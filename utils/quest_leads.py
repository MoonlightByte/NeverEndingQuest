# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
"""The Leads note (#2577): where the party can go next, from recorded facts.

A read-only projection for the player's journal: at most one main row and two
side rows. It makes no model call, no engine call and no write, and it is never
stored or sent to the storyteller.

A quest is named only once it is started, so its title is already on the
journal page. A place is named only once the party has been there. The main
quest's own area (or room) may be named as an approach when the party already
knows its single entrance and a road to it. Side quests list their places for
the author, not the player, so a side row carries the title alone. Text is
never read for meaning: only ids, statuses, the visited record and typed links.

``leads`` returns None when the records are busy, missing or disagree: the
journal is then shown as before.
"""
import heapq
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from utils import quest_record as quests

MAX_SIDE = 2
MAX_LABEL = 160
NONE_KNOWN = "No known leads yet."
_WORD = {"unstarted": quests.NOT_STARTED, "started": quests.IN_PROGRESS,
         "completed": quests.COMPLETED, "failed": "failed"}


def leads(module: str, plot: Dict[str, Any], *, root: str = ".") -> Optional[List[str]]:
    """The note's lines without its heading. `plot` is quest_record.module_plot's
    answer for `module`. An empty list means there is nothing to add."""
    try:
        module = str(module or "").replace(" ", "_")
        folder = _plain_folder(root, module)
        stamp = _stamp(root)
        party = quests.load(os.path.join(root, "party_tracker.json"))
        live = quests.load(os.path.join(root, "live_state.json"))
        lines = _lines(module, plot, party, live, folder)
        # A turn may have moved the party or a quest while this was read.
        return lines if stamp == _stamp(root) else None
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RuntimeError):
        return None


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


def _lines(module, plot, party, live, folder):
    if live["format"] != "nql-live-state" or party["module"].replace(" ", "_") != module:
        return None
    rows = _quests(module, plot, live)
    if rows is None:
        return None
    mains = [e for _, parent, e in rows if parent is None]
    started = [e for e in mains if e["status"] == quests.IN_PROGRESS and not e["open"]]
    out = []
    if len(started) == 1 and _label(started[0].get("title")):
        out.append(_row("Main quest", started[0]["title"],
                        *_approach(module, started[0].get("location"), party, live, folder)))
    ticks = _ticks(module, live)
    sides = [(-ticks.get(key, 0), order, e["title"]) for order, (key, parent, e) in enumerate(rows)
             if parent is not None and e["status"] == quests.IN_PROGRESS and not e["open"]
             and _label(e.get("title"))]
    out += [_row("Side quest", title) for _, _, title in sorted(sides)[:MAX_SIDE]]
    if not mains:
        return None
    if not any(e["status"] == quests.IN_PROGRESS for _, _, e in rows) and not all(map(quests.is_closed, mains)):
        return [NONE_KNOWN]
    return out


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


def _approach(module, target, party, live, folder) -> Tuple[Optional[str], Optional[str], bool]:
    """(place, first stop, already there) for the main quest's own area or room."""
    from utils.path_encounter_analyzer import build_active_module_snapshot
    from utils.roster_conversion import declared_routes
    from utils.travel_map import edge_ticks, party_members

    nothing = (None, None, False)
    travel = live.get("map")
    where = party["worldConditions"]
    here = where["currentLocationId"]
    if not isinstance(travel, dict) or not isinstance(target, str):
        return nothing  # a save from before the engine's map: the title alone
    stands = {c["id"]: c.get("location") for c in live["characters"]}
    place = "loc:%s/%s" % (module, here)
    members = [ident for ident, _ in party_members(party)]
    if not members or any(stands.get(ident) != place for ident in members):
        return nothing  # the engine and the tracker disagree about the party's place
    snapshot = build_active_module_snapshot(module, roster=False, module_dir=folder)
    nodes = snapshot["nodes"]
    invalid = set(snapshot["invalid_location_ids"])
    if (snapshot["read_errors"] or here not in nodes or here in invalid
            or nodes[here]["area_id"] != where["currentAreaId"]):
        return nothing
    # Seen: the engine's visited record and the player's map agree.
    known = {key for key, node in nodes.items() if key not in invalid and node["visited"]
             and "loc:%s/%s" % (module, key) in travel["visited"]} | {here}
    names = _names(nodes)
    if target == here:
        return (names[here], None, True) if here in names else nothing
    if target == nodes[here]["area_id"] or travel["closed"] or travel["hazards"]:
        return nothing  # inside the area already, or a road is not simply open
    roads = _roads(module, snapshot, known, live)
    if target in nodes:
        goals = [target] if target in known else []
    else:
        # Every known way in counts here, so a doubtful second one is no guess.
        goals = [key for key in known if nodes[key]["area_id"] == target
                 and any(end in known and nodes[end]["area_id"] != target
                         for end in snapshot["edges"].get(key, ()))]
    if len(goals) != 1:
        return nothing
    goal = goals[0]
    declared = declared_routes(folder, [])
    first = _first_stop(roads, here, goal, lambda a, b: edge_ticks(nodes, declared, a, b))
    if first not in names or goal not in names:
        return nothing
    return names[goal], None if first == goal else names[first], False


def _names(nodes) -> Dict[str, str]:
    """Place names that mean one place in this module."""
    count: Dict[str, int] = {}
    labels = {key: _label(node["location_data"].get("name")) for key, node in nodes.items()}
    for name in labels.values():
        if name:
            count[name.casefold()] = count.get(name.casefold(), 0) + 1
    return {key: name for key, name in labels.items() if name and count[name.casefold()] == 1}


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
            if frozenset((start, end)) in walked or (
                    end in stated and not _barred(nodes[start]) and not _barred(nodes[end])):
                out.setdefault(start, set()).add(end)
    return out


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


def _first_stop(roads, here, goal, ticks) -> Optional[str]:
    """The first stop of the quickest road, or None when none, or two tie."""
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
        return None
    stops = [end for end in roads[here] if end in best and best[end] + ticks(here, end) == best[here]]
    return stops[0] if len(stops) == 1 else None
