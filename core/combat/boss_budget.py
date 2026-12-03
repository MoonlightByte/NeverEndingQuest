# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0

"""The initial roster limit for an explicitly marked authored boss fight."""

from collections import Counter, defaultdict
import json

from core.managers.combat_state import is_hostile, sheet_is_down
from utils.enhanced_logger import file_only
from utils.xp import get_xp_for_cr


# SRD 5.2.1, p. 202, High XP budget per character by level.
HIGH_XP = (
    0, 100, 200, 400, 500, 1100, 1400, 1700, 2100, 2600, 3100,
    4100, 4700, 5400, 6200, 7800, 9800, 11700, 14200, 17200, 22000,
)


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


def load_markers(module, location, live, *, root="."):
    """Return the marked IDs and authored seeds for this exact live place."""
    from utils import roster_conversion, shipped_modules

    entries, source, error = shipped_modules.boss_encounter_markers(module, root)

    def ignored(reason):
        log_record("BOSS_MARKER_IGNORED", module=module, locationId=location,
                   source=source, reason=reason)

    if error:
        ignored(error)
        return set(), {}, source
    if source is None:
        return set(), {}, None
    if not isinstance(entries, list):
        ignored("invalid_entries")
        return set(), {}, source

    tails = set()
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) != {"locationId", "occupant"}
                or not all(isinstance(value, str) and value for value in entry.values())):
            ignored("invalid_entry")
            continue
        if entry["locationId"] == location:
            tails.add(entry["occupant"])
    if not tails:
        return set(), {}, source

    try:
        game = roster_conversion.Game(root, [module], tracker={})
        seeds = {seed.id: seed for seed in roster_conversion.seeds(game, []) if seed.loc == location}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        ignored("authored_roster_unreadable")
        return set(), {}, source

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
    return markers, verified, source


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


def _fresh_floor(seed, row, creature):
    hp = creature.get("currentHitPoints")
    if (seed is None or row.get("kind") != "creatures" or "count" in row or row.get("tally")
            or seed.entry.get("person") is True or creature.get("person") is True
            or creature.get("status") != "alive" or creature.get("conditions")
            or type(hp) not in (int, float) or not 0 < hp == creature.get("maxHitPoints")):
        return None
    if not seed.range:
        return None
    low, high = seed.range
    if low < high and row.get("range") == {"min": low, "max": high}:
        return low
    return None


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
    remaining = Counter(oid for _, oid, _, _ in hostiles if oid)
    floors = {}
    groups = defaultdict(list)
    for slot, oid, source, xp in hostiles:
        if oid not in seeds or oid in markers or slot in pinned or not _fighting(participants[slot]):
            continue
        floor = _fresh_floor(seeds[oid], live[oid], source["creature"])
        if floor is not None:
            floors[oid] = floor
            signature = _scene_class(participants[slot], roles[slot])
            groups[(oid, source["sourceRef"], signature)].append((slot, oid, xp))

    extras = [copy for group in groups.values() for copy in group[1:]]
    extras.sort(key=lambda row: (-row[2], row[1], -int(row[0].split(":")[1])))
    removable = []
    for slot, oid, xp in extras:
        if remaining[oid] > floors[oid]:
            remaining[oid] -= 1
            removable.append((slot, xp))
    return removable


def decide(parameters, sources, companion_keys, markers, live, seeds):
    """Return the kept roster's decision and exact bindings, or no boss fight."""
    scene = parameters["scene"]
    participants = {row["participantKey"]: row for row in scene["participants"]}
    hostiles = []
    levels = []
    seen_fighters = set()
    for source in sources:
        slot, creature = source["participantKey"], source["creature"]
        participant = participants[slot]
        sheet = source.get("sheet")
        if (is_hostile(creature) and participant["initiativeEligible"] is True
                and participant["participation"] != "observer"):
            oid = _binding(slot, creature, live)
            hostiles.append((slot, oid, source, creature_xp(sheet)))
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
    final_counts = counts.copy()
    removed = []
    trimmed_groups = set()
    floor = None
    reason = None
    final = price
    if cap is None or price is None:
        result = "unpriced"
        reason = "fighter_level" if cap is None else "hostile_cr"
    else:
        extras = _removable_slots(hostiles, markers, live, seeds, participants, scene)
        floor = price - sum(xp for _, xp in extras)
        identities = {slot: oid for slot, oid, _, _ in hostiles}
        for slot, xp in extras:
            if final <= cap:
                break
            removed.append(slot)
            final -= xp
            oid = identities[slot]
            final_counts[oid] -= 1
            trimmed_groups.add(oid)
        if floor > cap:
            result = "floor_over_budget"
        elif removed:
            result = "trimmed"
        else:
            result = "within_budget" if extras else "fixed_or_concrete"

    decision = dict(bossOccupantIds=bosses, fighterLevels=levels, tier="high", capXp=cap,
                    proposedXp=price, floorXp=floor, finalXp=final,
                    floorExcessXp=max(floor - cap, 0) if floor is not None else None,
                    proposedCounts=dict(sorted(counts.items())), finalCounts=dict(sorted(final_counts.items())),
                    removedSlots=removed, result=result, unpricedReason=reason)
    # Only a group whose count changed needs its inferred binding fixed before
    # the normal encounter declaration. The rest use the original build path.
    bindings = {slot: oid for slot, oid, source, _ in hostiles
                if oid in trimmed_groups and slot not in removed and not source["creature"].get("occupantId")}
    return decision, bindings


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
