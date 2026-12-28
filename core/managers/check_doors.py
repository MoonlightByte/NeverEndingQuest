# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""Two faces of one declared barrier. No inference from names, checks or paths."""

import json
from pathlib import Path

from core.managers import checks_state
from core.nql import checks


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _present(path):
    try:
        path.stat()
    except FileNotFoundError:
        return False
    return True


def _rooms(folder):
    from utils.completed_scenes import _direct

    rooms = {}
    for parent in (folder, _direct(folder, "areas")):
        if not _present(parent):
            continue
        for path in parent.iterdir():
            if not path.name.endswith("_BU.json"):
                continue
            if parent == folder and path.name.startswith(("module_", "map_", "party_")):
                continue
            area = _read(_direct(parent, path.name))
            if not isinstance(area, dict) or not isinstance(area.get("locations"), list):
                continue
            for room in area["locations"]:
                key = room["locationId"]
                rooms[key] = None if key in rooms else (path, room)
    return rooms


def _played_rooms(folder, master):
    """Follow the area reader's subdirectory, then legacy root preference."""
    from utils.completed_scenes import _direct

    name = master.name.removesuffix("_BU.json") + ".json"
    for parent in (_direct(folder, "areas"), folder):
        path = _direct(parent, name)
        if _present(path):
            rooms = _read(path)["locations"]
            by_id = {room["locationId"]: room for room in rooms}
            if len(by_id) != len(rooms):
                raise ValueError
            return by_id
    return None


def _same_slot(face, slot):
    # The lock bit changes in play. Neither names nor descriptions identify a face.
    return (isinstance(slot, dict) and slot.get("type") == face["kind"]
            and slot.get("trapped") is False and type(slot.get("locked")) is bool
            and all(type(slot.get(k)) is type(face[k]) and slot.get(k) == face[k]
                    for k in ("lockDC", "breakDC")))


def _face(face, room):
    if not isinstance(room["connectivity"], list) or face["to"] not in room["connectivity"]:
        raise ValueError
    door = room["doors"][face["doorIndex"]]
    if (door["locked"] is not True or door["trapped"] is not False
            or door["type"] not in ("regular", "heavy")):
        raise ValueError
    methods = {}
    for method in face["methods"]:
        key, stat = method["id"], method["stat"]
        dc = door[{"force": "breakDC", "pick": "lockDC"}[key]]
        if (key in methods or checks.stat_id(stat) != stat or not stat.startswith(("skill:", "check:"))
                or type(dc) is not int or dc < 1):
            raise ValueError
        methods[key] = {"stat": stat, "dc": dc}
    return dict(face, methods=methods, kind=door["type"], lockDC=door.get("lockDC"), breakDC=door.get("breakDC"))


def pairs(module, root="."):
    """None means unavailable. Only a known absence or invalid declaration gives {}."""
    from utils.completed_scenes import _direct, _folder

    if not isinstance(module, str) or not module:
        return {}
    try:
        folder = _folder(root, module.replace(" ", "_"))
        declaration = _direct(folder, "module_declaration.json")
        if not _present(declaration):
            return {}
        doc = _read(declaration)
        if not doc.get("doorPairs"):
            return {}
        from core.validation.module_hazards import _validators
        validator, _ = _validators("doorPairs")
        validator_doc = {key: doc[key] for key in ("format", "version", "doorPairs")}
        if not validator.is_valid(validator_doc):
            return {}
        rooms = _rooms(folder)
        hidden = {(way["from"], way["to"]) for way in doc.get("hiddenWays", [])}
        seen, result, played = set(), {}, {}
        for pair in doc["doorPairs"]:
            key = pair["id"]
            a, b = pair["faces"]
            x, y = a["locationId"], b["locationId"]
            if (x == y or a["to"] != y or b["to"] != x or key in result
                    or rooms[x][0] != rooms[y][0]):
                return {}
            master = rooms[x][0]
            if master not in played:
                played[master] = _played_rooms(folder, master)
            faces = {}
            for face in (a, b):
                start = face["locationId"]
                slot = (start, face["doorIndex"])
                edge = (start, face["to"])
                if slot in seen or edge in seen or edge in hidden:
                    return {}
                seen.update((slot, edge))
                faces[start] = _face(face, rooms[start][1])
                if played[master] is not None:
                    slot = played[master][start]["doors"][face["doorIndex"]]
                    if not _same_slot(faces[start], slot):
                        return {}
            result[key] = {"module": folder.name, "doorId": key,
                           "generation": pair.get("generation", 1), "faces": faces}
        return result
    except (AttributeError, KeyError, IndexError, TypeError, ValueError, RecursionError):
        return {}
    except (OSError, RuntimeError):
        return None


def _receipts(root):
    if Path(root).resolve() == Path.cwd():
        state = checks_state.load_checks_state()
    else:
        try:
            state = _read(Path(root) / checks_state.CHECKS_STATE_PATH)
        except (ValueError, OSError, RecursionError):
            return {}
    rows = state.get("doorChecks") if isinstance(state, dict) else None
    return rows if isinstance(rows, dict) else {}


def _opened(pair, rows):
    for row in rows.values():
        if not isinstance(row, dict) or row.get("pair") != pair or row.get("success") is not True:
            continue
        face = pair["faces"].get(row.get("from")) if isinstance(row.get("from"), str) else None
        method = face and isinstance(row.get("methodId"), str) and face["methods"].get(row["methodId"])
        if method and type(row.get("total")) is int and row["total"] >= method["dc"]:
            return True
    return False


def roads(module, root="."):
    """Directed edge -> passable. Undeclared edges have no entry."""
    return _crossings(pairs(module, root) or {}, root)


def _crossings(declared, root):
    rows = _receipts(root) if declared else {}
    return {(start, face["to"]): _opened(pair, rows) for pair in declared.values()
            for start, face in pair["faces"].items()}


def project(module, location):
    """Overlay the committed lock state on just the declared slots of this room."""
    doors = location.get("doors")
    if not isinstance(doors, list) or not doors:
        return location
    for pair in (pairs(module) or {}).values():
        face = pair["faces"].get(location["locationId"])
        if face and face["doorIndex"] < len(doors):
            index = face["doorIndex"]
            slot = doors[index]
            if _same_slot(face, slot):
                doors = list(doors)
                doors[index] = dict(doors[index], locked=not _opened(pair, _receipts(".")))
                location = dict(location, doors=doors)
    return location


def match(params, place, declared=None):
    """A check on a declared crossing is distinct from a search or a spent quest deed."""
    if not place or not all(isinstance(params.get(key), str) for key in ("doorId", "methodId")):
        return None
    module, here = place
    if declared is None:
        declared = pairs(module)
    pair = (declared or {}).get(params["doorId"])
    face = pair and pair["faces"].get(here)
    method = face and face["methods"].get(params["methodId"])
    if (not method or method["stat"] != params.get("stat") or type(params.get("dc")) is not int
            or method["dc"] != params["dc"] or _opened(pair, _receipts("."))):
        return None
    return pair


def bind(params, place, declared=None):
    from core.managers.check_damage import target
    from core.managers.combat_state import live_encounter_id
    from utils.encoding_utils import safe_json_load

    pair = match(params, place, declared)
    if not pair:
        return None
    party = safe_json_load("party_tracker.json")
    if live_encounter_id(party, strict=True):
        return None
    actor = target(params.get("characterName"), party)
    if (not actor or actor[0]["name"] != params["characterName"]
            or actor[2].get("name") != actor[0]["name"] or actor[2]["hitPoints"] <= 0):
        return None
    binding = {"pair": pair, "from": place[1], "methodId": params["methodId"], "actor": actor[0]}
    return binding, actor[1], actor[2]


def receipt(entry, scored):
    if (scored.ok and scored.stat == entry["stat"] and scored.dc == entry["dc"]
            and scored.character == entry["characterName"]):
        return entry["doorCheckId"], dict(entry["door"], success=scored.success, total=scored.total)
    return None


def settle(entry, answer, result):
    """Only after the answer reader returns, under the same fence as the instant roll."""
    from core.managers import check_damage, checks_runtime

    with check_damage.boundary():
        if checks_state.pending_checks()[:1] != [entry]:
            return result
        try:
            bound = entry["door"]
            params = dict(entry, doorId=bound["pair"]["doorId"], methodId=bound["methodId"])
            place = checks_runtime.current_place()
            declared = pairs(place[0]) if place else {}
            if declared is None:
                result["readerUnavailable"] = True
                return result
            actor = bind(params, place, declared)
        except (KeyError, TypeError):
            actor = None
        if (not actor or actor[0] != bound or actor[1] != "player"
                or not isinstance(entry.get("doorCheckId"), str)):
            result["settled"] = checks_state.complete_pending(entry, None)
            return result
        scored = checks.resolve(actor[2], entry["stat"], dc=entry["dc"], mode=entry.get("mode"),
                                faces=answer or None)
        card = checks.describe(scored)
        line = card + (f" [{entry['reason']}]" if entry.get("reason") else "")
        settlement = checks_runtime.CheckSettlement(entry, scored) if scored.ok else None
        # The win is for this door only. It is neither a free-standing check at
        # the place nor evidence for a quest, an occupant or a stealth attempt.
        result["settled"] = checks_state.complete_pending(
            entry, line, settlement=settlement, failed=scored.success is False, door=receipt(entry, scored))
    if result["settled"] and settlement:
        result["settlement"] = settlement
        checks_runtime._show_check_receipt(card, stat=scored.stat)
    return result


def passage_snapshot(module, snapshot, root="."):
    """A local view only. Do not change the topology, walked history or cached atlas."""
    declared = pairs(module, root)
    if declared is None:
        # Without the declaration we cannot identify which crossing to exclude.
        return dict(snapshot, edges={}, read_errors=[*snapshot.get("read_errors", ()), {"kind": "busy"}])
    crossings = _crossings(declared, root)
    if not crossings:
        return snapshot
    edges = {a: [b for b in ends if crossings.get((a, b), True)]
             for a, ends in snapshot["edges"].items()}
    return dict(snapshot, edges=edges,
                openDoorEdges=[[a, b] for (a, b), opened in crossings.items() if opened])
