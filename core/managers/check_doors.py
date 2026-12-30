# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""Two faces of one declared door. Openings never decide permission to travel."""

import json
from dataclasses import dataclass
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
            doc = _read(path)
            rooms = doc["locations"]
            by_id = {room["locationId"]: room for room in rooms}
            if len(by_id) != len(rooms):
                raise ValueError
            return path, doc, by_id
    return _direct(master.parent, name), None, {}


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


def _carried(module):
    """Only current party sheets. Acquisition history can outlive a transfer."""
    from core.managers.item_acquisition import _held_member_paths

    party = _read(Path("party_tracker.json"))
    members, helpers = party["partyMembers"], party.get("partyNPCs", [])
    if (party["module"].replace(" ", "_") != module or not isinstance(members, list)
            or not members or not isinstance(helpers, list)):
        raise ValueError
    paths = _held_member_paths(party)
    if len(paths) != len(members) + len(helpers):
        raise ValueError
    held = set()
    for path in paths:
        sheet = _read(Path(path))
        if not isinstance(sheet.get("equipment"), list):
            raise ValueError
        for field in ("equipment", "ammunition"):
            items = sheet.get(field, [])
            if not isinstance(items, list):
                raise ValueError
            for item in items:
                ident = item.get("catalog_id")
                if ident is None:
                    continue
                count = item.get("quantity", 1)
                if not isinstance(ident, str) or type(count) is not int or count < 0:
                    raise ValueError
                if count:
                    held.add(ident)
    return held


def pairs(module, root=".", *, display=None, sources=None, crossing=None):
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
        held = None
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
            path, area, live = played[master]
            faces = {}
            played_open = crossing in ((x, y), (y, x))
            needs_update = False
            keys = pair.get("keyCatalogIds", ())
            for face in (a, b):
                start = face["locationId"]
                slot = (start, face["doorIndex"])
                edge = (start, face["to"])
                if slot in seen or edge in seen or edge in hidden:
                    return {}
                seen.update((slot, edge))
                room = rooms[start][1]
                faces[start] = _face(face, room)
                if area is not None:
                    room = live[start]
                    slot = room["doors"][face["doorIndex"]]
                    if not _same_slot(faces[start], slot):
                        return {}
                    if not slot["locked"]:
                        played_open = True
                if room["doors"][face["doorIndex"]]["locked"]:
                    needs_update = True
                if display is not None:
                    # A named alternative with no typed keys cannot be checked.
                    original = rooms[start][1]["doors"][face["doorIndex"]]
                    current = room["doors"][face["doorIndex"]]
                    if keys or original.get("keyname") == current.get("keyname") == "":
                        display[key, start] = current.get("name"), bool(keys)
            if keys:
                from core.nql import item_catalog

                if any(item_catalog.module_catalog_id(folder.name, k.rsplit("/", 1)[-1]) != k for k in keys):
                    return None
                if not played_open:
                    if held is None:
                        try:
                            held = _carried(folder.name)
                        except Exception:
                            # Unavailable possessions cannot retire a pending binding.
                            return None
                    played_open = bool(held.intersection(keys))
            result[key] = {"module": folder.name, "doorId": key,
                           "generation": pair.get("generation", 1), "faces": faces}
            if played_open:
                # An already open pair cannot bind, so this stays out of saved attempts.
                result[key]["playedOpen"] = True
            if sources is not None and needs_update:
                sources[key] = master, path, area
        return result
    except (json.JSONDecodeError, UnicodeError, RecursionError):
        return None
    except (AttributeError, KeyError, IndexError, TypeError, ValueError):
        return {}
    except Exception:  # Optional declaration, schema and area reads only.
        return None


def _publish(changes, source):
    """Apply both bits under the area's existing writer lock in one replace."""
    from utils.file_operations import atomic_lock_paths, atomic_writer
    from utils.path_transaction_lock import path_transaction_lock

    master, path, area = source
    target = atomic_lock_paths(path)[1]
    with path_transaction_lock(target, suffix=".lock", timeout_seconds=0) as lock:
        if lock is None:
            return
        current = _read(path) if _present(path) else None
        if current != area:
            return  # Never overwrite a newer room. The next projection can retry.
        doc = current if current is not None else _read(master)
        rooms = {room["locationId"]: room for room in doc["locations"]}
        for pair in changes:
            for place, face in pair["faces"].items():
                slot = rooms[place]["doors"][face["doorIndex"]]
                if not _same_slot(face, slot):
                    return
                slot["locked"] = False
        atomic_writer.write_json(str(path), doc, acquire_lock=False,
                                 on_read_only="raise", retry_replace=False)


def read_view(module, root=".", *, display=None, remember=False, crossing=None):
    """One optional read for one decision. No usable view means no overlay."""
    try:
        sources = {}
        declared = pairs(module, root, display=display, sources=sources, crossing=crossing)
        if declared is None:
            return None
        if not declared:
            return {}, {}
        path = Path(root) / checks_state.CHECKS_STATE_PATH
        state = _read(path) if _present(path) else {}
        rows = state.get("doorChecks", {})
        if isinstance(rows, dict):
            if remember:
                changes = {}
                for key, source in sources.items():
                    if _opened(declared[key], rows):
                        changes.setdefault(source[1], []).append(declared[key])
                for group in changes.values():
                    try:
                        _publish(group, sources[group[0]["doorId"]])
                    except Exception:
                        # A failed mirror cannot invalidate the already-read receipt.
                        continue
            return declared, rows
    except Exception:
        pass
    return None


def remember_openings(module=None, *, crossing=None):
    """Reconcile played areas only after a committed change."""
    if module is None:
        try:
            module = _read(Path("party_tracker.json"))["module"]
        except Exception:
            return
    read_view(module, remember=True, crossing=crossing)


def _opened(pair, rows):
    if pair.get("playedOpen"):
        return True
    for row in rows.values():
        if not isinstance(row, dict) or row.get("pair") != pair or row.get("success") is not True:
            continue
        face = pair["faces"].get(row.get("from")) if isinstance(row.get("from"), str) else None
        method = face and isinstance(row.get("methodId"), str) and face["methods"].get(row["methodId"])
        if method and type(row.get("total")) is int and row["total"] >= method["dc"]:
            return True
    return False


_METHOD_RULE = (
    "Only when attempting to open this locked door by a listed method, put its doorId and that methodId "
    "on rollCheck with the listed stat and DC. Leave both IDs off all other checks. Describe only the "
    "attempt and let the engine decide after the roll whether the door opens."
)


def _refresh_room(messages, module, here, view):
    """Refresh only the outgoing host room. A roll can settle after it was built."""
    from core.ai.conversation_utils import _is_location_message, compress_json_data

    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if not _is_location_message(message):
            continue
        header = "Current Location:\n"
        content = message["content"]
        if not isinstance(content, str) or not content.startswith(header):
            return messages
        body = content[len(header):]
        payload = body.rstrip()
        try:
            room = json.loads(payload)
            if (not isinstance(room, dict) or room.get("locationId") != here
                    or compress_json_data(room) != payload):
                return messages
            current = project(module, room, view=view)
            if current == room:
                return messages
            updated = dict(message, content=header + compress_json_data(current) + body[len(payload):])
        except (ValueError, RecursionError):
            return messages
        return [*messages[:index], updated, *messages[index + 1:]]
    return messages


@dataclass(frozen=True)
class TurnDoors:
    """One decision for the draft, review and all corrections, including a failed read."""
    place: tuple
    view: tuple
    notes: tuple
    destinations: tuple = ()


def _ways(methods, keyed):
    """The two replayed public clues, for faces with both methods."""
    if set(methods) != {"force", "pick"}:
        return None
    ways = "forced or picked by someone skilled with locks"
    if keyed:
        ways += ", or opened with a matching key"
    return ("Engine note: This locked door can be " + ways + ". When the party examines this locked door "
            "or has just failed to open it, describe all these ways in the scene as clues from the door. "
            "These clues are public and need no check. Leave the attempt to the player. "
            + ("Do not identify the key, its whereabouts or its guards." if keyed else "Mention only these methods."))


def for_turn(party, scope=None, *, ordinary=True, settling=False):
    from core.managers.check_hazards import place_of

    place = place_of(party) or ()
    empty = TurnDoors(place, ({}, {}), ())
    # Keep the release offer and projection on every path. Only the extra
    # clue depends on the operation and the receipt owned by this input.
    clues = ordinary and bool(place) and not party["worldConditions"].get("activeCombatEncounter")
    miss = getattr(scope, "door_miss", None) if settling else None
    if scope is None:
        return _snapshot(place, clues and not settling, None) or empty
    if scope.door_turn is None or scope.door_turn.place != place:
        # Only an unreadable snapshot can fall back to this input's committed opening.
        opened = scope.door_opening
        snapshot = _snapshot(place, clues and (not settling or miss is not None), miss)
        scope.door_turn = snapshot or (opened if opened and opened.place == place else empty)
    return scope.door_turn


def _snapshot(place, clues, miss):
    empty = TurnDoors(place, ({}, {}), ())
    if not place:
        return empty
    module, here = place
    display = {}
    view = read_view(module, display=display, remember=True)
    if view is None:
        return None
    declared, rows = view
    if any(not isinstance(row, dict) or not isinstance(row.get("pair"), dict)
           or not isinstance(row.get("from"), str) or not isinstance(row.get("methodId"), str)
           or type(row.get("success")) is not bool or type(row.get("total")) is not int
           for row in rows.values()):
        return empty
    notes, destinations = [], []
    for key, pair in declared.items():
        face = pair["faces"].get(here)
        if not face or not face["methods"] or _opened(pair, rows):
            continue
        if any((key, side) not in display for side in pair["faces"]):
            continue
        name, keyed = display[key, here]
        if not isinstance(name, str) or not name.strip():
            continue
        methods = [dict(methodId=method, stat=data["stat"], dc=data["dc"])
                   for method, data in face["methods"].items()]
        fact = dict(doorId=key, name=name, locked=True, methods=methods)
        notes.append({"role": "system", "content": json.dumps(fact, separators=(",", ":")) + "\n" + _METHOD_RULE})
        if not clues:
            continue
        if miss is not None:
            failed = rows.get(miss)
            if (not failed or failed["success"] or failed["pair"] != pair
                    or failed["from"] != here or failed["methodId"] not in face["methods"]):
                continue
        clue = _ways(face["methods"], keyed)
        if clue is not None:
            notes.append({"role": "system", "content": clue})
            destinations.append(face["to"])
    return TurnDoors(place, view, tuple(notes), tuple(destinations))


def with_methods(messages, party, *, turn=None):
    turn = turn or for_turn(party)
    return [*messages, *turn.notes] if turn.notes else messages


def with_live_methods(messages, *, turn=None, ordinary=True):
    if turn is None:
        try:
            turn = for_turn(_read(Path("party_tracker.json")), ordinary=ordinary)
        except Exception:
            return messages
    if turn.place:
        module, here = turn.place
        if any(here in pair["faces"] for pair in turn.view[0].values()):
            messages = _refresh_room(messages, module, here, turn.view)
    return with_methods(messages, None, turn=turn)


def roads(module, root="."):
    """Directed edge -> known open. A missing opening never rules out travel."""
    view = read_view(module, root)
    if not view:
        return {}
    declared, rows = view
    return {(start, face["to"]): _opened(pair, rows) for pair in declared.values()
            for start, face in pair["faces"].items()}


def project(module, location, *, view=None):
    """Overlay the committed lock state on just the declared slots of this room."""
    doors = location.get("doors")
    if not isinstance(doors, list) or not doors or not isinstance(location.get("locationId"), str):
        return location
    if view is None:
        view = read_view(module)
    if not view:
        return location
    declared, rows = view
    for pair in declared.values():
        face = pair["faces"].get(location["locationId"])
        if face and face["doorIndex"] < len(doors):
            index = face["doorIndex"]
            slot = doors[index]
            if _same_slot(face, slot):
                doors = list(doors)
                doors[index] = dict(doors[index], locked=not _opened(pair, rows))
                location = dict(location, doors=doors)
    return location


def local_pair(params, place, declared):
    """Only a method offered on this face identifies a door check."""
    key, method = params.get("doorId"), params.get("methodId")
    if not (place and declared and isinstance(key, str) and isinstance(method, str)):
        return None
    pair = declared.get(key)
    face = pair and pair["faces"].get(place[1])
    return pair if face and method in face["methods"] else None


def match(params, place, view=None):
    """A check on a declared crossing is distinct from a search or a spent quest deed."""
    if not place:
        return None
    view = view or read_view(place[0])
    if not view:
        return None
    declared, rows = view
    pair = local_pair(params, place, declared)
    if not pair:
        return None
    method = pair["faces"][place[1]]["methods"][params["methodId"]]
    if (method["stat"] != params.get("stat") or type(params.get("dc")) is not int
            or method["dc"] != params["dc"] or _opened(pair, rows)):
        return None
    return pair


def bind(params, place, party, view):
    from core.managers.check_damage import target
    from core.managers.combat_state import live_encounter_id

    pair = match(params, place, view)
    if not pair or live_encounter_id(party, strict=True):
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


def settle(entry, answer, result, scope=None):
    """Return None only when a readable declaration no longer has this pair."""
    from core.managers import check_damage, checks_runtime

    with check_damage.boundary():
        from core.managers.check_hazards import place_of
        from utils.encoding_utils import safe_json_load

        if checks_state.pending_checks()[:1] != [entry]:
            return result
        bound = entry["door"]
        params = dict(entry, doorId=bound["pair"]["doorId"], methodId=bound["methodId"])
        party = safe_json_load("party_tracker.json", quiet=True)
        place = place_of(party)
        view = read_view(bound["pair"]["module"])
        if not place or not view:
            result["readerUnavailable"] = True
            return result
        if params["doorId"] not in view[0]:
            return None
        # A confirmed move or relock retires this attempt. A missing actor
        # snapshot cannot establish that the queued roll is obsolete.
        unresolved = f"{entry['characterName']} {checks.label(entry['stat'])}: not resolved"
        if (place[0].replace(" ", "_") != bound["pair"]["module"] or place[1] != bound["from"]
                or match(params, place, view) != bound["pair"]):
            result["settled"] = checks_state.complete_pending(entry, unresolved)
            return result
        actor = bind(params, place, party, view)
        if not actor:
            result["readerUnavailable"] = True
            return result
        if (actor[0] != bound or actor[1] != "player"
                or not isinstance(entry.get("doorCheckId"), str)):
            result["settled"] = checks_state.complete_pending(entry, unresolved)
            return result
        scored = checks.resolve(actor[2], entry["stat"], dc=entry["dc"], mode=entry.get("mode"),
                                faces=answer or None)
        card = checks.describe(scored)
        line = card + (f" [{entry['reason']}]" if entry.get("reason") else "")
        settlement = checks_runtime.CheckSettlement(entry, scored) if scored.ok else None
        # The win is for this door only. It is neither a free-standing check at
        # the place nor evidence for a quest, an occupant or a stealth attempt.
        door = receipt(entry, scored)
        result["settled"] = checks_state.complete_pending(
            entry, line, settlement=settlement, failed=scored.success is False, door=door)
    if result["settled"] and settlement:
        if scope is not None and door and scored.success is False:
            scope.door_miss = door[0]
        if scope is not None and door and scored.success:
            key, row = door
            scope.door_opening = TurnDoors(place, ({params["doorId"]: bound["pair"]}, {key: row}), ())
        result["settlement"] = settlement
        checks_runtime._show_check_receipt(card, stat=scored.stat)
    return result


def passage_snapshot(module, snapshot, root="."):
    """Neither routing nor leads depend on the presence of a door declaration."""
    return snapshot
