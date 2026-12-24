# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""R2 (owner, 2026-10-16): one typed Bonus Action beside an actor's Action.

An intent may carry ``bonusAction``: a class feature the actor's sheet has
whose SRD activation is a Bonus Action. Which features those are is typed
data, ``feature_activation`` in data/srd/progression.json (the SRD sentence
and page for each); the player's words are never read. r0 resolves two of
them: Second Wind (a heal from its own use) and Cunning Action (Dash,
Disengage or Hide). The bonus action resolves before the Action, as its own
adjudicated ruling, and its outcome rides on the actor's one event.

R3 (owner, 2026-10-16): the Off-hand Attack, SRD 5.2.1 p89 Light: "When you
take the Attack action on your turn and attack with a Light weapon, you can
make one extra attack as a Bonus Action later on the same turn. That extra
attack must be made with a different Light weapon, and you don't add your
ability modifier to the extra attack's damage unless that modifier is
negative." p88, Two-Weapon Fighting (Fighting Style feat): "you can add your
ability modifier to the damage of that attack". It is listed when the sheet
holds two Light melee weapons (typed equipment rows and the catalog's Light
property) and resolves after the Action (owner: the SRD's order). Second Wind
at full hit points restores nothing and is refused, naming the other options.

A spell with a casting time of a Bonus Action whose marked target takes a die
from the caster's hits (Hex, Hunter's Mark: data/srd_damage_riders.json) is a
bonusAction too, for the player: ``type_bonus_spells`` writes its ``cast``.
So is a class feature whose use puts a lasting effect on its user (Rage:
core/effects/features.py), for any actor with a sheet: ``type_feature_starts``.
So is a spell cast right after the player's own melee hit (Divine Smite, the
same file's hitSpells): ``type_hit_spells``. Its ``cast`` waits on the open
attack roll and is paid only with a hit.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Dict, List, Optional

from core.leveling.tables import _feature_key, class_key, pool_key, tables, use_pools_at

# The bonus actions r0 resolves (owner Q3: class features only). Steady Aim
# is a Bonus Action in the SRD too, but its advantage is not resolved yet.
SECOND_WIND = "Second Wind"
R0_FEATURES = (SECOND_WIND, "Cunning Action")
CUNNING_ACTION_OPTIONS = ("dash", "disengage", "hide")
# R3: the Light property's extra attack, and the style that keeps its modifier.
OFF_HAND_ATTACK = "Off-hand Attack"
TWO_WEAPON_STYLE_FEATURE = "Fighting Style: Two-Weapon Fighting"


def bonus_cast(intent: Any) -> Optional[Dict[str, Any]]:
    """The ruling code typed as the intent's Bonus Action (a spell cast, a
    feature's start), or None."""
    bonus = intent.get("bonusAction") if isinstance(intent, dict) else None
    return bonus.get("cast") if isinstance(bonus, dict) else None


def _mark_ops(intent: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The Action's effect ops that put a mark with a typed damage rider on a creature."""
    from core.effects.riders import rider_for

    return [op for op in intent.get("effects") or [] if isinstance(op, dict) and op.get("op") == "add"
            and rider_for(None, op.get("effect"))]


def _aimed_at(encounter: Dict[str, Any], row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The creature a typed record names: its targetId, combatantId or owner."""
    from core.managers.combat_state import combatant_by_id

    return (combatant_by_id(encounter, row.get("targetId") or row.get("combatantId"))
            or next((c for c in encounter.get("creatures") or [] if row.get("owner") and c.get("name") == row["owner"]), None))


def _casts_a_levelled_spell(intent: Dict[str, Any]) -> bool:
    """The Action is a spell and not a known cantrip: a turn spends one spell slot."""
    from core.ai.srd_reference import load_srd_reference_index

    if intent.get("action") != "cast":
        return False
    name = intent.get("ability") or intent.get("spellName")
    reference = load_srd_reference_index().reference(name) if isinstance(name, str) else None
    return not reference or (reference.get("entry") or {}).get("level") != 0


def _pays_mark(row: Any, label: str) -> bool:
    """A resource row that pays for the mark: a spell slot, or a use of the class feature that casts it free."""
    from core.effects.riders import free_uses

    return isinstance(row, dict) and (row.get("kind") == "spellSlot" or (
        row.get("kind") == "featureUse" and label in free_uses() and row.get("name") == free_uses()[label]))


def _mark_payment(sheet: Dict[str, Any], actor_name: str, label: str, bonus: Dict[str, Any],
                  intent: Dict[str, Any]) -> Dict[str, Any]:
    """One payment for the mark: the class feature's free use while one is left,
    unless a slot above level 1 is typed; else a slot of the level typed, or of
    the lowest level the sheet has."""
    from core.combat.resolver import _resource_snapshot
    from core.effects.riders import free_uses

    free = free_uses().get(label)
    typed = [row for source in (bonus, intent) for row in source.get("resources") or [] if _pays_mark(row, label)]
    slots = [row.get("name") for row in typed if row["kind"] == "spellSlot"] + ["level%s" % bonus.get("slotLevel")]
    held = [name for name in ("level%d" % n for n in range(1, 10))
            if (_resource_snapshot(sheet, "spellSlot", name) or (0, 0))[1]]
    higher = slots[0] in held and slots[0] != "level1"
    pool = _resource_snapshot(sheet, "featureUse", free) if free else None
    # A free use typed alone stays the payment when none is left: the resolver refuses it with its reason.
    if not higher and (pool and pool[0] or len(slots) == 1 and typed):
        return {"owner": actor_name, "kind": "featureUse", "name": free, "delta": -1}
    return {"owner": actor_name, "kind": "spellSlot", "name": slots[0] if slots[0] in held else (held or ["level1"])[0],
            "delta": -1}


def _means(sheet: Dict[str, Any], label: str):
    """What pays for the spell as the sheet stands: (the class feature that
    casts it free or None, its (left, most), the lowest level with a slot left
    or None, {level: (left, most)})."""
    from core.combat.resolver import _resource_snapshot
    from core.effects.riders import free_uses

    free = free_uses().get(label)
    uses = (_resource_snapshot(sheet, "featureUse", free) if free else None) or (0, 0)
    slots = {n: _resource_snapshot(sheet, "spellSlot", "level%d" % n) or (0, 0) for n in range(1, 10)}
    return free, uses, next((n for n, (left, most) in slots.items() if left and most), None), slots


def _carries_mark(encounter: Dict[str, Any], characters: Dict[str, Any], actor_id: str, label: str,
                  creature: Dict[str, Any]) -> bool:
    from core.combat.resolver import attack_damage_riders

    return any(row["label"] == label for row in attack_damage_riders(encounter, characters, actor_id, creature))


def _mark_moves(encounter: Dict[str, Any], characters: Dict[str, Any], actor_id: str, label: str) -> bool:
    """The actor's mark sits on a creature that is down: it moves without a payment (both spells' text)."""
    return any(_carries_mark(encounter, characters, actor_id, label, c) and not c.get("currentHitPoints")
               for c in encounter.get("creatures") or [])


def mark_spell_note(encounter: Dict[str, Any], characters: Dict[str, Any], actor_ids: List[str]) -> Optional[str]:
    """What T096 is told of the Hex or Hunter's Mark on the acting player's
    sheet: the Bonus Action it is, the attack it goes with, and the payment as
    the sheet stands now; on a creature that carries it already, that nothing is
    cast or paid. None when no player's sheet in the window lists one."""
    from core.combat.resolver import _sheet_lists_spell
    from core.effects.riders import default_abilities
    from core.managers.combat_state import combatant_by_id, is_hostile, resolve_creature_controller

    notes = []
    for actor_id in actor_ids:
        actor = combatant_by_id(encounter, actor_id)
        if actor is None or resolve_creature_controller(actor, encounter.get("combatState")) != "human":
            continue
        sheet = (characters or {}).get(actor.get("name")) or {}
        casting = sheet.get("spellcasting")
        if not isinstance(casting, dict):
            continue
        for label, ability in default_abilities().items():
            if not _sheet_lists_spell(casting, label):
                continue
            free, uses, level, slots = _means(sheet, label)
            standing = [c for c in encounter.get("creatures") or [] if c.get("currentHitPoints")]
            marked = next((c for c in standing if _carries_mark(encounter, characters, actor_id, label, c)), None)
            shape, verb, to = "", "casts", ""
            if marked:
                notes.append(
                    "{0}'s {1} already runs on {2}. When the player casts {1} on {2} again, nothing new is cast: the "
                    "attack they name beside it is the intent's action alone, with no bonusAction for {1}, nothing "
                    "paid and no question.".format(actor["name"], label, marked["name"]))
                if not any(is_hostile(c) for c in standing if c is not marked):
                    continue
                to = " on another creature"
            if _mark_moves(encounter, characters, actor_id, label):
                paid, verb = "at no cost, because it moves on from a creature that is down", "casts or moves"
            elif uses[0]:
                paid = "paid with a use of %s (%d of %s left)" % (free, *uses)
            elif level:
                shape = ", slotLevel: %d" % level
                paid = "paid with one level %d slot (%d of %d left)" % (level, *slots[level])
            else:
                notes.append(
                    "{0} has no spell slot left for {1}{2}. When the player casts {1}{2}, say so and ask what they do "
                    "instead (requiresPlayerInput kind 'choice'), and spend nothing. When the player does not cast "
                    "{1}, leave it out.".format(actor["name"], label, to))
                continue
            cantrip = "a cantrip like Eldritch Blast" if _sheet_lists_spell(casting, "Eldritch Blast") else "a cantrip"
            notes.append(
                "For {0}, {1} is a Bonus Action and goes together with {2} or a weapon attack in the same turn. When "
                "the player {3} {1}{7}, the attack they name beside it is the intent's action and {1} is its bonusAction "
                "{{spellName: {1}, targetId{4}}}, {5}. {6}When the player does not cast {1}, leave it out.".format(
                    actor["name"], label, cantrip, verb, shape, paid,
                    "Do not ask which ability %s hinders: if the player names none, take %s. " % (label, ability)
                    if ability else "", to))
    return " ".join(notes) or None


def _caster_of_hit_spell(encounter: Dict[str, Any], characters: Dict[str, Any], actor_id: Any):
    """(actor, sheet, the spell's typed row) of a player who can cast a spell
    right after their own melee hit, or None: their sheet lists it, and nothing
    that forbids spells (Rage) runs."""
    from core.combat.resolver import _sheet_lists_spell
    from core.effects.features import forbids_concentration
    from core.effects.riders import hit_spells
    from core.managers.combat_state import combatant_by_id, resolve_creature_controller

    actor = combatant_by_id(encounter, actor_id)
    if actor is None or resolve_creature_controller(actor, encounter.get("combatState")) != "human":
        return None
    sheet = (characters or {}).get(actor.get("name")) or {}
    casting = sheet.get("spellcasting")
    if not isinstance(casting, dict) or forbids_concentration(sheet):
        return None
    row = next((row for row in hit_spells().values() if _sheet_lists_spell(casting, row["label"])), None)
    return (actor, sheet, row) if row else None


def waits_for_hit(bonus: Any) -> bool:
    """A bonusAction code typed as a spell that is cast only when the attack hits."""
    from core.effects.riders import hit_spells

    return isinstance(bonus, dict) and bool(bonus.get("cast")) and bonus.get("featureName") in hit_spells()


def types_hit_spell(intent: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The row of the spell cast right after a hit that the intent types: named
    by its bonusAction, or, with none, by the free use among its resources."""
    from core.effects.riders import hit_spell_named, hit_spells

    bonus = intent.get("bonusAction")
    if bonus is None:
        return next((row for row in hit_spells().values() for item in intent.get("resources") or []
                     if isinstance(item, dict) and item.get("kind") == "featureUse"
                     and item.get("name") == row["freeUse"]), None)
    if not isinstance(bonus, dict) or "item" in bonus:
        return None
    return next(filter(None, (hit_spell_named(bonus.get(key))
                              for key in ("featureName", "spellName", "spell", "ability", "name"))), None)


def hit_spell_bonus(encounter: Dict[str, Any], characters: Dict[str, Any], actor_id: Any, target_id: Any,
                    intent: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The bonusAction of an intent that types the spell cast right after a hit
    on ``target_id``, with the ``cast`` code pays: the free use first, else the
    slot typed or, when that one is spent, the lowest left; None when it types
    none, names another creature, or the actor cannot cast it."""
    from core.combat.resolver import _resource_snapshot

    caster = _caster_of_hit_spell(encounter, characters, actor_id)
    bonus = intent.get("bonusAction") or {}
    if caster is None or not target_id or types_hit_spell(intent) is not caster[2] or bonus.get("targetId") not in (
            None, target_id):
        return None
    actor, sheet, row = caster
    payment = _mark_payment(sheet, actor["name"], row["label"], bonus, intent)
    level = _means(sheet, row["label"])[2]
    if level and not (_resource_snapshot(sheet, payment["kind"], payment["name"]) or (0, 0))[0]:
        payment.update(kind="spellSlot", name="level%d" % level)
    return {"featureName": row["label"], "targetId": target_id, "cast": {
        "actorId": actor_id, "mode": "adjudicated", "action": "cast", "ability": row["label"],
        "description": row["label"], "targets": [], "effects": [],
        "resources": [payment]}}


def hit_spell_rider(encounter: Dict[str, Any], characters: Dict[str, Any], bonus: Dict[str, Any]) -> Dict[str, Any]:
    """The dice the spell adds to the hit's damage: more for a slot above level
    1 and against the creature types its row names (a monster sheet's typed
    ``type``, as _rider_exemption reads it)."""
    from core.effects.riders import hit_spells

    row, paid = hit_spells()[bonus["featureName"]], bonus["cast"]["resources"][0]
    against = _dice_against(encounter, characters, bonus["targetId"], row)
    level = int(paid["name"][-1]) if paid["kind"] == "spellSlot" else 1
    count = row["dice"] + row["dicePerSlotLevelAbove1"] * (level - 1) + (against["dice"] if against else 0)
    return {"label": row["label"], "die": "%dd%d" % (count, row["sides"]), "damageType": row["damageType"]}


def _dice_against(encounter: Dict[str, Any], characters: Dict[str, Any], target_id: Any,
                  row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The row's entry for the target's creature type, or None."""
    from core.combat.resolver import _raw_combatant_sheet
    from core.managers.combat_state import combatant_by_id

    target = combatant_by_id(encounter, target_id)
    if target is None or target.get("type") in ("player", "npc"):
        return None
    kind = _raw_combatant_sheet(encounter, characters, target).get("type")
    return row["diceAgainst"].get(kind.strip().casefold()) if isinstance(kind, str) else None


def hit_spell_can_follow(encounter: Dict[str, Any], characters: Dict[str, Any], record: Any) -> Optional[Dict[str, Any]]:
    """The bonusAction of the spell that can still be cast on the player's open
    attack roll, or None: a melee weapon has hit, its damage is not rolled, the
    spell is not cast yet, and a free use or a slot is left."""
    if (not isinstance(record, dict) or record.get("hit") is not True or record.get("phase") != "damage"
            or record.get("ready") is True or record.get("spell") or record.get("bonusAttack") or record.get("hitSpell")
            or (record.get("rowAtOpen") or {}).get("type") != "melee"):
        return None
    caster = _caster_of_hit_spell(encounter, characters, record.get("actorId"))
    if caster is None:
        return None
    _free, uses, level, _slots = _means(caster[1], caster[2]["label"])
    if not uses[0] and not level:
        return None
    return hit_spell_bonus(encounter, characters, record["actorId"], record.get("targetId"),
                           {"bonusAction": {"spellName": caster[2]["label"]}})


def hit_spell_line(encounter: Dict[str, Any], characters: Dict[str, Any], record: Dict[str, Any]) -> Optional[str]:
    """What the player's dice card adds when a spell can still follow the hit
    whose damage it asks for: the spell as their sheet writes it, and the words
    to say. Once a fight (combatState.hitSpellTold), and not when they cast one
    in this fight or when the turn's Bonus Action is taken. No model reads it."""
    from core.combat.resolver import _listed_spell

    intent = ((record.get("batch") or {}).get("intents") or [{}])[0]
    if (encounter.get("combatState") or {}).get("hitSpellTold") or intent.get("bonusAction"):
        return None
    if hit_spell_can_follow(encounter, characters, record) is None:
        return None
    _actor, sheet, row = _caster_of_hit_spell(encounter, characters, record["actorId"])
    name = _listed_spell(sheet["spellcasting"], row["label"])
    return '%s can still join this hit: say "I cast %s" before you roll the damage.' % (name, name)


def hit_spell_note(encounter: Dict[str, Any], characters: Dict[str, Any], pending: Dict[str, Any],
                   correction: Any = None) -> Optional[str]:
    """What T096 is told of the spell the acting player can cast right after a
    melee hit (Divine Smite). With a plan: that it waits for the hit, and its
    payment, or that nothing is left. With an open roll: only after a melee hit
    it can still follow, the dice it adds. None otherwise; also for a hero who
    makes more than one attack a turn, whose plan code does not roll."""
    from core.combat.resolver import critical_rider
    from core.nql.class_conditions import attack_action_count

    open_roll = correction.get("openRollReply") if isinstance(correction, dict) else None
    record = pending.get("weaponAttack") if isinstance(open_roll, dict) else None
    notes = []
    for actor_id in pending.get("actorIds") or []:
        caster = _caster_of_hit_spell(encounter, characters, actor_id)
        if caster is None:
            continue
        actor, sheet, row = caster
        name, label = actor["name"], row["label"]
        free, uses, level, slots = _means(sheet, label)
        shape = "" if uses[0] else ", slotLevel: %s" % level
        paid = ("a use of %s (%d of %s left)" % (free, *uses) if uses[0]
                else "one level %d slot (%d of %d left)" % (level, *slots[level]) if level else None)
        if isinstance(open_roll, dict):
            bonus = hit_spell_can_follow(encounter, characters, record)
            if bonus is None or record["actorId"] != actor_id:
                continue
            rider = hit_spell_rider(encounter, characters, bonus)
            rider = critical_rider(rider) if record.get("critical") else rider
            against = _dice_against(encounter, characters, bonus["targetId"], row)
            notes.append(
                "{0}'s {1} has just hit {2}, so {3} can follow now, as a Bonus Action. When the player's line smites, "
                "set bonusAction {{spellName: {3}, targetId: {4}{5}}} on the player's intent, paid with {6}. The hit "
                "stands: the game adds {7} {8}{9} to this same damage roll, and requiresPlayerInput.prompt asks for "
                "that roll. When the player's line does not smite, leave {3} out.".format(
                    name, open_roll.get("label"), record.get("targetName"), label, bonus["targetId"], shape, paid,
                    rider["die"], rider["damageType"],
                    " (%s is %s)" % (record.get("targetName"), against["named"]) if against else ""))
        elif attack_action_count(sheet) > 1:
            continue
        elif paid is None:
            notes.append(
                "{0} has no spell slot and no use of {1} left for {2}. When the player says they smite, the attack "
                "they name goes ahead alone: say in rollLead that nothing is left for the smite, and spend nothing. "
                "When the player does not smite, leave {2} out.".format(name, free, label))
        else:
            notes.append(
                "For {0}, {1} is a Bonus Action that follows a hit with a melee weapon or an Unarmed Strike. When the "
                "player says they smite, the intent's action is the melee attack they name, or one with the weapon in "
                "hand if they name none, and {1} is its bonusAction {{spellName: {1}, targetId{2}}}, paid with {3}. "
                "Ask for the attack roll alone: the game takes the payment and asks for the smite's dice only when "
                "the attack hits. When the player does not smite, leave {1} out.".format(name, label, shape, paid))
    return " ".join(notes) or None


START_NOTES = {
    "Rage": "Rage is a Bonus Action beside this turn's Action. When the player's words say the hero flies into a rage, "
            "add bonusAction {featureName:'Rage'} and keep the Action. Code spends the use and starts it.",
}


def feature_start_note(encounter: Dict[str, Any], characters: Dict[str, Any], actor_ids: List[str]) -> Optional[str]:
    """What T096 is told of the feature (Rage) the acting player can start as a
    Bonus Action now; None when there is none."""
    from core.effects.features import startable
    from core.managers.combat_state import combatant_by_id, resolve_creature_controller

    actors = [combatant_by_id(encounter, actor_id) for actor_id in actor_ids]
    names = [name for actor in actors
             if actor is not None and resolve_creature_controller(actor, encounter.get("combatState")) == "human"
             for name in startable((characters or {}).get(actor.get("name")))]
    return " ".join(START_NOTES[name] for name in dict.fromkeys(names)) or None


def type_bonus_spells(batch: Any, encounter: Dict[str, Any], characters: Dict[str, Any]) -> Any:
    """The player's Hex or Hunter's Mark, typed by the planner as the turn's
    bonusAction or among the effects of an attack or a cantrip, becomes one
    bonusAction with the ``cast`` code resolves before the Action. A mark the
    target already carries from this caster is not cast again; one whose
    creature is down moves without a payment (both spells' text). Beside a
    levelled spell, and for a spell the sheet does not list, nothing changes."""
    from core.ai.srd_reference import load_srd_reference_index
    from core.combat.resolver import _sheet_lists_spell
    from core.effects.riders import rider_for
    from core.managers.combat_state import combatant_by_id, resolve_creature_controller

    for intent in (batch.get("intents") if isinstance(batch, dict) else None) or []:
        if not isinstance(intent, dict):
            continue
        bonus = intent.get("bonusAction")
        if isinstance(bonus, dict):
            bonus.pop("cast", None)  # written here only
        actor = combatant_by_id(encounter, intent.get("actorId"))
        if (actor is None or resolve_creature_controller(actor, encounter.get("combatState")) != "human"
                or _casts_a_levelled_spell(intent)):
            continue
        ops = _mark_ops(intent) if intent.get("action") in ("attack", "cast") else []
        named = bonus if isinstance(bonus, dict) and "item" not in bonus else {}
        name = next((named[key] for key in ("featureName", "spellName", "spell", "ability", "name")
                     if rider_for(None, {"name": named.get(key)})), None)
        if name is None and not ops:
            continue
        rider = rider_for(None, {"name": name} if name else ops[0]["effect"])
        sheet = (characters or {}).get(actor.get("name")) or {}
        casting = sheet.get("spellcasting")
        if not isinstance(casting, dict) or not _sheet_lists_spell(casting, rider["label"]):
            continue
        own_ops = ops + _mark_ops(named)
        listed = [row for source in (named, intent) for row in source.get("targets") or [] if isinstance(row, dict)]
        target = next((c for c in (_aimed_at(encounter, row) for row in [named, *own_ops, intent, *listed])
                       if c is not None and c is not actor), None)
        if target is None:
            continue
        mark = (encounter, characters, actor["combatantId"], rider["label"])
        running = _carries_mark(*mark, target)
        if bonus is not None and name is None and not running:
            continue  # two Bonus Actions in one turn: the player chooses (_validate_bonus_actions)
        op = next((op for op in own_ops if _aimed_at(encounter, op) is target), {})
        paid = [] if _mark_moves(*mark) else [_mark_payment(sheet, actor["name"], rider["label"], named, intent)]
        intent["effects"] = [kept for kept in intent.get("effects") or [] if kept not in ops]
        intent["resources"] = [kept for kept in intent.get("resources") or [] if not _pays_mark(kept, rider["label"])]
        if name:
            intent.pop("bonusAction")
        if running:
            continue
        spell = load_srd_reference_index().reference(rider["label"])["entry"]
        holder = ({"owner": target["name"]} if target.get("type") in ("player", "npc")
                  else {"combatantId": target["combatantId"]})
        effect = {"description": spell["description"], **(op.get("effect") or {}),
                  "name": rider["label"], "concentration": True}
        intent["bonusAction"] = {
            "featureName": rider["label"], "targetId": target["combatantId"],
            "cast": {"actorId": actor["combatantId"], "mode": "adjudicated", "action": "cast",
                     "ability": rider["label"], "description": rider["label"], "targets": [],
                     "resources": paid, "effects": [dict(holder, op="add", effect=effect)]}}
    return batch


def type_feature_starts(batch: Any, encounter: Dict[str, Any], characters: Dict[str, Any]) -> Any:
    """A feature's start in the fight (Rage), typed by the planner as the turn's
    bonusAction, as a spent use or as an effect on its user, becomes one
    bonusAction with the ``cast`` code resolves before the Action: one use, one
    typed effect. While the effect runs nothing is started and nothing paid.
    Beside another bonusAction nothing changes (two_bonus_actions asks)."""
    from core.effects import features
    from core.managers.combat_state import combatant_by_id

    for intent in (batch.get("intents") if isinstance(batch, dict) else None) or []:
        if not isinstance(intent, dict):
            continue
        actor = combatant_by_id(encounter, intent.get("actorId")) or {}
        sheet = (characters or {}).get(actor.get("name"))
        found = features.fight_start(intent, sheet, actor.get("combatantId")) if isinstance(sheet, dict) else None
        if found is None:
            continue
        row, named, ops, spends = found
        if intent.get("bonusAction") is not None and not named:
            continue
        for field, typed in (("effects", ops), ("resources", spends)):
            if typed:
                intent[field] = [kept for kept in intent[field] if kept not in typed]
        intent.pop("bonusAction", None)
        if not features.running(sheet, row):
            intent["bonusAction"] = {"featureName": row["feature"]}
            if features.refusal(sheet, row) is None:
                intent["bonusAction"]["cast"] = features.fight_ruling(sheet, row, actor["combatantId"])
    return batch


def type_hit_spells(batch: Any, encounter: Dict[str, Any], characters: Dict[str, Any]) -> Any:
    """The spell cast right after a hit (Divine Smite), typed by the planner on
    the player's attack, becomes one bonusAction with the ``cast`` that waits on
    the open attack roll; its payment leaves the Action."""
    for intent in (batch.get("intents") if isinstance(batch, dict) else None) or []:
        if not isinstance(intent, dict) or intent.get("action") != "attack":
            continue
        listed = intent.get("targets")
        alone = (listed[0].get("combatantId") if isinstance(listed, list) and len(listed) == 1
                 and isinstance(listed[0], dict) and not listed[0].get("hpDelta") else None)
        target = intent.get("targetId") or alone
        bonus = hit_spell_bonus(encounter, characters, intent.get("actorId"), target, intent)
        if bonus is None:
            continue
        intent["bonusAction"] = bonus
        intent["resources"] = [row for row in intent.get("resources") or [] if not _pays_mark(row, bonus["featureName"])]
        if alone == target and not intent.get("playerRoll"):
            # The creature named twice: code rolls the attack all the same.
            intent.update(targetId=target, targets=[])
    return batch


def which_bonus_action(first: str, other: str) -> str:
    """The question when the player's turn holds two Bonus Actions."""
    return ("%s and %s both need your Bonus Action, and you have one each turn. Which one do you want to use?"
            % (first, other))


def bonus_action_label(sheet: Optional[Dict[str, Any]], bonus: Dict[str, Any]) -> Optional[str]:
    """What the player calls a typed bonusAction: its item's or its feature's name."""
    from core.nql.item_use import resolve_row

    row = resolve_row(sheet, bonus["item"]) if isinstance(bonus.get("item"), dict) else None
    return row[1].get("item_name") if row else bonus.get("featureName")


def two_bonus_actions(intent: Dict[str, Any], sheet: Optional[Dict[str, Any]]) -> Optional[str]:
    """The question for the player when a mark, a feature's start or a spell
    cast right after a hit stands beside another bonusAction, or None."""
    from core.effects.features import fight_start
    from core.effects.riders import rider_for

    bonus = intent.get("bonusAction")
    ops = _mark_ops(intent) if intent.get("action") in ("attack", "cast") else []
    if isinstance(bonus, dict) and not ops and isinstance(sheet, dict):
        started = fight_start(intent, sheet, intent.get("actorId"))
        ops = [{"effect": {"name": started[0]["feature"]}}] if started and not started[1] else [
            {"effect": {"name": row["label"]}} for row in [types_hit_spell(dict(intent, bonusAction=None))] if row]
    if (not isinstance(bonus, dict) or not ops or _casts_a_levelled_spell(intent)
            or not bonus.get("cast") and bonus_name_refused(sheet, bonus)):
        return None
    other = bonus_action_label(sheet, bonus)
    if not other:
        return None
    return which_bonus_action((rider_for(None, ops[0]["effect"]) or {}).get("label") or ops[0]["effect"]["name"], other)


def _level(sheet: Dict[str, Any]) -> int:
    level = (sheet or {}).get("level")
    return level if type(level) is int and level > 0 else 0


def bonus_action_names(sheet: Optional[Dict[str, Any]]) -> List[str]:
    """The r0 bonus actions the sheet's class has at its level, as the typed
    feature_activation records them (activation 'bonusAction'), in r0 order.
    A use pool's remaining uses are the resolver's to refuse, as today."""
    cls = class_key(sheet or {})
    level = _level(sheet or {})
    if cls is None or level < 1:
        return []
    record = tables()["classes"][cls]
    activation = record.get("feature_activation") or {}
    gained = {
        _feature_key(row)
        for lv in range(1, level + 1)
        for row in (record.get("features_by_level") or {}).get(str(lv), [])
    }
    names = []
    for name in R0_FEATURES:
        entry = activation.get(name)
        if not isinstance(entry, dict) or entry.get("activation") != "bonusAction":
            continue
        rows = [name] + list(entry.get("table_names") or [])
        if any(_feature_key(row) in gained for row in rows):
            names.append(name)
    return names + ([OFF_HAND_ATTACK] if holds_two_light_melee(sheet) else [])


def _second_wind_feature(sheet):
    """Find the existing row, preferring a pool over an unmetered duplicate."""
    key = pool_key(SECOND_WIND)
    unmetered = None
    for family in ("classFeatures", "feats"):
        features = (sheet or {}).get(family)
        if not isinstance(features, list):
            continue
        for feature in features:
            if not isinstance(feature, dict) or pool_key(feature) != key:
                continue
            if isinstance(feature.get("usage"), dict):
                return feature
            if unmetered is None:
                unmetered = feature
    return unmetered


def second_wind_pool(sheet):
    """Return the owned usage row and readable current/max counts."""
    feature = _second_wind_feature(sheet)
    usage = feature.get("usage") if feature is not None else None
    if not isinstance(usage, dict):
        return None
    try:
        current, maximum = int(usage["current"]), int(usage["max"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return usage, current, maximum


def available_bonus_action_names(sheet):
    from core.effects.features import startable

    names = startable(sheet) + bonus_action_names(sheet)
    if SECOND_WIND in names:
        pool = second_wind_pool(sheet)
        if pool is None or pool[1] < 1:
            names.remove(SECOND_WIND)
    return names


def repair_missing_second_wind_pool(sheet):
    """Add the table pool at zero when no prior balance is recorded."""
    if not isinstance(sheet, dict) or class_key(sheet) != "fighter":
        return False
    feature = _second_wind_feature(sheet)
    if feature is not None and feature.get("usage") is not None:
        return False
    pool = use_pools_at("fighter", _level(sheet), sheet.get("abilities")).get(SECOND_WIND)
    if pool is None:
        return False
    if feature is None:
        features = sheet.get("classFeatures")
        if features is None:
            features = sheet["classFeatures"] = []
        if not isinstance(features, list):
            return False
        activation = tables()["classes"]["fighter"]["feature_activation"][SECOND_WIND]
        feature = {"name": SECOND_WIND, "description": activation["evidence"][0], "source": "Fighter"}
        features.append(feature)
    feature["usage"] = pool.usage(0)
    return True


def holds_two_light_melee(sheet: Optional[Dict[str, Any]]) -> bool:
    """R3: two equipped weapon rows whose catalog entries are Light melee
    weapons (typed equipment, the catalog's Light property; a stack row is one
    weapon in hand, as the engine wears one)."""
    from core.nql import item_catalog

    held = 0
    for row in (sheet or {}).get("equipment") or []:
        if not isinstance(row, dict) or row.get("equipped") is not True:
            continue
        entry = item_catalog.entry(row.get("catalog_id"))
        weapon = entry.get("weapon") if isinstance(entry, dict) else None
        if isinstance(weapon, dict) and weapon.get("kind") == "Melee" and any(
                isinstance(p, dict) and p.get("name") == "Light" for p in weapon.get("properties") or []):
            held += 1
    return held >= 2


def bonus_name_refused(sheet: Optional[Dict[str, Any]], bonus: Any) -> bool:
    """True when a declared bonusAction names no feature in the actor's
    bonusActionNames (the correction then lists the names)."""
    if isinstance(bonus, dict) and "item" in bonus:
        return False
    return not isinstance(bonus, dict) or bonus.get("featureName") not in available_bonus_action_names(sheet)


def bonus_action_problem(sheet: Optional[Dict[str, Any]], bonus: Any, intent: Optional[Dict[str, Any]] = None,
                         encounter: Optional[Dict[str, Any]] = None, asking: bool = False,
                         actor_id: Optional[str] = None, controller: Optional[str] = None,
                         owner: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Why a declared bonusAction cannot be ruled as given, or None. With
    ``intent`` and ``encounter`` the Off-hand Attack is checked against the
    Action and its target too; ``asking`` (the intent still asks the player
    for a roll) leaves out the checks that need the answer. Live callers
    supply the actor's controller for the correction and its available options,
    and the sheet a named item comes from (``owner``, item_bonus_owner)."""
    names = bonus_action_names(sheet)
    if not isinstance(bonus, dict):
        return "bonusAction must be one object"
    if "item" in bonus:
        return item_bonus_problem(sheet, bonus, encounter, controller, owner)
    if bonus.get("cast"):
        return None  # written by code; the engine rules its payment
    name = bonus.get("featureName")
    from core.effects.features import start_refused

    if start_refused(sheet, name):
        return start_refused(sheet, name)
    if name not in names:
        if controller is not None:
            names = available_bonus_action_names(sheet)
        return ("bonusAction.featureName must be one of this actor's bonusActionNames (%s)"
                % (", ".join(repr(n) for n in names) or "none: this actor has no bonus action to take"))
    if name == "Second Wind" and at_full_hit_points(sheet):
        others = bonus_action_options(sheet, bonus)
        return ("Second Wind restores hit points and %s is at full hit points (%s of %s): it is not taken. "
                "Leave bonusAction out%s"
                % ((sheet or {}).get("name") or "the actor", sheet.get("hitPoints"), sheet.get("maxHitPoints"),
                   ", or use one of this actor's other bonus actions: %s" % ", ".join(repr(n) for n in others)
                   if others else " (this actor has no other bonus action)"))
    if name == OFF_HAND_ATTACK:
        return off_hand_problem(sheet, bonus, intent, encounter, actor_id)
    if asking:
        return None
    if name == "Cunning Action" and bonus.get("option") not in CUNNING_ACTION_OPTIONS:
        return "Cunning Action's bonusAction.option must be one of %s" % ", ".join(
            repr(o) for o in CUNNING_ACTION_OPTIONS)
    if name == "Second Wind" and _heal_target(bonus) is None:
        problem = ("Second Wind's bonusAction heals its user: targets [{combatantId: the actor, hpDelta, rolled}], "
                   "rolled the d10 face (1-10)")
        if controller is None or controller == "human":
            return problem + "; ask the player's d10 first with the intent's requiresPlayerInput"
        return problem + "."
    return None


def at_full_hit_points(sheet: Optional[Dict[str, Any]]) -> bool:
    """The sheet's typed hit points are at their maximum."""
    current, top = (sheet or {}).get("hitPoints"), (sheet or {}).get("maxHitPoints")
    return type(current) is int and type(top) is int and current >= top


def bonus_action_options(sheet: Optional[Dict[str, Any]], bonus: Any) -> List[str]:
    """The actor's bonusActionNames other than the refused one."""
    refused = bonus.get("featureName") if isinstance(bonus, dict) else None
    return [n for n in available_bonus_action_names(sheet) if n != refused]


def _items_differ(first: List[Any], second: List[Any]) -> bool:
    """One item of ``first`` and a different item of ``second`` exist."""
    return any(a != b for a in first for b in second)


def off_hand_problem(sheet: Optional[Dict[str, Any]], bonus: Dict[str, Any], intent: Optional[Dict[str, Any]],
                     encounter: Optional[Dict[str, Any]], actor_id: Optional[str] = None) -> Optional[str]:
    """Why the declared Off-hand Attack cannot be taken as given, or None: the
    Action is an Attack with a Light melee weapon in hand, the bonus swing is
    a different Light melee weapon in hand, and the target is hostile."""
    from core.managers.combat_state import combatant_by_id, is_combatant_targetable, is_hostile
    from core.nql import hands

    from core.combat.resolver import attack_row, row_refs, attack_family, json_ref_list

    rows = hands.light_melee_rows(sheet)
    if rows is None:
        return "the Off-hand Attack needs the rules engine, which is unavailable now: leave bonusAction out"
    # K1: both weapons are the rows their abilityRow names (the actor's own
    # list); the Light rows are then indexed by those rows' own names (code
    # data against code data), never by the ability text.
    actor_id = (intent or {}).get("actorId") or actor_id
    main_row = attack_row(sheet, (intent or {}).get("abilityRow"), actor_id) if intent is not None else None
    main = (main_row or {}).get("name")

    def listed(names):
        return json_ref_list(row_refs(sheet, actor_id, (attack_family(sheet),), lambda e: e.get("name") in names))

    if intent is not None and (intent.get("action") != "attack" or main not in rows):
        return ("the Off-hand Attack follows this turn's Attack action made with a Light melee weapon in hand "
                "(SRD Light): the Action must be action 'attack' with abilityRow the rowRef of one of %s, or leave "
                "bonusAction out" % listed(set(rows)))
    main_items = rows[main]["items"] if main in rows else []
    others = sorted(n for n in rows if intent is None or _items_differ(main_items, rows[n]["items"]))
    bonus_row = attack_row(sheet, bonus.get("abilityRow"), actor_id) if actor_id is not None else None
    if (bonus_row or {}).get("name") not in others:
        return ("Off-hand Attack's bonusAction.abilityRow is the attack rowRef of the other Light weapon in hand: "
                "one of %s" % listed(set(others)))
    if encounter is not None:
        target = combatant_by_id(encounter, bonus.get("targetId"))
        if target is None or not is_hostile(target) or not is_combatant_targetable(target):
            return "Off-hand Attack's bonusAction.targetId is the combatantId of one hostile creature"
    return None


def off_hand_damage_rule(sheet: Optional[Dict[str, Any]], row: Dict[str, Any]) -> Dict[str, Any]:
    """The Off-hand Attack's damage modifier rule (SRD Light; the Two-Weapon
    Fighting style keeps it): the ability modifier taken off the row's damage
    bonus, 0 when it is kept or negative."""
    modifier = int(row.get("abilityModifier") or 0)
    style = any(isinstance(f, dict) and f.get("name") == TWO_WEAPON_STYLE_FEATURE
                for f in (sheet or {}).get("classFeatures") or [])
    removed = 0 if style or modifier < 0 else modifier
    return {"ability": row.get("ability"), "abilityModifier": modifier, "modifierAdded": removed == 0,
            "removed": removed, "source": TWO_WEAPON_STYLE_FEATURE if style else "SRD Light"}


def _heal_target(bonus: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Second Wind's heal: the first target with a positive hpDelta or a
    rolled d10 face (code sets the heal from rolled, #881), else None."""
    for target in bonus.get("targets") or []:
        if not isinstance(target, dict):
            continue
        if (type(target.get("hpDelta")) is int and target["hpDelta"] > 0) or (
                type(target.get("rolled")) is int and target["rolled"] > 0):
            return target
    return None


def bonus_subintent(intent: Dict[str, Any], bonus: Dict[str, Any], actor_name: str) -> Dict[str, Any]:
    """The adjudicated ruling the bonus action resolves as, before the Action.
    Second Wind spends one of its own uses and heals its user (the #881
    formula: the rolled d10 plus the Fighter level); Cunning Action takes its
    option with no outcome of its own."""
    if bonus.get("cast"):
        return deepcopy(bonus["cast"])
    actor_id = intent.get("actorId")
    name = bonus.get("featureName")
    sub = {"actorId": actor_id, "mode": "adjudicated", "ability": name, "targets": [], "resources": [],
           "effects": [], "description": str(bonus.get("description") or name)}
    if name == "Second Wind":
        heal = _heal_target(bonus) or {}
        rolled = heal.get("rolled") if type(heal.get("rolled")) is int else bonus.get("rolled")
        declared = heal.get("hpDelta")
        if not (type(declared) is int and declared > 0):
            # Only the face was given: it stands as the declared heal, and the
            # #881 formula sets the heal to the face plus the Fighter level.
            declared = rolled
        target = {"combatantId": actor_id, "hpDelta": declared}
        if type(rolled) is int:
            target["rolled"] = rolled
        sub.update(action="Second Wind", featureName="Second Wind", targets=[target],
                   resources=[{"owner": actor_name, "kind": "featureUse", "name": "Second Wind", "delta": -1}])
    else:
        sub["action"] = bonus.get("option")
    return sub


def drop_bonus_spend(intent: Dict[str, Any], record: Dict[str, Any], actor_name: str,
                     target_name: Optional[str] = None) -> List[Dict[str, Any]]:
    """The bonus action's own use listed again on the Action's resources is the
    same spend, already made by the bonus action: it is removed from the
    Action (typed owner, kind and name) and returned for the journal. An
    item comes from the actor's pack or from that of the ally it is used on:
    whichever of the two the plan names, it is the one that was used."""
    spent = {(r.get("owner"), r.get("kind"), r.get("name")) for r in record.get("resources") or []
             if isinstance(r, dict)}
    owners = {actor_name}
    if "item" in record:
        owners.add(target_name)
        spent = {(owner, kind, name) for _, kind, name in spent for owner in owners}
    kept, dropped = [], []
    for resource in intent.get("resources") or []:
        key = (resource.get("owner"), resource.get("kind"), resource.get("name")) if isinstance(resource, dict) else None
        (dropped if key in spent and key[0] in owners else kept).append(resource)
    if dropped:
        intent["resources"] = kept
    return dropped


def bonus_record(bonus: Dict[str, Any], event: Dict[str, Any]) -> Dict[str, Any]:
    """The typed record of a resolved bonus action, kept on the actor's event:
    what was used, its outcome targets and resources (absolute after values,
    so a replay converges) and any normalization."""
    record = {"featureName": bonus.get("featureName"), "description": (event.get("intent") or {}).get("description")}
    if bonus.get("option"):
        record["option"] = bonus["option"]
    record["outcome"] = {"targets": deepcopy((event.get("outcome") or {}).get("targets") or [])}
    record["resources"] = deepcopy(event.get("resources") or [])
    if event.get("normalizations"):
        record["normalizations"] = deepcopy(event["normalizations"])
    if event.get("rolls"):
        record["rolls"] = deepcopy(event["rolls"])
    if event.get("effects"):
        # A spell's own effects: the pipeline moves them to the actor's event.
        record["effects"] = deepcopy(event["effects"])
    return record



_INVALID_ITEM_TARGET = "item bonusAction targetId must name a present, living encounter participant"


def with_fallen_allies_items(encounter, characters, actor_ids, listed):
    """T096's bonusActionItems with the remedies of whoever of the party lies at
    0 HP, each with its ``owner``, for every companion who acts and has none in
    ``listed``; and the sentence that says so, read last (#2577: the list alone
    was tried in 7 of 22 plans, with the sentence in 21). ``listed`` itself and
    None when nobody lies there with one. Whose pack it comes from in the end is
    ``item_bonus_owner``'s to say."""
    from core.managers.combat_state import combatant_by_id, is_party_member, normalize_status
    from core.nql.item_use import available

    fallen = {c["combatantId"]: [dict(row, owner=c["name"])
                                 for row in available((characters or {}).get(c["name"])) if row["name"]]
              for c in (encounter or {}).get("creatures") or []
              if is_party_member(c) and c.get("combatantId") and c.get("name") and c.get("currentHitPoints") == 0
              and normalize_status(c.get("status")) in ("alive", "unconscious")}
    items, told = {}, {}
    for actor_id in actor_ids:
        actor = combatant_by_id(encounter, actor_id) or {}
        rows = listed.get(actor_id)
        if not rows and actor.get("type") == "npc" and is_party_member(actor):
            rows = [row for owner_id, held_rows in fallen.items() if owner_id != actor_id for row in held_rows]
            for row in rows:
                friends, remedies = told.setdefault(row["owner"], ({}, {}))
                friends[actor["name"]] = remedies[row["name"]] = None  # each once, in order
        if rows:
            items[actor_id] = rows
    if not told:
        return listed, None
    notes = []
    for owner, (friends, remedies) in told.items():
        *others, last = friends
        one = len(remedies) == 1
        notes.append(
            "%s lies at 0 HP with %s in the pack: %s. %s can give %s to %s as the one Bonus Action of the turn and "
            "still attack or act as usual." % (
                owner, "a healing remedy" if one else "healing remedies", ", ".join(remedies),
                "%s or %s" % (", ".join(others), last) if others else last, "it" if one else "one of them", owner))
    return items, " ".join(notes)


def item_bonus_owner(encounter, characters, actor, bonus):
    """The sheet a named item comes from: the actor's own, or, when that has none
    left, the pack of the ally it is used on (#2577), both of the party. Found by
    the item's stored id; never a third one's pack, and never an enemy's. Of a
    player's character above 0 HP nothing is taken: item_bonus_problem."""
    from core.nql.item_use import held, resolve_row
    from core.managers.combat_state import combatant_by_id, is_party_member
    own = (characters or {}).get((actor or {}).get("name"))
    if not isinstance(bonus, dict) or not isinstance(bonus.get("item"), dict):
        return own
    target = combatant_by_id(encounter or {}, bonus.get("targetId"))
    packs = [own]
    if target is not None and is_party_member(actor) and is_party_member(target):
        packs.append((characters or {}).get(target.get("name")))
    rows = [(sheet, found[1]) for sheet in packs for found in [resolve_row(sheet, bonus["item"])] if found]
    return next((sheet for sheet, row in rows if held(row)), rows[0][0] if rows else own)


def item_bonus_problem(sheet, bonus, encounter, controller=None, owner=None):
    """P3/r3: only stock of its owner and present living targets; reach stays agentic.
    When somebody else than the player lacks the item, the words name them."""
    from core.nql.item_use import resolve_row, use_data
    from core.managers.combat_state import combatant_by_id, is_party_member, normalize_status
    if set(bonus) != {"item", "targetId"}:
        return "item bonusAction must contain only item and targetId; one Bonus Action per turn"
    owner = owner or sheet
    found = resolve_row(owner, bonus["item"])
    other = (owner or {}).get("name") if controller == "actor_agent" or owner is not sheet else None
    if found is None:
        asked = bonus["item"].get("nqlId") or bonus["item"].get("catalog_id") if isinstance(bonus["item"], dict) else None
        if other and asked:
            return "%s has no item with the id %s. Nothing was spent." % (other, asked)
        return "item bonusAction requires one owned item by nqlId or catalog_id, never a name"
    row = found[1]
    if type(row.get("quantity")) is not int or row["quantity"] <= 0:
        return "%s no %s left. Nothing was spent." % (other + " has" if other else "You have",
                                                      row.get("item_name", "item"))
    if use_data(row) is None:
        return "item has no typed bonus-action use"
    target = combatant_by_id(encounter or {}, bonus.get("targetId"))
    if (target is None or normalize_status(target.get("status")) not in ("alive", "unconscious")
            or (target.get("currentHitPoints") == 0 and not is_party_member(target))):
        return _INVALID_ITEM_TARGET
    if owner is not sheet and target.get("type") == "player" and target.get("currentHitPoints"):
        # The item is spent before anything is told, so the player could not refuse.
        return ("On %s's turn %s is above 0 HP, and only the player spends what is in %s's pack. Nothing was spent."
                % ((sheet or {}).get("name"), other, other))
    return None


def resolve_item_bonus(encounter, characters, actor, intent, bonus, event_id):
    """Engine-owned heal and spend, as one replayable bonus-action event."""
    from core.nql import item_use
    from core.combat.resolver import resolution_from_event, apply_resolution
    from core.managers.combat_state import combatant_by_id
    sheet = item_bonus_owner(encounter, characters, actor, bonus)
    target = combatant_by_id(encounter, bonus["targetId"])
    target_sheet = deepcopy(characters.get(target["name"]) or target)
    target_sheet.update(hitPoints=target["currentHitPoints"], maxHitPoints=target["maxHitPoints"])
    own = sheet is characters[actor["name"]]  # else it is in the target's pack
    owner_sheet = deepcopy(sheet) if own else target_sheet
    if own:
        owner_sheet["hitPoints"] = actor["currentHitPoints"]
    if target["combatantId"] == actor["combatantId"]:
        target_sheet = owner_sheet
    if target_sheet["hitPoints"] == 0:
        from core.managers.combat_state import normalize_status
        from core.nql import resources

        if normalize_status(target_sheet.get("status")) not in ("alive", "unconscious"):
            raise ValueError(_INVALID_ITEM_TARGET)
        # Battle creation needs positive HP. Use its roll and spend only,
        # then let the real pool cap the requested healing from zero.
        standing = dict(target_sheet, hitPoints=1)
        result = item_use.heal(owner_sheet if own else standing, standing, bonus["item"])
        roll, = result["rolls"]
        healed = resources.apply_deltas(target_sheet, {"hpDelta": roll["requested"]})
        if not healed.ok:
            raise ValueError(healed.reason)
        result["hitPoints"] = healed.sheet["hitPoints"]
        roll["actual"] = str(result["hitPoints"])
    else:
        result = item_use.heal(owner_sheet, target_sheet, bonus["item"])
    row = item_use.resolve_row(sheet, bonus["item"])[1]
    event = {"eventId": event_id + "-B", "actorId": actor["combatantId"],
             "stateVersion": intent["stateVersion"],
             "intent": {"action": "useItem", "item": deepcopy(bonus["item"])},
             "outcome": {"kind": "healing", "targets": [{"combatantId": target["combatantId"],
                 "hpBefore": target["currentHitPoints"], "hpAfter": result["hitPoints"], "statusAfter": "alive"}]},
             "resources": [{"owner": actor["name"] if own else target["name"], "kind": "item", "name": row["item_name"],
                 "item": deepcopy(bonus["item"]), "delta": -1, "before": row["quantity"],
                 "after": result["quantity"], "engine": True}],
             "rolls": result["rolls"], "effects": []}
    updated, sheets = apply_resolution(encounter, characters, resolution_from_event(encounter, characters, event))
    record = {"item": deepcopy(bonus["item"]), "targetId": bonus["targetId"],
              "outcome": event["outcome"], "resources": event["resources"], "rolls": event["rolls"]}
    return record, updated, sheets


def item_bonus_refusal(sheet, bonus, owner=None):
    """The existing #968 player-choice record for absent consumable stock."""
    from core.nql.item_use import resolve_row
    if not isinstance(bonus, dict) or not isinstance(bonus.get("item"), dict):
        return None
    owner = owner or sheet
    found = resolve_row(owner, bonus["item"])
    row = found[1] if found else {}
    quantity = row.get("quantity", 0)
    if type(quantity) is int and quantity > 0:
        return None
    return {"owner": (owner or {}).get("name"), "kind": "item", "name": row.get("item_name", "requested item"),
            "item": deepcopy(bonus["item"]), "before": quantity, "need": 1, "max": None,
            "actor": (sheet or {}).get("name")}
