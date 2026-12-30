# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
"""The Leads note (#2577): where the party can go next, from recorded facts.

A read-only projection for the player's journal: at most one main row and two
side rows, and while the main step is too hard for the hero, a row of places not
seen yet (``_untaken``). It makes no model call, no engine call and no write, and
it is never stored. ``notes`` tells the storyteller and its reviewer the same
rows, for one request each.

A quest is named only once it is started, so its title is already on the
journal page. Only a main step without its author's lead is named as soon as it
is open, with its title and its place (``_made``): that signpost is how the
party finds it. Any other place is named only once the party has been there. The
main quest's own area (or room) may be named as an approach when the party
already knows its single entrance and a road to it. Side quests list their
places for the author, not the player, so a side row carries the title alone.
Text is never read for meaning: only ids, statuses, the visited record and typed
links.

An author may add `publicLead` to a plot entry: ordered waypoints, each a task
label the player may be told, its place, and optionally the public road there.
Such a row shows the label, never the title. A quest that has not begun keeps it
back unless the author marks it `ready`; a main step tells it as well once the
party has been at that place for it, since the step before ended. The raw field
reaches no reader and no model: ``strip`` takes it out where the plot is read.

``ways`` lists the places one step from the party's own, from the game's map,
also places not seen yet: without them a player who looks for a way on is told
there is none. A way the author keeps secret is left out until the party has
walked it. Where only a door hints at one, nothing is listed. The same holds,
until it is walked, for a place whose secret way is marked `quiet`: somebody
there shows it, and a list without it would speak against them.

``trip`` names the goal of a trip that has stopped on its way, so that a player who
just goes on is taken there and not asked again.

``who`` tells the storyteller and its reviewer who is at the party's place, at
the places an author marks with `whoIsHere`: without it a player who asks there
for somebody who is elsewhere waits for an answer that nobody can bring.

``leads`` returns None when the records are busy, missing or disagree: the
journal is then shown as before. ``notes``, ``ways``, ``trip`` and ``who`` return None
in the same cases, and the requests are then sent as before.
"""
import heapq
import json
import os
import re
from functools import partial
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from utils import quest_parts, quest_record as quests

MAX_SIDE = 2
MAX_LABEL = 160
NONE_KNOWN = "No known leads yet."
TOO_HARD = "This may be too hard for you yet."
MAX_UNTAKEN = 3
_NOT_BEEN = "Places you have not been to yet: %s."
FIELD = "publicLead"
MAX_NOTE = 1024  # bytes of the storyteller's note as serialized
# The player's own line when a main step has ended: the ended steps, is or are, the next one.
_STEP_DONE = "Your journal: %s %s done. Next: %s."
_ENDED: Dict[str, Tuple[str, Set[str]]] = {}  # by game folder: the adventure, its main steps whose end was told
# The replayed wordings, byte for byte: a changed word needs a new replay.
_STORYTELLER = (
    "Engine note for the storyteller. Leads this party may be told, from the game's own records: ",
    " When the player asks where to go, what to do next or what to fight, the character who is speaking tells them these "
    "leads plainly, in their own voice, and names the first stop on the road. If nobody is there to speak, the narration "
    "tells them. Do not invent other places. When the player asks about something in the place where they are, answer only "
    "that. Then, and on any other turn, do not bring these leads up.")
_REVIEWER = (
    "Engine note for this review. The storyteller was given these public leads from the game's own records: ",
    " A character may tell the player any of them, with the places and roads as listed, without a check and without having "
    "been shown learning them. Do not reject a draft for that. The leads prove nothing else: no check passed, no hidden clue "
    "found, no travel made, no task finished, no fight safe. Judge every other place, road or claim by the usual rules. A "
    "draft that leaves the leads out is not wrong for that.")
_HEARD = "%s: the way is learned at %s"  # for both, where the goal is still to be found
_HARD = " (this is beyond the hero's strength for now, so say it may be too hard for them yet)"
# The same for the main lead when _UNTAKEN stands beside it: they were replayed together.
_HARD_GO = _HARD[:-1] + "; when the player sets out for it, the party goes: move it in this reply and do not ask again)"
_HARD_TOLD = (" The storyteller was also told this is beyond the hero's strength for now, so a character may warn that it "
              "may be too hard for them yet.")
# Places the party has seen the way to and never been to, for two of them. %s is the list.
_UNTAKEN = (
    "Engine note: the party is not strong enough for its main task yet. By the game's map there are places it has seen the "
    "way to and never been to, nearest first: %s. When the player asks for other work, for help with that task or for "
    "something to do first, the character who is speaking offers one or two of these as places the party could look at "
    "before. What is there is unknown: say so or say nothing about it, and begin no quest for it. If nobody is there to "
    "speak, the narration offers them. On any other turn, leave these places out.")
_UNTAKEN_REVIEWER = (
    "Engine note for this review. The storyteller was also told that the party is not strong enough for its main task yet, "
    "and was given places it has seen the way to and never been to, by the game's map: %s. A character may offer these "
    "places as something to look at first, and may say that what is there is unknown, without a check and without having "
    "been shown learning them. Do not reject a draft for that. It proves nothing else: no quest begun, nothing known about "
    "what is there. A draft that leaves them out is not wrong for that.")
# The ways on, for its three readers. %s is the one list; %s before it is the companion's name.
_WAYS_STORYTELLER = (
    "Engine note: the ways on from here, by the game's map: %s. %s When the player picks one, turns back "
    "the way they came or names a place further away, move the party there and do not ask. Name no other "
    "way unless the party has found it. On any other turn, leave these ways out.")
_NO_TRIP = (
    "When the player looks for a way, asks about one, or keeps going without choosing or naming a place, name them and "
    "ask which.")
# While a trip has stopped short of its goal: the goal's name, its id twice.
_TRIP = (
    "The party is on its way to %s (%s). When the player goes on without naming another place, newLocation is %s. When "
    "the player looks for a way or asks about one, name them and ask which.")
_WAYS_REVIEWER = (
    "Engine note for this review. The storyteller was given the ways on from here, by the game's map: %s. A character "
    "may name any of them, with these minutes, without a check and without having been shown learning them. Do not "
    "reject a draft for that. Naming a way moves nobody and proves nothing else.")
_WAYS_COMPANION = (
    "The ways on from here, as %s can see them: %s. When you are asked for a way, name these; never say there is "
    "none. Otherwise do not bring them up.")
# Who is here, for two of them. The first %s is the list, the second _ABSENT or nothing.
_WHO_STORYTELLER = (
    "Engine note: here at this place now, by the game's record: %s, and nobody else.%s Somebody who is not here cannot be "
    "fetched or asked from here, and these people say so. When the player asks to talk, or still waits for an answer, one "
    "of these gives it now, in this reply, unless this place's instructions start a fight first.")
_WHO_REVIEWER = (
    "Engine note for this review. The storyteller was told who is at this place now, by the game's record: %s, and nobody "
    "else.%s Any of them may come and answer when the player asks to talk, and may say who is not here, without a check and "
    "whatever was said before. Do not reject a draft for that. An answer opens no gate, wins no agreement and proves "
    "nothing else.")
_ABSENT = " %s is not at this place."
# For the reviewer alone: the foes here whom no action of the draft names, each with its id.
_STILL_HERE = (
    "Engine note for this review. The game's record still has these foes standing here: %s. An order or an agreement to "
    "leave in an earlier reply recorded nothing. If this draft tells that any of them have left this place, its actions need "
    "resolveOccupant for them: reject it when that is missing. If they are still here in this draft, even getting ready to "
    "go, it needs none: do not reject it for that.")
# For the reviewer alone, one for each quest here that only the storyteller can end and this draft does not. Title, id, id.
_LEFT_OPEN = (
    'Engine note for this review. The quest "%s" (%s) is in progress on the game\'s record, and the game cannot see its end '
    'by itself: only updatePlot with "completed" for %s closes it, and this draft sends none. If this draft tells, or the '
    "story before it shows, that its aim is reached, the draft needs that action: reject it when it is missing. If its aim "
    "is not reached yet, the draft needs none: do not reject it for that.")
# For the reviewer alone, on a move whose words nobody will read: the people whom the draft leaves here, and those words.
_LEFT_BEHIND = (
    "Engine note for this review. This draft leaves these people where they are: %s. If the storyteller's own words below "
    "have one of them go along with the party, reject the draft, category travel, and say that this person's moveOccupant "
    "to the stop is missing. A person who stays, sees the party off, points the way or declines is right as it is. Judge "
    "nothing else in these words; the player will not see them. The storyteller's words: %s")
_WAY_BACK = ", the way the party came"
_WAY_HARD = "; it may be too hard for the hero yet, say so"
# In module_declaration.json: [{"from": place id, "to": place id, "quiet": true or left out}]
HIDDEN_WAYS = "hiddenWays"
# In module_declaration.json: {place id: {"notHere": [occupant ids the player may ask for there], or left out}}
WHO_IS_HERE = "whoIsHere"
_ROOM = re.compile(r"[A-Z]{1,3}[0-9]{2}")
_WORD = {"unstarted": quests.NOT_STARTED, "started": quests.IN_PROGRESS,
         "completed": quests.COMPLETED, "failed": "failed"}


def leads(module: str, plot: Dict[str, Any], *, root: str = ".", by_quest=None, displayed=None) -> Optional[List[str]]:
    """The note's lines without its heading. `plot` is quest_record.module_plot's
    answer for `module`. An empty list means there is nothing to add. The phone
    has individual entries instead of a Leads box. Return each displayed
    direction with the ids of the deeds it replaces."""

    result = _read(module, plot, root, partial(_lines, displayed=displayed))
    if result is None:
        return None
    lines, inferred = result
    if by_quest is not None:
        by_quest.update(inferred)
    return lines


def notes(module: str, plot: Dict[str, Any], *, root: str = ".", door_turn=None, forward=None) -> Optional[Tuple[str, str]]:
    """(the storyteller's note, its reviewer's note) with the same leads, or None:
    a fight, no lead with a place, or unusable records."""
    return _read(module, plot, root, partial(_notes, door_turn=door_turn, forward=forward))


def ways(module: str, *, root: str = ".") -> Optional[str]:
    """The ways on from the party's place as one list in words, or None: a fight, no
    way to name, or unusable records."""
    return _read(module, None, root, _ways)


def too_hard_here(module: str, *, root: str = ".") -> Optional[str]:
    """The player's own line when the party's last move ended at a place that the records
    call too hard for the hero, or None; the first time there only, by the party's own moves.
    The author's mark for the place decides (``recommendedLevel`` of a publicLead), else the
    level its author gave the area. Once in an area, unless a place there is marked harder
    than all the party has been at. Not on the way out of an area as hard."""
    return _read(module, None, root, _hard_arrival)


def _hard_arrival(module, _, party, live, folder, authored, root):
    atlas, level = _Atlas(module, party, live, folder), _hero_level(party, root)
    came = _came_from(module, live, atlas.here)
    if not atlas.ready or level is None or came not in atlas.nodes:
        return None
    clean_leads(authored, [node["location_data"] for node in atlas.nodes.values()])
    prefix, area = "loc:%s/" % module, atlas.nodes[atlas.here]["area_id"]
    before = [entry["place"][len(prefix):] for entry in live["journal"]["entries"]
              if entry["kind"] in ("departure", "arrival") and entry["place"].startswith(prefix)][:-1]
    inside = [key for key in before if key in atlas.nodes and atlas.nodes[key]["area_id"] == area]
    marks: Dict[str, int] = {}
    for _, _, entry in quests.entries(authored):
        for way in entry[FIELD]["waypoints"] if FIELD in entry else ():
            if "recommendedLevel" in way:
                key = way["destinationLocationId"]
                marks[key] = max(marks.get(key, 1), way["recommendedLevel"])
    needed = marks.get(atlas.here) or atlas.area_level(atlas.here)
    told = any((marks.get(key) or atlas.area_level(key)) >= needed for key in inside)
    return TOO_HARD if needed > max(level, atlas.area_level(came)) and not told else None


def trip(module: str, *, root: str = ".") -> Optional[Tuple[str, str]]:
    """(name, place id) of the goal that the party's last move stopped short of, while the
    party still stands where that move ended (action_handler.last_move), or None."""
    return _read(module, None, root, _under_way)


def _under_way(module, _, party, live, folder, authored, root):
    from core.ai.action_handler import last_move

    goal = (last_move(party) or {}).get("goal")
    atlas = _Atlas(module, party, live, folder) if goal else None
    name = atlas.with_area.get(goal) if atlas and atlas.ready else None
    return (name, goal) if name else None


def with_ways(notes, listed, going=None):
    """(the storyteller's note, its reviewer's note) with the ways on after the leads. `going`
    is trip's answer: the storyteller alone is told where a trip under way goes on to."""
    asked = _TRIP % (*going, going[1]) if going else _NO_TRIP
    return _joined(notes, listed and (_WAYS_STORYTELLER % (listed, asked), _WAYS_REVIEWER % listed))


def who(module: str, *, root: str = ".") -> Optional[Tuple[str, str]]:
    """(the storyteller's note, its reviewer's note) on who is at the party's place, or
    None: a place without the author's mark, a fight, nobody there, or unusable records."""
    return _read(module, None, root, _who)


def with_who(notes, told):
    """The same two notes with who is here as the last words."""
    return _joined(notes, told)


def still_here(foes, actions, named) -> Optional[str]:
    """The reviewer's note on the foes on record here ((occupant id, row) each) whom no action of this draft names, or
    None: nobody is left to name, or the draft opens a fight. What a story tells of them is then not taken for a record."""
    if any(isinstance(action, dict) and action.get("action") == "createEncounter" for action in actions):
        return None
    told = ["%s [%s]" % (_crowd(row), oid) for oid, row in foes if oid not in named]
    return _STILL_HERE % _sentence(told) if told else None


def quest_to_ask(module, *, root=".") -> Optional[str]:
    """The one quest that this player turn's reviews ask about, or None: those here that only the storyteller can end
    (quest_record.left_to_the_story) take turns, as two such notes in one review misled it (checks_state.next_to_ask)."""
    from core.managers import checks_state

    told = {quests.quest_id(module, ident): ident for ident, _ in quests.left_to_the_story(module, root=root)}
    return told.get(checks_state.next_to_ask(list(told))) if told else None


def left_open(module, ident, actions, *, root=".") -> Optional[str]:
    """The reviewer's note on this quest (quest_to_ask), or None where it is over or this draft ends it."""
    title = dict(quests.left_to_the_story(module, root=root)).get(ident)
    if title is None or any(
            isinstance(action, dict) and action.get("action") == "updatePlot" and isinstance(action.get("parameters"), dict)
            and quests.ends_quest(action["parameters"])
            and quests._named_quest(action["parameters"], module, {ident: title}) == ident for action in actions):
        return None
    return _LEFT_OPEN % (title, ident, ident)


def left_behind(module, named, words, *, root=".") -> Optional[str]:
    """The reviewer's note on a move whose words (``words``) nobody will read, or None: nobody at the party's place is
    left behind by it. ``named`` are the occupant ids that its actions name."""
    return _read(module, None, root, lambda *read: _left_behind(read, named, words))


def who_to_ask(module, named, tow, *, root="."):
    """[(id, name)] of the people whom the storyteller's words on a move are asked about (core/ai/who_comes_along.py):
    those left behind by it whom its actions do not name (``named``), then those whom the engine takes along (``tow``)."""
    def people(module, _, party, live, *rest):
        names = {row["id"]: _label(_writable(row.get("name"))) for row in live["occupants"]}
        left = _left_here((module, _, party, live), set(named) | set(tow))
        return left + [(ident, names[ident]) for ident in tow if names.get(ident)]

    return _read(module, None, root, people) or []


def with_parts(notes, told):
    """The same two notes with the parts of quests (quest_parts.notes) as the last words."""
    return _joined(notes, told)


def _joined(notes, own):
    return tuple(" ".join(filter(None, pair)) for pair in zip(notes, own)) if notes and own else notes or own or None


def companion_ways(name, listed):
    return _WAYS_COMPANION % (name, listed)


def step_done(module: str, *, root: str = ".") -> Optional[str]:
    """The engine's line for the player's screen when a main step has ended and another is open,
    or None. Each end is told once; it waits until the journal has a next main step, as an author
    may hold one back until it has begun. The first look at an adventure only takes note, so a
    start, a load or a new adventure tells nothing old. The next step is the journal's own main
    lead: a place that the journal does not name is not named here."""
    from core.managers import checks_state

    if checks_state.pending_checks() or checks_state.pending_rest() is not None:
        return None  # nothing comes between the question for a roll and the roll
    module, key = str(module or "").replace(" ", "_"), os.path.abspath(root)
    found = _read(module, quests.module_plot(module, root=root), root, _done)
    if found is None:
        return None  # a fight or unusable records: told at a later look
    ended, following = found
    known = _ENDED.get(key)
    told = known[1] & set(ended) if known and known[0] == module else set(ended)
    _ENDED[key] = module, set(ended) if following else told
    fresh = [title for quest, title in ended.items() if title and quest not in told]
    return _STEP_DONE % (_sentence(fresh), "are" if fresh[1:] else "is", following) if fresh and following else None


def forget_steps_done(*, root: str = ".") -> None:
    """A game starts here, or another save was loaded: step_done takes note anew."""
    _ENDED.pop(os.path.abspath(root), None)


def _done(module, plot, party, *records):
    """({an ended main step: its title in quotes}, the next step in words or None)."""
    if party["worldConditions"].get("activeCombatEncounter"):
        return None
    found = _rows(module, plot, party, *records, player=plot)
    if found is None:
        return None
    main, _, atlas, level, rows = found

    def quoted(text):
        return '"%s"' % _label(text).rstrip(".") if _label(text) else None

    ended = {key: quoted(entry.get("title")) for key, parent, entry in rows
             if parent is None and entry["status"] == quests.COMPLETED}
    if not main:
        return ended, None
    _, entry, way = main[0]
    place = atlas.waypoint(way)[0] if way and "heard" not in way else None
    text = quoted(way["label"] if way else entry["title"]) + (", at %s" % place if place else "")
    return ended, "%s. %s" % (text, TOO_HARD.rstrip(".")) if _too_hard(way or {}, level) else text


def _read(module, plot, root, build):
    try:
        module = str(module or "").replace(" ", "_")
        folder = _plain_folder(root, module)
        stamp = _stamp(root)
        party = quests.load(os.path.join(root, "party_tracker.json"))
        live = quests.load(os.path.join(root, "live_state.json"))
        answer = build(module, plot, party, live, folder, _authored(module, root), root)
        # A turn may have moved the party or a quest while this was read.
        return answer if stamp == _stamp(root) else None
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RuntimeError):
        return None


def strip(plot):
    """Take the author-only fields out of a detached plot. Any shape is safe."""
    if isinstance(plot, dict) and isinstance(plot.get("plotPoints"), list):
        for point in plot["plotPoints"]:
            if isinstance(point, dict):
                point.pop(FIELD, None)
                point.pop(quest_parts.FIELD, None)
                point.pop(quest_parts.WHEN, None)
                point.pop(quest_parts.TELLS, None)
                for side in point["sideQuests"] if isinstance(point.get("sideQuests"), list) else ():
                    if isinstance(side, dict):
                        side.pop(FIELD, None)
                        side.pop(quest_parts.FIELD, None)
                        side.pop(quest_parts.WHEN, None)
                        side.pop(quest_parts.TELLS, None)
                        side.pop("xpTier", None)  # D-XP-9: both read by core/nql/quest_xp.py alone
                        side.pop("rewardOccupant", None)
    return plot


def _texts(value, most, form):
    return (isinstance(value, list) and 1 <= len(value) <= most
            and all(isinstance(v, str) and form(v) for v in value) and len(set(value)) == len(value))


def _fault(row, rooms, quest_ids):
    """Why a waypoint cannot be used, or None."""
    def room(value):
        return isinstance(value, str) and _ROOM.fullmatch(value) and len(rooms.get(value, ())) == 1

    if (not isinstance(row, dict) or not {"label", "destinationLocationId"} <= set(row)
            or set(row) - {"label", "destinationLocationId", "publicRoad", "activation", "after", "until",
                             "recommendedLevel"}):
        return "fields"
    if row.get("activation", "started") not in ("started", "ready"):
        return "activation"
    label = row["label"]
    if (not isinstance(label, str) or not 8 <= len(label) <= 64 or not label.isascii()
            or not label.isprintable() or label != label.strip() or label.endswith(".")):
        return "label"
    if not room(row["destinationLocationId"]):
        return "destination"
    if "publicRoad" in row:
        road = row["publicRoad"]
        if not _texts(road, 6, room) or len(road) < 2 or road[-1] != row["destinationLocationId"]:
            return "road"
        for a, b in zip(road, road[1:]):
            if b not in _joins(rooms[a][0]) and a not in _joins(rooms[b][0]):
                return "road %s to %s" % (a, b)
    for name in ("after", "until"):
        if name in row:
            when = row[name]
            if (not isinstance(when, dict) or not when
                    or set(when) - {"visited", "completed"} - ({"revisited"} if name == "until" else set())
                    or not _texts(when.get("revisited", ["-"]), 99, lambda v: v == "-" or room(v))
                    or not _texts(when.get("visited", ["-"]), 99, lambda v: v == "-" or room(v))
                    or not _texts(when.get("completed", ["-"]), 99, lambda v: v == "-" or quest_ids[v] == 1)):
                return name
    if "until" in row:
        after, until = row.get("after", {}), row["until"]
        met = {k: set(after.get(k, ())) for k in ("visited", "completed")}
        if ("revisited" not in until
                and ("visited" not in until or met["visited"] and met["visited"] <= set(until["visited"]))
                and set(until.get("completed", ())) <= met["completed"]):
            return "until already holds"
    level = row.get("recommendedLevel", 1)
    if type(level) is not int or not 1 <= level <= 20:
        return "recommendedLevel"
    return None


def _joins(location):
    return [end for field in ("connectivity", "areaConnectivityId")
            if isinstance(location.get(field), list) for end in location[field]]


def clean_leads(plot, locations):
    """Keep only usable waypoints in an author's detached plot, in place. Returns
    a note for each thing dropped. `locations` is every location of the module."""
    rooms: Dict[str, list] = {}
    for location in locations:
        if isinstance(location, dict) and isinstance(location.get("locationId"), str):
            rooms.setdefault(location["locationId"], []).append(location)
    rows = quests.entries(plot)
    ids = Counter(key for key, _, _ in quest_parts.with_entries(plot) if isinstance(key, str))
    dropped = []
    for key, _, entry in rows:
        if FIELD not in entry:
            continue
        lead = entry.pop(FIELD)
        if (not isinstance(key, str) or ids[key] != 1 or not isinstance(lead, dict)
                or set(lead) - {"version", "activation", "waypoints"}
                or type(lead.get("version")) is not int or lead["version"] != 1
                or lead.get("activation", "started") not in ("started", "ready")
                or not isinstance(lead.get("waypoints"), list) or not 1 <= len(lead["waypoints"]) <= 6):
            dropped.append("%s: publicLead" % key)
            continue
        kept = []
        for number, row in enumerate(lead["waypoints"], 1):
            fault = _fault(row, rooms, ids)
            if fault:
                dropped.append("%s: publicLead waypoint %d: %s" % (key, number, fault))
            else:
                kept.append(row)
        if kept:
            entry[FIELD] = dict(lead, waypoints=kept)
    return dropped


def label_notes(plot, locations):
    """An author's lint on a cleaned plot: a label that holds a creature's name
    or a quest title may give it away. It decides nothing in play."""
    names = {m["name"] for loc in locations if isinstance(loc, dict) and isinstance(loc.get("monsters"), list)
             for m in loc["monsters"] if isinstance(m, dict) and _label(m.get("name"))}
    rows = quests.entries(plot)
    names |= {e["title"] for _, _, e in rows if _label(e.get("title"))}
    return ["%s: publicLead label holds %r" % (key, name) for key, _, e in rows if FIELD in e
            for way in e[FIELD]["waypoints"] for name in sorted(names) if name in way["label"]]


def _authored(module, root) -> Dict[str, Any]:
    """The author's plot with the field: the installed copy when this game holds
    the same adventure (as completed_scenes checks it), else the game's own."""
    from utils import shipped_modules
    from utils.completed_scenes import _direct, _folder, matching_plot

    try:
        local = _folder(Path(root).absolute(), module)
        if (not _folder(shipped_modules.install_root(), module).is_dir()
                and not _direct(local, "module_plot_BU.json").is_file()):
            return quests.load(_direct(local, "module_plot.json"))
        return matching_plot(root, module) or {}
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RuntimeError):
        return {}


def _stamp(root):
    out = []
    for name in ("party_tracker.json", "live_state.json"):
        stat = os.stat(os.path.join(root, name))
        out.append((stat.st_mtime_ns, stat.st_size, stat.st_ino))
    return out


def _plain_folder(root, module):
    """The module's folder, with nothing in the read path a link elsewhere."""
    from utils.completed_scenes import _direct, _folder
    from utils.module_lifecycle import validate_module_name

    base = Path(root).absolute()
    folder = _folder(base, validate_module_name(module))
    for name in ("party_tracker.json", "live_state.json"):
        _direct(base, name)
    for directory in (folder, _direct(folder, "areas")):
        if directory.is_dir():
            for path in directory.iterdir():
                if path.suffix.lower() == ".json":
                    _direct(directory, path.name)
    return folder


def _rows(module, plot, party, live, folder, authored, root, *, player=None):
    """(the main row or none, the side rows, the atlas, the hero's level, the quests)."""
    if live["format"] != "nql-live-state" or party["module"].replace(" ", "_") != module:
        return None
    rows = _quests(module, plot, live)
    if rows is None:
        return None
    mains = [e for _, parent, e in rows if parent is None]
    if not mains:
        return None
    atlas = _Atlas(module, party, live, folder)
    # Validation may strip an unusable publicLead. Even then the release
    # display wins over a guess about what that author meant to disclose.
    active = {key for key, _, entry in quests.entries(player)
              if isinstance(key, str) and entry.get("status") == quests.IN_PROGRESS}
    if active:
        active.difference_update(key for key, _, entry in quests.entries(authored)
                                 if isinstance(key, str) and FIELD in entry)
    ways, spent = _waypoints(rows, authored, atlas)
    try:
        made, behind = _made(rows, authored, atlas, spent, root, active=active)
    except (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError, RuntimeError):
        made, behind = {}, set()  # fail forward: the author's leads stay
    level = _hero_level(party, root) if any("recommendedLevel" in w for w in [*ways.values(), *made.values()]) else None
    ticks = _ticks(module, live)
    main, side = [], []
    for order, (key, parent, entry) in enumerate(rows):
        started = entry["status"] == quests.IN_PROGRESS and not entry["open"]
        way = ways.get(key) or made.get(key)
        if key in behind or not way and not (started and _label(entry.get("title"))):
            continue
        # A waypoint first, the author's before the engine's, then the latest quest (step 1's
        # order), then a quest not begun.
        rank = ((-1 if key in ways else 0, order, 0) if way and started else (1, -ticks.get(key, 0), order) if started
                else (2 if key in ways else 3, order, 0))
        (main if parent is None else side).append((rank, entry, way))
    main.sort(key=lambda row: row[0])
    side.sort(key=lambda row: row[0])
    # Two current main quests and no waypoint: no choice between them.
    clear = main and (main[0][2] or len([r for r in main if r[0][0] == 1]) == 1)
    return main[:1] if clear else [], side[:MAX_SIDE], atlas, level, rows


def _lines(module, plot, party, live, folder, authored, root, *, displayed=None):
    found = _rows(module, plot, party, live, folder, authored, root, player=plot if displayed is None else displayed)
    if found is None:
        return None
    main, side, atlas, level, rows = found
    out = [_lead("Main quest", row, atlas, level) for row in main]
    out += [_lead("Side quest", row, atlas, level) for row in side]
    # The cap also limits what may be withheld. A direction omitted here
    # cannot replace the instructions in that quest's own journal entry.
    inferred = {entry["id"]: (line, way["withheld"]) for (_, entry, way), line in zip(main + side, out)
                if way and "withheld" in way}
    listed = _untaken(main, side, atlas, level, authored, root)
    out += [_NOT_BEEN % listed] if listed else []
    if not out and all(e["status"] == quests.NOT_STARTED for _, _, e in rows):
        return [NONE_KNOWN], {}  # only a new game: between two quests the note is left out
    return out, inferred


def _notes(module, plot, party, live, folder, authored, root, *, door_turn=None, forward=None):
    if party["worldConditions"].get("activeCombatEncounter"):
        return None
    found = _rows(module, plot, party, live, folder, authored, root)
    if found is None:
        return None
    main, side, atlas, level, _ = found
    listed = _untaken(main, side, atlas, level, authored, root)
    # One of each at most, and only a lead with a label and a place: a bare title has none.
    told = [[(lead, way) for _, _, way in rows if way for lead in [_told(way, atlas, level, hard)] if lead][:1]
            for rows, hard in ((main, _HARD_GO if listed else _HARD), (side, _HARD))]
    has_main = bool(told[0])
    listed = listed if told[0] else None  # they stand beside the main lead
    told = told[0] + told[1]
    most = MAX_NOTE + (len(_HARD_GO) - len(_HARD) if listed else 0)  # the longer warning costs no lead
    def render(leads):
        return tuple("%s%s%s" % (start, " ".join("(%d) %s" % (n, lead[who])
                                                  for n, lead in enumerate(leads, 1)), end)
                     for who, (start, end) in enumerate((_STORYTELLER, _REVIEWER)))

    while told:
        first, second = render([lead for lead, _ in told])
        if len(json.dumps(first, ensure_ascii=False).encode("utf-8")) <= most:
            # Keep the original size decision. A shorter warning must not admit another lead.
            if door_turn and door_turn.place == (module, atlas.here):
                first, second = render([
                    _told(way, atlas, None, "") if way["destinationLocationId"] == atlas.here
                    and any(end in door_turn.destinations for end in way.get("until", {}).get("visited", ()))
                    else lead for lead, way in told])
            # Only the surviving main lead supplies a direction. Never promote a
            # side quest or a bare destination into the player's proposed route.
            if forward is not None and has_main:
                lead, way = told[0]
                if lead[2]:
                    first_stop, goal, path = lead[2]
                    if _disclosed_path(atlas, root, path, way["destinationLocationId"]):
                        forward.append((module, atlas.here, first_stop, goal))
            return _joined((first, second), listed and (_UNTAKEN % listed, _UNTAKEN_REVIEWER % listed))
        told.pop()  # too long: the side lead goes, then the note; no name is ever cut
    return None


def _untaken(main, side, atlas, level, authored, root) -> Optional[str]:
    """While the main step is too hard for the hero: up to MAX_UNTAKEN places that the party
    has seen the way to and never been to, the nearest first, as one list in words, or None.
    Only in an area that its author made for a lower level than that step, never one marked too
    hard, one behind a secret way, or one that a row of the journal leads to already. Whether a
    quest waits there is not looked at, and nothing of the place but its name is told."""
    from utils.roster_conversion import declared_routes
    from utils.travel_map import edge_ticks

    way = main[0][2] if main else None
    if not way or not _too_hard(way, level) or not atlas.open:
        return None
    try:
        here, nodes, declared = atlas.here, atlas.nodes, declared_routes(atlas.folder, [])
        marks, walked = _hidden_ways(atlas.module, root), _walked(atlas.module, atlas.live)
        roads = _roads(atlas.module, atlas.snapshot, atlas.known, atlas.live)
        told = {other["destinationLocationId"] for _, _, other in (*main, *side) if other}
        hard = {other["destinationLocationId"] for _, _, entry in quests.entries(authored) if FIELD in entry
                for other in entry[FIELD]["waypoints"] if _too_hard(other, level)}

        def ticks(start, end):
            return edge_ticks(nodes, declared, start, end)

        best: Dict[str, Tuple[int, str]] = {}
        for start in sorted(atlas.known):
            fresh = [end for end in atlas.snapshot["edges"].get(start, ())
                     if end in nodes and not atlas.been(end) and end not in told | hard and end in atlas.with_area
                     and atlas.area_level(end) < way["recommendedLevel"] and not _secret(nodes, marks, walked, start, end, atlas.snapshot)]
            road = _quickest(roads, here, start, ticks, one=True) if fresh and start != here else []
            if start not in atlas.with_area or start != here and not road:
                continue
            for end in fresh:
                stops = [here, *road, end]
                best[end] = min(best.get(end, (float("inf"), "")), (sum(map(ticks, stops, stops[1:])), start))
    except (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError, RuntimeError):
        return None  # fail forward: the leads stay
    near = sorted(best, key=lambda end: (best[end][0], end))[:MAX_UNTAKEN]
    return ", ".join("%s (%s)" % (atlas.with_area[end], "straight from here" if best[end][1] == here
                                  else "past " + atlas.with_area[best[end][1]]) for end in near) or None


def _ways(module, _, party, live, folder, authored, root):
    from utils.roster_conversion import declared_routes
    from utils.travel_map import adjacent_minutes, edge_ticks

    if party["worldConditions"].get("activeCombatEncounter"):
        return None
    atlas = _Atlas(module, party, live, folder)
    if not atlas.ready or not atlas.open:
        return None
    here, nodes, declared = atlas.here, atlas.nodes, declared_routes(folder, [])
    near = adjacent_minutes(atlas.snapshot, here, declared)
    walked, marks = _walked(module, live), _hidden_ways(module, root)
    came = _came_from(module, live, here)
    if came in nodes and came not in near:
        # One move over several stops: the way back is the last of them, on the engine's
        # quickest road, unless two are as quick.
        back: Dict[str, Set[str]] = {}
        for start in nodes:
            for end in adjacent_minutes(atlas.snapshot, start, declared):
                back.setdefault(end, set()).add(start)
        came = (_quickest(back, here, came, lambda a, b: edge_ticks(nodes, declared, b, a)) or [None])[0]
    clean_leads(authored, [node["location_data"] for node in nodes.values()])
    level = _hero_level(party, root)
    hard = {way["destinationLocationId"] for _, _, entry in quests.entries(authored) if FIELD in entry
            for way in entry[FIELD]["waypoints"] if _too_hard(way, level)}

    def secret(key):
        return _secret(nodes, marks, walked, here, key, atlas.snapshot)

    if marks is None and any(map(secret, near)):
        return None  # the door rule cannot tell which ways are honest: a short list would deny them
    if marks and any(marks.get((here, key)) and secret(key) for key in near):
        return None  # a quiet way: somebody here shows it, and a list without it would speak against them
    out = []
    for key, minutes in near.items():
        name = _label(nodes[key]["location_data"].get("name")) if key == came else atlas.names.get(key)
        if name and minutes is not None and not secret(key):
            out.append((key != came, "%s (%d minute%s%s%s)" % (
                name, minutes, "" if minutes == 1 else "s", _WAY_BACK if key == came else "",
                _WAY_HARD if key in hard and not atlas.been(key) else "")))
    return _sentence([text for _, text in sorted(out, key=lambda row: row[0])]) or None  # the way back first


def _sentence(told):
    return " and ".join([", ".join(told[:-1]), told[-1]] if told[1:] else told)


def _who(module, _, party, live, folder, authored, root):
    from utils.completed_scenes import authored_field

    where = party["worldConditions"]
    mark = (authored_field(root, module, WHO_IS_HERE) or {}).get(where["currentLocationId"])
    place = "loc:%s/%s" % (module, where["currentLocationId"])
    if mark is None or where.get("activeCombatEncounter") or not _party_stands(party, live, place):
        return None
    there = [row for row in live["occupants"] if row.get("count") != 0]
    here = [_crowd(row) for row in there if row["location"] == place]
    if not here:
        return None
    # Only somebody whom the game itself has at another place is said to be away.
    away = {row["id"]: _label(row["name"]) for row in there if row["location"] != place}
    absent = "".join(_ABSENT % away[key] for key in mark.get("notHere", ()) if away.get(key))
    return _WHO_STORYTELLER % (_sentence(here), absent), _WHO_REVIEWER % (_sentence(here), absent)


def _writable(text):
    """The text without what UTF-8 cannot hold: JSON may carry half an emoji, and no request can be sent with one."""
    return text.encode("utf-8", "ignore").decode("utf-8") if isinstance(text, str) else text


def _left_behind(read, named, words):
    left = _left_here(read, named)
    return _LEFT_BEHIND % ("; ".join(name for _, name in left), _writable(words)) if left else None


def _left_here(read, named):
    """[(id, name)] of the people at the party's place who are neither of the party nor ``named``."""
    module, _, party, live, *_ = read
    place = "loc:%s/%s" % (module, party["worldConditions"]["currentLocationId"])
    if not _party_stands(party, live, place):
        return []
    companions = [row for row in party.get("partyNPCs") or () if isinstance(row, dict)]
    ids = {row.get("occupantId") for row in companions} | set(named)
    # A companion can have a second record of their own at a place, "Name, what they do": they go along as it is.
    names = [name.casefold() for name in (_label(_writable(row.get("name"))) for row in companions) if name]
    left = []
    for row in live["occupants"]:
        name = _label(_writable(row.get("name")))
        if (not name or row.get("location") != place or row.get("kind") != "person" or row.get("attitude") == "hostile"
                or row.get("count", 1) == 0 or row["id"] in ids
                or any(name.casefold() == known or name.casefold().startswith(known + ",") for known in names)):
            continue
        left.append((row["id"], name))
    return left


def _crowd(row):
    """An occupant's name, in the plural for a group that can be more than one."""
    name, most = _label(row["name"]), row.get("count", (row.get("range") or {}).get("max", 1))
    if most == 1:
        return name
    if name[-1:] == "y" and name[-2:-1] not in "aeiou":
        return name[:-1] + "ies"
    return name + ("es" if name.endswith(("s", "x", "z", "ch", "sh")) else "s")


def _party_stands(party, live, place) -> bool:
    """Whether the engine has the whole party at this place, as the tracker does."""
    from utils.travel_map import party_members

    stands = {c["id"]: c.get("location") for c in live["characters"]}
    members = [ident for ident, _ in party_members(party)]
    return bool(members) and all(stands.get(ident) == place for ident in members)


def _came_from(module, live, here) -> Optional[str]:
    """Where the party's last move began, when that move ended here."""
    prefix = "loc:%s/" % module
    moves = [e for e in (live.get("journal") or {}).get("entries") or [] if e["kind"] in ("departure", "arrival")]
    if len(moves) < 2:
        return None
    start, end = moves[-2:]
    one_trip = start["id"].rpartition("/")[0] == end["id"].rpartition("/")[0]
    if (one_trip and (start["kind"], end["kind"]) == ("departure", "arrival")
            and end["place"] == prefix + here and start["place"].startswith(prefix)):
        return start["place"][len(prefix):]
    return None


def _hidden_ways(module, root, *, strict=False) -> Optional[Dict[Tuple[str, str], bool]]:
    """The author's list of secret ways, each with its `quiet` mark, or None when there
    is none to use."""
    from utils.completed_scenes import authored_field

    try:
        rows = authored_field(root, module, HIDDEN_WAYS)
        if rows is None:
            return None
        pairs = {(row["from"], row["to"]): row.get("quiet") is True for row in rows}
        if all(isinstance(end, str) for pair in pairs for end in pair):
            return pairs
        raise ValueError("hiddenWays")
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RuntimeError):
        if strict:
            raise
        return None


def _secret_door(node):
    return any(isinstance(door, dict) and door.get("type") in ("secret", "hidden")
               for door in node["location_data"].get("doors") or [])


def _disclosed_path(atlas, root, path, goal):
    """A known endpoint need not make the selected shortcut public."""
    try:
        if not path or path[-1] != goal or atlas.here in path:
            return False
        marks = _hidden_ways(atlas.module, root, strict=True)
        walked = _walked(atlas.module, atlas.live)
        return not any(_secret(atlas.nodes, marks, walked, start, end, atlas.snapshot)
                       for start, end in zip([atlas.here, *path], path))
    except Exception:
        return False  # This optional check can withhold only the helper's road.


def _told(way, atlas, level, warning):
    """Give the reviewer the same first two stops as the storyteller."""
    path = []
    place, stops, here = atlas.waypoint(way, path=path)
    if not place:
        return None
    hard = _too_hard(way, level)
    at = (_HEARD if "heard" in way else "%s at %s") % (way["label"], place)
    forward = None
    if here:
        road = " The party is there now."
    else:
        road = " The road from here: %s." % ", then ".join(stops[:2]) if stops and None not in stops else ""
        if road and way["destinationLocationId"] != atlas.here:
            forward = (stops[0], place, path)
    return ("%s%s.%s" % (at, warning if hard else "", road),
            "%s.%s%s" % (at, road, _HARD_TOLD if hard else ""), forward)


def _too_hard(way, level):
    return level is not None and level < way.get("recommendedLevel", 1)


def _lead(kind, row, atlas, level):
    _, entry, way = row
    if not way:
        return _row(kind, entry["title"], *(atlas.approach(entry.get("location")) if kind == "Main quest" else ()))
    place, stops, here = atlas.waypoint(way)
    line = _row(kind, way["label"], place, stops[0] if len(stops) > 1 else None, here)
    return "%s %s" % (line, TOO_HARD) if _too_hard(way, level) else line


def _waypoints(rows, authored, atlas) -> Tuple[Dict[str, dict], Set[str]]:
    """({quest id: the waypoint to show}, the quests whose waypoints are all used up). The
    first in the author's order whose `after` holds and whose `until` does not."""
    if not atlas.ready or not any(FIELD in e for _, _, e in quests.entries(authored)):
        return {}, set()
    clean_leads(authored, [node["location_data"] for node in atlas.nodes.values()])
    plans = {key: e[FIELD] for key, _, e in quests.entries(authored) if FIELD in e}
    status = {key: e["status"] for key, _, e in rows}
    prefix = quests.quest_id(atlas.module, "")
    held = {r["id"][len(prefix):]: _WORD.get(r["status"]) for r in atlas.live["quests"] if r["id"].startswith(prefix)}
    status.update({part: held.get(part) for own in quest_parts.declared(authored).values() for part in own})
    ticks, (first, left) = _ticks(atlas.module, atlas.live), _stays(atlas.module, atlas.live)

    def returned(places, quest, passed):
        """The party left one of these places after the quest's last record and after
        every condition in `passed` came true. False when the order is not recorded."""
        since, after = [ticks.get(quest)], []
        for when in passed:
            since += [ticks.get(key) for key in asked(when, quest)]
            if "visited" in when:
                seen = [first.get(key) for key in when["visited"] if atlas.been(key)]
                after.append(None if None in seen else min(seen, default=None))
        if None in since or None in after:
            return False
        # Two records can share a tick, so the journal is compared by its own order.
        return any(tick > max(since) and turn > max(after, default=-1)
                   for turn, tick in (left[key] for key in places if key in left))

    def asked(when, quest):
        """What `completed` asks for. A game begun before the quest had these parts goes by the
        rest of the condition, or by the quest when there is no rest."""
        named = when.get("completed", [])
        known = [key for key in named if status.get(key)]
        return [quest] if named and not known and set(when) == {"completed"} else known

    def holds(when, quest, passed=()):
        # revisited ends a direction to go back; what was said there is not recorded.
        return (("visited" not in when or any(atlas.been(key) for key in when["visited"]))
                and ("revisited" not in when or returned(when["revisited"], quest, passed))
                and all(status.get(key) == quests.COMPLETED for key in asked(when, quest)))

    def stood(entry, place):
        """Whether the party came to this place, or left it, while the step was open to it: a
        visit from before may be to any well-known place, and says nothing about the step."""
        view = {r["id"][len(prefix):]: r for r in atlas.live["quests"] if r["id"].startswith(prefix)}
        since = quests.open_since(dict(view.get(entry["id"]) or {}, requires=entry.get("requires") or [], open=[]), view)
        return since is not None and any(
            e["kind"] in ("departure", "arrival") and e["place"] == "loc:%s/%s" % (atlas.module, place)
            and e.get("tick", -1) >= since for e in (atlas.live.get("journal") or {}).get("entries") or [])

    out, spent = {}, set()
    for key, parent, entry in rows:
        plan = plans.get(key)
        if not plan or quests.is_closed(entry) or entry["open"]:
            continue
        begun = entry["status"] == quests.IN_PROGRESS
        if not begun and not (entry["ready"] and (
                parent is None or status.get(parent) in (quests.IN_PROGRESS, quests.COMPLETED))):
            continue
        passed, held = [], False  # what has to be true before this waypoint's turn
        for way in plan["waypoints"]:
            waits = not begun and way.get("activation", plan.get("activation")) != "ready"  # its own word first
            if waits and (held or parent is not None):
                continue
            place, until = way["destinationLocationId"], way.get("until")
            # A visit retires a direction, not the task there: it stays until the party leaves,
            # and a later stay does not bring it back. A task on record as done is over at once.
            done = until and holds(until, key, [*passed, way.get("after", {})]) and (asked(until, key) or not (
                place == atlas.here and place not in left and place in until.get("visited", ())))
            if holds(way.get("after", {}), key) and not done:
                if waits and not stood(entry, place):
                    held = True  # a later one would come before its turn
                    continue
                out[key] = way
                break
            if done and not waits:
                passed.append(until)
        if len(passed) == len(plan["waypoints"]):
            spent.add(key)
    return out, spent


def _made(rows, authored, atlas, spent, root, *, active=()) -> Tuple[Dict[str, dict], Set[str]]:
    """({main step: a waypoint in the author's form}, the begun steps that the party has left
    behind): the engine's own signpost, for a main step without a publicLead or with a used-up one.
    Only typed data is read. The label is the step's title. The place is the first of its typed
    places that it still waits for (places_owed in utils/quest_record.py, the rule by which the
    engine ends a step of visits) and that no secret way hides; then one whose typed enemy or
    person the engine still has on record, there or at their home (on_record), unless they let
    the party pass (lets_pass). A step that has parts leads to those that are open, what they
    need first, is named by them once begun, and is never passed. An open part of a begun quest that
    gives away a thing which the party has not leads to where the thing lies, whichever quest finds
    it, by the quest's title. A step not begun begins where
    the party stands, when that is one of its places, a part that is open there waits for no
    other one, and the party has not left it for this step before. A begun step, or one that
    lets the party pass, with nothing left counts as passed, as the engine has it (_offer_next,
    lets_pass in utils/quest_record.py), and the signpost is the next step's.
    A side quest in progress that has parts leads to them as well; to any other one, and to one
    not begun, only its author sends the party.
    A quest with `tells` is a search: until the party can know the way to a place where it has
    never been, the signpost is for one of those that can tell it (heard_at)."""
    from utils.roster_conversion import declared_routes
    from utils.travel_map import edge_ticks

    if not atlas.ready:
        return {}, set()
    texts = {key: entry for key, _, entry in quests.entries(authored)
             if _label(entry.get("title")) and (FIELD not in entry or key in spent)}
    rows = [(key, parent, entry, entry["status"] == quests.IN_PROGRESS) for key, parent, entry in rows
            if key in texts and not quests.is_closed(entry)]
    here, nodes, declared = atlas.here, atlas.nodes, declared_routes(atlas.folder, [])
    ways, prefix = quests.party_ways(atlas.live, atlas.module), quests.quest_id(atlas.module, "")
    left = {key: max((e["tick"] for e in moves if e["kind"] == "departure"), default=-1) for key, moves in ways.items()}
    view = {row["id"][len(prefix):]: row for row in atlas.live["quests"] if row["id"].startswith(prefix)}
    known = {row.get("id"): row for row in atlas.live.get("occupants") or ()}
    deeds = {key: block.get("resolved") or [] for key, block in quests._played_blocks(authored, atlas.module, root)}
    later = {before for _, parent, entry, _ in rows if parent is None for before in entry.get("requires") or ()}
    open_way = {key for key in later & deeds.keys() if quests.lets_pass({"resolved": deeds[key]}, atlas.module, known, root)}
    parts = {key: own for key, own in quests.played_parts(root, atlas.module).items() if key in texts}
    still = {part for own in parts.values() for part in own if (view.get(part) or {}).get("status") in ("unstarted", "started")}
    seen = quest_parts.Seen(atlas.module, (), root=root)
    marks, walked = _hidden_ways(atlas.module, root), _walked(atlas.module, atlas.live)
    roads = {start: {end for end in atlas.snapshot["edges"].get(start, ())
                     if end in nodes and not _secret(nodes, marks, walked, start, end, atlas.snapshot)} for start in nodes}

    def reached(without=None):
        """The places that the party can get to, also without passing through this one."""
        seen, queue = {here}, [here]
        while queue:
            fresh = roads.get(queue.pop(), set()) - seen - {without}
            seen |= fresh
            queue += fresh
        return seen

    near = reached()

    def missing(key, part):
        """The places where the thing lies that this part of a begun quest gives away and the party has not."""
        begun = (view.get(key) or {}).get("status") == "started"
        return quest_parts.lies_at(parts[key][part], seen) & near if begun else set()

    def places(key, since):
        """(the quest's typed places, those of them still to go to)."""
        own = parts.get(key, {})
        if own:
            open_now = [part for part in own if part in still and not quest_parts.needs(own, part, still)]
            rooms = [end for part in own for end in sorted(quest_parts.rooms(own[part])) if end in near]
            ahead = [end for part in open_now for end in sorted(missing(key, part) or quest_parts.rooms(own[part])) if end in near]
            return rooms, sorted(ahead, key=lambda end: end != here)
        block = texts[key].get("completion")
        block = block if isinstance(block, dict) and block.get("version") == quests.COMPLETION_VERSION else {}
        foes = [(row["locationId"], quests.on_record(row, atlas.module, known)) for row in deeds.get(key, ())]
        rooms = [end for end in [*(block.get("visited") or ()), *(end for end, _ in foes)] if end in near]
        return rooms, owed(rooms, since) or [
            end for end, who in foes if key not in open_way and end in near and who is not None and who.get("count") != 0]

    def owed(rooms, since):
        return quests.places_owed(rooms, since, ways, {here})

    def opened(key, entry):
        """The tick from which being there counts; a step left behind is over since then."""
        ended = {before: dict(log=[dict(kind="completed", tick=tick)]) for before, tick in over.items()}
        record = dict(view.get(key) or {}, requires=entry.get("requires") or [], open=[])
        return quests.open_since(record, dict(view, **ended)) or 0

    def step(key, begun, since):
        """(the place to go to or None, the tick at which the party left the step behind or None)."""
        rooms, ahead = places(key, since)
        if not rooms:  # no typed deed: its own place, or the way into an area still unknown
            where = texts[key].get("location")
            inside = [end for end, node in nodes.items() if node["area_id"] == where]
            rooms = [end for end in ([where] if where in nodes else [] if any(map(atlas.been, inside)) else inside[:1])
                     if end in near]
            ahead = owed(rooms, since)
        gone = left.get(here, -1) >= since  # been here for this step already: only passing through
        # With parts it is `ahead` that says it, this place first: a deed here may be done, or wait for another one.
        if here in rooms and not (begun and (ahead or gone) or ahead and (gone or key in parts)):
            return here, None
        if ahead or not rooms:
            return ahead[0] if ahead else None, None
        past = (begun or key in open_way) and not still & parts.get(key, {}).keys()
        return rooms[-1], max(left.get(end, since) for end in rooms) if past else None

    def silent(room):
        """Whether this place has people on record and none of them is left there."""
        at = "%s/%s" % (atlas.module, room)
        there = {home: True for (place, _), home in quests.declared_people(atlas.module, root=root).items()
                 if place == room and home in known}  # somebody of several places
        there.update({row["id"]: row.get("location") == "loc:" + at for row in known.values()
                      if row.get("kind") == "person" and row["id"].startswith("occ:%s/" % at)})
        return bool(there) and not any(here and known[ident].get("count") != 0 for ident, here in there.items())

    def heard_at(key, end, since):
        """The first of the quest's `tells` where the party can hear of this place, or None: it has been to one
        of them since this tick, or to the place itself; the storyteller has written something down since, which
        may be the way; or nobody is left to tell it, or no open road leads there. A search always leads on."""
        rooms, noted = quest_parts.tellers(texts[key]), quests._last(view.get(key) or {}, "note")
        if (not rooms or end not in quest_parts.goals(texts[key]) or atlas.been(end) or not atlas.open or owed(rooms, since) != rooms
                or noted is not None and noted >= since):
            return None
        open_to = reached(without=end)
        return next((room for room in rooms if room in open_to and not silent(room)), None)

    def waypoint(key, end, since=None):
        told = heard_at(key, end, since) if since is not None else None
        end = told or end
        road = _quickest(roads, here, end, lambda a, b: edge_ticks(nodes, declared, a, b), one=True) if atlas.open else []
        title = texts[key]["title"].strip()
        way = dict(label=title.rstrip("."), destinationLocationId=end, road=road, **({"heard": True} if told else {}))
        own = parts.get(key, {}) if (view.get(key) or {}).get("status") == "started" else {}
        if key in active and own:
            try:
                place, stops, at = atlas.waypoint(way)
                # Naming the current room cannot replace the player's instructions.
                if place and not at and stops and None not in stops:
                    hidden = quest_parts.unseen(own, view, atlas, seen)
                    if hidden is not None:
                        way["withheld"] = hidden
            except Exception:
                pass  # optional display only: keep this entry's ordinary task and checklist
        if not told:
            for part, row in own.items():
                if part in still and end in quest_parts.rooms(row) and not quest_parts.needs(own, part, still):
                    if part not in way.get("withheld", ()):
                        way["label"] = (_label(row["label"]) or title).rstrip(".")
                    break
        # A warning only where the ground gets harder: the party is here already.
        level = atlas.area_level(end)
        return dict(way, recommendedLevel=level) if level > atlas.area_level(here) else way

    out, passed, over, errands, begins = {}, {}, {}, {}, {}
    for key, parent, entry, begun in rows:
        if parent is None and set(entry["open"]) <= set(over) and (begun or entry["ready"] or entry["open"]):
            begins[key] = opened(key, entry)
            end, gone = step(key, begun, begins[key])
            if gone is not None:
                passed[key], over[key] = end, gone
            elif end:
                out[key] = end
        elif parent is not None and begun and not entry["open"] and key in parts:
            errands.update({key: end for end in places(key, 0)[1][:1]})
            begins[key] = quests._last(view.get(key) or {}, "started", "reopened") or 0
    behind = set(passed) if out else set()
    if passed and not out and not any(set(entry["open"]) & set(passed) for _, _, entry, _ in rows):
        out = passed  # the last step: back to where it ends
    return {key: waypoint(key, end, begins.get(key)) for key, end in {**out, **errands}.items()}, behind


def _secret(nodes, marks, walked, start, end, snapshot=None) -> bool:
    if snapshot and [start, end] in snapshot.get("openDoorEdges", ()):
        return False
    if frozenset((start, end)) in walked:
        return False
    # Without the author's list a secret door at either end may stand on this way.
    return (start, end) in marks if marks is not None else _secret_door(nodes[start]) or _secret_door(nodes[end])


def _hero_level(party, root) -> Optional[int]:
    from utils.module_path_manager import character_sheet_path

    try:
        level = quests.load(character_sheet_path(party["partyMembers"][0], root=root))["level"]
    except (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError):
        return None
    return level if type(level) is int else None


def _quests(module, plot, live):
    """The plot's entries, or None unless every one is the engine's own record."""
    prefix = quests.quest_id(module, "")
    held = {}
    for record in live["quests"]:
        if record["id"] in held:
            return None
        held[record["id"]] = record["status"]
    rows = quests.entries(plot)
    seen = set()
    for key, _, entry in rows:
        # module_plot falls back to the file's statuses; those rows have no "ready".
        if (not isinstance(key, str) or not key or key in seen or type(entry.get("ready")) is not bool
                or _WORD.get(held.get(prefix + key)) != entry["status"]):
            return None
        seen.add(key)
    return rows


def _ticks(module, live):
    prefix = quests.quest_id(module, "")
    return {r["id"][len(prefix):]: r["log"][-1]["tick"] for r in live["quests"]
            if r["id"].startswith(prefix) and r.get("log")}


def _stays(module, live) -> Tuple[Dict[str, int], Dict[str, Tuple[int, int]]]:
    """From the engine's journal, in its order: {place: the first entry there} and
    {place: (the entry, its tick) when the party last left it}."""
    prefix = "loc:%s/" % module
    first: Dict[str, int] = {}
    left: Dict[str, Tuple[int, int]] = {}
    for turn, entry in enumerate((live.get("journal") or {}).get("entries") or []):
        if entry["kind"] in ("departure", "arrival") and entry["place"].startswith(prefix):
            key = entry["place"][len(prefix):]
            first.setdefault(key, turn)
            if entry["kind"] == "departure":
                left[key] = turn, entry.get("tick", -1)
    return first, left


def _label(value):
    """Display text: one printable line, not a paragraph."""
    if not isinstance(value, str) or not value.isprintable():
        return None
    value = value.strip()
    return value if 0 < len(value) <= MAX_LABEL else None


def _row(kind, title, place=None, via=None, here=False):
    task = _label(title).rstrip(".")
    line = "%s: %s%s" % (kind, task, "" if task[-1:] in ("!", "?") else ".")
    if here:
        return "%s You're at %s." % (line, place)
    if via:
        return "%s Head toward %s via %s." % (line, place, via)
    return "%s Head to %s." % (line, place) if place else line


class _Atlas:
    """The module's places, the party's own, and what it has seen, from one read.
    `ready` is false when the records disagree; then no place is named."""

    def __init__(self, module, party, live, folder):
        from utils.path_encounter_analyzer import build_active_module_snapshot

        self.module, self.live, self.folder, self.ready = module, live, folder, False
        travel, where = live.get("map"), party["worldConditions"]
        self.here = here = where["currentLocationId"]
        if not isinstance(travel, dict):
            return  # a save from before the engine's map
        if not _party_stands(party, live, "loc:%s/%s" % (module, here)):
            return  # the engine and the tracker disagree about the party's place
        from core.managers.check_doors import passage_snapshot
        snapshot = build_active_module_snapshot(module, roster=False, module_dir=folder)
        self.snapshot = passage_snapshot(module, snapshot, folder.parent.parent)
        self.nodes = nodes = self.snapshot["nodes"]
        invalid = set(self.snapshot["invalid_location_ids"])
        if (self.snapshot["read_errors"] or here not in nodes or here in invalid
                or nodes[here]["area_id"] != where["currentAreaId"]):
            return
        self.visited = set(travel["visited"])
        # Seen: the engine's visited record and the player's map agree.
        self.known = {key for key, node in nodes.items()
                      if key not in invalid and node["visited"] and self.been(key)} | {here}
        self.names = _names(nodes)
        self.with_area = _names_with_area(nodes, self.names)
        self.open = not travel["closed"] and not travel["hazards"]
        self.ready = True

    def been(self, key):
        return key == self.here or "loc:%s/%s" % (self.module, key) in self.visited

    def area_level(self, key) -> int:
        """The author's recommended level of the area around this place, or 1."""
        area = quests.load(self.folder.parent / self.snapshot["areas"][self.nodes[key]["area_id"]]["source_file"])
        level = area.get("recommendedLevel")
        return level if type(level) is int and 1 <= level <= 20 else 1

    def approach(self, target) -> Tuple[Optional[str], Optional[str], bool]:
        """(place, first stop, already there) for the main quest's own area or room."""
        nothing = (None, None, False)
        if not self.ready or not isinstance(target, str):
            return nothing
        here, nodes, names, known = self.here, self.nodes, self.names, self.known
        if target == here:
            return (names[here], None, True) if here in names else nothing
        if target == nodes[here]["area_id"]:
            return nothing  # inside the area already
        if target in nodes:
            goals = [target] if target in known else []
        else:
            # Every known way in counts here, so a doubtful second one is no guess.
            goals = [key for key in known if nodes[key]["area_id"] == target
                     and any(end in known and nodes[end]["area_id"] != target
                             for end in self.snapshot["edges"].get(key, ()))]
        first = (self._road(goals[0]) or [None])[0] if len(goals) == 1 else None
        if first not in names or goals[0] not in names:
            return nothing
        return names[goals[0]], None if first == goals[0] else names[first], False

    def waypoint(self, way, *, path=None) -> Tuple[Optional[str], List[Optional[str]], bool]:
        """(place, every stop on the road there, already there) for an authored
        waypoint: its place is public, its road only where the party has been or
        the author says so (the engine's own waypoint brings its road along). A stop is
        None when its name does not mean one place."""
        goal, names = way["destinationLocationId"], self.with_area if "road" in way else self.names
        if goal not in names:
            return None, [], False
        if goal == self.here:
            return names[goal], [], True
        road = way["road"] if "road" in way else self._road(goal, way.get("publicRoad", ()))
        if path is not None:
            path.extend(road)
        return names[goal], [names.get(key) for key in road], False

    def _road(self, goal, public=()) -> List[str]:
        from utils.roster_conversion import declared_routes
        from utils.travel_map import edge_ticks

        if not self.open:
            return []  # a road is not simply open
        roads = _roads(self.module, self.snapshot, self.known, self.live)
        for a, b in zip(public, public[1:]):
            for start, end in ((a, b), (b, a)):
                if end in self.snapshot["edges"].get(start, ()):
                    roads.setdefault(start, set()).add(end)
        declared = declared_routes(self.folder, [])
        return _quickest(roads, self.here, goal, lambda a, b: edge_ticks(self.nodes, declared, a, b), public)


def _names(nodes) -> Dict[str, str]:
    """Place names that mean one place in this module."""
    count: Dict[str, int] = {}
    labels = {key: _label(node["location_data"].get("name")) for key, node in nodes.items()}
    for name in labels.values():
        if name:
            count[name.casefold()] = count.get(name.casefold(), 0) + 1
    return {key: name for key, name in labels.items() if name and count[name.casefold()] == 1}


def _names_with_area(nodes, names) -> Dict[str, str]:
    """For the engine's own waypoint: where two areas have a place of the same name, the
    area is said with it."""
    full = {}
    for key, node in nodes.items():
        name = _label(node["location_data"].get("name"))
        if name and key not in names:
            full[key] = _label("%s in %s" % (name, node.get("area_name")))
    count = Counter(name.casefold() for name in [*names.values(), *full.values()] if name)
    return dict(names, **{key: name for key, name in full.items() if name and count[name.casefold()] == 1})


def _roads(module, snapshot, known, live) -> Dict[str, Set[str]]:
    """Roads between places the party has been. A road beside a locked door, or
    one the area file does not state by id, counts only once it was walked."""
    nodes = snapshot["nodes"]
    walked = _walked(module, live)
    out: Dict[str, Set[str]] = {}
    for start in known:
        stated = set(nodes[start]["internal_connections"]) | set(nodes[start]["area_connectivity_ids"])
        for end in snapshot["edges"].get(start, ()):
            if end not in known or end == start:
                continue
            if [start, end] in snapshot.get("openDoorEdges", ()) or frozenset((start, end)) in walked or (
                    end in stated and not _barred(nodes[start]) and not _barred(nodes[end])):
                out.setdefault(start, set()).add(end)
    return out


def road_past(module: str, stop: str, goal: str, *, root: str = ".") -> Optional[int]:
    """The ticks of the quickest road that leads from the party's place past `stop` to
    `goal`, or None. Every place before `goal` is one the party has been to. A way beside
    a locked or secret door, or one the author hides, counts only once it was walked; the
    step to `stop` itself always counts. None as well while any way in the world is
    closed or any place is marked as a hazard, and on unusable records."""
    def build(module, _, party, live, folder, authored, root):
        from utils.roster_conversion import declared_routes
        from utils.travel_map import edge_ticks

        atlas = _Atlas(module, party, live, folder)
        if not atlas.ready or not atlas.open:
            return None
        here, edges, declared = atlas.here, atlas.snapshot["edges"], declared_routes(folder, [])
        trips, hidden = _walked(module, live), _hidden_ways(module, root) or ()
        roads = _roads(module, atlas.snapshot, atlas.known | {goal}, live)
        for start in atlas.known:
            for end in edges.get(start, ()):
                if (start, end) in hidden or end not in roads.get(start, ()):
                    walked = (start, end) == (here, stop) or _needed(start, end, edges, trips)
                    ends = roads.setdefault(start, set())
                    ends.add(end) if walked else ends.discard(end)

        def ticks(start, end):
            return edge_ticks(atlas.nodes, declared, start, end)

        road = _quickest(roads, here, goal, ticks)
        return sum(map(ticks, [here] + road, road)) if stop in road[:-1] else None

    return _read(module, None, root, build)


def _needed(start, end, edges, trips) -> bool:
    """Whether the party has walked this way for certain: one of its trips is this way,
    or cannot be made without it. A trip's record holds its two ends, not its stops."""
    way = {start, end}

    def reached(here, goal):
        seen, queue = {here}, [here]
        while queue:
            place = queue.pop()
            for step in edges.get(place, ()):
                if step not in seen and {place, step} != way:
                    seen.add(step)
                    queue.append(step)
        return goal in seen

    return any(not reached(a, b) and not reached(b, a) for a, b in (tuple(t) for t in trips if len(t) == 2))


def _barred(node):
    """A door here that is locked, or not an ordinary one. Which road it stands
    on is not recorded. (typedFacts.locks also lists chests, so it says nothing.)"""
    return any(not isinstance(door, dict) or door.get("locked") is not False
               or door.get("type") not in (None, "", "regular", "heavy")
               for door in node["location_data"].get("doors") or [])


def _walked(module, live) -> Set[frozenset]:
    """Pairs of places one move joined: a departure and an arrival of one trip."""
    prefix = "journal:%s/" % module
    trips: Dict[str, Dict[str, str]] = {}
    for entry in (live.get("journal") or {}).get("entries") or []:
        if entry["id"].startswith(prefix) and entry["kind"] in ("departure", "arrival"):
            trip = entry["id"][len(prefix):].rpartition("/")[0]
            trips.setdefault(trip, {})[entry["kind"]] = entry["place"].partition("/")[2]
    return {frozenset(t.values()) for t in trips.values() if len(t) == 2}


def _quickest(roads, here, goal, ticks, public=(), one=False) -> List[str]:
    """Every stop of the quickest road, or [] when there is none or two first stops
    tie and the author's `public` road names not just one of them. A tie further on,
    or with `one` any tie, takes the first by id: both are as quick."""
    best = {goal: 0}
    back: Dict[str, List[str]] = {}
    for start, ends in roads.items():
        for end in ends:
            back.setdefault(end, []).append(start)
    queue = [(0, goal)]
    while queue:
        cost, place = heapq.heappop(queue)
        if cost > best[place] or place == here:
            continue
        for start in back.get(place, ()):
            total = cost + ticks(start, place)
            if total < best.get(start, total + 1):
                best[start] = total
                heapq.heappush(queue, (total, start))
    if here not in best:
        return []
    road: List[str] = []
    while here != goal:
        stops = sorted(end for end in roads[here] if end in best and best[end] + ticks(here, end) == best[here])
        if not road and len(stops) > 1 and not one:
            stops = [end for end in stops if end in public]
            stops = stops if len(stops) == 1 else []
        if not stops or stops[0] in road:
            return []
        here = stops[0]
        road.append(here)
    return road
