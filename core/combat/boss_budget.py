# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0

"""The initial roster limit for an explicitly marked authored boss fight."""

from collections import Counter, defaultdict
import json
import os

from core.managers.combat_state import is_hostile, sheet_is_down
from utils.enhanced_logger import file_only
from utils.xp import cr_to_xp, get_xp_for_cr, person_hint_cr


# SRD 5.2.1, p. 202, High XP budget per character by level.
HIGH_XP = (
    0, 100, 200, 400, 500, 1100, 1400, 1700, 2100, 2600, 3100,
    4100, 4700, 5400, 6200, 7800, 9800, 11700, 14200, 17200, 22000,
)


# The same table, Low and Moderate.
LOW_XP = (
    0, 50, 100, 150, 250, 500, 600, 750, 1000, 1300, 1600,
    1900, 2200, 2600, 2900, 3300, 3800, 4500, 5000, 5500, 6400,
)
MODERATE_XP = (
    0, 75, 150, 225, 375, 750, 1000, 1300, 1700, 2000, 2300,
    2900, 3700, 4200, 4900, 5400, 6100, 7200, 8700, 10700, 13200,
)


def rating_for(level, heroes, last=False, among=1):
    """The challenge rating of one foe for this party: Low for a hero alone, Moderate for more, High for the last fight
    of a story (#2577). In 250 simulated fights for each class and sheet a hero of level 1 alone wins 7 to 8 of 10, and
    the last one every second time. One foe is worth more against few: it is never above half of the level for one hero, below
    it for two, and at most the level for more. ``among``: how many share what one fight may be worth; None when nothing is
    left for each."""
    if type(level) is not int or not 1 <= level < len(HIGH_XP):
        return None
    table = HIGH_XP if last else LOW_XP if heroes == 1 else MODERATE_XP
    top = {1: level / 2, 2: max(1, level - 1)}.get(heroes, level)
    return max((cr for cr, xp in cr_to_xp.items() if xp * among <= table[level] * heroes and cr <= top), default=None)


def high_budget(levels):
    if any(type(level) is not int or not 1 <= level < len(HIGH_XP) for level in levels):
        return None
    return sum(HIGH_XP[level] for level in levels)


def creature_xp(sheet):
    cr = sheet.get("challengeRating") if isinstance(sheet, dict) else None
    if type(cr) not in (str, int, float):
        return None
    try:
        return get_xp_for_cr(cr) or None
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def log_record(event, **fields):
    file_only(f"{event} {json.dumps(fields, separators=(',', ':'))}", category="boss_budget")


def load_markers(module, location, live, *, root=".", report_ignored=True):
    """Return the marked IDs and authored seeds for this exact live place."""
    return load_budget_terms(module, location, live, root=root, report_ignored=report_ignored)[:3]


def load_budget_terms(module, location, live, *, root=".", report_ignored=True):
    from utils import roster_conversion, shipped_modules

    entries, source, error, person_hint = shipped_modules.boss_encounter_snapshot(module, root)

    def ignored(reason):
        if report_ignored:
            log_record("BOSS_MARKER_IGNORED", module=module, locationId=location,
                       source=source, reason=reason)

    if error:
        ignored(error)
        return set(), {}, source, None
    if source is None:
        return set(), {}, None, None
    if not isinstance(entries, list):
        ignored("invalid_entries")
        return set(), {}, source, None

    tails = set()
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) != {"locationId", "occupant"}
                or not all(isinstance(value, str) and value for value in entry.values())):
            ignored("invalid_entry")
            continue
        if entry["locationId"] == location:
            tails.add(entry["occupant"])
    if not tails:
        return set(), {}, source, None

    try:
        game = roster_conversion.Game(root, [module], tracker={})
        seeds = {seed.id: seed for seed in roster_conversion.seeds(game, []) if seed.loc == location}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        ignored("authored_roster_unreadable")
        return set(), {}, source, None

    verified = {}
    for occupant_id, seed in seeds.items():
        row = live.get(occupant_id)
        if (row and row.get("kind") == seed.kind and row.get("count") != 0
                and (seed.kind == "person" or row.get("type") == seed.monster_key())):
            verified[occupant_id] = seed
    markers = set()
    for tail in sorted(tails):
        occupant_id = f"occ:{module}/{location}/{tail}"
        if occupant_id in verified:
            markers.add(occupant_id)
        else:
            ignored("seed_or_live_id_mismatch")
    price = None
    if (isinstance(person_hint, dict) and set(person_hint) == {"locationId", "occupant", "challengeRating"}
            and person_hint["locationId"] == location and isinstance(person_hint["occupant"], str)):
        oid = f"occ:{module}/{location}/{person_hint['occupant']}"
        rating = person_hint_cr(person_hint["challengeRating"])
        if oid in markers and verified[oid].kind == "person" and rating is not None:
            price = (oid, get_xp_for_cr(rating))
    return markers, verified, source, price


def _fighting(participant):
    return participant["participation"] == "active" and participant["initiativeEligible"] is True


def _binding(slot, creature, live):
    occupant_id = creature.get("occupantId")
    if occupant_id or not slot.startswith("monster:"):
        return occupant_id
    # The builder mints new keys for names that lack a canonical selection.
    # Only an exact canonical type with one live group can supply an ID.
    key = creature["monsterType"]
    matches = [oid for oid, row in live.items() if row.get("kind") == "creatures"
               and row.get("type") == key and row.get("count") != 0]
    return matches[0] if len(matches) == 1 else None


def _range_floor(seed, row):
    if (seed is None or row.get("kind") != "creatures" or "count" in row or row.get("tally")
            or seed.entry.get("person") is True):
        return None
    if not seed.range:
        return None
    low, high = seed.range
    if low < high and row.get("range") == {"min": low, "max": high}:
        return low
    return None


def _fresh_floor(seed, row, creature):
    hp = creature.get("currentHitPoints")
    if (creature.get("person") is True or creature.get("status") != "alive"
            or creature.get("conditions") or type(hp) not in (int, float)
            or not 0 < hp == creature.get("maxHitPoints")):
        return None
    return _range_floor(seed, row)


def _scene_roles(scene):
    """Slot-local typed facts that must agree before two bodies are interchangeable."""
    pinned = set()
    roles = defaultdict(list)
    for row in scene["relations"]:
        subject, target = row["subjectKey"], row["objectKey"]
        if subject == target:
            roles[subject].append(("self", row["disposition"]))
        else:
            roles[subject].append(("out", target, row["disposition"]))
            roles[target].append(("in", subject, row["disposition"]))
    for index, row in enumerate(scene["objectives"]):
        pinned.update(row["targetKeys"])
        owners = set(row["ownerKeys"])
        if len(owners) == 1:
            pinned.update(owners)
        for owner in owners:
            roles[owner].append(("objective", index))
    for row in scene["disclosureGrants"]:
        roles[row["observerKey"]].append(("disclosure", *row["factPaths"]))
    return pinned, roles


def _scene_class(participant, roles):
    flags = [participant.get("side") or "hostile", participant.get("surprised", False),
             participant["controller"], participant.get("controllerCause", "initial_scene"),
             participant.get("controllerScope", "encounter"),
             participant.get("controllerExpiresAtRevision"), participant.get("consentEventId")]
    return json.dumps((flags, sorted(roles)), sort_keys=True)


def _removable_slots(hostiles, markers, live, seeds, participants, scene):
    pinned, roles = _scene_roles(scene)
    floors = {}
    groups = defaultdict(list)
    for slot, oid, source, xp in hostiles:
        if oid not in seeds or oid in markers or slot in pinned or not _fighting(participants[slot]):
            continue
        floor = _fresh_floor(seeds[oid], live[oid], source["creature"])
        if floor is not None:
            floors[oid] = floor
            signature = _scene_class(participants[slot], roles[slot])
            groups[(oid, source["sourceRef"], signature)].append((oid, xp, slot, 1))

    return floors, [copy for group in groups.values() for copy in group[1:]]


def _trim_roster(cap, price, counts, floors, extras):
    """Price the reachable floor and limit a proposal using proven extra copies.

    An extra is (occupant id, XP per copy, real slot or None, copies).
    A view can supply a run of identical copies without creating scene slots.
    """
    def order(extra):
        oid, xp, slot, _copies = extra
        return -xp, oid, -int(slot.split(":")[1]) if slot else 0

    floor = None
    final = price
    final_counts = counts.copy()
    removed = []
    reason = None
    if cap is None or price is None:
        result = "unpriced"
        reason = "fighter_level" if cap is None else "hostile_cr"
    else:
        floor = price
        remaining = counts.copy()
        for oid, xp, slot, copies in sorted(extras, key=order):
            available = min(copies, max(0, remaining[oid] - floors[oid]))
            remaining[oid] -= available
            floor -= available * xp
            if final > cap and available:
                cut = min(available, (final - cap + xp - 1) // xp)
                final_counts[oid] -= cut
                final -= cut * xp
                if slot:
                    removed.append(slot)
        if floor > cap:
            result = "floor_over_budget"
        elif final < price:
            result = "trimmed"
        else:
            result = "within_budget" if floor < price else "fixed_or_concrete"
    return dict(capXp=cap, proposedXp=price, floorXp=floor, finalXp=final,
                floorExcessXp=max(floor - cap, 0) if floor is not None else None,
                proposedCounts=dict(sorted(counts.items())), finalCounts=dict(sorted(final_counts.items())),
                removedSlots=removed, result=result, unpricedReason=reason)


def decide(parameters, sources, companion_keys, markers, live, seeds, *, person_price=None):
    """Return the kept roster's decision and exact bindings, or no boss fight."""
    scene = parameters["scene"]
    participants = {row["participantKey"]: row for row in scene["participants"]}
    hostiles = []
    levels = []
    seen_fighters = set()
    award_basis = None
    for source in sources:
        slot, creature = source["participantKey"], source["creature"]
        participant = participants[slot]
        sheet = source.get("sheet")
        if (is_hostile(creature) and participant["initiativeEligible"] is True
                and participant["participation"] != "observer"):
            oid = _binding(slot, creature, live)
            xp = creature_xp(sheet)
            if (xp is None and person_price is not None and creature.get("occupantId") == person_price[0]
                    and creature["type"] == "npc" and source.get("sourceKind") == "character"
                    and slot not in companion_keys):
                xp = person_price[1]
                award_basis = (creature, xp)
            hostiles.append((slot, oid, source, xp))
        elif _fighting(participant) and (slot == "player:0" or slot in companion_keys):
            identities = {source["sourceRef"], creature.get("occupantId")} - {None}
            if seen_fighters.isdisjoint(identities) and not sheet_is_down(sheet):
                seen_fighters.update(identities)
                levels.append((sheet or {}).get("level"))

    bosses = sorted({oid for _, oid, _, _ in hostiles if oid in markers})
    if not bosses:
        return None, {}
    cap = high_budget(levels)
    price = None if any(xp is None for _, _, _, xp in hostiles) else sum(row[3] for row in hostiles)
    counts = Counter(oid or slot for slot, oid, _, _ in hostiles)
    floors, extras = {}, []
    if cap is not None and price is not None:
        floors, extras = _removable_slots(hostiles, markers, live, seeds, participants, scene)
    decision = dict(bossOccupantIds=bosses, fighterLevels=levels, tier="high",
                    **_trim_roster(cap, price, counts, floors, extras))
    removed = set(decision["removedSlots"])
    trimmed_groups = {oid for slot, oid, _, _ in hostiles if slot in removed}
    # Only a group whose count changed needs its inferred binding fixed before
    # the normal encounter declaration. The rest use the original build path.
    bindings = {slot: oid for slot, oid, source, _ in hostiles
                if oid in trimmed_groups and slot not in removed and not source["creature"].get("occupantId")}
    if award_basis is not None:
        decision["personAwardBasis"] = award_basis
    return decision, bindings


def _read_sheet(path):
    from utils.file_operations import safe_read_json

    sheet = safe_read_json(path, quiet=True)
    return sheet if isinstance(sheet, dict) else None


def _view_cap(tracker, root):
    from utils.module_path_manager import character_sheet_path

    players = tracker.get("partyMembers")
    companions = tracker.get("partyNPCs", [])
    if not isinstance(players, list) or len(players) != 1 or not isinstance(companions, list):
        return None
    levels = []
    seen = set()
    for member in players + companions:
        name = member.get("name") if isinstance(member, dict) else member
        oid = member.get("occupantId") if isinstance(member, dict) else None
        if not isinstance(name, str) or not name.strip():
            return None
        path = character_sheet_path(name, root=root)
        identities = {os.path.realpath(path)}
        if isinstance(oid, str) and oid:
            identities.add(oid)
        if not seen.isdisjoint(identities):
            continue
        sheet = _read_sheet(path)
        sheet_name = (sheet or {}).get("name")
        if not isinstance(sheet_name, str) or character_sheet_path(sheet_name, root=root) != path:
            return None
        seen.update(identities)
        if not sheet_is_down(sheet):
            levels.append(sheet.get("level"))
    return high_budget(levels)


def view_counts(module, location, live, tracker, *, root="."):
    """Return changed count values for the full ordinary pre-fight proposal."""
    from utils.module_path_manager import ModulePathManager

    hostiles = {oid: row for oid, row in live.items() if row.get("attitude") == "hostile"}
    # A hostile person is priced from its bound sheet only at fight start.
    if not hostiles or any(row.get("kind") != "creatures" for row in hostiles.values()):
        return {}
    markers, seeds, _source = load_markers(module, location, live, root=root, report_ignored=False)
    if markers.isdisjoint(hostiles):
        return {}
    floors = {oid: floor for oid, row in hostiles.items()
              if oid not in markers and type(floor := _range_floor(seeds.get(oid), row)) is int}
    if not floors:
        return {}
    cap = _view_cap(tracker, root)
    if cap is None:
        return {}

    counts = {}
    price = 0
    extras = []
    paths = ModulePathManager(module)
    for oid, row in hostiles.items():
        count = row.get("count", (row.get("range") or {}).get("max"))
        if type(count) is not int or count < 1:
            return {}
        key = row.get("type")
        if not isinstance(key, str) or not key or key != paths.format_filename(key):
            return {}
        xp = creature_xp(_read_sheet(os.path.join(root, paths.get_monster_path(key))))
        if xp is None:
            return {}
        counts[oid] = count
        price += count * xp
        if oid in floors:
            extras.append((oid, xp, None, count - floors[oid]))

    final = _trim_roster(cap, price, counts, floors, extras)["finalCounts"]
    return {oid: low if final[oid] == low else f"{low} to {final[oid]}"
            for oid, low in floors.items() if final[oid] < counts[oid]}


def project(parameters, sources, removed, bindings):
    """Project every positional scene reference from one kept-slot map."""
    removed = set(removed)
    monsters = []
    kept = {}
    for index, name in enumerate(parameters["monsters"]):
        slot = f"monster:{index}"
        if slot not in removed:
            kept[slot] = f"monster:{len(monsters)}"
            monsters.append(name)

    def key(slot):
        return kept.get(slot, slot)

    projected = dict(parameters, monsters=monsters)
    for field in ("occupantIds", "monsterKeys"):
        if field in parameters:
            projected[field] = {key(slot): value for slot, value in (parameters[field] or {}).items()
                                if slot not in removed}
    survivors = []
    for source in sources:
        slot = source["participantKey"]
        if slot in removed:
            continue
        if slot in bindings:
            source["creature"]["occupantId"] = bindings[slot]
            projected.setdefault("occupantIds", {})[key(slot)] = bindings[slot]
        survivors.append(dict(source, participantKey=key(slot)))

    scene = parameters["scene"]
    projected["scene"] = dict(
        scene,
        participants=[dict(row, participantKey=key(row["participantKey"]))
                      for row in scene["participants"] if row["participantKey"] not in removed],
        relations=[dict(row, subjectKey=key(row["subjectKey"]), objectKey=key(row["objectKey"]))
                   for row in scene["relations"] if removed.isdisjoint((row["subjectKey"], row["objectKey"]))],
        objectives=[dict(row, ownerKeys=[key(slot) for slot in row["ownerKeys"] if slot not in removed],
                         targetKeys=[key(slot) for slot in row["targetKeys"]]) for row in scene["objectives"]],
        disclosureGrants=[dict(row, observerKey=key(row["observerKey"]))
                          for row in scene["disclosureGrants"] if row["observerKey"] not in removed],
    )
    return projected, survivors
