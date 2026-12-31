# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
"""Local, task-bound party membership (#2148)."""
import json
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from core.nql import apply, occupants, posted_return
from utils.capture.live_provider_call import _check_live_authority, get_live_provider_scope
from utils.file_operations import safe_write_json
from utils.roster_conversion import declared_not_recruitable, slug

FIELD = "helperTaskId"
TERMINAL = frozenset(("completed", "failed"))
TRACKER = Path("party_tracker.json")
_notes = ContextVar("party_helper_departures", default=())


def tagged(rows):
    return [row for row in rows or [] if isinstance(row, dict) and FIELD in row]


def _module(value):
    return str(value or "").replace(" ", "_")


def read_document(raw):
    live = json.loads(raw)
    if (not isinstance(live, dict) or live.get("format") != "nql-live-state"
            or not isinstance(live.get("checksum"), str)
            or any(not isinstance(live.get(key), list)
                   for key in ("places", "occupants", "requests"))
            or not isinstance(live.get("quests", []), list)):
        raise ValueError("Incomplete primary world document")
    return live


def primary():
    try:
        return read_document(Path(occupants.document_path()).read_bytes())
    except (OSError, ValueError):
        return None


def _unique(rows, key, ident):
    matches = [row for row in rows if isinstance(row, dict) and row.get(key) == ident]
    return matches[0] if len(matches) == 1 else None


def person(live, ident):
    row = _unique(live["occupants"], "id", ident) if live else None
    return row if row and row.get("kind") == "person" else None


def _task(live, module, ident):
    prefix = "quest:%s/" % _module(module)
    if not live or not isinstance(ident, str) or not ident.startswith(prefix) or not ident[len(prefix):]:
        return None
    return _unique(live.get("quests", []), "id", ident)


def _task_has_ended(task):
    return task and (task.get("status") in TERMINAL or any(
        isinstance(entry, dict) and entry.get("kind") in TERMINAL for entry in task.get("log", [])
    ))


def _task_started(task):
    return task and task.get("status") == "started" and not _task_has_ended(task)


def service_people(module, live):
    """Return the module marks and their exact world bindings where available."""
    module = _module(module)
    marks = declared_not_recruitable(module, require_home=False)
    people = [row for row in (live or {}).get("occupants", []) if
              isinstance(row, dict) and row.get("kind") == "person"
              and str(row.get("id") or "").startswith(f"occ:{module}/")]
    bindings = {}
    for mark in marks.values():
        exact = [row for row in people if row["id"] == mark["id"] and row.get("name") == mark["name"]]
        if not exact:
            # A missing/bad home does not nullify the mark. Bind only a unique
            # authored person, never a generated copy with the same name.
            exact = []
            for row in people:
                if row.get("name") not in mark["names"] or occupants.is_fallback_id(row["id"]):
                    continue
                parts = row["id"].split("/")
                if len(parts) != 3:
                    continue
                authored = occupants._authored_entry(occupants._authored(".").get(module, {}).get(parts[1]), row["id"])
                if authored and authored.get("name") == row["name"]:
                    exact.append(row)
        if len(exact) == 1:
            ident = exact[0]["id"]
            bindings.setdefault(ident, []).append(mark)
    return marks, bindings


def service_sides(module, live, ident, name, sheet_path):
    marks, bindings = service_people(module, live)
    if not marks:
        return [], [], []
    sheet = posted_return._read_sheet(Path(sheet_path))
    stems = {slug(name or ""), Path(sheet_path).stem}
    if isinstance((sheet or {}).get("name"), str):
        stems.add(slug(sheet["name"]))
    by_id = bindings.get(ident, []) or [mark for mark in marks.values() if mark["id"] == ident]
    row = person(live, ident)
    if row and isinstance(row.get("name"), str) and not by_id:
        by_id = [mark for mark in marks.values() if slug(row["name"]) in mark["stems"]]
    by_sheet = [mark for mark in marks.values() if stems & mark["stems"]]
    return by_id, by_sheet, bindings.get(ident, [])


def same_name(left, right):
    """Compare character names as the character lookup does."""
    def key(name):
        return " ".join(name.replace("_", " ").lower().split())

    return isinstance(left, str) and isinstance(right, str) and bool(key(left)) and key(left) == key(right)


def _named_travel_sheet(occupant):
    path, healthy = posted_return._travel_sheet(occupant, Path("."))
    if healthy and path is not None:
        sheet = posted_return._read_sheet(Path(path))
        healthy = (same_name((sheet or {}).get("name"), occupant.get("name"))
                   and posted_return._can_travel(sheet, "hitPoints"))
    return path, healthy


def admission(module, location, live, parameters, ident, name, sheet_path, carried):
    """Return (service name for the existing refusal, permitted)."""
    by_id, by_sheet, bound = service_sides(module, live, ident, name, sheet_path)
    mark = (by_id or by_sheet or [{}])[0]
    if not mark and FIELD not in parameters:
        return None, True
    refusal = mark.get("name") or name or ident
    if (parameters.get("occupantId", ident) != ident or len(bound) != 1 or by_id != bound or by_sheet != bound
            or carried is not None and carried.get(FIELD) != parameters.get(FIELD)
            or not _task_started(_task(live, module, parameters.get(FIELD)))):
        return refusal, False
    row = person(live, ident)
    place = occupants.place_id(module, location)
    if (not row or not same_name(name, row.get("name")) or not _placed(live, place)
            or carried is not None and not same_name(carried.get("name"), row.get("name"))):
        return refusal, False
    sheet, healthy = _named_travel_sheet(row)
    if not healthy or (sheet is not None and Path(sheet) != Path(sheet_path)):
        return refusal, False
    if carried is not None and _joined(row, _module(module)):
        return refusal, True
    return refusal, row.get("location") == place and _failed_join(live, row, _module(module))


def ordinary_change(module, parameters, roster=None, turn_roster=None):
    """The add or remove without its helper tag when the tag has no meaning: neither the
    id nor the name is a person marked in service, and a remove's roster row carries no tag.
    The ordinary join or leave rules then decide. A remove that repeats its own row's tag is
    an ordinary goodbye too. Anyone else in service keeps the tag, and so does any other
    change while the world cannot be read."""
    if not isinstance(parameters, dict) or FIELD not in parameters:
        return parameters
    ident = parameters.get("occupantId")
    if parameters.get("operation") == "add":
        npc = parameters.get("npc")
        name = npc.get("name") if isinstance(npc, dict) else None
    elif parameters.get("operation") == "remove":
        from core.ai.action_handler import _removed_row

        row = _removed_row(parameters, roster, turn_roster)
        if row is None or FIELD in row:
            if row is None or row[FIELD] != parameters[FIELD]:
                return parameters
            return {key: value for key, value in parameters.items() if key != FIELD}
        name = row.get("name")
        ident = "" if ident is None else ident  # a row without an id is named by its slot
    else:
        return parameters
    live = primary()
    if live is None or not isinstance(name, str) or not isinstance(ident, str):
        return parameters
    from core.ai.action_handler import _party_sheet_path

    by_id, by_sheet, bound = service_sides(module, live, ident.strip(), name, _party_sheet_path(module, name))
    if by_id or by_sheet or bound:
        return parameters
    return {key: value for key, value in parameters.items() if key != FIELD}


def _placed(live, place):
    return isinstance(place, str) and live["places"].count(place) == 1


def _failed_join(live, row, module):
    place = row.get("location")
    return (_placed(live, place) and place.startswith(f"loc:{module}/")
            and row.get("count") == 1 and posted_return._present_at(row, place))


def _checked_source(live):
    # Keep bare places already held by the document, as the normal reader
    # does, without taking its backup or publication path.
    source, places, _ = occupants._world(".")
    declared = {place[0] if isinstance(place, tuple) else place for place in places}
    held = [place for place in live["places"] if isinstance(place, str) and place not in declared]
    return source + "".join("location %s named %s;\n" % (json.dumps(place), json.dumps(place)) for place in held)


def _native_document_ok(source, live):
    """Ask Firelight to read these exact records without writing or recovering a file."""
    return apply.call({"world": source, "live_state": live}, timeout=posted_return._ENGINE_TIMEOUT,
                      on_timeout="raise").get("ok") is True


def _joined(row, module):
    tally = row.get("tally")
    return (type(row.get("count")) is int and row["count"] == 0
            and isinstance(tally, list) and len(tally) == 1
            and occupants.joined_entry(row) is not None and tally[0].get("count") == 1
            and row.get("outcome") in (None, "joined")
            and str(row.get("location") or "").startswith(f"loc:{module}/"))


def _dead_in_world(row):
    tally = row.get("tally")
    return (type(row.get("count")) is int and row["count"] == 0
            and isinstance(tally, list) and len(tally) == 1
            and isinstance(tally[0], dict) and tally[0].get("outcome") == "died"
            and row.get("outcome") in (None, "died"))


def _local_party(live, party, place):
    from core.nql import travel
    members = travel._members(party)
    projected = (live.get("map") or {}).get("party")
    if (not members or not _placed(live, place) or not isinstance(projected, list)
            or sorted(members) != sorted(projected)):
        return False
    return all((_unique(live.get("characters", []), "id", member) or {}).get("location") == place
               for member in members)


@dataclass
class ReleaseResult:
    removed: list = field(default_factory=list)
    departed: list = field(default_factory=list)


def release(party, *, ident=None, reason=None):
    """Reread primary authority. Track all removals and confirmed living departures."""
    result = ReleaseResult()
    if not tagged(party.get("partyNPCs")):
        return result
    from core.managers.campaign_manager import _visible_transition_lock
    from core.ai.action_handler import _apply_party_npc_lifecycle, build_lines, forget_last_move_escort
    from updates.update_character_info import find_character_file_fuzzy

    scope = get_live_provider_scope()
    try:
        # Also held across the tracker and world steps of a helper join.
        with _visible_transition_lock("party", scope=scope):
            before_party = TRACKER.read_bytes()
            current = json.loads(before_party)
            conditions = current["worldConditions"]
            module = _module(current["module"])
            place_id = conditions["currentLocationId"]
            place = occupants.place_id(module, place_id)
            if (conditions.get("activeCombatEncounter") or current["module"] != party.get("module")
                    or place_id != (party.get("worldConditions") or {}).get("currentLocationId")):
                return result
            path = Path(occupants.document_path())
            party["partyNPCs"] = current.get("partyNPCs", [])
            for row in tagged(current.get("partyNPCs")):
                oid = row.get("occupantId")
                if ident is not None and oid != ident:
                    continue
                if not isinstance(oid, str) or not oid.startswith(f"occ:{module}/"):
                    continue
                before = path.read_bytes()
                live = read_document(before)
                roster = current["partyNPCs"]
                if (sum(isinstance(other, dict) and other.get("occupantId") == oid for other in roster) != 1
                        or not _local_party(live, current, place)):
                    continue
                blocked = posted_return._fight_blockers(Path("."), live, conditions, module, place_id, place)
                if blocked is None or oid in blocked:
                    continue
                occupant = person(live, oid)
                if not occupant or not _placed(live, occupant.get("location")):
                    continue
                name = row.get("name")
                if not same_name(name, occupant.get("name")):
                    continue
                failed = _failed_join(live, occupant, module)
                if not failed and ident is None and not _task_has_ended(_task(live, module, row.get(FIELD))):
                    continue
                retire = failed or _dead_in_world(occupant)
                sheet, healthy = _named_travel_sheet(occupant) if not retire else (None, False)

                def eligible():
                    return (healthy and sheet is not None
                            and _named_travel_sheet(occupant) == (sheet, True)
                            and find_character_file_fuzzy(name, strict_path=True) == sheet)

                if sum(isinstance(other, dict) and (same_name(other.get("name"), name) or
                        sheet is not None and find_character_file_fuzzy(other.get("name"), strict_path=True) == sheet)
                       for other in roster) != 1:
                    continue
                if not retire and (not _joined(occupant, module) or not eligible()):
                    continue
                source = _checked_source(live)
                if retire and not _native_document_ok(source, live):
                    continue
                after = None
                if not retire:
                    request = f"helper-release:{uuid4().hex}"
                    lines = build_lines("leave", oid, row["name"], module, place_id, live, reason=reason)
                    response = apply.call({
                        "world": source, "live_state": live, "actions": "\n".join(lines),
                        "actor": occupants._actor_of(source), "request": request,
                    }, timeout=posted_return._ENGINE_TIMEOUT, on_timeout="raise")
                    after = response.get("live_state")
                    moved = person(after, oid) if isinstance(after, dict) else None
                    if not response.get("ok") or response.get("historical") or not moved or not posted_return._present_at(moved, place):
                        continue

                @contextmanager
                def before_roster():
                    _check_live_authority(scope)
                    if TRACKER.read_bytes() != before_party or path.read_bytes() != before or not (retire or eligible()):
                        raise ValueError("Helper release authority changed")
                    yield

                updated = dict(current, partyNPCs=[other for other in roster if other is not row])
                forget_last_move_escort(updated, oid)
                if not safe_write_json(str(TRACKER), updated, create_backup=False, commit_guard=before_roster, on_read_only="raise"):
                    break
                before_party = TRACKER.read_bytes()
                if json.loads(before_party) != updated:
                    break
                current = updated
                party["partyNPCs"] = updated["partyNPCs"]
                forget_last_move_escort(party, oid)
                result.removed.append(row)
                if retire:
                    continue

                def authority():
                    _check_live_authority(scope)
                    return TRACKER.read_bytes() == before_party and eligible()

                # Same roster-first split as an ordinary unjoin. A lost
                # world publication leaves its joined tally and makes no claim.
                if (posted_return._publish_checked(path, before, after, authority)
                        and read_document(path.read_bytes()) == after):
                    result.departed.append(row)
                    name = row["name"]
                    place_name = conditions.get("currentLocation") or place_id
                    _notes.set((*_notes.get(), (request, f"{name} left the party at {place_name}.")))
                    if ident is None and getattr(scope, "operation_id", None):
                        _apply_party_npc_lifecycle(
                            current, "remove", name, sheet, None, scope.operation_id, seed_profile=False,
                        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError, apply.EngineUnavailable):
        pass
    # Only confirmed living, automatic departures, after releasing the
    # transition lock. Explicit dismissal has its own action feedback.
    if ident is None and result.departed:
        from utils.player_notice import show_player_notice

        for helper in result.departed:
            show_player_notice(
                f"{helper['name']}'s task has ended. They leave the party to return to their post.",
                session_only=True,
            )
    return result


def has_departure_notes():
    """True before the storyteller consumes this turn's one-use departure facts."""
    return bool(_notes.get())


def forget_notes():
    _notes.set(())


def model_context(messages, *, tell_departures=False):
    try:
        party = json.loads(TRACKER.read_bytes())
        module = party["module"]
        location = party["worldConditions"]["currentLocationId"]
        live = primary()
        _, bindings = service_people(module, live)
        facts = {
            "inServiceIds": sorted(ident for ident, marks in bindings.items()
                if len(marks) == 1 and posted_return._present_at(person(live, ident) or {}, occupants.place_id(module, location))),
            "startedTaskIds": sorted(row["id"] for row in (live or {}).get("quests", [])
                if isinstance(row, dict) and _task_started(_task(live, module, row.get("id")))),
            "helpers": [{key: row.get(key) for key in ("occupantId", FIELD)} for row in tagged(party.get("partyNPCs"))],
        }
    except (OSError, ValueError, KeyError, TypeError):
        return messages
    # Shared late request context for T067 (with departures) and T065.
    from utils.quest_record import open_quest_impacts
    facts.update(open_quest_impacts(module, live, include_progress=tell_departures))
    notes = ()
    if tell_departures:
        receipts = posted_return._requests(live) if live else set()
        notes = tuple(text for request, text in _notes.get() if request in receipts)
        forget_notes()
    lines = [json.dumps(facts, ensure_ascii=True), *notes] if any(facts.values()) or notes else []
    # The one-shot departure note does not survive Load. The engine receipt
    # does, but it proves no one's current whereabouts (they can rejoin).
    if any(isinstance(row, dict) and isinstance(row.get("id"), str)
           and row["id"].startswith("helper-release:") for row in (live or {}).get("requests", [])):
        lines.append("Current party and local occupant records override earlier narration about who "
                     "is present or travelling with the player.")
    if not lines:
        return messages
    addition = {"role": "system", "content": "\n".join(lines)}
    # Preserve the role of the packet's last message.
    return [*messages[:-1], addition, messages[-1]] if messages else [addition]


def without_helper_action(content):
    """The accepted transcript does not need the action's admission field."""
    if not isinstance(content, str) or FIELD not in content:
        return content
    try:
        reply = json.loads(content)
        actions = reply.get("actions", [])
    except (ValueError, AttributeError):
        return content
    changed = False
    if not isinstance(actions, list):
        return content
    for action in actions:
        if isinstance(action, dict) and action.get("action") == "updatePartyNPCs":
            parameters = action.get("parameters")
            if isinstance(parameters, dict) and FIELD in parameters:
                del parameters[FIELD]
                changed = True
    return json.dumps(reply, ensure_ascii=True) if changed else content


def commit_join(party, outcome, parameters):
    """Validate against the commit-time primary, then make the ordinary split."""
    from core.managers.campaign_manager import _visible_transition_lock

    try:
        with _visible_transition_lock("party"):
            scope = get_live_provider_scope()
            _check_live_authority(scope)
            old_tracker = TRACKER.read_bytes()
            current = json.loads(old_tracker)
            ident = outcome["occupant_id"]
            module = outcome["module"]
            location = outcome["location"]
            if (current.get("module") != module or current.get("partyNPCs") != outcome["roster_before"]
                    or current["worldConditions"].get("currentLocationId") != location
                    or current["worldConditions"].get("activeCombatEncounter")):
                return False
            path = Path(occupants.document_path())
            before = path.read_bytes()
            live = read_document(before)
            carried = _unique(outcome["roster_before"], "occupantId", ident)
            npc_name = parameters["npc"]["name"]
            from core.ai.action_handler import _party_sheet_path

            _, allowed = admission(module, location, live, parameters, ident, npc_name,
                                   _party_sheet_path(module, npc_name), carried)
            if not allowed or not _local_party(live, current, occupants.place_id(module, location)):
                return False
            occupant = person(live, ident)
            finished = _unique(outcome["roster_after"], "occupantId", ident)
            if (not finished or finished.get(FIELD) != parameters[FIELD]
                    or not same_name(finished.get("name"), occupant.get("name"))
                    or (carried is None and finished.get("name") != occupant.get("name"))):
                return False
            sheet, healthy = _named_travel_sheet(occupant)
            if not healthy or sheet is None:
                return False
            if carried is not None and _joined(occupant, _module(module)):
                outcome["engine_lines"] = []
                return True
            source = _checked_source(live)
            native = apply.call({
                "world": source, "live_state": live, "actions": "\n".join(outcome["engine_lines"]),
                "actor": occupants._actor_of(source), "request": outcome["request_id"] or f"helper-join:{uuid4().hex}",
            }, timeout=posted_return._ENGINE_TIMEOUT, on_timeout="raise")
            after = native.get("live_state")
            moved = person(after, ident) if isinstance(after, dict) else None
            if not native.get("ok") or native.get("historical") or not moved or not _joined(moved, _module(module)):
                return False

            @contextmanager
            def roster_guard():
                _check_live_authority(scope)
                if (TRACKER.read_bytes() != old_tracker or path.read_bytes() != before
                        or _named_travel_sheet(occupant) != (sheet, True)):
                    raise ValueError("Helper admission authority changed")
                yield

            updated = dict(current, partyNPCs=outcome["roster_after"])
            if carried is None and not safe_write_json(str(TRACKER), updated, create_backup=False, commit_guard=roster_guard, on_read_only="raise"):
                return False
            written_tracker = TRACKER.read_bytes()
            if json.loads(written_tracker) != updated:
                return False
            party["partyNPCs"] = updated["partyNPCs"]
            outcome["engine_lines"] = []

            def authority():
                _check_live_authority(scope)
                return TRACKER.read_bytes() == written_tracker and _named_travel_sheet(occupant) == (sheet, True)

            try:
                if posted_return._publish_checked(path, before, after, authority):
                    return True
            except (OSError, ValueError, apply.EngineUnavailable):
                pass

            # Undo this addition only while both files still prove the failed
            # join. Any competing change is left to the next checked pass.
            if carried is None:
                @contextmanager
                def rollback_guard():
                    _check_live_authority(scope)
                    if TRACKER.read_bytes() != written_tracker or path.read_bytes() != before:
                        raise ValueError("Helper join compensation authority changed")
                    yield

                if safe_write_json(str(TRACKER), current, create_backup=False,
                                   commit_guard=rollback_guard, on_read_only="raise"):
                    party["partyNPCs"] = current["partyNPCs"]
            return False
    except (OSError, ValueError, KeyError, TypeError, AttributeError, apply.EngineUnavailable):
        return False


def selected_authority(original, selected):
    """A tagged roster must come from the same frozen selection as its world and sheets."""
    from updates.update_character_info import is_character_backup_file, normalize_character_name

    def load(inventory, path):
        kind, raw = inventory.get(path, ("absent", None))
        return json.loads(raw) if kind == "file" else {}

    tracker_is_selected = str(TRACKER) in selected
    try:
        tracker = load(selected if tracker_is_selected else original, str(TRACKER))
    except (ValueError, TypeError):
        try:
            outgoing = load(original, str(TRACKER))
        except (ValueError, TypeError):
            return True
        return not (isinstance(outgoing, dict) and tagged(outgoing.get("partyNPCs")))
    helpers = tagged(tracker.get("partyNPCs")) if isinstance(tracker, dict) else []
    if not helpers:
        return True
    try:
        if not tracker_is_selected or selected.get("live_state.json", (None,))[0] != "file":
            return False
        live = read_document(selected["live_state.json"][1])
        sheets = {}
        for path, (kind, raw) in selected.items():
            if (kind == "file" and Path(path).parent == Path("characters")
                    and path.endswith(".json") and not is_character_backup_file(Path(path).name)):
                sheet = json.loads(raw)
                if not isinstance(sheet, dict):
                    return False
                sheets[path] = sheet

        for row in helpers:
            occupant = person(live, row.get("occupantId"))
            if not occupant or not isinstance(row.get(FIELD), str):
                return False
            if not occupants.joined_entry(occupant):
                continue
            file_ids = {normalize_character_name(occupant["name"]),
                        normalize_character_name(occupants.id_stem(occupant))}
            found = [path for path, sheet in sheets.items()
                     if Path(path).stem in file_ids or same_name(sheet.get("name"), occupant["name"])]
            if len(found) != 1:
                return False
            canonical = Path("characters", normalize_character_name(row["name"]) + ".json")
            if str(canonical) in sheets and str(canonical) != found[0]:
                return False
            sheet = sheets[found[0]]
            hp = sheet.get("hitPoints")
            if (not same_name(row.get("name"), occupant["name"]) or not same_name(sheet.get("name"), occupant["name"])
                    or type(hp) is not int or hp < 0):
                return False
    except (OSError, ValueError, TypeError, AttributeError, KeyError, apply.EngineUnavailable):
        return False
    return True


def private_history(messages):
    """Remove admission fields from already accepted assistant actions."""
    result = []
    for message in messages:
        if isinstance(message, dict):
            old = message.get("content")
            new = without_helper_action(old) if message.get("role") == "assistant" else old
            if new != old:
                message = dict(message, content=new)
        result.append(message)
    return result


def encounter_after_release(action, released):
    """Remove a former companion's stale approved slot; keep other keys aligned."""
    if not released:
        return action
    from copy import deepcopy

    parameters = action["parameters"]
    ids = parameters.get("occupantIds") or {}
    names = parameters.get("npcs") or []
    remove = {
        f"npc:{i}" for i, name in enumerate(names)
        if any((ids.get(f"npc:{i}") == row["occupantId"])
               or (f"npc:{i}" not in ids and same_name(name, row["name"]))
               for row in released)
    }
    if not remove:
        return action
    action = deepcopy(action)
    parameters = action["parameters"]
    remap = {}
    npcs = []
    for index, name in enumerate(names):
        key = f"npc:{index}"
        if key not in remove:
            remap[key] = f"npc:{len(npcs)}"
            npcs.append(name)

    def key(value):
        return remap.get(value, value)

    parameters["npcs"] = npcs
    if "occupantIds" in parameters:
        parameters["occupantIds"] = {key(slot): ident for slot, ident in ids.items() if slot not in remove}
    scene = parameters["scene"]
    for list_key, fields in (
        ("participants", ("participantKey",)),
        ("relations", ("subjectKey", "objectKey")),
        ("disclosureGrants", ("observerKey",)),
    ):
        retained = []
        for row in scene[list_key]:
            if not any(row[field] in remove for field in fields):
                retained.append(dict(row, **{field: key(row[field]) for field in fields}))
        scene[list_key] = retained
    scene["objectives"] = [
        dict(row, ownerKeys=[key(value) for value in row["ownerKeys"]],
             targetKeys=[key(value) for value in row["targetKeys"]])
        for row in scene["objectives"]
        if not remove.intersection((*row["ownerKeys"], *row["targetKeys"]))
    ]
    return action
