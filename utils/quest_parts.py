# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
"""The parts of a quest (#2577): a plot entry may list the deeds that it needs, one or several.

    "parts": [{"id": "north", "label": "Mend the north mill",
               "done": {"checks": [{"locationId": "A02", "stat": "skill:athletics", "dc": 12}]}}, ...]

The engine keeps each part as a quest of its own (`SQ001.north`) that the entry
requires, so it refuses to complete the entry while a part is open. `done` names
what the game can see for itself; any one way is enough:

- checks: a check won there with that skill and DC ("missedToo": a missed one too;
  "needs": item keys, without one of which in the party's packs nobody can try it);
- handedOver: the party had the item, and has it no more, at that place;
- found: the party took the item;
- resolved, visited: as in `completion`; with `standsDown` a foe who stood down on record is resolved too;
- solved: the module's puzzle is on record as solved.

A puzzle by which a foe lets the party pass and the end of that foe do the same part.

A part without a way that can be seen is the storyteller's to report by its id.
`locationId` is the place of a part whose ways name none (a thing found, a puzzle).
`after` names parts of the same entry without which this one cannot be done: when
it is done, so are they, whoever saw it. A check is its deed only when it was made
after those of them that the game can see were done, and while the engine's book
of things (core/nql/things.py) does not say that nobody has what it needs: any
other was for something else.
An entry that is a search may say where the party can hear of its goal:
`"tells": ["A03", "B01"]`, places that are not its own. utils/quest_leads.py sends
the party to one of them first. Without it, it leads to the goal at once.
The lists are read from the played file, as `completion` is: a game that began
without them plays as before. Only ids, numbers and records are compared, never
words. utils/quest_record.py declares the parts and closes them.
"""
import re
from typing import Any, Dict, List, Optional, Tuple

FIELD = "parts"
TELLS = "tells"
NEEDS = "needs"
MOST = 12
_ID = re.compile(r"[a-z][a-z0-9_-]{0,31}")
# What a row of each way must name.
_ROWS = {
    "checks": {"locationId": str, "stat": str, "dc": int},
    "handedOver": {"itemKey": str, "locationId": str},
    "resolved": {"locationId": str, "occupant": str},
}
_LISTS = ("found", "solved", "visited")
WHEN = "doneWhen"  # an entry's own sentence, for the storyteller: "Done when ..."
WHEN_FORM = "Done when "


def _said(value, kind):
    return type(value) is kind and value != ""


def read(entry) -> List[Dict[str, Any]]:
    """The entry's parts, or [] when it has none or the list is not usable as a
    whole: a quest that lost one of its parts would close too early."""
    rows = entry.get(FIELD) if isinstance(entry, dict) else None
    if not isinstance(rows, list) or not 1 <= len(rows) <= MOST:
        return []
    for row in rows:
        if (not isinstance(row, dict) or not _said(row.get("id"), str) or not _ID.fullmatch(row["id"])
                or not _said(row.get("label"), str) or not row["label"].strip()):
            return []
    return rows if len({row["id"] for row in rows}) == len(rows) else []


def _ids(record, field) -> List[str]:
    ids = record.get(field) if isinstance(record, dict) else None
    return ids if isinstance(ids, list) and all(_said(ident, str) for ident in ids) and len(set(ids)) == len(ids) else []


def tellers(entry) -> List[str]:
    """The places where the party can hear of a search's goal, in the author's order, or []."""
    return _ids(entry, TELLS)


def things(check) -> List[str]:
    """The item keys of which this check needs one, in the author's order, or []."""
    return _ids(check, NEEDS)


def ways(part) -> Dict[str, list]:
    """The usable rows of `done`, by kind. What cannot be used is left out: the
    part stays the storyteller's."""
    from core.managers import checks_state

    done = part.get("done") if isinstance(part, dict) else None
    if not isinstance(done, dict):
        return {}
    out = {}
    for kind, named in _ROWS.items():
        rows = [row for row in (done.get(kind) if isinstance(done.get(kind), list) else ())
                if isinstance(row, dict) and all(_said(row.get(key), form) for key, form in named.items())
                and (kind != "checks" or checks_state.lasts(row["stat"]))]
        if rows:
            out[kind] = rows
    for kind in _LISTS:
        ids = [value for value in (done.get(kind) if isinstance(done.get(kind), list) else ()) if _said(value, str)]
        if ids:
            out[kind] = ids
    return out


def either(part, pairs) -> Dict[str, Any]:
    """The part, done by the end of a foe as well as by the puzzle with which that foe lets the party pass, when it
    names one of the two. ``pairs``: [(puzzle id, place, occupant id)] (quest_record._puzzles_of_foes)."""
    way = ways(part)
    named = {(row["locationId"], row["occupant"]) for row in way.get("resolved", ())}
    solved = [puzzle for puzzle, *foe in pairs if tuple(foe) in named and puzzle not in way.get("solved", ())]
    ended = [dict(locationId=place, occupant=who) for puzzle, place, who in pairs
             if puzzle in way.get("solved", ()) and (place, who) not in named]
    if not solved and not ended:
        return part
    done = {**part["done"], "solved": [*way.get("solved", ()), *solved], "resolved": [*way.get("resolved", ()), *ended]}
    return {**part, "done": done}


def before(own, key) -> List[str]:
    """The full ids of the entry's parts that are done when this one is: those that
    it comes `after`, and those that they do."""
    entry, out, todo = key[:len(key) - len(own[key]["id"])], [], [key]
    while todo:
        named = own[todo.pop()].get("after")
        for ident in named if isinstance(named, list) else ():
            other = entry + ident if isinstance(ident, str) else None
            if other in own and other != key and other not in out:
                out.append(other)
                todo.append(other)
    return out


def goals(entry) -> set:
    """Every place where a typed deed of this entry is done."""
    block = entry.get("completion") if isinstance(entry.get("completion"), dict) else {}
    own = {row.get("locationId") for row in block.get("resolved") or () if isinstance(row, dict)}
    return own.union(room for room in block.get("visited") or () if isinstance(room, str)).union(*map(rooms, read(entry)))


def rooms(part) -> set:
    """Every place that a usable way of this part names, or else its own."""
    way = ways(part)
    named = {row["locationId"] for rows in way.values() for row in rows if isinstance(row, dict)} | set(way.get("visited", ()))
    return named or {part["locationId"]} if _said(part.get("locationId"), str) else named


def lies_at(part, seen) -> set:
    """Where the thing lies that this part gives away, when that is its only way and the party has no such thing;
    else nothing. ``seen``: the records (Seen)."""
    way = ways(part)
    if set(way) != {"handedOver"}:
        return set()
    items = [seen.item(row["itemKey"]) for row in way["handedOver"]]
    if any(map(seen.is_held, items)):
        return set()
    return {room for item in items for kind, room in seen.things.get(item, ()) if kind == "lies"}


def declared(plot) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """{entry id: {part's full id: part}} in authored order."""
    from utils.quest_record import entries

    rows = [(ident, entry) for ident, _, entry in entries(plot) if isinstance(ident, str) and ident.strip()]
    ids = [ident for ident, _ in rows]
    out = {}
    for ident, entry in rows:
        own = {"%s.%s" % (ident, row["id"]): row for row in read(entry)}
        if own and ids.count(ident) == 1 and not own.keys() & set(ids):
            out[ident] = own
    return out


def with_entries(plot) -> List[Tuple[Any, Any, Dict[str, Any]]]:
    """quest_record.entries, each followed by its parts: (id, parent id or None, record)."""
    from utils.quest_record import entries

    parts, out = declared(plot), []
    for ident, parent, entry in entries(plot):
        out.append((ident, parent, entry))
        if isinstance(ident, str):
            out += [(key, ident, row) for key, row in parts.get(ident, {}).items()]
    return out


def _same_end(plot, people) -> List[str]:
    """A person or a group ends once. Two deeds that only the end of the same one can do are one deed: the second
    would wait for somebody who is gone. Any one way is enough, for a part and for a `completion`: whoever else is
    named, and a place to be visited, do it too. Two quests may end with the same one when the `completion` of both
    says so, but not two plot points: the later one would be over before it has begun."""
    from utils.quest_record import entries

    def ended(way):
        return {people.get((row["locationId"], row["occupant"]), "%s/%s" % (row["locationId"], row["occupant"]))
                for row in way.get("resolved", ())}

    parts, wanted, wished = declared(plot), {}, {}
    for ident, parent, entry in entries(plot):
        if not isinstance(ident, str):
            continue
        authored = ways({"done": entry.get("completion")})
        wished[ident] = (parent is not None, ended(authored))
        for key, way in ({key: ways(part) for key, part in parts[ident].items()} if ident in parts else {ident: authored}).items():
            if set(way) == {"resolved"} and len(ended(way)) == 1:
                wanted.setdefault(ended(way).pop(), []).append((key, ident))

    def together(who, one, other):
        return one != other and any(wished[ident][0] for ident in (one, other)) and all(who in wished[ident][1] for ident in (one, other))

    own, out = {key for rows in parts.values() for key in rows}, []
    for who, keys in wanted.items():
        keys = [key for key, ident in keys if any(key != other and not together(who, ident, entry) for other, entry in keys)]
        if own & set(keys):
            out.append("%s: the end of %s is the deed of %s too, and it can happen only once"
                       % (keys[-1], who, " and ".join(keys[:-1])))
    return out


def faults(plot, rooms, occupants_at, items, puzzles, people=None) -> List[str]:
    """What a part names that the module does not have, one line each. ``rooms`` is
    {location id: location}, ``items`` and ``puzzles`` the module's own ids, ``people``
    {(place, name slug): id} of those who are at several places (quest_record.declared_people)."""
    from utils.quest_record import entries

    out = ["%s: parts are not usable" % ident for ident, _, entry in entries(plot) if FIELD in entry and not read(entry)]
    for ident, _, entry in entries(plot):
        told = tellers(entry)
        if TELLS in entry and not told:
            out.append("%s: `tells` is not usable" % ident)
        out += ["%s: place %r in `tells` is not a location" % (ident, room) for room in told if room not in rooms]
        out += ["%s: place %r in `tells` is where the quest leads" % (ident, room) for room in told if room in goals(entry)]
    for own in declared(plot).values():
        for key, part in own.items():
            way = ways(part)
            after = part.get("after", [])
            if (not isinstance(after, list) or len(set(map(str, after))) != len(after)
                    or any(ident == part["id"] or ident not in [row["id"] for row in own.values()] for ident in after)
                    or any(key in before(own, other) for other in before(own, key))):
                out.append("%s: `after` names something else than other parts of its quest" % key)
            done = part.get("done", {})
            for kind, rows in done.items() if isinstance(done, dict) else [("nothing", None)]:
                if len(way.get(kind, ())) != (len(rows) if isinstance(rows, list) else -1):
                    out.append("%s: `done` names %s that the game cannot use" % (key, kind))
            places = [row["locationId"] for kind in _ROWS for row in way.get(kind, ())] + way.get("visited", [])
            places += [part["locationId"]] if "locationId" in part else []
            out += ["%s: place %r is not a location" % (key, place) for place in places
                    if not isinstance(place, str) or place not in rooms]
            checks = way.get("checks", [])
            out += ["%s: `needs` of a check is not usable" % key for row in checks if NEEDS in row and not things(row)]
            out += ["%s: its checks at %s do not need the same things" % (key, room)  # one sentence tells of them all
                    for room in dict.fromkeys(row["locationId"] for row in checks)
                    if len({frozenset(things(row)) for row in checks if row["locationId"] == room}) > 1]
            out += ["%s: %r is not an occupant of %s" % (key, row["occupant"], row["locationId"])
                    for row in way.get("resolved", ())
                    if row["locationId"] in rooms and row["occupant"] not in occupants_at(rooms[row["locationId"]])]
            out += ["%s: item %r is not one the game can use" % (key, item)
                    for item in [row["itemKey"] for row in way.get("handedOver", ())] + way.get("found", [])
                    + [item for row in checks for item in things(row)] if item not in items]
            out += ["%s: puzzle %r is not a puzzle of the module" % (key, item)
                    for item in way.get("solved", ()) if item not in puzzles]
    return out + _same_end(plot, people or {})


def deed(stat) -> str:
    """'skill:sleight-of-hand' -> 'Sleight of Hand', 'check:strength' -> 'Strength'."""
    from core.nql import checks

    text = checks.label(stat)
    return text[:-len(" check")] if text.endswith(" check") else text


def _listed_as(stat, dc) -> Tuple[str, str]:
    """How a room's dcChecks list opens the line of this check, in both authored forms:
    'Athletics DC 12:' and 'Strength (Athletics) DC 12:'."""
    from core.nql import srd_stats

    kind, _, name = stat.partition(":")
    ability = srd_stats.SKILLS.get(name) if kind == "skill" else None
    plain = "%s DC %d:" % (deed(stat), dc)
    return plain, ("%s (%s) DC %d:" % (ability.capitalize(), deed(stat), dc) if ability else plain)


def spent_checks(module, room, states, *, root=".") -> Dict[Tuple[str, int], str]:
    """{(stat, DC): label} of the checks that at this place belong only to parts that
    are over. ``states`` is {part's full id: status}."""
    from utils import quest_record as quests

    over, still = {}, set()
    for own in quests.played_parts(root, module).values():
        for key, part in own.items():
            for row in ways(part).get("checks", ()):
                if row["locationId"] != room:
                    continue
                if states.get(key) in ("completed", "failed"):
                    over.setdefault((row["stat"], row["dc"]), " ".join(part["label"].split()))
                else:
                    still.add((row["stat"], row["dc"]))
    return {check: label for check, label in over.items() if check not in still}


def without_spent(location, spent):
    """The room without the listed checks of parts that are over. A line that the
    room holds twice stays: it may be another deed."""
    rows = location.get("dcChecks")
    if not spent or not isinstance(rows, list):
        return location
    gone = []
    for stat, dc in spent:
        named = [i for i, line in enumerate(rows) if isinstance(line, str) and line.startswith(_listed_as(stat, dc))]
        gone += named if len(named) == 1 else []
    return dict(location, dcChecks=[line for i, line in enumerate(rows) if i not in gone]) if gone else location


def owner(parts, ident) -> Optional[str]:
    """The entry that this part belongs to, or None."""
    return next((entry for entry, own in parts.items() if ident in own), None)


# What the game sees ---------------------------------------------------------

class Seen:
    """The records a part's ways are held against, each read once and only when
    a part asks for it."""

    def __init__(self, module, places, *, root="."):
        self.module, self.places, self.root = module, places, root
        self._kept: Dict[str, Any] = {}

    def _once(self, name, read_it):
        if name not in self._kept:
            self._kept[name] = read_it()
        return self._kept[name]

    @property
    def party(self):
        from utils.encoding_utils import safe_json_load
        import os

        return self._once("party", lambda: safe_json_load(os.path.join(self.root, "party_tracker.json")) or {})

    @property
    def here(self) -> str:
        """The party's place in this module, or ""."""
        if str(self.party.get("module") or "").replace(" ", "_") != self.module:
            return ""
        return str((self.party.get("worldConditions") or {}).get("currentLocationId") or "")

    @property
    def checks(self):
        from core.managers import checks_state

        return self._once("checks", checks_state.load_checks_state)

    @property
    def things(self) -> Dict[str, set]:
        """Where the engine keeps the module's things (core/nql/things.py)."""
        from core.nql import things

        return self._once("things", lambda: things.where(self.module, root=self.root))

    def is_held(self, item) -> bool:
        """Whether the thing is the party's, in a pack or in its own chests."""
        return any(kind in ("has", "chest") for kind, _ in self.things.get(item, ()))

    @property
    def people(self) -> Dict[Tuple[str, str], str]:
        """Whom the engine keeps at another place than a row names them (quest_record.on_record)."""
        from utils.quest_record import declared_people

        return self._once("people", lambda: declared_people(self.module, root=self.root))

    @property
    def solved(self) -> set:
        from core.nql.event_xp import solved_puzzles

        return self._once("solved", lambda: solved_puzzles(self.module, self.root))

    @property
    def marked(self) -> set:
        """The parts that the game has closed by itself (quest_record.parts_marked)."""
        from utils.quest_record import parts_marked

        return self._once("marked", lambda: parts_marked(self.module, root=self.root))

    def item(self, key) -> Optional[str]:
        from core.nql.item_catalog import module_catalog_id

        return module_catalog_id(self.module, key)

    def scored(self, row) -> List[int]:
        """The numbers of the checks on record that this row names."""
        from core.managers import checks_state

        kept = checks_state.kept_checks(self.checks, "placeWon")
        if row.get("missedToo") is True:
            kept += checks_state.kept_checks(self.checks, "placeMissed")
        return [n for r, n in kept if r["place"][0].replace(" ", "_") == self.module and r["place"][1] == row["locationId"]
                and r["stat"] == row["stat"] and r["dc"] == row["dc"]]

    def found(self, key) -> bool:
        """The party has or had it: it is somewhere else than where it lies from the beginning."""
        return any(kind != "lies" for kind, _ in self.things.get(self.item(key), ()))

    def handed_over(self, row) -> bool:
        """The last one that the party had left it in this place, wherever the party is now, and it has no other since."""
        item = self.item(row["itemKey"])
        return ("last", row["locationId"]) in self.things.get(item, ()) and not self.is_held(item)

    def ready(self, check) -> Optional[bool]:
        """Whether one of the things that this check needs is in the packs of the party. False only while one still lies
        where the party can fetch it. None when nothing can be said of it: it left them here and may be at work, it lies
        in the party's own chest, nobody knows where it is, or it is gone for good (used up or given away elsewhere, or
        with somebody who left). Then the check is as open to the party as one that needs nothing."""
        items = [self.item(thing) for thing in things(check)]
        if not items or None in items or not self.things:
            return None
        at = {place for item in items for place in self.things.get(item, ())}
        if any(kind == "has" for kind, _ in at):
            return True
        here = {("left", check["locationId"]), ("last", check["locationId"])}
        if at & here or any(kind in ("chest", "unknown") for kind, _ in at):
            return None
        return False if any(kind == "lies" for kind, _ in at) else None


NOT_BY_CHECK = -1


def met(part, seen: Seen, completion_met, after=NOT_BY_CHECK) -> Optional[int]:
    """None when none of the part's ways is on record; else the number of the first check
    since ``after`` that did it, or NOT_BY_CHECK. `completion_met` is quest_record's test of
    visited and resolved."""
    way = ways(part)
    state = {key: way[key] for key in ("visited", "resolved") if key in way}
    if "resolved" in state:
        state["resolved"] = [{**row, "home": seen.people.get((row["locationId"], row["occupant"]))} for row in way["resolved"]]
    if (state and completion_met(state, seen.module, seen.places, seen.root)
            or any(seen.handed_over(row) for row in way.get("handedOver", ()))
            or any(seen.found(key) for key in way.get("found", ()))
            or any(key in seen.solved for key in way.get("solved", ()))):
        return NOT_BY_CHECK
    return min((n for row in way.get("checks", ()) for n in seen.scored(row) if n > after), default=None)


def without_its_thing(part, seen: Seen) -> int:
    """The number of the last check on record that was made while nobody in the party has what it needs, or NOT_BY_CHECK.
    It was for something else: it is no deed of this part, now or when the thing is there."""
    return max((n for row in ways(part).get("checks", ()) if seen.ready(row) is False for n in seen.scored(row)),
               default=NOT_BY_CHECK)


def needs(own, key, still_open) -> List[str]:
    """Which of the open parts this one comes `after`, of those that the game can see for itself."""
    return [other for other in before(own, key) if other in still_open and ways(own[other])]


def taken_back(module, part, *, root=".") -> None:
    """The storyteller took this part back: what was handed over for it until now counts no more."""
    from core.nql import things

    seen = Seen(module, (), root=root)
    left = [(seen.item(row["itemKey"]), row["locationId"]) for row in ways(part).get("handedOver", ())]
    if left:
        things.taken_back(module, left, root=root)


def ask_for_things(parts) -> bool:
    """Whether a part of these quests is done by a thing, or a check of it needs one."""
    return any({"found", "handedOver"} & way.keys() or any(things(row) for row in way.get("checks", ()))
               for own in parts.values() for way in map(ways, own.values()))


# What is told ---------------------------------------------------------------

def standing(module, *, root=".") -> List[Tuple[str, str, List[Dict[str, Any]]]]:
    """[(entry id, title, its parts with "id", "label", "state", "part")] for every
    quest in progress that has parts; state is done, failed or open."""
    from utils import quest_record as quests

    module = (module or "").replace(" ", "_")
    parts = quests.played_parts(root, module)
    view = quests.quest_view(module, root=root) if parts else None
    if not view:
        return []
    titles = quests._titles(module, root)
    return [(ident, titles[ident], _part_rows(own, view))
            for ident, own in parts.items()
            if ident in titles and str((view.get(ident) or {}).get("status")) == "started"]


def _part_rows(own, view):
    states = {"completed": "done", "failed": "failed"}
    return [{"id": key, "label": " ".join(part["label"].split()), "part": part,
             "state": states.get(str((view.get(key) or {}).get("status")), "open")}
            for key, part in own.items()]


def aimed_at(won, *, root=".") -> List[str]:
    """The occupant ids at whom this won check was aimed: an open part has it among its ways, beside the end of a foe of
    the same place, and names everybody there who could be meant (_nobody_else). Not a check made without the thing that
    it needs. ``won``: its typed record."""
    module, place = won["place"][0].replace(" ", "_"), won["place"][1]
    seen, out = Seen(module, (), root=root), []
    for _, _, rows in standing(module, root=root):
        for row in rows:
            way = ways(row["part"])
            if row["state"] != "open" or not any(
                    (check["locationId"], check["stat"], check["dc"]) == (place, won["stat"], won["dc"])
                    and seen.ready(check) is not False for check in way.get("checks", ())):
                continue
            named = [oid for foe in way.get("resolved", ()) if foe["locationId"] == place
                     for oid in ("occ:%s/%s/%s" % (module, place, foe["occupant"]), seen.people.get((place, foe["occupant"]))) if oid]
            out += named if named and _nobody_else(named, won["stat"], seen, place) else []
    return list(dict.fromkeys(out))


def _nobody_else(named, stat, seen: Seen, place) -> bool:
    """Whether at this place the engine has nobody on record, now, who could be meant by this check but those ``named``:
    another creature for Animal Handling, another person for a talk, or somebody else of the kind of those who are named.
    The player persuaded one person, and the villain who stood beside her was paid for (evening 47). Companions are not
    counted, nor those who left or died. False when the record cannot be read."""
    from core.managers.campaign_manager import default_visible_waits
    from core.nql import occupants

    spot = occupants.place_id(seen.module, place)
    with default_visible_waits("who_is_here"):
        answer = occupants.request(view=(spot,), root=seen.root, create=False)
    if not answer or not answer.get("ok"):
        return False
    ours = {row.get("occupantId") for row in seen.party.get("partyNPCs") or []}
    here = {row["id"]: row["kind"] for row in answer["live_state"]["occupants"]
            if row["location"] == spot and row.get("count") != 0 and row["id"] not in ours}
    meant = {"creatures" if stat == "skill:animal-handling" else "person"} | {here[oid] for oid in named if oid in here}
    return all(oid in named for oid, kind in here.items() if kind in meant)


def visits(module, live, here):
    """Only this adventure's recorded visits, including the starting place."""
    prefix = "loc:%s/" % module
    places = {place[len(prefix):] for place in (live.get("map") or {}).get("visited", ())
              if isinstance(place, str) and place.startswith(prefix)}
    places.update(row["place"][len(prefix):] for row in (live.get("journal") or {}).get("entries", ())
                  if row.get("kind") in ("arrival", "departure") and str(row.get("place")).startswith(prefix))
    return places | {here}


def known(part, seen, *, completed=False):
    """One display rule for an inferred task, its checklist and the next-step notice.
    A visit (or doing the deed) does not prove the party found a particular
    item: even a check can have a different solution."""
    if not completed and not rooms(part).intersection(seen.places):
        return False
    way = ways(part)
    items = set(way.get("found", ()))
    items.update(row["itemKey"] for row in way.get("handedOver", ()))
    items.update(item for check in way.get("checks", ()) for item in things(check))
    return all(seen.found(item) for item in items)


def journal(module, *, root=".", withheld=None) -> Dict[str, List[Dict[str, str]]]:
    """Visible parts of each started quest. A single deed is the quest itself.
    Report even a single withheld deed so the page can omit revealing prose."""
    import os
    from utils import quest_leads, quest_record as quests

    module = (module or "").replace(" ", "_")
    parts = quests.played_parts(root, module)
    if not parts:
        return {}
    public = {key for key, _, entry in quests.entries(quest_leads._authored(module, root)) if quest_leads.FIELD in entry}
    inferred = parts.keys() - public
    if withheld is not None:
        withheld.update(inferred)
    view = quests.quest_view(module, root=root)
    if not view:
        return {}
    titles = quests._titles(module, root)
    seen = Seen(module, set(), root=root)
    if inferred:
        try:
            live = quests.load(os.path.join(root, "live_state.json"))
            seen.places = visits(module, live, seen.here)
        except (OSError, ValueError, TypeError, AttributeError, RuntimeError):
            pass  # no proof of a visit
    out = {}
    for ident, own in parts.items():
        status = (view.get(ident) or {}).get("status")
        if status not in ("started", "completed", "failed"):
            continue
        rows = _part_rows(own, view)
        shown = [row for row in rows if ident in public or known(row["part"], seen, completed=row["state"] == "done")]
        if withheld is not None and len(shown) == len(rows):
            withheld.discard(ident)
        if status == "started" and ident in titles and len(rows) > 1 and shown:
            out[ident] = [{"label": row["label"], "state": row["state"]} for row in shown]
    return out


# The replayed words (replay95, replay102, replay141), byte for byte: a changed word needs a new replay.
_KEPT = 'the quest "%s" (%s) has parts, and the game keeps them.%s'
_DONE_STAYS = (" A part that is done stays done: the people there know it, and nobody does it a second time. An open part "
               "is not done, whatever was said before.")
_LEAVE_TO_GAME = (' The game marks a part when it happens and closes the quest with the last one: send no updatePlot with '
                  '"completed" for %s.')
_LOST = (' A failed part can never be done, so the quest cannot be completed any more: when its story is over, send '
         'updatePlot with "failed" for %s.')
_REPORT = 'send updatePlot with plotPointId "%s" and "completed" in the reply that tells it.'
_HERE = ' Here "%s" is done %s.%s When the party does it in another good way%s, ' + _REPORT
_HERE_GIVES = (' Here "%s" is done when the party hands over the %s: the reply that tells it records that with transferItem, '
               'also to somebody outside the party, or with updateCharacterInfo where nobody takes it, and the game marks the '
               'part. Only when the party does it in another good way, without handing it over, ' + _REPORT)
_ONLY_YOU = ' Only you can tell when "%s" is done: ' + _REPORT
_ONLY_YOU_WHEN = "only you can tell when %s: " + _REPORT  # a main step without a deed that the game sees
_REVIEW = (" A done part may be told, shown and used, without a check, and needs no updatePlot. A draft that says an open "
           "part is done is wrong, unless the party does it in this turn; it then sends updatePlot with that part's id and "
           "\"completed\", and if only that is missing, ask for it.")
_REVIEW_CHECK = (' Here "%s" needs a won check first: %s.%s Only another good way, one that needs no such check, goes '
                 "without it.")
_NEEDS = ' That check needs %s, and %s. When the party tries with something else in its place, that fails: '
_NEEDS_TOLD = _NEEDS + "tell it in the same reply, and ask for no check."
_NEEDS_REVIEW = _NEEDS + "a draft that tells it at once is right, and a draft that asks for a check is wrong."
_READY = {True: "the party has it here", False: "nobody in the party has it"}
_REVIEW_SEEN = (' Here "%s" is also done %s: the game sees that itself, so ask for no updatePlot then, and never reject a draft '
                'only because it sends one.')
_REVIEW_MARKS = (' The game itself marks "%s" as done when %s: ask for no updatePlot then, and never reject a draft only '
                 "because it sends one.")
_REVIEW_WON = (' The game has already marked "%s" as done by the check %s: ask for no updatePlot for it, and never reject a '
               "draft only because it sends one.")
_REVIEW_LEAVE = (' The game closes the quest itself: ask for no updatePlot with "completed" for %s, and never reject a '
                 "draft only because it sends one.")
_REVIEW_LOST = " A failed part can never be done, so this quest cannot be completed any more."
# Goes back to the storyteller with a draft that asks for such a check.
SPENT_CHECK = ('rollCheck %s DC %d is the check for "%s", and that is over. Nobody does it a second time: leave the check '
               "out and tell what the character finds. If the player tries something else here, keep the check.")
MOST_TOLD = 2048  # bytes of the storyteller's words on parts; a second quest goes before a name is cut


def _lists(rows) -> str:
    out = ""
    for state, word in (("done", "Done"), ("failed", "Failed"), ("open", "Still open")):
        named = ['"%s"%s' % (row["label"], " (%s)" % row["id"] if state == "open" else "")
                 for row in rows if row["state"] == state]
        if named:
            out += " %s: %s." % (word, ", ".join(named))
    return out


def _seen_here(part, seen: Seen) -> Optional[Tuple[str, str]]:
    """How the game itself can see this open part done at the party's place now:
    ("check", the checks) or ("gives", the thing), or None. A thing that the party
    has only in the story is none: then the part is the storyteller's to report."""
    from core.nql import item_catalog

    way = ways(part)
    checks = ["%s DC %d" % (deed(row["stat"]), row["dc"]) for row in way.get("checks", ()) if row["locationId"] == seen.here]
    if checks:
        return "check", " or ".join(dict.fromkeys(checks))
    for row in way.get("handedOver", ()):
        item = seen.item(row["itemKey"])
        if row["locationId"] == seen.here and seen.is_held(item):
            return "gives", item_catalog.entry(item)["name"]
    return None


def _needed_here(part, seen: Seen) -> Optional[Tuple[str, bool]]:
    """What the checks of this part at the party's place need, by name, and whether the party has it here. None when they
    need nothing, or not all the same, or when nothing can be said of it (Seen.ready): then the note is as it always was."""
    from core.nql import item_catalog

    checks = [row for row in ways(part).get("checks", ()) if row["locationId"] == seen.here]
    ready = seen.ready(checks[0]) if len({frozenset(things(row)) for row in checks}) == 1 else None
    if ready is None:
        return None
    names = [" ".join(item_catalog.entry(seen.item(thing))["name"].split()) for thing in things(checks[0])]
    return " or ".join('"%s"' % name for name in names), ready


def _scored_here(part, seen: Seen) -> str:
    """The checks on record at the party's place by which this done part was seen, for the reviewer: it asked for a
    report of what the check of this very turn had done (seat 44, calls 1739 and 1928)."""
    checks = ["%s DC %d" % (deed(row["stat"]), row["dc"]) for row in ways(part).get("checks", ())
              if row["locationId"] == seen.here and seen.scored(row)]
    return " and ".join(dict.fromkeys(checks))


def _marked_by_draft(part, seen: Seen) -> List[str]:
    """The actions of a draft by which the game sees this open part done, for the reviewer: it demanded a report that
    nobody has to send, and three good drafts were lost (seat 45, call 176). A won check is on record before the draft
    is written, and what is handed over counts only at its own place (_seen_here). Not the end of somebody: who only
    fled, or keeps a truce, is no end for the game, and that part must still be reported."""
    from core.nql import item_catalog

    way = ways(part)
    things = [name for name in ((item_catalog.entry(seen.item(key)) or {}).get("name") for key in way.get("found", ())) if name]
    return (["transitionLocation brings the party to %s" % room for room in way.get("visited", ())]
            + ["acquireItem takes the %s" % name for name in things]
            + ["resolvePuzzle solves %s" % puzzle for puzzle in way.get("solved", ())])


def _only_told(part, seen: Seen) -> bool:
    """A part without any way that the game can see, or one whose thing should be
    handed over here and is not a thing of the game."""
    way = ways(part)
    return not way or any(row["locationId"] == seen.here for row in way.get("handedOver", ()))


def _words(ident, title, rows, seen: Seen) -> Tuple[str, str]:
    lost = any(row["state"] == "failed" for row in rows)
    head = _KEPT % (title, ident, _lists(rows))
    told, review = head + _DONE_STAYS + (_LOST if lost else _LEAVE_TO_GAME) % ident, head + _REVIEW
    own, still_open = {row["id"]: row["part"] for row in rows}, {row["id"] for row in rows if row["state"] == "open"}
    for row in rows:
        if row["state"] != "open":
            won = _scored_here(row["part"], seen) if row["state"] == "done" else ""
            review += _REVIEW_WON % (row["label"], won) if won else ""
            continue
        how = _seen_here(row["part"], seen)
        need = _needed_here(row["part"], seen) if how and how[0] == "check" else None
        if how and how[0] == "check" and needs(own, row["id"], still_open) and (need is None or need[1]):
            pass  # a check is no deed of this part yet; that nobody has what it needs is true before that too
        elif how and how[0] == "check":
            asks = [words % (need[0], _READY[need[1]]) if need else "" for words in (_NEEDS_TOLD, _NEEDS_REVIEW)]
            told += _HERE % (row["label"], "by a won check: " + how[1], asks[0], " that needs no such check", row["id"])
            review += _REVIEW_CHECK % (row["label"], how[1], asks[1])
        elif how:
            told += _HERE_GIVES % (row["label"], how[1], row["id"])
            review += _REVIEW_SEEN % (row["label"], "when the party hands over the " + how[1])
        elif _only_told(row["part"], seen):
            told += _ONLY_YOU % (row["label"], row["id"])
        by_draft = _marked_by_draft(row["part"], seen)
        if by_draft and row["id"] not in seen.marked:  # taken back: the game marks no part a second time
            review += _REVIEW_MARKS % (row["label"], " or ".join(by_draft))
    return told, review + (_REVIEW_LOST if lost else _REVIEW_LEAVE % ident)


def _by_word(module, plot, root) -> List[Tuple[str, str]]:
    """The words on each main step in progress whose end the game cannot see, by what its author wrote that it is done
    by. A step with parts has their labels, and one that names somebody is over with them."""
    from utils import quest_record as quests

    own, view, told = declared(plot), quests.quest_view(module, root=root) or {}, []
    for ident, parent, entry in quests.entries(plot):
        when, end = entry.get(WHEN), entry.get("completion")
        if (parent is None and ident not in own and _said(when, str) and when.startswith(WHEN_FORM)
                and not (isinstance(end, dict) and end.get("resolved"))
                and str((view.get(ident) or {}).get("status")) == "started"):
            told.append((_ONLY_YOU_WHEN % (" ".join(when[len(WHEN_FORM):].split()).rstrip("."), ident), ""))
    return told


def notes(module, *, root=".") -> Optional[Tuple[str, str]]:
    """(the storyteller's note, its reviewer's note or "") on the quests in progress that have parts and to which the
    party's place belongs, and on the main steps that only the storyteller can end; or None."""
    from utils import quest_record as quests

    seen = Seen((module or "").replace(" ", "_"), (), root=root)
    plot = quests.played_plot(root, seen.module)
    about = {ident: entry.get("involvedLocations") for ident, _, entry in quests.entries(plot)}
    own = []
    for ident, title, rows in standing(module, root=root):
        here = any(seen.here in rooms(r["part"]) for r in rows)
        if here or not about.get(ident) or seen.here in about[ident]:
            own.append((not here, ident, title, rows))
    told = _by_word(seen.module, plot, root)
    first = len(told)
    own.sort(key=lambda row: row[0])
    told += [_words(ident, title, rows, seen) for _, ident, title, rows in own]
    left_out = []
    while len(told) > first + 1 and len(" ".join(words for words, _ in told[first:]).encode("utf-8")) > MOST_TOLD:
        told.pop()
        left_out.insert(0, own.pop()[1])
    if left_out:
        from utils.enhanced_logger import info

        info("QUEST PARTS: the turn's note is full (%d bytes); left out: %s" % (MOST_TOLD, ", ".join(left_out)), category="plot_updates")
    if not told:
        return None
    storyteller, reviewer = (" ".join(words[0].upper() + words[1:] for words in side if words) for side in zip(*told))
    return "Engine note: " + storyteller[0].lower() + storyteller[1:], reviewer and "Engine note for this review. " + reviewer
