# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""Deterministic, persisted combat sequencing and recovery primitives.

Models may propose and narrate combat actions.  This module is the authority
for actor identity, initiative progression, rounds, duplicate prevention, and
the durable boundary around an in-progress turn.
"""

import re
import uuid
import logging
from collections.abc import Mapping
from copy import deepcopy


COMBAT_STATE_VERSION = 1
ACTIVE_STATUS = "alive"
RESOLVED_HOSTILE_STATUSES = frozenset({"dead", "defeated", "unconscious"})
VALID_PHASES = frozenset(
    {"initializing", "awaiting_actor", "resolving_turn", "complete", "recovery_required"}
)
NARRATION_ATTEMPT_STATUSES = frozenset(
    {"rejected", "provider_error", "parse_error", "contract_error"}
)
_NARRATION_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,79}$")
NPC_VOICE_INTENTS_VERSION = "npc-voice-intents/v1"
_LOGGER = logging.getLogger(__name__)


def normalize_npc_voice_intents(value):
    """Return one complete versioned advisory envelope or None.

    The envelope is optional and never mechanics authority. A malformed
    advisory degrades loudly at its caller without invalidating committed
    mechanics or their delivery receipt.
    """
    if not isinstance(value, Mapping):
        return None
    if set(value) != {"contractVersion", "sourceBeatId", "actors"}:
        return None
    if value.get("contractVersion") != NPC_VOICE_INTENTS_VERSION:
        return None
    source_beat_id = value.get("sourceBeatId")
    actors = value.get("actors")
    if not isinstance(source_beat_id, str) or not source_beat_id:
        return None
    if not isinstance(actors, Mapping) or not actors:
        return None
    normalized = {}
    for actor_id, row in actors.items():
        if not isinstance(actor_id, str) or not actor_id:
            return None
        if not isinstance(row, Mapping):
            return None
        if not set(row).issubset({"npcName", "say", "do", "want", "thought"}):
            return None
        npc_name = row.get("npcName")
        thought = row.get("thought")
        if not isinstance(npc_name, str) or not npc_name.strip():
            return None
        if not isinstance(thought, str) or not thought.strip():
            return None
        entry = {"npcName": npc_name, "thought": thought}
        for field in ("say", "do", "want"):
            text = row.get(field)
            if text is None:
                continue
            if not isinstance(text, str) or not text.strip():
                return None
            entry[field] = text
        normalized[actor_id] = entry
    return {
        "contractVersion": NPC_VOICE_INTENTS_VERSION,
        "sourceBeatId": source_beat_id,
        "actors": normalized,
    }


def valid_pending_delivery(delivery):
    """Return whether a committed narration receipt has the exact safe shape.

    Delivery receipts are new-format transaction data, so there is no legacy
    partial shape to repair. The delivery ID is derived from the turn ID and
    every persisted event needs its own stable identity; accepting anything
    looser risks acknowledging corrupt or colliding output.
    """
    if not isinstance(delivery, dict):
        return False
    turn_id = delivery.get("turnId")
    delivery_id = delivery.get("deliveryId")
    events = delivery.get("events")
    if not isinstance(turn_id, str) or not turn_id:
        return False
    if delivery_id != "combat-turn:%s" % turn_id:
        return False
    if not isinstance(events, list) or not events:
        return False
    event_ids = []
    for event in events:
        if (
            not isinstance(event, dict)
            or not isinstance(event.get("eventId"), str)
            or not event.get("eventId")
            or not isinstance(event.get("actorId"), str)
            or not event.get("actorId")
            or type(event.get("stateVersion")) is not int
            or not isinstance(event.get("intent"), dict)
            or not isinstance(event.get("outcome"), dict)
            or (
                "resources" in event
                and not isinstance(event.get("resources"), list)
            )
            or (
                "effects" in event
                and not isinstance(event.get("effects"), list)
            )
        ):
            return False
        event_ids.append(event["eventId"])
    if len(set(event_ids)) != len(event_ids):
        return False
    for field in ("roundBefore", "roundAfter"):
        if type(delivery.get(field)) is not int or delivery[field] < 1:
            return False
    if not isinstance(delivery.get("historyInput"), str):
        return False
    if not isinstance(delivery.get("displayPrefix"), str):
        return False
    narration = delivery.get("narration")
    if narration is not None and (
        not isinstance(narration, str) or not narration.strip()
    ):
        return False
    fallback = delivery.get("narrationFallback")
    if fallback is not None and not isinstance(fallback, bool):
        return False
    attempts = delivery.get("narrationAttempts", [])
    if not isinstance(attempts, list) or len(attempts) > 12:
        return False
    for index, attempt in enumerate(attempts, start=1):
        if not isinstance(attempt, dict) or set(attempt) != {
            "attempt", "status", "candidate", "violations", "warnings"
        }:
            return False
        if attempt.get("attempt") != index:
            return False
        if attempt.get("status") not in NARRATION_ATTEMPT_STATUSES:
            return False
        candidate = attempt.get("candidate")
        if not isinstance(candidate, str):
            return False
        for field in ("violations", "warnings"):
            codes = attempt.get(field)
            if (
                not isinstance(codes, list)
                or any(
                    not isinstance(code, str)
                    or not _NARRATION_CODE_RE.fullmatch(code)
                    for code in codes
                )
            ):
                return False
    return True


# What the storyteller needs of an exchange; rolled faces and bindings stay behind.
_TOLD_EXCHANGE_FIELDS = (
    "playerInput", "offeredAction", "dmRequest", "requestedDie", "requestedRoll", "requestedPhase",
    "rollLead", "withdrawn",
)


class CombatStateConflict(ValueError):
    """Raised when stale or out-of-order work attempts to mutate combat."""


def _slug(value):
    value = re.sub(r"[^a-z0-9]+", "-", str(value or "unknown").lower()).strip("-")
    return value or "unknown"


def normalize_status(value):
    status = str(value or ACTIVE_STATUS).strip().lower()
    return {
        "destroyed": "dead",
        "fled": "defeated",
        "fleeing": "defeated",
        "dying": "unconscious",
        "panicked": "alive",
    }.get(status, status)


def is_combatant_targetable(creature):
    """Return whether a combatant is alive and remains a legal target."""
    if not isinstance(creature, dict):
        return False
    if normalize_status(creature.get("status")) != ACTIVE_STATUS:
        return False
    hit_points = creature.get("currentHitPoints")
    return not isinstance(hit_points, (int, float)) or hit_points > 0


def stated_incapacitation(creature):
    """#1894: the first incapacitating condition the row states (copied from
    the sheet at build, at each loop top and after each applied resolution,
    #1895), or None."""
    from core.effects.lifecycle import INCAPACITATING_CONDITIONS

    for name in (creature or {}).get("conditions") or []:
        if isinstance(name, str) and name.strip().casefold() in INCAPACITATING_CONDITIONS:
            return name.strip().casefold()
    return None


def stated_hold(creature):
    """#1894: the stated incapacitating condition that holds this row in a
    fight, or None. On the party's side (``sleeper.party_side``: the player, a
    companion, a friendly npc) only an effect holds (D-1894-5 as ruled after
    the audit): a stated sleep and a stated hold are seated as effects at the
    start of a fight, and a name left in the list (an old save, a name stated
    mid-fight, "unconscious" left after a heal) plays as on main."""
    from core.combat.sleeper import party_side

    if party_side(creature):
        return None
    return stated_incapacitation(creature)


def incapacitated(creature):
    """#1894: a combat effect's projection, or a stated hold (``stated_hold``)."""
    return (creature or {}).get("effectIncapacitated") is True or stated_hold(creature) is not None


def stated_only(creature):
    """#1894: held by a stated condition alone (no combat effect holds it)."""
    return (creature or {}).get("effectIncapacitated") is not True and stated_hold(creature) is not None


def is_turn_eligible(creature):
    if not is_combatant_targetable(creature):
        return False
    return not incapacitated(creature)


def has_left_fight(creature):
    """Return whether a party member left the fight on their feet (#466).

    A ``flee`` or ``yield`` intent marks its actor ``defeated`` without
    touching hit points. For a party member that value with hit points above
    zero can only mean "out of the fight": attacks never produce it (a party
    member at zero is ``unconscious``, D-242-1). Decided from the roster
    values, never from a name or entity type.
    """
    if not isinstance(creature, dict) or not is_party_member(creature):
        return False
    if normalize_status(creature.get("status")) != "defeated":
        return False
    hit_points = creature.get("currentHitPoints")
    return not isinstance(hit_points, (int, float)) or hit_points > 0


LEFT_FIGHT_DISPLAY = "left the fight"
LEFT_FIGHT_RESOLUTIONS = ("fled", "yielded")


def left_by_resolution(creature):
    """Return whether the resolver recorded a typed flee or yield (#466).

    The encounter row owns that outcome while the sheet keeps its own
    status, so the per-loop sheet sync never copies a status over it (#1110).
    """
    return isinstance(creature, dict) and creature.get("resolution") in LEFT_FIGHT_RESOLUTIONS


_UNSET = object()
PARTICIPATION_DISPLAY = {
    "observer": "watching, not fighting",
    "departed": "left the scene",
    "hidden": "not in the fight",
    "unaware": "not in the fight",
}


def _hp_display(creature, hp):
    if isinstance(hp, bool) or not isinstance(hp, (int, float)):
        return "unknown"
    if hp > 0:
        return ACTIVE_STATUS
    return "unconscious" if is_party_member(creature) else "down"


def display_status(creature, status=_UNSET, *, hp=_UNSET, encounter=None):
    """The status a model is shown for ``creature`` (#1404), never empty.

    A party member who left the fight on their feet (flee or yield) is
    stored ``defeated``, the marker has_left_fight reads; shown verbatim, a
    model reads it as a defeat. Such a member is shown "left the fight".
    ``status`` is the value the caller chose (a sheet's status, an event's
    statusAfter); it is replaced only when it is that same ``defeated``
    marker. Omitted, the creature's stored status is read. The stored status
    never changes.

    A missing value (None, empty, not a string) is shown from typed fields.
    An event caller passes ``hp`` (the target's hpAfter): only that HP is
    read, never the creature's current state, so an earlier event does not
    borrow a later status. Otherwise: left the fight, then the creature's
    sceneFacts participation in ``encounter``, then its current HP. A party
    member at 0 HP is unconscious (D-242-1), anyone else down.
    """
    value = creature.get("status") if status is _UNSET and isinstance(creature, dict) else status
    if isinstance(value, str) and value.strip():
        if normalize_status(value) == "defeated" and has_left_fight(creature):
            return LEFT_FIGHT_DISPLAY
        return value
    if hp is not _UNSET:
        return _hp_display(creature, hp)
    if has_left_fight(creature):
        return LEFT_FIGHT_DISPLAY
    combatant_id = creature.get("combatantId") if isinstance(creature, dict) else None
    for row in (((encounter or {}).get("sceneFacts") or {}).get("participants") or []):
        if isinstance(row, dict) and combatant_id and row.get("combatantId") == combatant_id:
            if row.get("participation") in PARTICIPATION_DISPLAY:
                return PARTICIPATION_DISPLAY[row["participation"]]
            break
    return _hp_display(creature, (creature or {}).get("currentHitPoints") if isinstance(creature, dict) else None)


def is_down(creature):
    """Return whether an encounter creature is down (D-242 house rule).

    The complement of ``is_combatant_targetable`` so the boundary that speaks
    to a downed human and the windows that skip that human can never
    disagree, except that a party member who left the fight on their feet
    (``has_left_fight``) is not down. Rescuability is not part of this value:
    the down-scene rules text renders each member's status verbatim.
    """
    if not isinstance(creature, dict) or is_combatant_targetable(creature):
        return False
    return not has_left_fight(creature)


def sheet_is_down(sheet):
    """Return whether a character sheet is down (sheet-field form of ``is_down``)."""
    if not isinstance(sheet, dict):
        return False
    if normalize_status(sheet.get("status")) != ACTIVE_STATUS:
        return True
    hit_points = sheet.get("hitPoints")
    return isinstance(hit_points, (int, float)) and hit_points <= 0


def is_party_member(creature):
    """Return whether a creature is on the party side (value, not entity type).

    ``faction`` is stamped on every typed roster (``ensure_combatant_ids``);
    the entity-type fallback keeps pre-faction encounters on the same answer
    ``all_party_resolved`` has always given them.
    """
    if not isinstance(creature, dict):
        return False
    faction = creature.get("faction")
    if faction in ("party", "hostile"):
        return faction == "party"
    return creature.get("type") in ("player", "npc")


def falls_unconscious(creature):
    """Return whether a creature drops unconscious and stable at 0 HP instead
    of dying (D-242-1 as amended on #1403 and #1837).

    A party member, any person (an ``npc`` row: every hostile person
    included), or a creature row the area data marks a person (``"person":
    true``, copied from its occupant by id). Any other combatant, a monster,
    dies at 0. Typed row values only, never a name.
    """
    if not isinstance(creature, dict):
        return False
    return (
        is_party_member(creature)
        or creature.get("type") == "npc"
        or creature.get("person") is True
    )


def is_hostile(creature):
    return isinstance(creature, dict) and (
        creature.get("faction") == "hostile" or creature.get("type") == "enemy"
    )


def combat_provenance(encounter):
    """Return the accepted combat route, or require recovery for invalid typed state.

    - "typed"     : a new agentic encounter carrying sceneFacts.contractVersion.
    - "pre_typed" : an opted-in agentic encounter from before typed scene facts.
    - "legacy"    : everything else, including every pre-existing encounter.
    - "recovery_required": sceneFacts is present without the supported contract.

    An encounter that lacks all of the new fields is always "legacy" and is
    handled exactly as on origin/main. Absence is never an error and no
    migration is performed: old, completed encounters keep working untouched.
    """
    if not isinstance(encounter, dict):
        return "legacy"
    if "sceneFacts" in encounter:
        scene = encounter.get("sceneFacts")
        if (
            isinstance(scene, dict)
            and scene.get("contractVersion") == "typed-agentic-v1"
        ):
            return "typed"
        return "recovery_required"
    state = encounter.get("combatState")
    if isinstance(state, dict) and state.get("pipelineMode") == "agentic":
        return "pre_typed"
    return "legacy"


def resolve_creature_controller(creature, combat_state=None):
    """Resolve who controls a creature ("human" or "actor_agent").

    Prefers the accepted combatState.controllers entry when present; otherwise
    falls back to the existing type-based rule (player -> human, everything else
    -> actor_agent). Absence-safe: for any encounter without the controller map
    this is byte-identical in effect to today's behavior.
    """
    combatant_id = creature.get("combatantId") if isinstance(creature, dict) else None
    if isinstance(combat_state, dict) and combatant_id is not None:
        controllers = combat_state.get("controllers")
        entry = controllers.get(combatant_id) if isinstance(controllers, dict) else None
        controller = entry.get("controller") if isinstance(entry, dict) else None
        if controller in ("human", "actor_agent"):
            return controller
    if isinstance(creature, dict) and str(creature.get("type") or "").lower() == "player":
        return "human"
    return "actor_agent"


def victory_hostiles(encounter):
    """Return the hostiles the victory rule counts.

    A typed encounter commits which participants may act in
    ``sceneFacts.participants`` (``initiativeEligible``). A hostile outside
    that membership (observer, hidden, unaware, departed) never receives a
    turn, so play can never defeat it; counting it would leave the fight
    unable to end (#446). Legacy and pre-typed encounters keep counting
    every hostile, byte-identical to the previous rule.
    """
    hostiles = [c for c in encounter.get("creatures", []) if is_hostile(c)]
    if combat_provenance(encounter) != "typed":
        return hostiles
    eligible = initiative_eligible_ids(encounter)
    return [c for c in hostiles if c.get("combatantId") in eligible]


def all_hostiles_resolved(encounter):
    hostiles = victory_hostiles(encounter)
    return bool(hostiles) and all(
        normalize_status(c.get("status")) in RESOLVED_HOSTILE_STATUSES
        or (isinstance(c.get("currentHitPoints"), (int, float)) and c["currentHitPoints"] <= 0)
        for c in hostiles
    )


def party_withdrawn(encounter):
    """Return whether the fight ended because the party left it (#466).

    True when at least one party member left the fight on their feet and no
    party member can still act. The remaining hostiles are untouched: the
    encounter completes as a withdrawal, not a victory or a defeat. Only the
    committed initiative membership counts (#1354).
    """
    members = initiative_eligible_ids(encounter)
    party = [
        creature
        for creature in encounter.get("creatures", [])
        if is_party_member(creature) and creature.get("combatantId") in members
    ]
    if not any(has_left_fight(creature) for creature in party):
        return False
    return not any(is_combatant_targetable(creature) for creature in party)


def no_opposition_left(encounter):
    """Return whether no one is left to fight (#1908).

    True when every human-controlled initiative member left the fight on
    their feet (at least one is human) and no two standing initiative
    members are on opposite sides. A human who is down, or incapacitated
    for a while, has not left, and a paralyzed foe still stands. Only the
    committed initiative membership counts (#1354).
    """
    members = initiative_eligible_ids(encounter)
    state = encounter.get("combatState") or {}
    rows = [
        creature
        for creature in encounter.get("creatures", [])
        if isinstance(creature, dict) and creature.get("combatantId") in members
    ]
    humans = [
        creature for creature in rows
        if resolve_creature_controller(creature, state) == "human"
    ]
    if not humans or not all(has_left_fight(creature) for creature in humans):
        return False
    sides = {is_party_member(creature) for creature in rows if is_combatant_targetable(creature)}
    return len(sides) < 2


def combat_resolved(encounter):
    """Return whether the fight is over: every actable hostile is resolved,
    the party has withdrawn, or no one is left to fight (#446, #466, #1908)."""
    return (
        all_hostiles_resolved(encounter)
        or party_withdrawn(encounter)
        or no_opposition_left(encounter)
        or ended_in_standoff(encounter)
    )


def ended_in_standoff(encounter):
    """#1894 K-b: the commit wrote ``completion.endedBy`` "standoff" (nobody on
    either side could act and someone was held by a stated condition)."""
    state = (encounter or {}).get("combatState")
    completion = state.get("completion") if isinstance(state, dict) else None
    return isinstance(completion, dict) and completion.get("endedBy") == "standoff"


def turn_awaits_recovery(encounter):
    """Return whether the pending turn is recovered before completion (#1908).

    Staged events apply first through recovery; a recovery conflict pauses
    as it does today, and completion follows once it is resolved.
    """
    pending = (encounter.get("combatState") or {}).get("pendingTurn")
    return isinstance(pending, dict) and pending.get("stage") in (
        "events_staged",
        "recovery_conflict",
    )


def world_focus_pending(encounter):
    pending = (encounter.get("combatState") or {}).get("pendingTurn")
    return turn_awaits_recovery(encounter) and pending.get("worldFocus") is not None


def abandon_unstaged_turn(state):
    """At completion, drop a claimed turn that has nothing to resolve (#1908).

    Only a claim at stage ``intent_pending`` with no events and no open
    player roll phase (``weaponAttack``) is dropped. Returns the dropped
    turn id, else None.
    """
    pending = state.get("pendingTurn")
    if not (
        isinstance(pending, dict)
        and pending.get("stage") == "intent_pending"
        and not pending.get("events")
        and pending.get("weaponAttack") is None
    ):
        return None
    state["pendingTurn"] = None
    return str(pending.get("turnId"))


def player_control_unavailable(encounter):
    """Return whether the encounter's player is physically down.

    A temporary ``effectIncapacitated`` projection means the player loses an
    ordinary action, but combat and the effect clock still have to advance.
    The shipped recovery pause is reserved for a player who is actually at
    zero HP or has a resolved non-active status.
    """
    if combat_provenance(encounter) == "typed":
        state = encounter.get("combatState") or {}
        human_actors = [
            creature
            for creature in encounter.get("creatures", [])
            if isinstance(creature, dict)
            and creature.get("combatantId") in initiative_eligible_ids(encounter)
            and resolve_creature_controller(creature, state) == "human"
        ]
        return bool(human_actors) and all(
            normalize_status(actor.get("status")) != ACTIVE_STATUS
            or (
                isinstance(actor.get("currentHitPoints"), (int, float))
                and actor["currentHitPoints"] <= 0
            )
            for actor in human_actors
        )
    players = [
        creature
        for creature in encounter.get("creatures", [])
        if isinstance(creature, dict) and creature.get("type") == "player"
    ]
    return bool(players) and all(
        normalize_status(player.get("status")) != ACTIVE_STATUS
        or (
            isinstance(player.get("currentHitPoints"), (int, float))
            and player["currentHitPoints"] <= 0
        )
        for player in players
    )


def all_party_resolved(encounter):
    """Return whether every player/NPC combatant is physically down.

    A party member who left the fight on their feet (#466) is neither down
    nor still fighting, so it is left out of the count. On a typed encounter
    only the committed initiative membership counts (#1354): an observer
    standing beside a downed solo player is not a standing ally.
    """
    members = initiative_eligible_ids(encounter)
    party = [
        creature
        for creature in encounter.get("creatures", [])
        if is_party_member(creature)
        and creature.get("combatantId") in members
        and not has_left_fight(creature)
    ]
    return bool(party) and all(
        normalize_status(creature.get("status")) != ACTIVE_STATUS
        or (
            isinstance(creature.get("currentHitPoints"), (int, float))
            and creature["currentHitPoints"] <= 0
        )
        for creature in party
    )


def active_encounter_is_live(encounter):
    """Return whether a tracker's active encounter is still a fight (#230).

    An agentic fight is live until its completion closes; a legacy fight is
    live while neither side is resolved. Unreadable data is not live.
    """
    if not isinstance(encounter, dict):
        return False
    state = encounter.get("combatState") or {}
    if state.get("pipelineMode") == "agentic":
        return (state.get("completion") or {}).get("status") != "closed"
    return not (all_hostiles_resolved(encounter) or all_party_resolved(encounter))


def live_encounter_id(party_tracker, *, strict=False):
    """The tracker's active encounter id while that fight is live, else None.

    Reads worldConditions.activeCombatEncounter and the encounter file
    modules/encounters/encounter_<id>.json (cwd-relative, as every module
    reader), judged by active_encounter_is_live. A missing or non-object
    file is not live. An unreadable file (corrupt JSON, an OS error) is not
    live either (fail-open) unless ``strict``: then the read error is raised,
    as the turn router has always done. A public helper: a switch that does
    not go through the DM route calls it to refuse a fight in its own words.
    """
    if not isinstance(party_tracker, Mapping):
        return None
    world = party_tracker.get("worldConditions")
    encounter_id = world.get("activeCombatEncounter", "") if isinstance(world, Mapping) else ""
    if not isinstance(encounter_id, str) or not encounter_id:
        return None
    import os
    from utils.encoding_utils import safe_json_load

    path = os.path.join("modules", "encounters", f"encounter_{encounter_id}.json")
    try:
        encounter = safe_json_load(path)
    except Exception:
        if strict:
            raise
        _LOGGER.warning("live_encounter_id: encounter %s unreadable; read as not live", encounter_id)
        return None
    return encounter_id if active_encounter_is_live(encounter) else None


def ensure_combatant_ids(encounter):
    """Upgrade a roster with persisted unique IDs and deterministic tie breaks."""
    if not isinstance(encounter, dict):
        raise ValueError("Encounter must be an object")
    creatures = encounter.get("creatures")
    if not isinstance(creatures, list) or not creatures:
        raise ValueError("Encounter requires at least one creature")

    used = set()
    counters = {}
    for index, creature in enumerate(creatures):
        if not isinstance(creature, dict):
            raise ValueError("Every combatant must be an object")
        role = str(creature.get("type") or "creature").lower()
        base = f"cmb-{role}-{_slug(creature.get('name'))}"
        combatant_id = creature.get("combatantId")
        if combatant_id:
            combatant_id = str(combatant_id)
            if combatant_id in used:
                raise ValueError(f"Duplicate combatantId: {combatant_id}")
        else:
            counters[base] = counters.get(base, 0) + 1
            combatant_id = f"{base}-{counters[base]}"
            while combatant_id in used:
                counters[base] += 1
                combatant_id = f"{base}-{counters[base]}"
            creature["combatantId"] = combatant_id
        used.add(combatant_id)
        creature.setdefault("faction", "hostile" if role == "enemy" else "party")
        creature.setdefault("initiativeTieBreaker", len(creatures) - index)
    return encounter


def combatant_by_id(encounter, combatant_id):
    return next(
        (c for c in encounter.get("creatures", []) if c.get("combatantId") == combatant_id),
        None,
    )


def combatant_presentation_name(encounter, combatant_id, fallback="A combatant"):
    """Return the typed scene label for one exact combatant identity."""
    creature = combatant_by_id(encounter, combatant_id)
    mechanical_name = creature.get("name") if isinstance(creature, dict) else None
    if not isinstance(mechanical_name, str) or not mechanical_name.strip():
        mechanical_name = fallback
    if combat_provenance(encounter) != "typed":
        return mechanical_name
    for participant in (encounter.get("sceneFacts") or {}).get("participants", []):
        if not isinstance(participant, dict):
            continue
        if participant.get("combatantId") != combatant_id:
            continue
        display_name = participant.get("displayName")
        if isinstance(display_name, str) and display_name.strip():
            return display_name
        break
    return mechanical_name


def canonical_initiative_order(encounter):
    ensure_combatant_ids(encounter)
    eligible_ids = initiative_eligible_ids(encounter)
    ordered = sorted(
        (
            creature
            for creature in encounter["creatures"]
            if creature["combatantId"] in eligible_ids
        ),
        key=lambda creature: (
            -int(creature.get("initiative", 0)),
            -int(creature.get("initiativeTieBreaker", 0)),
            creature["combatantId"],
        ),
    )
    return [creature["combatantId"] for creature in ordered]


# #1483: the participation values the T096/T097 prompts explain.
PACKET_PARTICIPATION = ("active", "observer")


def participation_of(encounter, combatant_id):
    """#1483: the typed sceneFacts participation of ``combatant_id`` for the
    model packets, "active" or "observer", else None. A pure reader; only a
    typed encounter has participants. ``join_as_hostile`` sets the row to
    "active", so a bystander who joins reads "active" from then on.
    """
    if combat_provenance(encounter) != "typed" or not combatant_id:
        return None
    for row in ((encounter.get("sceneFacts") or {}).get("participants") or []):
        if isinstance(row, dict) and row.get("combatantId") == combatant_id:
            value = row.get("participation")
            return value if value in PACKET_PARTICIPATION else None
    return None


def bystanders_attacked(encounter, event):
    """#1415: the present observers a human actor's event attacks, in order.

    An observer is a typed participant with participation "observer" and
    initiativeEligible false. Attacked means the event's intent is an
    ``attack`` naming it as targetId, or an outcome target row lowers its HP.
    Only typed fields are read; a non-typed encounter has no observers.
    """
    if combat_provenance(encounter) != "typed" or not isinstance(event, dict):
        return []
    scene = encounter.get("sceneFacts") or {}
    observers = {
        participant.get("combatantId")
        for participant in scene.get("participants", []) or []
        if isinstance(participant, dict)
        and participant.get("participation") == "observer"
        and participant.get("initiativeEligible") is not True
        and combatant_by_id(encounter, participant.get("combatantId")) is not None
    }
    named = []
    intent = event.get("intent") if isinstance(event.get("intent"), dict) else {}
    if intent.get("action") == "attack" and intent.get("targetId"):
        named.append(intent.get("targetId"))
    for target in (event.get("outcome") or {}).get("targets", []) or []:
        if not isinstance(target, dict):
            continue
        before, after = target.get("hpBefore"), target.get("hpAfter")
        if type(before) is int and type(after) is int and after < before:
            named.append(target.get("combatantId"))
    result = []
    for combatant_id in named:
        if combatant_id in observers and combatant_id not in result:
            result.append(combatant_id)
    return result


def roster_companion_ids(tracker):
    """Read the occupant IDs supplied by the typed party roster."""
    roster = tracker.get("partyNPCs") if isinstance(tracker, dict) else None
    if not isinstance(roster, list):
        return frozenset()
    ids = (entry.get("occupantId") for entry in roster if isinstance(entry, dict))
    return frozenset(oid for oid in ids if isinstance(oid, str) and re.fullmatch(r"occ:[^/]+/[^/]+/[^/]+", oid))


def roster_protects_join(creature, companion_ids):
    """Protect only an NPC whose occupant ID matches the roster."""
    if not creature or creature.get("type") != "npc":
        return False
    occupant_id = creature.get("occupantId")
    return isinstance(occupant_id, str) and occupant_id in companion_ids


def join_as_hostile(encounter, combatant_id, by=None, *, companion_ids=frozenset()):
    """#1415 (D-2026-10-24-BYSTANDER): an observer the player attacked joins
    the fight as a hostile participant. Its participant row becomes active and
    initiative-eligible, its faction hostile; it is inserted into the
    initiative order at its initiative and counted as having acted this
    round, so it first acts next round. The row keeps ``joinedHostile``
    ({by, round}): the fight's end reads it, the turn record does not last.
    Idempotent: a creature already eligible is left as it is. Roster
    companions stay out of the hostile side. Returns whether anything changed."""
    if combat_provenance(encounter) != "typed":
        return False
    creature = combatant_by_id(encounter, combatant_id)
    scene = encounter.get("sceneFacts") or {}
    row = next(
        (
            participant
            for participant in scene.get("participants", []) or []
            if isinstance(participant, dict)
            and participant.get("combatantId") == combatant_id
        ),
        None,
    )
    if creature is None or row is None or row.get("initiativeEligible") is True:
        return False
    if roster_protects_join(creature, companion_ids):
        return False
    row["participation"] = "active"
    row["initiativeEligible"] = True
    creature["faction"] = "hostile"
    state = encounter.setdefault("combatState", {})
    row["joinedHostile"] = {"by": by, "round": state.get("round")}

    def _key(entry):
        return (
            -int(entry.get("initiative", 0) or 0),
            -int(entry.get("initiativeTieBreaker", 0) or 0),
            entry.get("combatantId") or "",
        )

    order = [cid for cid in state.get("initiativeOrder") or [] if cid != combatant_id]
    position = len(order)
    for index, other_id in enumerate(order):
        other = combatant_by_id(encounter, other_id) or {}
        if _key(creature) < _key(other):
            position = index
            break
    order.insert(position, combatant_id)
    state["initiativeOrder"] = order
    acted = list(state.get("actedThisRound") or [])
    if combatant_id not in acted:
        acted.append(combatant_id)
    state["actedThisRound"] = acted
    return True


def initiative_eligible_ids(encounter):
    """Return the committed initiative membership for this provenance route."""
    creature_ids = {
        creature["combatantId"] for creature in encounter.get("creatures", [])
    }
    if combat_provenance(encounter) != "typed":
        return creature_ids
    scene = encounter.get("sceneFacts") or {}
    return {
        participant.get("combatantId")
        for participant in scene.get("participants", [])
        if isinstance(participant, dict)
        and participant.get("initiativeEligible") is True
        and participant.get("combatantId") in creature_ids
    }


def _projected_member(creature, include_downed_party):
    """Return whether a creature belongs in the UI projection.

    Living combatants always do. With ``include_downed_party`` a downed party
    member stays too (#282): the player's own row at 0 HP is what tells them
    they are down rather than out of the fight. Targeting and turn order are
    unaffected; the projection is display-only.
    """
    if not isinstance(creature, dict):
        return False
    if is_combatant_targetable(creature):
        return True
    return include_downed_party and is_party_member(creature) and is_down(creature)


def _projected_copy(creature):
    projected = deepcopy(creature)
    if not is_combatant_targetable(creature):
        projected["downed"] = True
    return projected


def initiative_ui_projection(encounter, include_downed_party=False):
    """Project initiative order and typed input ownership for UI consumers.

    Legacy encounters retain the existing living-roster/raw-initiative shape.
    Typed encounters are projected strictly from the committed stable ledger;
    observers never appear merely because they are alive, and source ``type``
    never decides who owns the current input window. ``include_downed_party``
    keeps downed party members in place, marked ``downed`` (the initiative
    bar only; NPC access and scene context keep the living roster).
    """
    creatures = [
        creature
        for creature in encounter.get("creatures", [])
        if _projected_member(creature, include_downed_party)
    ]
    if combat_provenance(encounter) != "typed":
        return [
            _projected_copy(creature)
            for creature in sorted(
                creatures,
                key=lambda creature: creature.get("initiative", 0),
                reverse=True,
            )
        ]

    state = encounter.get("combatState")
    if not isinstance(state, dict):
        return []
    order = state.get("initiativeOrder")
    if not isinstance(order, list):
        return []
    by_id = {
        creature.get("combatantId"): creature
        for creature in creatures
        if isinstance(creature.get("combatantId"), str)
    }
    eligible = initiative_eligible_ids(encounter)
    committed_order = [
        combatant_id
        for combatant_id in order
        if combatant_id in eligible and combatant_id in by_id
    ]

    current_id = None
    if state.get("phase") not in {"complete", "recovery_required"} and order:
        cursor = state.get("turnCursor", 0)
        if type(cursor) is not int:
            cursor = 0
        cursor = max(0, min(cursor, len(order) - 1))
        acted = set(state.get("actedThisRound", []))
        for offset in range(len(order)):
            combatant_id = order[(cursor + offset) % len(order)]
            if combatant_id not in eligible or combatant_id not in by_id:
                continue
            creature = by_id[combatant_id]
            if combatant_id not in acted and is_turn_eligible(creature):
                current_id = combatant_id
                break

    projection = []
    for combatant_id in committed_order:
        creature = _projected_copy(by_id[combatant_id])
        creature["controller"] = resolve_creature_controller(creature, state)
        creature["isCurrent"] = combatant_id == current_id
        projection.append(creature)
    return projection


def _history_marks_encounter(history, encounter_id):
    prefix = "Current Combat Encounter:"
    markers = [
        message.get("content", "").strip()[len(prefix):].strip()
        for message in history
        if isinstance(message, dict)
        and message.get("role") == "system"
        and isinstance(message.get("content"), str)
        and message["content"].strip().startswith(prefix)
    ] if isinstance(history, list) else []
    return bool(markers) and markers[-1] == encounter_id


def activate_encounter(expected_tracker_value, encounter_id, history_marker):
    """Durably publish a prepared typed encounter using conditional activation.

    The complete combat history is written before the tracker can point at the
    encounter.  The short party-transition authority covers the comparison and
    all three writes.  A competing active encounter wins without allowing this
    candidate to replace its history or tracker authority.
    """
    from core.managers.campaign_manager import _bounded_transition_lock
    from utils.encoding_utils import safe_json_load
    from utils.file_operations import safe_write_json

    encounter_id = str(encounter_id or "").strip()
    if not encounter_id or not _history_marks_encounter(history_marker, encounter_id):
        raise CombatStateConflict("Activation requires a full matching combat history")
    expected = str(expected_tracker_value or "").strip()
    encounter_path = "modules/encounters/encounter_%s.json" % encounter_id
    history_path = "modules/conversation_history/combat_conversation_history.json"

    # S8 R7: the fight's start waits for a holder at most the fail-fast bound;
    # a busy fence stops the start with the existing failure line.
    with _bounded_transition_lock() as held:
        if held is None:
            from core.managers.combat_transaction import CombatLeaseBusy

            raise CombatLeaseBusy("Combat state is busy; retry the preserved action")
        tracker = safe_json_load("party_tracker.json")
        encounter = safe_json_load(encounter_path)
        if not isinstance(tracker, dict) or not isinstance(encounter, dict):
            raise CombatStateConflict("Activation authority files are unavailable")
        state = encounter.get("combatState")
        activation = state.get("activation") if isinstance(state, dict) else None
        if (
            combat_provenance(encounter) != "typed"
            or not isinstance(activation, dict)
            or activation.get("encounterId") != encounter_id
        ):
            raise CombatStateConflict("Encounter lacks matching typed activation authority")

        world = tracker.setdefault("worldConditions", {})
        current = str(world.get("activeCombatEncounter") or "").strip()
        if current not in ("", expected, encounter_id):
            activation["status"] = "superseded"
            activation["trackerActivated"] = False
            if not safe_write_json(encounter_path, encounter):
                raise CombatStateConflict("Could not persist superseded activation")
            return False

        # A cleared expected encounter is a legitimate fresh retry. Record the
        # exact value actually compared while authority remains continuously held.
        activation["expectedTrackerEncounterId"] = current or None
        if current != encounter_id:
            if not safe_write_json(history_path, history_marker):
                raise CombatStateConflict("Could not persist combat history before activation")
            world["activeCombatEncounter"] = encounter_id
            if not safe_write_json("party_tracker.json", tracker):
                raise CombatStateConflict("Could not conditionally activate encounter")
        else:
            existing_history = safe_json_load(history_path)
            if not _history_marks_encounter(existing_history, encounter_id):
                if not safe_write_json(history_path, history_marker):
                    raise CombatStateConflict("Could not repair activated combat history")

        activation["status"] = "active"
        activation["historyMarkerEncounterId"] = encounter_id
        activation["trackerActivated"] = True
        if not safe_write_json(encounter_path, encounter):
            raise CombatStateConflict("Could not finalize encounter activation receipt")
        return encounter


def _completion_state(existing=None):
    completion = deepcopy(existing) if isinstance(existing, dict) else {}
    completion.setdefault("recordId", uuid.uuid4().hex)
    completion.setdefault("status", "active")
    completion.setdefault("rewardsApplied", False)
    completion.setdefault("summaryPublished", False)
    completion.setdefault("transcriptArchived", False)
    return completion


def encounter_round(encounter):
    """Read the normalized combat round without changing the encounter."""
    state = encounter.get("combatState")
    round_number = state.get("round") if isinstance(state, dict) else None
    if type(round_number) is int and round_number >= 1:
        return round_number
    legacy_round = encounter.get("combat_round", encounter.get("current_round", 1))
    return legacy_round if type(legacy_round) is int and legacy_round >= 1 else 1


def ensure_combat_state(encounter, new_encounter=False, pipeline_mode=None):
    """Add/repair backward-compatible combat metadata in memory."""
    ensure_combatant_ids(encounter)
    state = encounter.get("combatState")
    if not isinstance(state, dict):
        state = {}
    state.setdefault("version", COMBAT_STATE_VERSION)
    requested_mode = pipeline_mode if pipeline_mode in {"legacy", "agentic"} else None
    state.setdefault(
        "pipelineMode",
        requested_mode if new_encounter and requested_mode else "legacy",
    )
    state.setdefault("revision", 0)
    state.setdefault("phase", "initializing" if new_encounter else "awaiting_actor")
    state["round"] = encounter_round(encounter)
    state.setdefault("initiativeOrder", canonical_initiative_order(encounter))
    state.setdefault("turnCursor", 0)
    state.setdefault("actedThisRound", [])
    state.setdefault("pendingTurn", None)
    state.setdefault("pendingDelivery", None)
    state.setdefault("appliedTurnIds", [])
    state.setdefault("appliedEventIds", [])
    state.setdefault("deliveredDeliveryIds", [])
    state.setdefault("narrationActivity", {})
    state["completion"] = _completion_state(state.get("completion"))

    valid_ids = {c["combatantId"] for c in encounter["creatures"]}
    initiative_ids = initiative_eligible_ids(encounter)
    order = state.get("initiativeOrder")
    if (
        not isinstance(order, list)
        or len(order) != len(initiative_ids)
        or set(order) != initiative_ids
    ):
        state["initiativeOrder"] = canonical_initiative_order(encounter)
        order = state["initiativeOrder"]
    if state.get("phase") not in VALID_PHASES:
        state["phase"] = "recovery_required"
    if state.get("pipelineMode") not in {"legacy", "agentic"}:
        state["phase"] = "recovery_required"
    # Absence-safe typed scene-facts guard: an encounter WITHOUT sceneFacts (every
    # pre-existing/legacy encounter) is untouched here. A present-but-malformed or
    # unknown-version sceneFacts fails closed to recovery rather than being silently
    # misread; only the supported typed contract is accepted.
    scene = encounter.get("sceneFacts")
    if "sceneFacts" in encounter and (
        not isinstance(scene, dict)
        or scene.get("contractVersion") != "typed-agentic-v1"
    ):
        state["phase"] = "recovery_required"
    elif isinstance(scene, dict) and scene.get("contractVersion") == "typed-agentic-v1":
        state.setdefault("recoveryConflict", None)
    if type(state.get("revision")) is not int or state["revision"] < 0:
        state["revision"] = 0
    if type(state.get("turnCursor")) is not int:
        state["turnCursor"] = 0
    state["turnCursor"] = max(0, min(state["turnCursor"], max(len(order) - 1, 0)))
    state["actedThisRound"] = list(dict.fromkeys(
        actor_id
        for actor_id in state.get("actedThisRound", [])
        if actor_id in initiative_ids
    ))
    state["appliedTurnIds"] = list(dict.fromkeys(
        str(item) for item in state.get("appliedTurnIds", []) if item
    ))[-200:]
    state["appliedEventIds"] = list(dict.fromkeys(
        str(item) for item in state.get("appliedEventIds", []) if item
    ))[-1000:]
    state["deliveredDeliveryIds"] = list(dict.fromkeys(
        str(item) for item in state.get("deliveredDeliveryIds", []) if item
    ))[-200:]
    if not isinstance(state.get("narrationActivity"), dict):
        state["narrationActivity"] = {}

    delivery = state.get("pendingDelivery")
    if delivery is not None and not valid_pending_delivery(delivery):
        state["phase"] = "recovery_required"
        state["pauseReason"] = "invalid_combat_delivery_receipt"

    encounter["combatState"] = state
    encounter["combat_round"] = state["round"]
    encounter["current_round"] = state["round"]
    return state


def expected_actor_ids(encounter, stop_after_player=True):
    """Return the exact eligible sequence starting at the durable cursor."""
    state = ensure_combat_state(encounter)
    order = state["initiativeOrder"]
    if not order:
        return []
    result = []
    for offset in range(len(order)):
        actor_id = order[(state["turnCursor"] + offset) % len(order)]
        if actor_id in state["actedThisRound"]:
            continue
        creature = combatant_by_id(encounter, actor_id)
        if not creature or not is_turn_eligible(creature):
            continue
        result.append(actor_id)
        if stop_after_player and _current_controller(encounter, creature) == "human":
            break
    return result


def expected_automatic_actor_ids(encounter):
    """Return only NPC/enemy turns before control must return to the player."""
    state = ensure_combat_state(encounter)
    order = state["initiativeOrder"]
    result = []
    for offset in range(len(order)):
        actor_id = order[(state["turnCursor"] + offset) % len(order)]
        if actor_id in state["actedThisRound"]:
            continue
        creature = combatant_by_id(encounter, actor_id)
        if not creature or not is_turn_eligible(creature):
            continue
        if _current_controller(encounter, creature) == "human":
            break
        result.append(actor_id)
    return result


def expected_player_window_ids(encounter):
    """Return the next human-controlled turn and the remaining round window."""
    state = ensure_combat_state(encounter)
    order = state["initiativeOrder"]
    result = []
    found_player = False
    for offset in range(len(order)):
        actor_id = order[(state["turnCursor"] + offset) % len(order)]
        if actor_id in state["actedThisRound"]:
            continue
        creature = combatant_by_id(encounter, actor_id)
        if not creature or not is_turn_eligible(creature):
            continue
        if not found_player:
            if _current_controller(encounter, creature) != "human":
                return []
            found_player = True
        result.append(actor_id)
    return result


def _current_controller(encounter, creature):
    state = encounter.get("combatState") if isinstance(encounter, dict) else None
    return resolve_creature_controller(creature, state)


def _skipped_actor_ids_through_window(encounter, actor_ids):
    """Return already-passed ineligible actors covered by one legal window.

    Incapacitated combatants are omitted from model work, but their initiative
    position still has to be consumed. Persisting that fact with the turn claim
    prevents an effect that ends later in the same transaction from granting a
    retroactive turn or making the round clock tick twice.
    """
    state = ensure_combat_state(encounter)
    order = state["initiativeOrder"]
    if not order:
        return []
    if not actor_ids:
        # A clock-only window is legal only when every unresolved living
        # combatant is temporarily unable to act. Consume those initiative
        # positions so a deterministic duration tick can advance the round.
        return [
            actor_id
            for offset in range(len(order))
            for actor_id in (order[(state["turnCursor"] + offset) % len(order)],)
            if actor_id not in state["actedThisRound"]
            and is_combatant_targetable(combatant_by_id(encounter, actor_id))
            and not is_turn_eligible(combatant_by_id(encounter, actor_id))
        ]
    claimed = set(actor_ids)
    last_actor = actor_ids[-1]
    remaining_eligible = {
        actor_id
        for actor_id in order
        if actor_id not in state["actedThisRound"]
        and actor_id not in claimed
        and is_turn_eligible(combatant_by_id(encounter, actor_id))
    }
    consume_full_round = not remaining_eligible
    skipped = []
    for offset in range(len(order)):
        actor_id = order[(state["turnCursor"] + offset) % len(order)]
        if actor_id in state["actedThisRound"]:
            continue
        if actor_id in claimed:
            if actor_id == last_actor and not consume_full_round:
                break
            continue
        creature = combatant_by_id(encounter, actor_id)
        if creature is None or not is_turn_eligible(creature):
            skipped.append(actor_id)
    return skipped


def woken_before_their_turn(encounter, pending, events):
    """Whom this window skipped as down although their place comes after the heal.

    The claim passes the places of those who are down. Whoever is healed from 0
    hit points before the order reaches them has a turn left in this round, so
    their place is not used up. A place that lay before the healer's is gone:
    they act in the next round. ``encounter`` holds the events; the cursor is
    still the claim's. Only the events' records are read, so staging, commit
    and a replay agree.
    """
    state = encounter.get("combatState") or {}
    order = list(state.get("initiativeOrder") or [])
    cursor = state.get("turnCursor") if type(state.get("turnCursor")) is int else 0
    place = {actor_id: (index - cursor) % len(order) for index, actor_id in enumerate(order)}
    skipped = set(pending.get("skippedActorIds") or [])
    woken = []
    for event in events or []:
        bonus = event.get("bonusAction") if isinstance(event.get("bonusAction"), dict) else {}
        for deed in (event, bonus):
            for record in (deed.get("outcome") or {}).get("targets") or []:
                target_id = record.get("combatantId")
                if (record.get("hpBefore") == 0 and record.get("statusAfter") == ACTIVE_STATUS
                        and target_id in skipped and target_id not in woken
                        and place.get(event.get("actorId"), len(order)) < place.get(target_id, -1)
                        and is_turn_eligible(combatant_by_id(encounter, target_id))):
                    woken.append(target_id)
    return woken


def begin_turn(encounter, actor_ids, turn_id=None, expected_revision=None):
    """Persist a recoverable turn claim before any model or mechanical work."""
    state = ensure_combat_state(encounter)
    if expected_revision is not None and expected_revision != state["revision"]:
        raise CombatStateConflict("Combat changed before this turn could begin")
    if state.get("pendingTurn"):
        pending = state["pendingTurn"]
        if turn_id and pending.get("turnId") == turn_id:
            return pending
        raise CombatStateConflict("Another combat turn is already pending recovery")
    if state.get("pendingDelivery") is not None:
        raise CombatStateConflict(
            "The previous committed combat turn must be delivered first"
        )
    actor_ids = list(actor_ids)
    legal_windows = [
        window
        for window in (
            expected_automatic_actor_ids(encounter),
            expected_player_window_ids(encounter),
        )
        if window
    ]
    skipped_actor_ids = _skipped_actor_ids_through_window(encounter, actor_ids)
    clock_only = not actor_ids
    if clock_only and (legal_windows or not skipped_actor_ids):
        raise CombatStateConflict(
            "An empty turn is allowed only to advance timed incapacitation"
        )
    if not clock_only and actor_ids not in legal_windows:
        raise CombatStateConflict(
            f"Out-of-order actors: expected one of {legal_windows!r}, received {actor_ids!r}"
        )
    pending = {
        "turnId": turn_id or uuid.uuid4().hex,
        "baseRevision": state["revision"],
        "round": state["round"],
        "actorIds": actor_ids,
        "skippedActorIds": skipped_actor_ids,
        "clockOnly": clock_only,
        "stage": "intent_pending",
        "events": [],
    }
    state["pendingTurn"] = pending
    state["phase"] = "resolving_turn"
    return pending


def stage_turn_events(encounter, turn_id, events):
    """Durably attach proposed deterministic events before committing them."""
    state = ensure_combat_state(encounter)
    pending = state.get("pendingTurn")
    if not pending or pending.get("turnId") != turn_id:
        raise CombatStateConflict("No matching pending turn")
    if pending.get("baseRevision") != state["revision"]:
        raise CombatStateConflict("Pending turn was based on stale combat state")
    event_ids = []
    normalized = []
    for event in events:
        if not isinstance(event, dict) or not event.get("eventId"):
            raise ValueError("Every combat event requires an eventId")
        event_id = str(event["eventId"])
        if event_id in event_ids:
            raise ValueError(f"Duplicate eventId in turn: {event_id}")
        event_ids.append(event_id)
        normalized.append(deepcopy(event))
    # A clock-only claim has one engine event and no model actor. It exists
    # solely to durably tick timed effects when every living combatant is
    # temporarily incapacitated.
    if not pending.get("actorIds"):
        if not (
            pending.get("clockOnly") is True
            and len(normalized) == 1
            and normalized[0].get("actorId") == "combat-clock"
            # #1894 K-b: or the one standoff event that ends the fight.
            and (normalized[0].get("outcome") or {}).get("kind")
            in ("effectClock", "standoff")
        ):
            raise CombatStateConflict(
                "Clock-only turns require exactly one engine effect-clock event"
            )
        if normalized[0].get("stateVersion") != pending.get("baseRevision"):
            raise CombatStateConflict(
                "The effect-clock event was resolved from a stale combat revision"
            )
        pending["events"] = normalized
        pending["stage"] = "events_staged"
        return pending

    # Every still-capable actor needs exactly one event in initiative order.
    # An earlier event may defeat a later actor before that actor's turn; that
    # actor is then legitimately absent instead of receiving a fabricated turn.
    pending_actor_ids = pending.get("actorIds") or []
    event_index = 0
    rendered_ineligible = set()
    for actor_id in pending_actor_ids:
        if (
            event_index < len(normalized)
            and normalized[event_index].get("actorId") == actor_id
        ):
            event = normalized[event_index]
            event_index += 1
            # #1806: a bonus action's target can fall too, the Off-hand Attack's.
            bonus = event.get("bonusAction") if isinstance(event.get("bonusAction"), dict) else {}
            for target in (
                ((event.get("outcome") or {}).get("targets", []) or [])
                + ((bonus.get("outcome") or {}).get("targets", []) or [])
            ):
                if (
                    target.get("hpAfter") == 0
                    or normalize_status(target.get("statusAfter"))
                    in RESOLVED_HOSTILE_STATUSES
                ):
                    rendered_ineligible.add(target.get("combatantId"))
        elif actor_id not in rendered_ineligible:
            raise CombatStateConflict(
                "Staged events omitted a pending actor that remained eligible"
            )
    if event_index != len(normalized):
        raise CombatStateConflict(
            "Staged events include an actor outside the pending initiative order"
        )
    if any(
        event.get("stateVersion") != pending.get("baseRevision")
        for event in normalized
    ):
        raise CombatStateConflict(
            "Staged events were resolved from a stale combat revision"
        )
    pending["events"] = normalized
    pending["stage"] = "events_staged"
    attack = pending.get("weaponAttack")
    # A bound attack keeps its authority if staging has to return to intent.
    if not isinstance(attack, dict) or attack.get("boundRequest") is not True:
        pending.pop("weaponAttack", None)
    return pending


ROUND_EVENTS_KEEP_ROUNDS = 3
ROUND_EVENTS_MAX_PER_ROUND = 64
ROUND_EVENT_DESCRIPTION_CHARS = 300
ROUND_EVENT_NAME_CHARS = 80


def compact_combat_event(event):
    """The mechanical record of one committed event, for the round summary.

    Actor, action, every target's hp before and after with its status, the
    rolls and the resources spent. The narration and the provider payload are
    left out; the full event stays on the pending delivery as before.
    """
    intent = event.get("intent") if isinstance(event.get("intent"), dict) else {}
    outcome = event.get("outcome") if isinstance(event.get("outcome"), dict) else {}
    targets = []
    for target in outcome.get("targets") or []:
        if isinstance(target, dict):
            targets.append({
                key: target.get(key)
                for key in ("combatantId", "hpBefore", "hpAfter", "statusAfter")
            })
    resources = []
    for record in event.get("resources") or []:
        if isinstance(record, dict):
            resources.append({
                key: record.get(key)
                for key in ("owner", "kind", "name", "delta", "before", "after")
                if key in record
            })
    rolls = []
    # #879: a Great Weapon Fighting die keeps what it counted as.
    for roll in event.get("rolls") or []:
        if isinstance(roll, dict):
            rolls.append({
                key: roll.get(key)
                for key in ("purpose", "die", "total", "value", "success", "treated", "faces", "facesTreated", "rule")
                if key in roll
            })
    description = intent.get("description") or outcome.get("description") or ""
    if not isinstance(description, str):
        description = str(description)
    ticks = []
    for tick in event.get("effectTicks") or []:
        if isinstance(tick, dict):
            compact_tick = {
                key: tick.get(key)
                for key in ("owner", "combatantId", "effectId", "name", "roundsBefore", "roundsAfter", "expired")
                if key in tick
            }
            if isinstance(compact_tick.get("name"), str):
                compact_tick["name"] = compact_tick["name"][:ROUND_EVENT_NAME_CHARS]
            if tick.get("trigger") not in (None, "end_of_round"):
                # #1914: a turn-end tick keeps its trigger; round-end ticks and
                # old records stay byte-equal.
                compact_tick["trigger"] = tick.get("trigger")
            ticks.append(compact_tick)
    compact = {
        "eventId": event.get("eventId"),
        "actorId": event.get("actorId"),
        "action": intent.get("action") or outcome.get("kind"),
        "description": description[:ROUND_EVENT_DESCRIPTION_CHARS],
        "targets": targets,
        "rolls": rolls,
        "resources": resources,
    }
    if ticks:
        compact["effectTicks"] = ticks
    return compact


def record_round_events(state, round_number, events):
    """Keep the committed events of a round on the combat state, bounded.

    ``roundEvents`` maps the round number (as a string) to its compact
    events. Only the current round and the two before it are kept, because
    round compression summarizes round N once round N+2 has begun. Encounters
    written before this field exist read as having no round events.
    """
    try:
        current = int(round_number)
    except (TypeError, ValueError):
        return
    store = state.get("roundEvents")
    if not isinstance(store, dict):
        store = {}
    rows = list(store.get(str(current)) or [])
    rows.extend(compact_combat_event(event) for event in events if isinstance(event, dict))
    store[str(current)] = rows[-ROUND_EVENTS_MAX_PER_ROUND:]
    kept = {}
    for key, value in store.items():
        try:
            number = int(key)
        except (TypeError, ValueError):
            continue
        # Only the window current-2 .. current: rows above the current round
        # (a restored or re-staged turn, a reused encounter) never linger and
        # never receive appended events once the round catches up.
        if current - ROUND_EVENTS_KEEP_ROUNDS < number <= current:
            kept[str(number)] = value
    state["roundEvents"] = kept


def round_events(encounter, round_number):
    """The compact committed events of one round, or an empty list."""
    state = (encounter or {}).get("combatState") or {}
    store = state.get("roundEvents")
    if not isinstance(store, dict):
        return []
    rows = store.get(str(round_number))
    return list(rows) if isinstance(rows, list) else []


def round_ends(encounter, acted):
    """#1919: the round ends when every targetable initiative member has acted.

    The one definition: the commit advances the round by it, and staging plans
    the round-end ticks by it. A row outside the initiative order (an observer)
    never acts, so it never holds a round open.
    """
    state = encounter.get("combatState") or {}
    members = {
        actor_id
        for actor_id in state.get("initiativeOrder") or []
        if is_combatant_targetable(combatant_by_id(encounter, actor_id))
    }
    return bool(members) and members.issubset(set(acted))


def commit_turn(encounter, turn_id, applied_event_ids):
    """Advance once after callers atomically apply the staged event effects."""
    state = ensure_combat_state(encounter)
    if turn_id in state["appliedTurnIds"]:
        return state
    pending = state.get("pendingTurn")
    if not pending or pending.get("turnId") != turn_id:
        raise CombatStateConflict("No matching pending turn to commit")
    staged_ids = [str(event["eventId"]) for event in pending.get("events", [])]
    supplied_ids = [str(event_id) for event_id in applied_event_ids]
    if staged_ids != supplied_ids:
        raise CombatStateConflict("Committed events do not match the staged event sequence")
    duplicate = set(staged_ids).intersection(state["appliedEventIds"])
    if duplicate:
        raise CombatStateConflict(f"Combat events were already applied: {sorted(duplicate)!r}")

    committed_round = pending.get("round")
    if committed_round is None:
        committed_round = state["round"]
    record_round_events(state, committed_round, pending.get("events") or [])
    for event in pending.get("events") or []:
        # #1894 K-b: the standoff ends the fight in this same commit; the key
        # makes every resume see the same end (a replayed turn returns above).
        if isinstance(event, dict) and (event.get("intent") or {}).get("action") == "endStandoff":
            state["completion"]["endedBy"] = "standoff"

    actor_ids = pending["actorIds"]
    # Whoever was healed before the order reached them still acts this round.
    waiting = woken_before_their_turn(encounter, pending, pending.get("events"))
    consumed_actor_ids = [
        actor_id for actor_id in pending.get("skippedActorIds") or [] if actor_id not in waiting
    ] + actor_ids
    for actor_id in consumed_actor_ids:
        if actor_id not in state["actedThisRound"]:
            state["actedThisRound"].append(actor_id)
    if round_ends(encounter, state["actedThisRound"]):
        state["round"] += 1
        state["actedThisRound"] = []
        state["turnCursor"] = 0
    else:
        last_consumed = (actor_ids or consumed_actor_ids)[-1]
        last_index = state["initiativeOrder"].index(last_consumed)
        state["turnCursor"] = (last_index + 1) % len(state["initiativeOrder"])

    state["appliedTurnIds"] = (state["appliedTurnIds"] + [turn_id])[-200:]
    state["appliedEventIds"] = (state["appliedEventIds"] + staged_ids)[-1000:]
    from core.ai.combat_narration import update_narration_activity

    state["narrationActivity"] = update_narration_activity(
        state.get("narrationActivity"), pending.get("events") or []
    )
    delivery_context = pending.get("deliveryContext")
    if not isinstance(delivery_context, dict):
        delivery_context = {}
    state["pendingDelivery"] = {
        "deliveryId": "combat-turn:%s" % turn_id,
        "turnId": str(turn_id),
        "roundBefore": pending.get("round"),
        "roundAfter": state["round"],
        "events": deepcopy(pending.get("events") or []),
        "historyInput": str(delivery_context.get("historyInput") or ""),
        "displayPrefix": str(delivery_context.get("displayPrefix") or ""),
        "narration": None,
        "narrationFallback": None,
        "narrationAttempts": [],
    }
    # The player's words of this turn, for the storyteller (combat_narration).
    exchanges = [
        {key: exchange[key] for key in _TOLD_EXCHANGE_FIELDS if key in exchange}
        for exchange in pending.get("playerExchanges") or [] if isinstance(exchange, dict)
    ]
    if exchanges:
        state["pendingDelivery"]["playerExchanges"] = exchanges
    voice_envelope = normalize_npc_voice_intents(
        pending.get("npcVoiceIntents")
    )
    if voice_envelope is not None:
        state["pendingDelivery"]["npcVoiceIntents"] = voice_envelope
    elif pending.get("npcVoiceIntents") is not None:
        _LOGGER.warning(
            "Staged combat voice advisory was invalid and was omitted at commit"
        )
    state["pendingTurn"] = None
    state["revision"] += 1
    if combat_resolved(encounter):
        state["phase"] = "complete"
        state["completion"]["status"] = "complete"
    else:
        state["phase"] = "awaiting_actor"
    encounter["combat_round"] = state["round"]
    encounter["current_round"] = state["round"]
    return state


def recovery_action(encounter):
    """Describe the only safe action after reconnecting during a pending turn."""
    state = ensure_combat_state(encounter)
    pending = state.get("pendingTurn")
    delivery = state.get("pendingDelivery")
    if not pending:
        if valid_pending_delivery(delivery):
            return {
                "action": "deliver_committed_events",
                "pendingDelivery": deepcopy(delivery),
            }
        if delivery is not None:
            return {
                "action": "pause_invalid_delivery",
                "actorIds": [],
                "reason": "invalid_combat_delivery_receipt",
            }
        automatic = expected_automatic_actor_ids(encounter)
        actors = automatic or expected_player_window_ids(encounter)
        if not actors:
            skipped = _skipped_actor_ids_through_window(encounter, [])
            if skipped:
                return {
                    "action": "advance_effect_clock",
                    "actorIds": [],
                    "skippedActorIds": skipped,
                }
        return {"action": "continue", "actorIds": actors}
    conflict = state.get("recoveryConflict")
    if (
        isinstance(conflict, dict)
        and conflict.get("status") == "pending"
    ):
        return {
            "action": "pause_recovery_conflict",
            "pendingTurn": deepcopy(pending),
            "recoveryConflict": deepcopy(conflict),
        }
    if (
        pending.get("clockOnly") is True
        and state.get("phase") == "recovery_required"
        and state.get("pauseReason") == "untimed_total_incapacitation"
    ):
        return {
            "action": "pause_untimed_incapacitation",
            "pendingTurn": deepcopy(pending),
        }
    if pending.get("stage") == "events_staged":
        return {"action": "apply_staged_events", "pendingTurn": deepcopy(pending)}
    return {"action": "regenerate_intent", "pendingTurn": deepcopy(pending)}
