# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""Pure orchestration of one claimed combat actor window.

The provider chooses ordered intents.  This module validates and resolves one
actor at a time against the result of every prior actor, so a batched model
decision can never become a batched or stale mutation.
"""

from copy import deepcopy

from core.combat.bonus_actions import (
    OFF_HAND_ATTACK,
    available_bonus_action_names,
    bonus_action_options,
    bonus_action_problem,
    bonus_name_refused,
    bonus_record,
    bonus_subintent,
    drop_bonus_spend,
    item_bonus_owner,
    off_hand_damage_rule,
)
from core.combat.events import make_event_id, validate_event
from core.combat.listed_casts import own_spell_attack
from core.combat.handover import HandOverRefused, stage_hand_over
from core.combat.sleeper import restore_woken_after
from core.effects.lifecycle import apply_effect_ops
from core.combat.resolver import (
    _refresh_character_effect_projections,
    _refresh_effect_control_flags,
    attack_row,
    attack_target_rejection,
    json_ref,
    apply_encounter_effect_ticks,
    apply_effect_ticks,
    settle_effect_zero_status,
    apply_resolution,
    end_dodge,
    plan_effect_ticks,
    resolve_adjudicated,
    resolve_intent,
    resolve_own_spell_attack,
    resolve_player_spell_attack,
    resolve_player_spell_auto_hit,
    resolve_player_spell_save,
    resolve_player_weapon_attack,
    stage_dodge,
    stand_up_ops,
    validate_intent,
    _living_opponent_ids,
)
from core.managers.combat_state import (
    combatant_by_id,
    compact_combat_event,
    bystanders_attacked,
    combat_provenance,
    has_left_fight,
    join_as_hostile,
    incapacitated,
    is_combatant_targetable,
    is_party_member,
    is_turn_eligible,
    left_by_resolution,
    resolve_creature_controller,
    round_ends,
    round_events,
    stated_incapacitation,
    stated_only,
    woken_before_their_turn,
    STILL_TO_ACT,
)


PLAYER_OUTCOME_REMEDY = (
    "From the player's rolls, give targets [{combatantId, hpDelta}] "
    "(hpDelta 0 on a miss), or set requiresPlayerInput for the roll it "
    "still needs (the damage dice after a hit)."
)


class CombatIntentError(ValueError):
    """A provider-produced intent cannot safely resolve the claimed window."""

    def __init__(self, message, actor_id=None, feedback=None):
        super().__init__(message)
        self.actor_id = actor_id
        self.feedback = feedback or {}


class CombatPlayerInputRequired(CombatIntentError):
    """The player's claimed turn needs a roll or decision before resolution."""


class CombatSpellRollDue(CombatIntentError):
    """The player's cast of a spell attack states no outcome, and nobody has
    rolled its d20 yet. The intent goes back once; the next time code asks."""


class CombatBonusAttackRollRequired(Exception):
    """R3: the player's Off-hand Attack is valid and its Action resolved, but
    its dice are not in yet; code asks them with a roll line (owner ruling)
    and resolves the stored batch when they are. ``request`` holds the typed
    ability and targetId."""

    def __init__(self, actor_id, request):
        super().__init__("The player's Off-hand Attack needs its dice")
        self.actor_id = actor_id
        self.request = request


def _ordered_intents(batch, revision):
    if not isinstance(batch, dict):
        raise CombatIntentError("Intent batch must be an object")
    if batch.get("stateVersion") != revision:
        raise CombatIntentError("Intent batch was produced from stale combat state")
    intents = batch.get("intents")
    if not isinstance(intents, list):
        raise CombatIntentError("Intent batch requires an intents array")
    return intents


def _intent_for_actor(intents, index, actor_id):
    if index >= len(intents):
        raise CombatIntentError("Intent batch omitted an eligible actor", actor_id)
    intent = intents[index]
    if not isinstance(intent, dict) or intent.get("actorId") != actor_id:
        raise CombatIntentError(
            "Intent batch does not match the persisted initiative order",
            actor_id,
        )
    return deepcopy(intent)


def _recover_stale_known_target(original_encounter, current_encounter, characters, actor, intent):
    """Repair only a target invalidated by an earlier event in this batch.

    The provider made its whole ordered proposal from the original snapshot.
    A later non-player attack can therefore name a target that was legal when
    proposed but was defeated by an earlier resolved intent. If exactly one
    opposing target remains, retargeting is unambiguous. Otherwise Defend is
    the conservative no-call fallback. Pre-existing bad targets and player
    actions still reject normally. A spell attack code scores is such an attack.
    """
    spell = actor.get("type") != "player" and own_spell_attack(original_encounter, characters, intent)
    if not spell and (
        actor.get("type") == "player"
        or intent.get("mode", "known") != "known"
        or intent.get("action") != "attack"
        or not intent.get("targetId")
    ):
        return intent, None
    target_id = intent["targetId"]
    original_target = combatant_by_id(original_encounter, target_id)
    current_target = combatant_by_id(current_encounter, target_id)
    if (
        not is_combatant_targetable(original_target)
        or is_combatant_targetable(current_target)
        or original_target.get("faction") == actor.get("faction")
    ):
        return intent, None

    if combat_provenance(original_encounter) == "typed":
        # Keep #1379 in charge of flight and leave compound intents to correction.
        original_hp = original_target.get("currentHitPoints")
        if (
            not is_party_member(actor)
            or resolve_creature_controller(actor, original_encounter.get("combatState")) == "human"
            or intent.get("requiresPlayerInput")
            or intent.get("bonusAction") is not None
            or intent.get("handOver") is not None
            or type(original_hp) is not int
            or original_hp <= 0
            or not current_target
            or left_by_resolution(current_target)
            or type(current_target.get("currentHitPoints")) is not int
            or current_target["currentHitPoints"] != 0
        ):
            return intent, None
        original_intent = {**intent, "stateVersion": (original_encounter.get("combatState") or {}).get("revision")}
        if not validate_intent(original_encounter, characters, original_intent, strict=not spell)[0]:
            return intent, None
        legal_targets = _living_opponent_ids(current_encounter, actor)
    else:
        legal_targets = [
            creature.get("combatantId")
            for creature in current_encounter.get("creatures", [])
            if is_combatant_targetable(creature)
            and creature.get("faction") != actor.get("faction")
        ]
    normalization = {
        "kind": "staleBatchTargetFallback",
        "actorId": actor.get("combatantId"),
        "fromTargetId": target_id,
    }
    if len(legal_targets) == 1:
        recovered = deepcopy(intent)
        recovered["targetId"] = legal_targets[0]
        for op in recovered.get("effects") or []:
            if op.get("combatantId") == target_id:
                op["combatantId"] = legal_targets[0]
        normalization["action"] = "retarget"
        normalization["toTargetId"] = legal_targets[0]
        return recovered, normalization

    recovered = {
        "actorId": actor.get("combatantId"),
        "mode": "known",
        "action": "defend",
        "description": (
            "The planned target fell earlier in this turn window, so the "
            "combatant takes a defensive stance."
        ),
    }
    normalization["action"] = "defend"
    normalization["remainingLegalTargets"] = len(legal_targets)
    return recovered, normalization


def _states_no_hit_points(intent):
    """True when no target of the plan carries an hpDelta (0 is a miss): an
    attack spell's effects alone do not say whether it struck."""
    return not any(isinstance(row, dict) and type(row.get("hpDelta")) in (int, float) for row in intent.get("targets") or [])


def _defend_for_fled_target(current_encounter, actor, intent):
    """#1379: on a typed encounter, a non-player known attack whose target
    left the fight earlier in this batch (flee or yield) becomes Defend when
    no opponent remains for the actor; the T096 contract already rules the
    same ("If no valid opponent would remain, use defend"). Any other case is
    the model's: the intent goes on to the normal correction. Only typed
    fields are read."""
    if (
        actor.get("type") == "player"
        or intent.get("mode", "known") != "known"
        or intent.get("action") != "attack"
        or not intent.get("targetId")
    ):
        return intent, None
    target = combatant_by_id(current_encounter, intent["targetId"])
    if not has_left_fight(target) or _living_opponent_ids(current_encounter, actor):
        return intent, None
    recovered = {
        "actorId": actor.get("combatantId"),
        "mode": "known",
        "action": "defend",
        "description": "The combatant takes a defensive stance.",
    }
    return recovered, {
        "kind": "targetLeftFightDefend",
        "actorId": actor.get("combatantId"),
        "fromTargetId": intent["targetId"],
        "action": "defend",
    }


def _spare_waiting_hero(encounter, characters, pending_turn, passed, events, actor, intent):
    """Before the hero's first turn only one enemy may attack the hero.

    A second one attacks somebody else who still stands: whoever the enemies
    went for least often this round, then the one with the most hit points,
    then the initiative order. With nobody else to attack it holds back and
    defends. A later round or a hero whose turn has come leaves every attack
    as declared. Only typed fields are read, and no provider is asked.
    """
    hero = combatant_by_id(encounter, intent.get("targetId"))
    state = encounter.get("combatState") or {}
    if (
        pending_turn.get("round", state.get("round")) != 1
        or intent.get("mode", "known") != "known"
        or intent.get("action") != "attack"
        or not hero
        or hero.get("type") != "player"
        or not is_combatant_targetable(hero)
        or is_party_member(actor)
        or hero["combatantId"] in set(state.get("actedThisRound") or []).union(passed)
    ):
        return intent, None
    hero_id = hero["combatantId"]
    attacked = {}
    for event in round_events(encounter, 1) + [compact_combat_event(event) for event in events]:
        attacker = combatant_by_id(encounter, event.get("actorId"))
        if attacker is None or is_party_member(attacker):
            continue
        for target_id in {target.get("combatantId") for target in event.get("targets") or []}:
            attacked[target_id] = attacked.get(target_id, 0) + 1
    if not attacked.get(hero_id) or not validate_intent(encounter, characters, intent, strict=True)[0]:
        return intent, None
    record = {"kind": "heroFirstTurnTarget", "actorId": actor.get("combatantId"), "fromTargetId": hero_id}
    others = [target_id for target_id in _living_opponent_ids(encounter, actor) if target_id != hero_id]
    if not others:
        return {
            "actorId": actor.get("combatantId"),
            "stateVersion": intent.get("stateVersion"),
            "mode": "known",
            "action": "defend",
            "description": "The combatant takes a defensive stance.",
        }, dict(record, action="defend")
    order = list(state.get("initiativeOrder") or [])
    target_id = min(others, key=lambda target_id: (
        attacked.get(target_id, 0),
        -int(combatant_by_id(encounter, target_id).get("currentHitPoints") or 0),
        order.index(target_id) if target_id in order else len(order),
    ))
    turned = dict(deepcopy(intent), targetId=target_id)
    turned.pop("description", None)  # it may still name the hero
    return turned, dict(record, action="retarget", toTargetId=target_id)


def _wake_struck_sleepers(event, encounter, characters):
    """#1900 C4 and C6 on one event's committed target records."""
    from core.combat.sleeper import wake_removals

    ops = wake_removals(event, encounter, characters)
    if not ops:
        return encounter, characters
    before = characters
    characters = deepcopy(characters)
    for op in ops:
        characters[op["owner"]] = apply_effect_ops(characters[op["owner"]], [op])
    event.setdefault("effects", []).extend(deepcopy(ops))
    restore_woken_after(before, characters)
    encounter = deepcopy(encounter)
    # #1895: the woken row takes its conditions (and HP) from the sheet now, so
    # the window's next attacker no longer sees the sleeper as unconscious.
    _refresh_character_effect_projections(encounter, characters, before=before)
    _refresh_effect_control_flags(encounter, characters)
    return encounter, characters


def _record_character_state_after(event, before, after):
    """Attach absolute post-event character fields needed for crash replay.

    Character files are persisted before the encounter receipt. If a process
    dies between those writes, replay starts with already-updated sheets and
    an old encounter journal. Effect onApply/onRemove deltas are intentionally
    idempotent and will not run twice, so the staged event also records the
    final consumed HP/status values that replay must converge to.
    """
    snapshots = event.setdefault("characterStateAfter", {})
    for name in sorted(set(before or {}).union(after or {})):
        old_sheet = (before or {}).get(name)
        new_sheet = (after or {}).get(name)
        if not isinstance(old_sheet, dict) or not isinstance(new_sheet, dict):
            continue
        snapshot = dict(snapshots.get(name) or {})
        for field in ("hitPoints", "temporaryHitPoints", "status"):
            if old_sheet.get(field) != new_sheet.get(field):
                snapshot[field] = deepcopy(new_sheet.get(field))
        if snapshot:
            snapshots[name] = snapshot
    if not snapshots:
        event.pop("characterStateAfter", None)


def _record_draw_applied(event, after):
    """NUM-B2: record on the staged event whether the swing's draw (NUM-B,
    BQ1) landed on the owner's sheet, by the guard apply_resolution uses. The
    narrator states a draw only when it did."""
    hands = event.get("hands")
    draw = hands.get("draw") if isinstance(hands, dict) else None
    if not isinstance(draw, dict):
        return
    sheet = (after or {}).get(hands.get("owner"))
    rows = sheet.get("equipment") if isinstance(sheet, dict) else None
    index = draw.get("index")
    draw["applied"] = bool(
        isinstance(rows, list) and type(index) is int and 0 <= index < len(rows)
        and isinstance(rows[index], dict) and rows[index].get("item_name") == draw.get("item_name")
        and rows[index].get("equipped") is True
    )


def turn_slots_passed(encounter, pending_turn, ends_round):
    """#1914: the initiative slots this window passes, in turn order.

    The walk the claim makes (combat_state._skipped_actor_ids_through_window):
    from ``turnCursor``, modular over ``initiativeOrder``, every slot not yet in
    ``actedThisRound``. It stops after the last claimed actor unless the window
    ends the round (#1919's ``round_ends``), when it takes every such slot to
    the round's end; a clock-only window (no claimed actor) always does. A slot
    is passed whether its creature acts, is skipped, is down, fled or is gone.
    """
    state = encounter.get("combatState") or {}
    order = list(state.get("initiativeOrder") or [])
    if not order:
        return []
    acted = set(state.get("actedThisRound") or [])
    claimed = list(pending_turn.get("actorIds") or [])
    last = claimed[-1] if claimed else None
    cursor = state.get("turnCursor") if type(state.get("turnCursor")) is int else 0
    slots = []
    for offset in range(len(order)):
        slot_id = order[(cursor + offset) % len(order)]
        if slot_id in acted:
            continue
        slots.append(slot_id)
        if slot_id == last and not ends_round:
            break
    return slots


def _slot_turn_ticks(encounter, characters, slot_id, created_by_event=None):
    """#1914: the end_of_turn ticks of one slot's holder (none for a gone row)."""
    creature = combatant_by_id(encounter, slot_id)
    if creature is None:
        return []
    owner = creature.get("name") if creature.get("type") in ("player", "npc") else None
    return plan_effect_ticks(
        characters,
        "end_of_turn",
        encounter=encounter,
        holder={"owner": owner, "combatantId": slot_id},
        created_by_event=created_by_event,
    )


def _apply_turn_ticks(encounter, characters, ticks, event_id, actor_id):
    """#1914: apply turn-end ticks in staging through apply_resolution (a
    tick-only resolution, the stand-up's pattern), so the projection refresh
    (row flags and conditions) runs before the next actor resolves."""
    if not ticks:
        return encounter, characters
    return apply_resolution(
        encounter,
        characters,
        {"event": {"eventId": event_id, "actorId": actor_id, "outcome": {"targets": []},
                   "rolls": [], "resources": [], "effects": [], "effectTicks": deepcopy(ticks)},
         "charDeltas": {}, "creatureDeltas": {}, "effectOps": [], "violations": []},
    )


def standoff_held(encounter, characters=None):
    """#1894 K-b: who holds the fight still, one entry per living targetable
    combatant in the initiative order, or None when no one is held by a stated
    condition alone (an effect-only hold keeps today's pause). A party member
    the DM confirmed held (D-1894-5 A) counts as stated: read from its own
    effect's id and sourceEncounterId on its sheet, never from a name."""
    from core.combat.sleeper import held_seat

    state = encounter.get("combatState") or {}
    held, stated = [], False
    for combatant_id in state.get("initiativeOrder") or []:
        creature = combatant_by_id(encounter, combatant_id)
        if not is_combatant_targetable(creature):
            continue
        if not incapacitated(creature):
            return None
        sheet = (characters or {}).get(creature.get("name")) if creature.get("type") in ("player", "npc") else None
        if stated_only(creature):
            stated = True
            condition = stated_incapacitation(creature)
        elif held_seat(sheet, creature, encounter):
            stated = True
            condition = stated_incapacitation(creature) or "held"
        else:
            condition = "effect"
        held.append({"combatantId": combatant_id, "name": creature.get("name"), "condition": condition})
    return held if stated and held else None


def _can_act_next_round(encounter):
    """#1894 K-b: whether a targetable combatant in the initiative order is
    turn-eligible (it acted already this round, or a window would have it)."""
    state = encounter.get("combatState") or {}
    return any(
        is_turn_eligible(combatant_by_id(encounter, combatant_id))
        for combatant_id in state.get("initiativeOrder") or []
    )


def _standoff_event(encounter, characters, pending_turn, state):
    """#1894 K-b: nobody on either side can act, no timed effect can advance,
    and someone is held by a stated condition: one provider-free event that
    ends the fight as a standoff (the commit writes completion.endedBy). No
    mutation. None when the hold is effects only."""
    held = standoff_held(encounter, characters)
    if held is None:
        return None
    parts = [
        "%s is %s" % (item["name"], item["condition"]) if item["condition"] != "effect"
        else "%s is held by an effect" % item["name"]
        for item in held
    ]
    event = {
        "eventId": make_event_id(
            encounter.get("encounterId", "encounter"),
            pending_turn.get("round", state.get("round", 1)),
            pending_turn.get("turnId"),
            0,
        ),
        "actorId": "combat-clock",
        "stateVersion": state.get("revision"),
        "intent": {"action": "endStandoff"},
        "outcome": {
            "kind": "standoff",
            "description": "Nobody on either side can act (%s); the fight ends in a standoff." % "; ".join(parts),
            "held": held,
            "targets": [],
        },
        "resources": [],
        "effects": [],
        "effectTicks": [],
    }
    resolution = {"event": event, "charDeltas": {}, "creatureDeltas": {}, "effectOps": [], "violations": []}
    next_encounter, next_characters = apply_resolution(encounter, characters, resolution)
    _record_character_state_after(event, characters, next_characters)
    problems = validate_event(event)
    if problems:
        raise CombatIntentError("; ".join(problems), "combat-clock", {"violations": problems})
    return [event], next_encounter, next_characters


def resolve_effect_clock_window(encounter, characters, pending_turn):
    """Build one provider-free event when no living combatant can act."""
    if not isinstance(pending_turn, dict) or pending_turn.get("clockOnly") is not True:
        raise CombatIntentError("A persisted clock-only turn is required")
    state = encounter.get("combatState") or {}
    if pending_turn.get("baseRevision") != state.get("revision"):
        raise CombatIntentError("Effect-clock turn no longer matches combat revision")
    # #1914: the clock window passes every remaining slot (it ends the round),
    # downed holders included; their turn-end ticks lead, in slot order.
    turn_ticks = []
    for slot_id in turn_slots_passed(encounter, pending_turn, ends_round=True):
        turn_ticks.extend(_slot_turn_ticks(encounter, characters, slot_id))
    ticks = turn_ticks + plan_effect_ticks(
        characters,
        "end_of_round",
        encounter=encounter,
        created_in_round=pending_turn.get("round", state.get("round", 1)),
    )
    if not ticks:
        # If every timed effect was created during this same round, the first
        # boundary must advance without decrementing it. Rejecting that legal
        # zero-tick boundary would permanently pause a fight immediately after
        # a control effect landed. With no end-of-round candidate at all, keep
        # the existing stable pause rather than spinning on an indefinite
        # incapacitation. #1914: a turn-anchored effect is a candidate too.
        future_ticks = plan_effect_ticks(
            characters,
            "end_of_round",
            encounter=encounter,
        ) or plan_effect_ticks(
            characters,
            "end_of_turn",
            encounter=encounter,
        )
        # #1894 K-b: someone who already acted this round and can act again
        # (the rest held, a stated hold among them) needs only the round to
        # turn: advance the boundary with no ticks, as above.
        if not future_ticks and not _can_act_next_round(encounter):
            standoff = _standoff_event(encounter, characters, pending_turn, state)
            if standoff is not None:
                return standoff
            raise CombatIntentError(
                "All living combatants are incapacitated, but no timed effect can advance"
            )
    event = {
        "eventId": make_event_id(
            encounter.get("encounterId", "encounter"),
            pending_turn.get("round", state.get("round", 1)),
            pending_turn.get("turnId"),
            0,
        ),
        "actorId": "combat-clock",
        "stateVersion": state.get("revision"),
        "intent": {"action": "advanceEffectClock"},
        "outcome": {
            "kind": "effectClock",
            "description": (
                "Every living combatant is temporarily unable to act; "
                + (
                    "timed effects advance to the next round."
                    if ticks
                    else "the round ends without shortening effects created this round."
                )
            ),
            "targets": [],
        },
        "resources": [],
        "effects": [],
        "effectTicks": ticks,
    }
    resolution = {
        "event": event,
        "charDeltas": {},
        "creatureDeltas": {},
        "effectOps": [],
        "violations": [],
    }
    next_encounter, next_characters = apply_resolution(
        encounter,
        characters,
        resolution,
    )
    _record_character_state_after(event, characters, next_characters)
    problems = validate_event(event)
    if problems:
        raise CombatIntentError(
            "; ".join(problems),
            "combat-clock",
            {"violations": problems},
        )
    return [event], next_encounter, next_characters


def _raise_bonus_problem(sheet, bonus, actor_id, problem, controller, owner=None):
    """The typed correction for a bonusAction that cannot be ruled as given.
    Only the player is asked for another choice when an item is not there
    (#968); for anybody else the planner reads the problem and plans again."""
    if problem:
        from core.combat.bonus_actions import item_bonus_refusal
        refusal = item_bonus_refusal(sheet, bonus, owner) if controller == "human" else None
        extra = {"playerResourceRefusal": [refusal]} if refusal else {}
        raise CombatIntentError(
            problem,
            actor_id,
            {"violations": [problem], "bonusActionNames": available_bonus_action_names(sheet),
             "bonusActionProblem": problem, "bonusActionNameRefused": bonus_name_refused(sheet, bonus),
             "bonusActionOptions": bonus_action_options(sheet, bonus), "retryable": True, **extra},
        )


def _resolve_off_hand(encounter, characters, actor, controller, bonus, event_id, roll_source, phase, sneak_used=False):
    """R3: the Off-hand Attack, after the Action (SRD Light: "later on the
    same turn"). A target already down is not attacked (nothing is spent). The
    player's swing is scored by code from the faces of its completed roll phase;
    with none yet, CombatBonusAttackRollRequired asks for them. Another actor's
    swing is rolled by code. The row's damage leaves out the ability modifier
    unless the Two-Weapon Fighting style keeps it. Returns (record, encounter,
    characters)."""
    from core.nql import hands

    actor_id = actor.get("combatantId")
    record = {"featureName": OFF_HAND_ATTACK, "ability": bonus.get("ability"), "targetId": bonus.get("targetId"),
              "description": str(bonus.get("description") or OFF_HAND_ATTACK), "order": "afterAction",
              "outcome": {"targets": []}, "resources": []}
    target = combatant_by_id(encounter, bonus.get("targetId"))
    if target is None or not is_combatant_targetable(target) or int(target.get("currentHitPoints", 0) or 0) <= 0:
        record["notTaken"] = "targetDown"
        return record, encounter, characters
    sheet = (characters or {}).get(actor.get("name"))
    if controller == "actor_agent":
        rejection = attack_target_rejection(
            encounter, characters, combatant_by_id(encounter, actor_id) or actor,
            {"action": "attack", "targetId": target["combatantId"]}, strict=True,
        )
        _raise_bonus_problem(sheet, bonus, actor_id, rejection["reason"] if rejection is not None else None, controller)
    # K1 (F2, F6): the weapon is the row bonusAction.abilityRow names in the
    # actor's own list, resolved on the unadjusted sheet; a miss is retryable.
    ref = bonus.get("abilityRow")
    weapon = attack_row(sheet, ref, actor_id)
    if weapon is None:
        problem = ("the Off-hand Attack's bonusAction.abilityRow %s names no attack row of this actor; give the "
                   "other Light weapon's listed rowRef" % json_ref(ref))
        raise CombatIntentError(problem, actor_id, {"violations": [problem], "retryable": True})
    record["ability"] = weapon.get("name")
    if controller == "human" and not (isinstance(phase, dict) and phase.get("ready") is True):
        raise CombatBonusAttackRollRequired(
            actor_id, {"ability": weapon.get("name"), "abilityRow": deepcopy(ref), "targetId": bonus.get("targetId"),
                       "sneakAttackUsed": sneak_used})
    rows = hands.light_melee_rows(sheet)
    row = (rows or {}).get(weapon.get("name"))
    if row is None:
        problem = "the Off-hand Attack's weapon is no longer a Light melee weapon in hand"
        raise CombatIntentError(problem, actor_id, {"violations": [problem]})
    rule = off_hand_damage_rule(sheet, row)
    scoring = dict(characters)
    if rule["removed"]:
        # F3: the scoring copy's row at the same position is lowered in place,
        # so the position still names it.
        scoring[actor.get("name")] = adjusted = deepcopy(sheet)
        entry = attack_row(adjusted, ref, actor_id)
        entry["damageBonus"] = int(entry.get("damageBonus", 0) or 0) - rule["removed"]
    sub = {"actorId": actor_id, "action": "attack", "ability": weapon.get("name"), "abilityRow": deepcopy(ref),
           "targetId": bonus.get("targetId"), "description": record["description"]}
    if controller == "human":
        resolution = resolve_player_weapon_attack(
            encounter, scoring, sub, phase, "%s-B" % event_id, roll_source, sneak_used=sneak_used)
    else:
        resolution = resolve_intent(encounter, scoring, sub, roll_source, "%s-B" % event_id, sneak_used=sneak_used)
    if resolution.get("violations"):
        feedback = {"violations": ["bonusAction: %s" % v for v in resolution["violations"]], "retryable": True}
        raise CombatIntentError("; ".join(feedback["violations"]), actor_id, feedback)
    event = resolution["event"]
    problems = validate_event(event)
    if problems:
        raise CombatIntentError("; ".join(problems), actor_id, {"violations": problems})
    next_encounter, next_characters = apply_resolution(encounter, characters, resolution)
    record["outcome"] = deepcopy(event.get("outcome") or {"targets": []})
    record["rolls"] = deepcopy(event.get("rolls") or [])
    record["damageRule"] = rule
    return record, next_encounter, next_characters


def _resolve_bonus_action(encounter, characters, actor, controller, intent, bonus, event_id, roll_source,
                          clamp_feature_heals=False, durable_owners=None):
    """R2: the actor's typed Bonus Action, resolved and applied before its
    Action (owner: bonus action first). Returns (record, encounter,
    characters); the record rides on the actor's one event."""
    actor_id = actor.get("combatantId")
    sheet = (characters or {}).get(actor.get("name"))
    owner = item_bonus_owner(encounter, characters, actor, bonus)
    problem = bonus_action_problem(
        sheet, bonus, encounter=encounter, actor_id=actor_id, controller=controller, owner=owner
    )
    _raise_bonus_problem(sheet, bonus, actor_id, problem, controller, owner)
    if "item" in bonus:
        from core.combat.bonus_actions import resolve_item_bonus
        from core.nql.apply import EngineUnavailable
        try:
            return resolve_item_bonus(encounter, characters, actor, intent, bonus, event_id)
        except (ValueError, EngineUnavailable) as error:
            raise CombatIntentError(str(error), actor_id, {"retryable": True}) from error
    sub = bonus_subintent(intent, bonus, actor.get("name"))
    sub["stateVersion"] = intent.get("stateVersion")
    resolution = resolve_adjudicated(
        encounter,
        characters,
        sub,
        roll_source,
        "%s-B" % event_id,
        clamp_feature_heals=clamp_feature_heals,
    )
    if resolution.get("violations"):
        feedback = {"violations": ["bonusAction: %s" % v for v in resolution["violations"]], "retryable": True}
        if controller == "human" and resolution.get("resourceRefusals"):
            # #671 / T5: the player's feature use has none left; the player keeps the choice.
            feedback["playerResourceRefusal"] = deepcopy(resolution["resourceRefusals"])
        if resolution.get("featureHealLimits"):
            feedback["featureHealLimits"] = deepcopy(resolution["featureHealLimits"])
            feedback["featureHealPlayer"] = controller == "human"
        raise CombatIntentError("; ".join(feedback["violations"]), actor_id, feedback)
    problems = validate_event(resolution.get("event"))
    if problems:
        raise CombatIntentError("; ".join(problems), actor_id, {"violations": problems})
    next_encounter, next_characters = apply_resolution(encounter, characters, resolution,
                                                       concentration_owners=durable_owners)
    return bonus_record(bonus, resolution["event"]), next_encounter, next_characters


def resolve_claimed_window(encounter, characters, pending_turn, batch, roll_source, clamp_feature_heals=False,
                           drop_removals_for=(), durable_owners=frozenset(), world_focus=None,
                           *, companion_ids=frozenset(), spell_rolls_due=None):
    """Resolve a provider batch sequentially and return staged events.

    The batch must contain one ordered intent per claimed actor. Actors
    defeated by an earlier event still consume their matching intent, but no
    event is resolved for them. Every still-eligible actor produces one event.
    ``mode='known'`` uses the deterministic weapon/stance resolver;
    ``mode='adjudicated'`` uses the bounded general outcome contract.
    ``clamp_feature_heals`` (#669): the batch is a correction of a feature heal
    over its typed limit; a heal still over it is clamped and journaled.
    ``durable_owners`` (#145): the names whose sheets are character files the
    commit writes; only they give or receive a ``handOver``.
    ``spell_rolls_due``: {actorId: "correct" | "ask"} for the player's cast of
    a spell attack that states no outcome before its d20 is rolled.
    """
    spell_rolls_due = spell_rolls_due or {}
    if not isinstance(pending_turn, dict):
        raise CombatIntentError("A persisted pending turn is required")
    state = encounter.get("combatState") or {}
    revision = state.get("revision")
    if pending_turn.get("baseRevision") != revision:
        raise CombatIntentError("Pending turn no longer matches combat revision")
    intents = _ordered_intents(batch, revision)

    next_encounter = deepcopy(encounter)
    next_characters = deepcopy(characters or {})
    events = []
    intent_index = 0
    # #1914: one walk over the initiative slots the window passes. Each slot's
    # turn-end ticks are applied at the slot's own position; a claimed actor's
    # ride its own event, every other slot's ride the next event (or the last).
    walk = turn_slots_passed(next_encounter, pending_turn, ends_round=False)
    passed = []
    carried = []
    carried_before = [None]
    waiting = []

    def carry_slot(slot_id):
        passed.append(slot_id)
        carry_ticks(slot_id)

    def carry_ticks(slot_id):
        nonlocal next_encounter, next_characters
        ticks = _slot_turn_ticks(next_encounter, next_characters, slot_id)
        if ticks:
            if not carried:
                carried_before[0] = next_characters
            next_encounter, next_characters = _apply_turn_ticks(
                next_encounter, next_characters, ticks,
                "%s-turn-end-%s" % (pending_turn.get("turnId"), slot_id), slot_id)
            carried.extend(ticks)

    def pass_slot(slot_id):
        # Somebody healed before their place has their turn still to come: the
        # turn-end ticks wait for it. Who cannot act as their place comes (held)
        # has had it.
        if slot_id in woken_before_their_turn(encounter, next_encounter, pending_turn):
            waiting.append(slot_id)
        else:
            carry_slot(slot_id)

    def pass_slots_before(actor_id):
        if actor_id not in walk:
            return
        while walk[0] != actor_id:
            pass_slot(walk.pop(0))
        walk.pop(0)
        passed.append(actor_id)

    def ride_event(event, actor_id, created_by_event, before):
        """The carried ticks and this actor's own turn-end ticks ride its event."""
        nonlocal next_encounter, next_characters
        own = _slot_turn_ticks(next_encounter, next_characters, actor_id, created_by_event)
        if not carried and not own:
            return
        start = carried_before[0] if carried else before
        if own:
            next_encounter, next_characters = _apply_turn_ticks(
                next_encounter, next_characters, own, "%s-turn-end" % event["eventId"], actor_id)
        event["effectTicks"] = list(event.get("effectTicks") or []) + carried + own
        del carried[:]
        _record_character_state_after(event, start, next_characters)
        problems = validate_event(event)
        if problems:
            raise CombatIntentError("; ".join(problems), actor_id, {"violations": problems})

    for sequence, actor_id in enumerate(pending_turn.get("actorIds") or [], start=1):
        intent = _intent_for_actor(intents, intent_index, actor_id)
        intent_index += 1
        pass_slots_before(actor_id)
        actor = combatant_by_id(next_encounter, actor_id)
        if not actor:
            continue
        if not is_turn_eligible(actor):
            # A living actor can become incapacitated from an earlier event in
            # this same ordered batch. Persist an explicit no-mutation event so
            # staging can prove the claimed initiative position was consumed,
            # narration can explain the skipped action, and any end-of-round
            # ticks attach to a durable event. Defeated actors remain omitted.
            if (
                is_combatant_targetable(actor)
                and incapacitated(actor)
            ):
                # #1894: a stated condition gets its own reason, kind and name;
                # the effect case is byte-equal to before.
                stated_name = stated_incapacitation(actor) if stated_only(actor) else None
                skipped_event = {
                    "eventId": make_event_id(
                        next_encounter.get("encounterId", "encounter"),
                        pending_turn.get("round", state.get("round", 1)),
                        pending_turn.get("turnId"),
                        sequence,
                    ),
                    "actorId": actor_id,
                    "stateVersion": revision,
                    "intent": {
                        "action": "skipTurn",
                        "reason": "statedIncapacitation" if stated_name else "effectIncapacitated",
                    },
                    "outcome": {
                        "kind": "skipped",
                        "description": (
                            "%s is %s and cannot act." % (actor.get("name", "The combatant"), stated_name)
                            if stated_name else
                            "%s is incapacitated and cannot act." % actor.get("name", "The combatant")
                        ),
                        "targets": [],
                    },
                    "resources": [],
                    "effects": [],
                    "normalizations": [
                        {
                            "kind": "actorStatedIncapacitated" if stated_name
                            else "actorIncapacitatedEarlierInBatch",
                            "actorId": actor_id,
                        }
                    ],
                }
                end_dodge(skipped_event, actor)
                skipped_problems = validate_event(skipped_event)
                if skipped_problems:
                    raise CombatIntentError(
                        "; ".join(skipped_problems),
                        actor_id,
                        {"violations": skipped_problems},
                    )
                ride_event(skipped_event, actor_id, None, next_characters)
                events.append(skipped_event)
            else:
                # #1914: an actor dropped or fled earlier in the batch has no
                # event; its turn still ends, so its ticks ride the next event.
                carry_ticks(actor_id)
            continue
        # #1889: a Prone actor stands at the start of its own turn, before its
        # intent is checked or resolved, so its own swing and every later
        # actor of the window see it standing. The ops are applied here once
        # and ride at the head of this actor's own event (below), which the
        # commit and a crash replay apply like any effect op.
        stood = stand_up_ops(next_encounter, next_characters, actor)
        if stood:
            stand_id = make_event_id(
                next_encounter.get("encounterId", "encounter"),
                pending_turn.get("round", state.get("round", 1)),
                pending_turn.get("turnId"),
                sequence,
            )
            next_encounter, next_characters = apply_resolution(
                next_encounter,
                next_characters,
                {"event": {"eventId": stand_id, "actorId": actor_id, "outcome": {"targets": []},
                           "rolls": [], "resources": [], "effects": deepcopy(stood)},
                 "charDeltas": {}, "creatureDeltas": {}, "effectOps": deepcopy(stood), "violations": []},
            )
        intent, stale_target_normalization = _recover_stale_known_target(
            encounter,
            next_encounter,
            characters,
            actor,
            intent,
        )
        if stale_target_normalization is None and combat_provenance(encounter) == "typed":
            intent, stale_target_normalization = _defend_for_fled_target(
                next_encounter, actor, intent
            )
        intent["stateVersion"] = revision
        if stale_target_normalization is None:
            intent, stale_target_normalization = _spare_waiting_hero(
                next_encounter, next_characters, pending_turn, passed, events, actor, intent
            )
        mode = intent.get("mode", "known")
        controller = resolve_creature_controller(
            actor,
            next_encounter.get("combatState"),
        )
        if controller == "human" and mode != "adjudicated":
            raise CombatIntentError(
                "Player actions must be adjudicated from the submitted action and player-provided rolls",
                actor_id,
            )
        if controller == "human" and intent.get("requiresPlayerInput"):
            raise CombatPlayerInputRequired(
                "The player's turn needs additional input",
                actor_id,
                {"request": deepcopy(intent.get("requiresPlayerInput"))},
            )
        if controller != "human" and intent.get("requiresPlayerInput"):
            # Only the human's actor can answer a roll request. An NPC intent
            # that carries one would otherwise commit its declared values
            # (a heal of 0) while still spending the resource. Send it back
            # as a correction: the model rolls the NPC's dice in the ruling.
            raise CombatIntentError(
                "%s is not the player: requiresPlayerInput cannot be answered "
                "for an NPC or enemy. Remove it and supply the final hpDelta, "
                "resources, and effects for this action, rolling its dice in "
                "the ruling." % (actor.get("name") or actor_id),
                actor_id,
                {"retryable": True},
            )
        valid, rejection = validate_intent(
            next_encounter,
            next_characters,
            intent,
            strict=mode == "known",
        )
        if not valid:
            raise CombatIntentError(
                rejection.get("reason", "Intent rejected"),
                actor_id,
                dict(rejection),
            )

        event_id = make_event_id(
            next_encounter.get("encounterId", "encounter"),
            pending_turn.get("round", state.get("round", 1)),
            pending_turn.get("turnId"),
            sequence,
        )
        intent.pop("mode", None)
        before_characters = next_characters
        bonus = intent.pop("bonusAction", None)
        bonus_done = None
        bonus_spend_dropped = []
        off_hand = isinstance(bonus, dict) and bonus.get("featureName") == OFF_HAND_ATTACK
        if off_hand:
            # R3: checked now against the Action; resolved after it.
            off_sheet = (next_characters or {}).get(actor.get("name"))
            problem = bonus_action_problem(
                off_sheet, bonus, intent=intent, encounter=next_encounter, controller=controller
            )
            _raise_bonus_problem(off_sheet, bonus, actor_id, problem, controller)
        elif bonus is not None:
            bonus_done, next_encounter, next_characters = _resolve_bonus_action(
                next_encounter, next_characters, actor, controller, intent, bonus, event_id,
                roll_source, clamp_feature_heals, durable_owners,
            )
            # The bonus action's own use, listed again on the Action, is the
            # same spend: it is not taken twice.
            bonus_spend_dropped = drop_bonus_spend(intent, bonus_done, actor.get("name"), (combatant_by_id(
                next_encounter, bonus.get("targetId")) or {}).get("name"))
        hand_over = intent.pop("handOver", None)
        hand_over_done = None
        if hand_over is not None:
            # #145: the actor's hand-over, after its Bonus Action and before
            # its Action; the engine moves the item here, and only here.
            try:
                hand_over_done, next_characters = stage_hand_over(
                    next_encounter, next_characters, actor, hand_over, event_id, durable_owners,
                    player=controller == "human",
                )
            except HandOverRefused as refused:
                feedback = {"violations": ["handOver: %s" % refused], "retryable": True}
                if refused.refusal is not None:
                    feedback["playerResourceRefusal"] = [refused.refusal]
                raise CombatIntentError(feedback["violations"][0], actor_id, feedback) from refused
        replacement = None
        weapon_attack = pending_turn.get("weaponAttack")
        if world_focus is not None and mode == "adjudicated" and weapon_attack is None:
            from core.combat import world_concentration

            replacement = world_concentration.prepare(next_encounter, next_characters, actor, intent, world_focus)
            if replacement is not None:
                next_encounter, next_characters = replacement[:2]
        projected = bonus_done is not None or hand_over_done is not None or replacement is not None
        if projected and controller == "actor_agent" and intent.get("action") == "attack":
            rejection = attack_target_rejection(
                next_encounter, next_characters, combatant_by_id(next_encounter, actor_id) or actor,
                intent, strict=mode == "known",
            )
            if rejection is not None:
                raise CombatIntentError(rejection["reason"], actor_id, dict(rejection))
        off_hand_phase = None
        if (
            isinstance(weapon_attack, dict)
            and weapon_attack.get("bonusAttack") is True
            and weapon_attack.get("actorId") == actor_id
        ):
            # R3: the open phase is the Off-hand Attack's; the Action's own
            # code-scored swing (if any) rides on it, already complete.
            off_hand_phase = weapon_attack
            weapon_attack = weapon_attack.get("mainSwing")
        no_outcome = None
        if (
            isinstance(weapon_attack, dict)
            and weapon_attack.get("ready") is True
            and weapon_attack.get("actorId") == actor_id
        ):
            # Item 3: the player's swing, scored by code from the faces the
            # completed roll phase holds (never from a model-written field);
            # #672: a recorded spell attack, the same way; #723: a recorded
            # save spell, save first; #652: an auto-hit spell, at its damage.
            if isinstance(weapon_attack.get("spell"), dict) and weapon_attack["spell"].get("type") == "save":
                resolution = resolve_player_spell_save(
                    next_encounter,
                    next_characters,
                    intent,
                    weapon_attack,
                    event_id,
                    roll_source,
                )
            elif isinstance(weapon_attack.get("spell"), dict) and weapon_attack["spell"].get("type") == "auto_hit":
                resolution = resolve_player_spell_auto_hit(
                    next_encounter,
                    next_characters,
                    intent,
                    weapon_attack,
                    event_id,
                    roll_source,
                )
            elif isinstance(weapon_attack.get("spell"), dict):
                resolution = resolve_player_spell_attack(
                    next_encounter,
                    next_characters,
                    intent,
                    weapon_attack,
                    event_id,
                    roll_source,
                )
            else:
                resolution = resolve_player_weapon_attack(
                    next_encounter,
                    next_characters,
                    intent,
                    weapon_attack,
                    event_id,
                    roll_source,
                )
        elif intent.get("action") in ("flee", "yield"):
            # Leaving the fight is the same act in either mode (#466): a
            # player's flee/yield arrives adjudicated and must not be dropped.
            resolution = resolve_intent(
                next_encounter,
                next_characters,
                intent,
                roll_source,
                event_id,
            )
        elif mode == "known":
            resolution = resolve_intent(
                next_encounter,
                next_characters,
                intent,
                roll_source,
                event_id,
            )
        elif mode == "adjudicated" and (own_spell := own_spell_attack(next_encounter, next_characters, intent)):
            resolution = resolve_own_spell_attack(
                next_encounter, next_characters, *own_spell, event_id, roll_source)
        elif mode == "adjudicated":
            target = combatant_by_id(next_encounter, intent.get("targetId"))
            from core.ai.srd_roll_contracts import is_spell_attack

            casts = controller != "human" and is_spell_attack(intent, on_cast=True)
            attacks = intent.get("action") == "attack" or casts
            if (
                attacks
                and target is not None
                and target.get("combatantId") != actor_id
                and (_states_no_hit_points(intent) if casts
                     else not intent.get("targets") and not intent.get("effects"))
            ):
                # #839: a companion's or enemy's attack with no outcome spent
                # an arrow, rolled nothing and left the narrator guessing.
                # D-HC-2: the same check for the player's attack, whose ruling
                # states hit or miss from the player's rolls, or asks for the
                # next one. The player's typed refusals (charge, resource,
                # feature heal) are raised first, below: a shot with an empty
                # quiver gets the engine's refusal, not a request for an outcome.
                if controller == "human":
                    remedy = PLAYER_OUTCOME_REMEDY
                else:
                    remedy = (
                        "Declare it with mode 'known', the listed weapon/action row's rowRef as "
                        "abilityRow and its name as ability so code rolls it, or roll it in the "
                        "ruling and give targets "
                        "[{combatantId, hpDelta}] (hpDelta 0 on a miss)."
                    )
                no_outcome = CombatIntentError(
                    "%s's attack on %s states no outcome. %s"
                    % (actor.get("name") or actor_id, target.get("name") or target.get("combatantId"), remedy),
                    actor_id,
                    {"retryable": True, **({"castRefused": "noOutcome"} if intent.get("action") == "cast" else {})},
                )
                if controller != "human":
                    raise no_outcome
            elif (
                attacks
                and not intent.get("targetId")
                and not intent.get("targets")
                and not intent.get("effects")
                and intent.get("resources")
            ):
                # #1636: an attack with no target, no outcome and a spend (an
                # arrow) spent it on nothing. Returned as #839's is, in the
                # same order for the player (after the typed refusals).
                kinds = sorted({str(r.get("kind")) for r in intent["resources"] if isinstance(r, dict)})
                no_outcome = CombatIntentError(
                    "%s's attack names no listed target but spends %s. Give targetId of a listed "
                    "combatant and the outcome, or drop the spend."
                    % (actor.get("name") or actor_id, ", ".join(kinds) or "a resource"),
                    actor_id,
                    {"retryable": True},
                )
                if controller != "human":
                    raise no_outcome
            resolution = resolve_adjudicated(
                next_encounter,
                next_characters,
                intent,
                roll_source,
                event_id,
                clamp_feature_heals=clamp_feature_heals,
                # #725: this actor's refused remove op was re-ruled once.
                drop_refused_removals=actor_id in drop_removals_for,
                # A mark cast this turn is news to the planner: the damage it
                # states for a spell keeps its own dice, as before.
                riders=[] if bonus_done and bonus_done.get("effects") and intent.get("action") == "cast" else None,
            )
        else:
            raise CombatIntentError("Unknown intent mode %r" % mode, actor_id)

        if resolution.get("weaponRequest") and controller == "human":
            raise CombatPlayerInputRequired("The player's turn needs additional input", actor_id,
                                            resolution["weaponRequest"])
        if stale_target_normalization:
            resolution["event"].setdefault("normalizations", []).append(
                stale_target_normalization
            )
        for draw in pending_turn.get("rechargeRolls") or []:
            # MS-b: the claim's recharge draws ride on the actor's own event so
            # the narrator and the log can state them.
            if isinstance(draw, dict) and draw.get("actorId") == actor_id:
                resolution["event"].setdefault("rechargeRolls", []).append(deepcopy(draw))
        # Item 2: the actor's own turn ends its earlier Dodge; the typed
        # dodge action (either mode) starts a new one. defend stays empty.
        end_dodge(resolution["event"], actor, resolution)
        if intent.get("action") == "dodge":
            stage_dodge(next_encounter, resolution)

        if controller == "human" and resolution.get("chargeRefusals"):
            # H3b: the player chose to use an item that cannot pay for it.
            # The player keeps agency: the DM narrates the failed use and
            # asks for another action; the round does not fire. The
            # orchestrator pauses for the player if the correction does not.
            refusals = deepcopy(resolution["chargeRefusals"])
            raise CombatIntentError(
                "; ".join(resolution["violations"]),
                actor_id,
                {"violations": list(resolution["violations"]),
                 "playerChargeRefusal": refusals, "retryable": True},
            )
        if controller == "human" and resolution.get("resourceRefusals"):
            # #671: the player's spell slot or feature use has none left. The
            # player keeps agency, as H3b: the correction asks the player.
            raise CombatIntentError(
                "; ".join(resolution["violations"]),
                actor_id,
                {"violations": list(resolution["violations"]),
                 "playerResourceRefusal": deepcopy(resolution["resourceRefusals"]), "retryable": True},
            )
        if controller == "human" and resolution.get("featureHealUnspent"):
            # #669: the corrected batch still spends the player's feature on
            # a heal that restores nothing. Nothing is committed; the
            # orchestrator pauses for the player's choice.
            raise CombatIntentError(
                "feature heal limit: the corrected intent still restores nothing",
                actor_id,
                {"violations": ["feature heal limit: the corrected intent still restores nothing"],
                 "featureHealLimits": deepcopy(resolution["featureHealUnspent"]),
                 "featureHealPlayer": True, "retryable": True},
            )
        if no_outcome is not None:
            raise no_outcome
        if resolution.get("violations"):
            feedback = {"violations": list(resolution["violations"])}
            if resolution.get("weaponRowAmbiguous"):
                feedback.update(resolution["weaponRowAmbiguous"])
            if resolution.get("featureHealLimits"):
                # #669: the typed limits the correction names; a player's
                # actor keeps the choice (the orchestrator pauses for it).
                feedback["featureHealLimits"] = deepcopy(resolution["featureHealLimits"])
                feedback["featureHealPlayer"] = controller == "human"
                feedback["retryable"] = True
            if resolution.get("removalRefusals"):
                # #725: the typed removal refusals the correction names.
                feedback["removalRefusals"] = deepcopy(resolution["removalRefusals"])
            raise CombatIntentError(
                "; ".join(resolution["violations"]),
                actor_id,
                feedback,
            )
        if hand_over_done is not None:
            resolution["event"]["handOver"] = hand_over_done
        if bonus_done is not None:
            resolution["event"]["bonusAction"] = bonus_done
            if bonus_spend_dropped:
                resolution["event"].setdefault("normalizations", []).append(
                    {"kind": "bonusActionSpendNotRepeated", "actorId": actor_id,
                     "resources": deepcopy(bonus_spend_dropped)})
        event_problems = validate_event(resolution.get("event"))
        if event_problems:
            raise CombatIntentError(
                "; ".join(event_problems),
                actor_id,
                {"violations": event_problems},
            )
        # After every refusal above: a cast the engine turns down is never rolled for.
        if spell_rolls_due.get(actor_id) == "correct":
            raise CombatSpellRollDue(
                "%s's attack on %s states no outcome. No attack roll has been made yet: ask for the d20 first. %s"
                % (actor.get("name") or actor_id,
                   combatant_by_id(next_encounter, intent["targetId"]).get("name") or intent["targetId"],
                   PLAYER_OUTCOME_REMEDY),
                actor_id,
                {"retryable": True},
            )
        if spell_rolls_due.get(actor_id) == "ask":
            # The player's line comes from the typed fields (_request_text).
            raise CombatPlayerInputRequired(
                "The player's turn needs additional input", actor_id,
                {"request": {"kind": "roll", "phase": "attack", "die": "1d20",
                             "spellName": intent.get("ability") or intent.get("spellName")}},
            )
        next_encounter, next_characters = apply_resolution(
            next_encounter,
            next_characters,
            resolution,
            concentration_owners=durable_owners,
        )
        _record_draw_applied(resolution["event"], next_characters)
        if replacement is not None:
            world_focus["casts"].append({"eventId": event_id, "proof": replacement[2]})
            world_focus["outside"].update(replacement[3])
            world_concentration.reconcile_new_pointer(next_encounter, next_characters, actor_id, event_id)
        if off_hand:
            resolution["event"]["bonusAction"], next_encounter, next_characters = _resolve_off_hand(
                next_encounter, next_characters, actor, controller, bonus, event_id, roll_source, off_hand_phase,
                sneak_used="sneakAttack" in resolution["event"]["outcome"],
            )
        # #1900 C4: a sleeper this event damaged and left above 0 wakes in the
        # same commit (the remove op is on the event, so the commit replay
        # wakes it too); C6 then restores its status before the snapshot.
        next_encounter, next_characters = _wake_struck_sleepers(
            resolution["event"], next_encounter, next_characters
        )
        # #1806: after the Off-hand Attack, or this snapshot writes over its
        # damage at commit and a replay matches neither staged value.
        _record_character_state_after(
            resolution["event"],
            before_characters,
            next_characters,
        )
        if bonus_done is not None and bonus_done.get("effects"):
            # A spell cast as the Bonus Action: its effects (and what they
            # replaced) lead the event's own, so commit and recovery apply them.
            for key in ("normalizations", "effects"):
                resolution["event"][key] = bonus_done.pop(key, []) + list(resolution["event"].get(key) or [])
        if stood:
            # #1889: after this actor's own resolution is applied (an empty
            # effectOps falls back to event.effects, so not before), its
            # stand-up leads the event's effects; standUp is the fact.
            resolution["event"]["effects"] = deepcopy(stood) + list(resolution["event"].get("effects") or [])
            # headOps: how many of the effects lead as the stand-up's own, so the
            # narration reads only the actor's own ops (the ops carry no new key).
            resolution["event"]["standUp"] = {"combatantId": actor_id, "ended": ["prone"], "headOps": len(stood)}
        snapshot_problems = validate_event(resolution.get("event"))
        if snapshot_problems:
            raise CombatIntentError(
                "; ".join(snapshot_problems),
                actor_id,
                {"violations": snapshot_problems},
            )
        if controller == "human":
            # #1415: an observer the player attacked joins the fight as a
            # hostile; the record is replayed at commit (apply_staged_turn).
            for joined_id in bystanders_attacked(next_encounter, resolution["event"]):
                if join_as_hostile(next_encounter, joined_id, by=actor_id, companion_ids=companion_ids):
                    resolution["event"].setdefault("normalizations", []).append(
                        {"kind": "bystanderJoinedHostile", "combatantId": joined_id, "by": actor_id}
                    )
        # #1914: the actor's turn ends after its whole resolution; an effect its
        # own event made has not yet lasted to the end of its next turn.
        ride_event(resolution["event"], actor_id, event_id, next_characters)
        events.append(resolution["event"])

    if intent_index != len(intents):
        raise CombatIntentError("Intent batch contains actors outside the claimed window")

    state = next_encounter.get("combatState") or {}
    still_to_act = [slot_id for slot_id in woken_before_their_turn(encounter, next_encounter, pending_turn)
                    if slot_id not in passed]
    acted_after = set(state.get("actedThisRound") or []).union(
        pending_turn.get("skippedActorIds") or [],
        pending_turn.get("actorIds") or [],
    ).difference(still_to_act)
    ends_round = round_ends(next_encounter, acted_after)
    # #1914: slots the walk still holds, and, when the window ends the round,
    # every slot to the round's end; their ticks ride the last event.
    for slot_id in waiting + list(walk):
        if slot_id not in still_to_act:
            carry_slot(slot_id)
    del walk[:]
    if still_to_act and events:
        events[-1][STILL_TO_ACT] = still_to_act
    if ends_round:
        for slot_id in turn_slots_passed(next_encounter, pending_turn, ends_round=True):
            if slot_id not in passed:
                carry_slot(slot_id)
    if carried and events:
        events[-1]["effectTicks"] = list(events[-1].get("effectTicks") or []) + carried
        del carried[:]
        _record_character_state_after(events[-1], carried_before[0], next_characters)
        carried_problems = validate_event(events[-1])
        if carried_problems:
            raise CombatIntentError(
                "; ".join(carried_problems),
                events[-1].get("actorId"),
                {"violations": carried_problems},
            )
    # #1919: the commit's own round-end test (initiative members only), so an
    # observer outside the order no longer holds the round-end ticks back.
    if events and ends_round:
        effect_ticks = plan_effect_ticks(
            next_characters,
            "end_of_round",
            encounter=next_encounter,
            created_in_round=pending_turn.get("round", state.get("round", 1)),
        )
        if effect_ticks:
            # #1914: extend; the last event may already carry turn-end ticks.
            events[-1]["effectTicks"] = list(events[-1].get("effectTicks") or []) + effect_ticks
            tick_problems = validate_event(events[-1])
            if tick_problems:
                raise CombatIntentError(
                    "; ".join(tick_problems),
                    events[-1].get("actorId"),
                    {"violations": tick_problems},
                )
            before_ticks = next_characters
            next_characters = apply_effect_ticks(next_characters, effect_ticks)
            next_encounter = apply_encounter_effect_ticks(
                next_encounter,
                effect_ticks,
            )
            settle_effect_zero_status(next_encounter, before_ticks, next_characters)
            # #1900 C6: a sleeper whose wake effect the round-1 tick ended.
            restore_woken_after(before_ticks, next_characters)
            _record_character_state_after(
                events[-1],
                before_ticks,
                next_characters,
            )
            tick_snapshot_problems = validate_event(events[-1])
            if tick_snapshot_problems:
                raise CombatIntentError(
                    "; ".join(tick_snapshot_problems),
                    events[-1].get("actorId"),
                    {"violations": tick_snapshot_problems},
                )
    return events, next_encounter, next_characters
