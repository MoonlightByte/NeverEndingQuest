# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
"""Return posted people after a fresh, committed departure (#2165), and have the people
whom a quest names in the room that the party comes into (#2577)."""
import json
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from core.effects.lifecycle import INCAPACITATING_CONDITIONS, effect_incapacitates
from core.nql import apply, occupants, travel
from utils.capture.live_provider_call import _check_live_authority
from utils.enhanced_logger import warning
from utils.file_operations import safe_write_json
from utils.module_path_manager import character_sheet_path
from utils.roster_conversion import slug

_BLOCKERS = frozenset((*INCAPACITATING_CONDITIONS, "grappled", "restrained"))
_ENGINE_TIMEOUT = 3
_PUBLISH_TIMEOUT = 1


def _can_travel(record, hp_key):
    hp = record.get(hp_key)
    if type(hp) is not int or hp <= 0 or record.get("effectIncapacitated") is True:
        return False
    status = record.get("status")
    if status is not None and status != "alive":
        return False
    conditions = []
    for key in ("condition_affected", "conditions"):
        listed = record.get(key)
        if listed is not None:
            if not isinstance(listed, list):
                return False
            conditions.extend(listed)
    if record.get("condition") is not None:
        conditions.append(record["condition"])
    effects = record.get("temporaryEffects")
    if effects is not None and not isinstance(effects, list):
        return False
    for effect in effects or []:
        if not isinstance(effect, dict) or effect_incapacitates(effect):
            return False
        listed = effect.get("conditions", [])
        if not isinstance(listed, list):
            return False
        conditions.extend(listed)
    return all(isinstance(name, str) and name.strip().casefold() not in _BLOCKERS for name in conditions)


def _read_sheet(path):
    """None means no sheet. An empty record is present but unreadable."""
    try:
        sheet = json.loads(path.read_bytes())
    except FileNotFoundError:
        return {} if path.is_symlink() else None
    except (OSError, ValueError):
        return {}
    return sheet if isinstance(sheet, dict) else {}


def _person_sheet(occupant):
    return Path(character_sheet_path(occupants.id_stem(occupant)))


def _travel_sheet(occupant, root):
    from updates.update_character_info import find_character_file_fuzzy

    name = occupant.get("name")
    if not isinstance(name, str) or not name.strip():
        return None, False
    try:
        path = find_character_file_fuzzy(name, strict_path=True, file_id=occupants.id_stem(occupant))
    except (OSError, ValueError):
        return None, False
    if path is None:
        return None, True
    sheet = _read_sheet(root / path)
    return path, sheet is not None and _can_travel(sheet, "hitPoints")


def _moving_party(live, tracker, destination, operation_id):
    members = travel._members(tracker)
    projected = (live.get("map") or {}).get("party")
    if not members or not isinstance(projected, list) or sorted(projected) != sorted(members):
        return False
    locations = {row.get("id"): row.get("location") for row in live.get("characters") or []}
    if any(locations.get(member) != destination for member in members):
        return False
    return any(request_id in _requests(live) for request_id in (
        f"travel:{operation_id}", f"realign:{operation_id}", f"realign:{operation_id}:move",
    ))


def _requests(live):
    return {row.get("id") for row in live["requests"]}


def _matching_people(people, names, sheet_path=None):
    """All exact matches, so a conflicting alias cannot hide another person."""
    keys = {slug(name) for name in names if isinstance(name, str) and name.strip()}
    return {
        person["id"] for person in people
        if any(occupants._person_matches(person, key) for key in keys)
        or (sheet_path is not None and _person_sheet(person) == sheet_path)
    }


def _companion_ids(live, tracker, root):
    from core.ai.action_handler import _party_sheet_path

    companions = tracker.get("partyNPCs", [])
    if not isinstance(companions, list):
        return None
    people = [person for person in live["occupants"] if person.get("kind") == "person"]
    ids = set()
    for row in companions:
        ident = row.get("occupantId") if isinstance(row, dict) else None
        linked = occupants.world_occupant(live, ident) if isinstance(ident, str) and ident else None
        if linked is None or linked.get("kind") != "person":
            return None
        name = row.get("name")
        if not isinstance(name, str) or not name.strip():
            return None
        path = Path(_party_sheet_path(tracker["module"], name))
        sheet = _read_sheet(root / path)
        matches = _matching_people(
            people, (name, (sheet or {}).get("name")), path if sheet is not None else None
        )
        if not matches:
            return None
        # A live ID can belong to a different person. Protect both the saved
        # target and whoever the roster's own name or sheet can identify.
        ids.update(matches | {ident})
    return ids


def _uncertain_escorts(checkpoint):
    blocked = set()
    for record in checkpoint["deferred_actions"]["actions"]:
        if record.get("family") != "moveOccupant":
            continue
        receipt = record.get("receipt") or {}
        ident = receipt.get("occupant_id")
        if not isinstance(ident, str) or not ident:
            return None
        # An applied escort has left the source. A success claim with the
        # person still there, or an indeterminate attempt, cannot send them home.
        if (record.get("status") != "committed" or receipt.get("status") != "refused"
                or not receipt.get("line")):
            blocked.add(ident)
    return blocked


def _combatant_blockers(root, live_rows, people, creature, participant, *, typed_only=False):
    from core.managers.fight_effect_release import _sheet_ref
    from updates.update_character_info import is_character_backup_file, resolve_npc_sheet_id

    missing = creature is None
    if missing:
        creature = {}
    source_kind = participant.get("sourceKind")
    occupant_ref = participant.get("sourceRef") if source_kind == "occupant" else None
    direct = {ident for ident in (creature.get("occupantId"), participant.get("occupantId"), occupant_ref)
              if isinstance(ident, str) and ident}
    resolved = direct.intersection(live_rows)
    name = creature.get("name")
    if source_kind == "character":
        reference = _sheet_ref(participant.get("sourceRef"))
        if not reference or is_character_backup_file(Path(reference).name):
            return None
        path = Path(reference).relative_to(root.resolve())
        sheet = _read_sheet(root / path)
        if not isinstance((sheet or {}).get("name"), str) or not sheet["name"].strip():
            return None
    else:
        sheet_id = resolve_npc_sheet_id(name) if not typed_only and creature.get("type") == "npc" else None
        path = Path(character_sheet_path(sheet_id)) if sheet_id else None
        sheet = _read_sheet(root / path) if path is not None else None
    bound = _matching_people(people, ((sheet or {}).get("name"),), path)
    identified = {person["id"] for person in people if person["id"] in resolved}
    if typed_only and (len(direct) > 1
                       or (source_kind == "occupant" and (not isinstance(occupant_ref, str) or not occupant_ref))):
        return None
    if source_kind == "character":
        same_sheet = set()
        for person in people:
            current, _ = _travel_sheet(person, root)
            if current is not None and Path(current) == path:
                same_sheet.add(person["id"])
        linked = identified | bound
        if linked - same_sheet:
            return linked | same_sheet
        bound.update(same_sheet)
    if missing or typed_only:
        # A retained participant can still identify a person whose row is gone.
        return bound | identified
    matched = _matching_people(people, (name, participant.get("displayName"))) | bound
    matched.update(identified)

    departed = participant.get("participation") == "departed"
    archived_bad = not _can_travel(creature, "currentHitPoints")
    sheet_bad = sheet is not None and not _can_travel(sheet, "hitPoints")
    if not matched:
        # A known other ID or the typed player role can exclude a posted
        # person. An adverse row without such evidence cannot.
        other = (bool(direct) and direct == resolved) or source_kind == "monster" or creature.get("type") == "player"
        if not other and (departed or archived_bad or sheet_bad):
            return None
        return set()
    if (len(matched | direct) != 1 or departed or sheet_bad
            or (sheet is not None and not bound)):
        return matched
    if not archived_bad or sheet is not None:
        return set()
    person = live_rows[next(iter(matched))]
    current, healthy = _travel_sheet(person, root)
    return set() if current is not None and healthy else matched


def _fight_blockers(root, live, world, module, location_id, origin):
    """Typed evidence that a person at the source cannot travel."""
    directory = root / "modules" / "encounters"
    try:
        files = list(directory.iterdir())
    except FileNotFoundError:
        files = []
    prefix = "encounter_"
    previous = world.get("lastCompletedEncounter")
    if isinstance(previous, str) and previous.rsplit("-E", 1)[0] == location_id:
        if directory / f"{prefix}{previous}.json" not in files:
            return None
    live_rows = {row["id"]: row for row in live["occupants"]}
    people = [row for row in live_rows.values() if row.get("kind") == "person" and row.get("location") == origin]
    blocked = set()
    for path in files:
        if not path.name.startswith(prefix) or path.suffix != ".json":
            continue
        encounter_id = path.stem[len(prefix):]
        if encounter_id.rsplit("-E", 1)[0] != location_id:
            continue
        encounter = json.loads(path.read_bytes())
        if encounter.get("encounterId") != encounter_id:
            return None
        creatures = encounter.get("creatures")
        if not isinstance(creatures, list):
            return None
        participants = (encounter.get("sceneFacts") or {}).get("participants") or []
        by_combatant = {row["combatantId"]: row for row in participants}
        if len(by_combatant) != len(participants):
            return None
        creature_ids = [row["combatantId"] for row in creatures if row.get("combatantId") is not None]
        if len(creature_ids) != len(set(creature_ids)):
            return None
        pairs = [(row, by_combatant.get(row.get("combatantId"), {})) for row in creatures]
        pairs.extend((None, by_combatant[ident]) for ident in by_combatant.keys() - set(creature_ids))

        tag = encounter.get("module")
        if isinstance(tag, str) and tag.strip() and tag.strip().replace(" ", "_") != module:
            # Occupant IDs follow people when they move. Only the raw tag
            # can put a fight elsewhere, and a local typed link keeps it relevant.
            linked = set()
            for creature, participant in pairs:
                affected = _combatant_blockers(root, live_rows, people, creature, participant,
                                               typed_only=True)
                if affected is None:
                    return None
                linked.update(affected)
            if not linked:
                continue
            blocked.update(linked)
        completion = (encounter.get("combatState") or {}).get("completion") or {}
        if completion.get("status") != "closed":
            return None
        departed = {row.get("combatantId") for row in participants if row.get("participation") == "departed"}
        record = completion.get("recordId") or encounter.get("combatCompletionId") or "0"
        if f"combat-end:{encounter_id}:{record}" not in _requests(live):
            if (occupants.combat_actions(live, origin, creatures, departed)[0]
                    or occupants.joined_person_actions(live, origin, encounter)):
                return None
        for creature, participant in pairs:
            affected = _combatant_blockers(root, live_rows, people, creature, participant)
            if affected is None:
                return None
            blocked.update(affected)
    return blocked


def _present_at(row, place):
    return (row.get("kind") == "person" and row.get("location") == place
            and type(row.get("count")) is int and row["count"] > 0
            and row.get("tally") in (None, []) and row.get("outcome") is None)


def _move_checked(path, before, live, world_source, module, ident, post, authority):
    line, problem = occupants.dm_action_line(
        "moveOccupant", {"occupantId": ident, "locationId": post.split("/", 1)[1]}, module
    )
    if problem or path.read_bytes() != before:
        return None
    response = apply.call({
        "world": world_source, "live_state": live, "actions": line,
        "actor": occupants._actor_of(world_source), "request": f"posted-return:{uuid4().hex}",
    }, timeout=_ENGINE_TIMEOUT, on_timeout="raise")
    after = response.get("live_state")
    moved = occupants.world_occupant(after, ident) if isinstance(after, dict) else None
    if not response.get("ok") or response.get("historical") or not moved or not _present_at(moved, post):
        return None
    return after if _publish_checked(path, before, after, authority) else None


def _publish_checked(path, before, after, authority):
    deadline = time.monotonic() + _PUBLISH_TIMEOUT

    @contextmanager
    def unchanged():
        if time.monotonic() >= deadline or path.read_bytes() != before or not authority():
            raise RuntimeError("The checked occupant document is no longer available")
        yield

    return safe_write_json(str(path), after, create_backup=False, commit_guard=unchanged, on_read_only="raise")


def come_to_deeds(checkpoint, tracker):
    """The party has just come into a room, and its arrival is not told yet. A person whom the author shows in
    several rooms has one record, at home. When a typed deed of a quest that is not over names them in this room,
    the engine moves them here, so that the arrival, the storyteller and a join have the same person; and back,
    when the party comes to their home. Nobody is moved who travels with the party, is fighting or cannot walk, whom
    somebody has dealt with, whom the story took to a place that is not one of theirs, or who joins or leaves the
    party in this very reply. In doubt everybody stays."""
    from utils import quest_record

    root = Path(".")
    try:
        module, world = tracker["module"].replace(" ", "_"), tracker["worldConditions"]
        here = world["currentLocationId"]
        live = occupants._load(str(root))
        if live is None or world.get("activeCombatEncounter"):
            return
        called = quest_record.called_people(module, live, here)
        rows = [(row, room) for row in live["occupants"] for room in called.get(row.get("id"), ())
                if _present_at(row, occupants.place_id(module, room))]
        if not rows:
            return
        companions = _companion_ids(live, tracker, root)
        deferred = checkpoint.get("deferred_actions")
        escorts = _uncertain_escorts(checkpoint) if deferred else set()
        # A join is staged and comes after the arrival: until then they are not on the party's list.
        changing = {(record.get("receipt") or {}).get("occupant_id") for record in deferred["actions"]
                    if record.get("family") == "updatePartyNPCs"} if deferred else set()
        if companions is None or escorts is None:
            return
        for row, room in rows:
            ident = row["id"]
            fights = _fight_blockers(root, live, world, module, room, row["location"])
            if fights is None or ident in companions | escorts | changing | fights or not _travel_sheet(row, root)[1]:
                continue
            line, problem = occupants.dm_action_line("moveOccupant", {"occupantId": ident, "locationId": here}, module)
            answer = None if problem else occupants.request(line, "called:%s:%s" % (checkpoint["operation_id"], ident))
            if not (answer and answer.get("ok")):
                warning("OCCUPANTS: %s could not be brought to %s; the party goes on" % (ident, here),
                        category="location_transitions")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, apply.EngineUnavailable) as exc:
        warning("OCCUPANTS: nobody was brought to the party's room (%r)" % (exc,), category="location_transitions")


def after_departure(operation_id, *, scope=None):
    """Optional one-shot tail for the caller that just committed this movement."""
    from core.ai.action_handler import load_current_transition_checkpoint
    from core.managers.campaign_manager import _visible_transition_lock
    from utils.path_encounter_analyzer import build_active_module_snapshot

    root = Path(".")
    tracker_path = root / "party_tracker.json"
    try:
        with _visible_transition_lock("posted_return", str(tracker_path), scope=scope):
            _check_live_authority(scope)
            checkpoint = load_current_transition_checkpoint(operation_id)
            if (not checkpoint or checkpoint.get("operation_id") != operation_id
                    or checkpoint.get("movement_kind") != "within_module"
                    or checkpoint.get("module_handoff") is not None
                    or checkpoint.get("authority") not in ("engine", "snapshot")
                    or checkpoint.get("phase") == "planned"
                    or checkpoint.get("departure_commit", {}).get("status") != "committed"):
                return
            module = checkpoint["module_name"]
            location_id = checkpoint["origin_location_id"]
            target = checkpoint["destination_location_id"]
            if not location_id or not target or location_id == target:
                return
            origin, destination = occupants.place_id(module, location_id), occupants.place_id(module, target)
            tracker_bytes = tracker_path.read_bytes()
            tracker = json.loads(tracker_bytes)
            world = tracker["worldConditions"]
            if world.get("activeCombatEncounter") or travel.travel_map.tracker_place(tracker) != destination:
                return

            path = Path(occupants.document_path(str(root)))
            before = path.read_bytes()
            live = json.loads(before)
            if (live.get("format") != "nql-live-state" or not isinstance(live.get("requests"), list)
                    or not {origin, destination} <= set(live["places"])
                    or not _moving_party(live, tracker, destination, operation_id)):
                return
            companions = _companion_ids(live, tracker, root)
            escorts = _uncertain_escorts(checkpoint)
            if companions is None or escorts is None:
                return
            candidates = [row for row in live["occupants"] if _present_at(row, origin)]
            if not candidates:
                return
            posts = {}
            source, places, _ = occupants._world(str(root), posts=posts)
            declared = {p[0] if isinstance(p, tuple) else p for p in places}
            if not {origin, destination} <= declared or not posts:
                return
            atlas = build_active_module_snapshot(module, modules_root=root / "modules", roster=False)
            nodes = atlas["nodes"]
            valid = set(nodes).difference(atlas["invalid_location_ids"])
            if (atlas["read_errors"] or not {location_id, target} <= valid
                    or nodes[location_id]["area_id"] != checkpoint["origin_area_id"]
                    or nodes[target]["area_id"] != world.get("currentAreaId")):
                return
            route_places = {occupants.place_id(module, loc) for loc in valid}
            fights = _fight_blockers(root, live, world, module, location_id, origin)
            if fights is None:
                return
            blocked = companions | escorts | fights

            def authority():
                _check_live_authority(scope)
                return tracker_path.read_bytes() == tracker_bytes

            for row in candidates:
                ident = row.get("id")
                post = posts.get(ident)
                if (not post or post == origin or post not in route_places or post not in live["places"]
                        or ident in blocked):
                    continue
                sheet, healthy = _travel_sheet(row, root)
                if not healthy:
                    continue
                if not authority():
                    return

                def still_eligible():
                    return authority() and _travel_sheet(row, root) == (sheet, True)

                after = _move_checked(path, before, live, source, module, ident, post, still_eligible)
                if after is None:
                    return
                before = path.read_bytes()
                if json.loads(before) != after:
                    return
                live = after
    except (OSError, ValueError, KeyError, TypeError, AttributeError, apply.EngineUnavailable):
        # A return is optional. This tail never rebuilds or retries a live document.
        return
