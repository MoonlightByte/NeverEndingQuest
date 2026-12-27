# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
"""A cast in a fight against the caster's own sheet.

The planner names a spell and its payment; whether the caster has that spell
is a fact of the sheet. One check, before any dice are asked for, for every
actor with a character sheet, the hero included:

- a rulebook spell that stands nowhere on the sheet goes back to the planner;
- a levelled spell without a payment is paid from the lowest slot that fits,
  and goes back only when there is none. A spell that lasts is paid only as
  the plan says: its later strikes are free, and nothing tells them apart.

A hero's or a companion's plan that names a rulebook spell but calls its
action "adjudicated" is read as the cast it is (read_spells_as_casts), before
anything else looks at the plan.

And what a companion or a foe attacks with is scored by code: a cast or an
attack that states no outcome, aims at one opponent and names exactly one row
of the actor's own attack list becomes that row's attack, as the planner may
declare it itself; a spell only when the rulebook gives it an attack roll. A levelled spell among those rows costs its slot there too.
A spell attack with a typed record that has no such row, but stands in the
caster's spell list, is scored as the player's is, from that list.

It speaks only where the sheet is sure. A name the rulebook does not know, a
cast that an item, its charges or a feature pays for, a row of a stat block, a
spell that some feat, feature, trait or item on the sheet names, one that the
rulebook grants where the sheet does not name it, and later strikes of a
lasting spell are left as they are.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

PAID_WITHOUT_A_SLOT = ("featureUse", "item", "charges")
_ROWS = ("classFeatures", "racialTraits", "feats", "equipment", "attacksAndSpellcasting")
_CASTING = ("Spellcasting", "Pact Magic")
_INITIATE = "Magic Initiate"
# Spells whose names are also plain acts: whoever jumps, heals or raises a shield need not cast.
_PLAIN_ACTS = frozenset((
    "aid", "alarm", "awaken", "blink", "calm_emotions", "command", "confusion", "creation", "darkness", "disguise_self",
    "dream", "entangle", "fear", "find_traps", "fly", "gate", "grease", "guidance", "harm", "heal", "identify", "jump",
    "knock", "light", "mending", "message", "mislead", "resistance", "sending", "shatter", "shield", "silence", "sleep",
    "slow", "suggestion", "web", "wish"))
_INITIATE_LISTS = ("Cleric", "Druid", "Wizard")
# The spells the SRD keeps prepared for a subclass, by (subclass, its spell
# feature). Read only to leave a cast alone: it grants nothing.
_SUBCLASS_SPELLS = {
    ("Circle of the Land", "Circle of the Land Spells"): (
        "Blur", "Burning Hands", "Fire Bolt", "Fog Cloud", "Hold Person", "Ray of Frost", "Misty Step",
        "Shocking Grasp", "Sleep", "Acid Splash", "Ray of Sickness", "Web", "Fireball", "Sleet Storm",
        "Lightning Bolt", "Stinking Cloud", "Blight", "Ice Storm", "Freedom of Movement", "Polymorph",
        "Wall of Stone", "Cone of Cold", "Tree Stride", "Insect Plague"),
    ("Life Domain", "Life Domain Spells"): (
        "Aid", "Bless", "Cure Wounds", "Lesser Restoration", "Mass Healing Word", "Revivify", "Aura of Life",
        "Death Ward", "Greater Restoration", "Mass Cure Wounds"),
    ("Oath of Devotion", "Oath of Devotion Spells"): (
        "Protection from Evil and Good", "Shield of Faith", "Aid", "Zone of Truth", "Beacon of Hope",
        "Dispel Magic", "Freedom of Movement", "Guardian of Faith", "Commune", "Flame Strike"),
    ("Draconic Sorcery", "Draconic Spells"): (
        "Alter Self", "Chromatic Orb", "Command", "Dragon's Breath", "Fear", "Fly", "Arcane Eye",
        "Charm Monster", "Legend Lore", "Summon Dragon"),
    ("Fiend Patron", "Fiend Spells"): (
        "Burning Hands", "Command", "Scorching Ray", "Suggestion", "Fireball", "Stinking Cloud",
        "Fire Shield", "Wall of Fire", "Geas", "Insect Plague"),
}


def _rows(sheet: Dict[str, Any]) -> Iterator[Tuple[str, Dict[str, Any]]]:
    for field in _ROWS:
        for row in sheet.get(field) or []:
            if isinstance(row, dict):
                yield field, row
    if isinstance(sheet.get("backgroundFeature"), dict):
        yield "backgroundFeature", sheet["backgroundFeature"]


def _names(row: Dict[str, Any], key: str) -> bool:
    """True when the row's name or its text holds the spell's name."""
    from core.ai.srd_reference import normalize_rule_name

    text = normalize_rule_name(" ".join(
        str(row.get(field) or "") for field in ("item_name", "name", "srd_name", "description")))
    return "_%s" % key in "_%s" % text


def _titles(row: Dict[str, Any]) -> Set[str]:
    return {str(row.get(field)) for field in ("srd_name", "name") if row.get(field)}


def _subclass_spells(sheet: Dict[str, Any]) -> List[str]:
    """The spells the rulebook keeps prepared for a subclass that stands on
    the sheet, by its own name or by that of its spell feature, at any level."""
    own = {title for _field, row in _rows(sheet) for title in _titles(row)} | {str(sheet.get("subclass") or "")}
    return [name for titles, names in _SUBCLASS_SPELLS.items() if own.intersection(titles) for name in names]


def _initiate_could_hold(sheet: Dict[str, Any], entry: Dict[str, Any], index) -> bool:
    """A Magic Initiate feat that does not say which spells it gave: any
    cantrip or level 1 spell of its list may be one of them."""
    for row in sheet.get("feats") or []:
        if not isinstance(row, dict) or row.get("grantedSpells"):
            continue
        title = next((title for title in _titles(row) if title.startswith(_INITIATE)), None)
        if title is None or entry["level"] > 1:
            continue
        lists = [name for name in _INITIATE_LISTS if name in title] or list(_INITIATE_LISTS)
        if set(lists).intersection(entry.get("classes") or []):
            return not any(_names(row, key) for key in index.entries)
    return False


def _listed(name: Any, key: str, index) -> bool:
    """True when a name of the spell lists is the spell, also with an addition
    ("Cure Wounds (1st level)") or without its apostrophe ("Hunters Mark")."""
    from core.ai.srd_reference import normalize_rule_name

    own = index.resolve_key(name)
    if own:
        return own == key
    return (_names({"name": name}, key)
            or normalize_rule_name(name).replace("_", "") == key.replace("_", ""))


def _lasts(spell: Dict[str, Any]) -> bool:
    return spell["duration"] not in ("Instantaneous", "1 round")


def _one_round_cast(spell):
    """A one-round mark cannot pay for a new cast. A slow cast can leave a portal to use."""
    level = spell.get("level")
    timing = spell.get("casting_time")
    if not (type(level) is int and 1 <= level <= 9 and spell.get("concentration") is False
            and spell.get("duration") == "1 round" and isinstance(timing, str)):
        return False
    # The repository appends a trigger to some bonus actions and reactions.
    unit, separator, trigger = timing.partition(", ")
    return timing == "Action" or (unit in ("Bonus Action", "Reaction") and (not separator or bool(trigger.strip())))


def _always_prepared(sheet: Dict[str, Any]) -> List[str]:
    from core.leveling.choices import always_prepared_spells
    from core.leveling.tables import class_key

    level = sheet.get("level") if type(sheet.get("level")) is int else 1
    return [row["key"] for row in always_prepared_spells(sheet, class_key(sheet) or "", level, None)]


def _known(sheet: Dict[str, Any], key: str, index) -> bool:
    """True when the sheet, or the rulebook for this sheet, gives the spell."""
    from core.ai.srd_reference import _sheet_spell_names

    if any(_listed(name, key, index) for name in _sheet_spell_names(sheet)):
        return True
    if any(_names(row, key) for _field, row in _rows(sheet)):
        return True
    return (key in _always_prepared(sheet) or key in {index.resolve_key(name) for name in _subclass_spells(sheet)}
            or _initiate_could_hold(sheet, index.entries[key], index))


def _free(sheet: Dict[str, Any], key: str) -> bool:
    """True when something other than the caster's slots may give this cast:
    a feat's bound spell, or a feature, trait or item that names it. One whose
    uses are spent gives nothing."""
    paid = {*_CASTING, *(feature for _name, feature in _SUBCLASS_SPELLS)}
    for field, row in _rows(sheet):
        usage = row.get("usage")
        if isinstance(usage, dict) and usage.get("current") == 0:
            continue
        if field == "attacksAndSpellcasting" or _titles(row).intersection(paid):
            continue
        bound = [grant.get("spell") for grant in row.get("grantedSpells") or [] if isinstance(grant, dict)]
        if key in bound or _names(row, key):
            return True
    return False


def _shows_it_runs(effect: Any, key: str, index) -> bool:
    """Whether this effect tells that the spell is still going on; what a hit of it left behind does not."""
    from core.ai.srd_spell_attacks import left_by_a_hit

    return isinstance(effect, dict) and index.resolve_key(effect.get("name")) == key and not left_by_a_hit(effect)


def _concentration(sheet: Dict[str, Any]) -> Dict[str, Any]:
    """The sheet's own concentration record, which does not say itself that it is one, as an effect."""
    record = sheet.get("concentration")
    return {**record, "concentration": True} if isinstance(record, dict) else {}


def _runs(encounter: Dict[str, Any], characters: Dict[str, Any], key: str, index) -> bool:
    """True while an effect of the spell stands on anybody in the fight."""
    held = [effect for sheet in (characters or {}).values() if isinstance(sheet, dict)
            for effect in [*(sheet.get("temporaryEffects") or []), _concentration(sheet)]]
    held += [effect for creature in encounter.get("creatures") or [] if isinstance(creature, dict)
             for effect in creature.get("activeEffects") or []]
    return any(_shows_it_runs(effect, key, index) for effect in held)


def _spends(row: Any) -> bool:
    """True when the resource row takes something away, read as the resolver reads it."""
    try:
        return isinstance(row, dict) and int(row.get("delta")) < 0
    except (TypeError, ValueError, OverflowError):
        return False


def _own_spell_runs(encounter: Dict[str, Any], characters: Dict[str, Any], actor: Dict[str, Any], key: str, index) -> bool:
    """True while the actor concentrates on the spell, or an effect of theirs by its name stands in the fight."""
    held = [effect for row in (characters or {}).values() if isinstance(row, dict) for effect in row.get("temporaryEffects") or []]
    held += [effect for row in encounter.get("creatures") or [] if isinstance(row, dict) for effect in row.get("activeEffects") or []]
    own = [effect for effect in held if isinstance(effect, dict) and (
        effect.get("sourceCombatantId") == actor["combatantId"] or effect.get("source") == actor.get("name"))]
    return any(_shows_it_runs(effect, key, index) for effect in [*own, _concentration(characters[actor.get("name")])])


def _is_paid_for(encounter: Dict[str, Any], characters: Dict[str, Any], intent: Dict[str, Any],
                 actor: Dict[str, Any]) -> bool:
    """Whether code may roll this cast of a companion: only where it is known what it costs. A cantrip costs nothing.
    A levelled spell is paid by a row of the plan that spends something; else

    - one that lasts is free as a later attack: it runs, or the plan states the slotLevel it was cast at, of a level
      the actor has slots for;
    - an instant one gets its slot from settle_cast, unless a feature may give it: then the plan has to say.
    """
    from core.ai.srd_reference import load_srd_reference_index
    from core.ai.srd_roll_contracts import _typed_slot_level

    try:
        index = load_srd_reference_index()
    except (OSError, ValueError):
        return False
    key, sheet, rows = index.resolve_key(intent.get("ability")), (characters or {}).get(actor.get("name")), intent.get("resources") or []
    if key is None or not isinstance(sheet, dict) or not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return False
    spell = index.entries[key]
    if not spell["level"]:
        return True
    pays = [row for row in rows if row.get("kind") in ("spellSlot", *PAID_WITHOUT_A_SLOT)]
    if any(map(_spends, pays)):
        return True
    if _lasts(spell):
        level = _typed_slot_level(intent, None) or 0
        return (level >= spell["level"] and _slots(sheet).get(level, (0, 0))[1] > 0
                or _own_spell_runs(encounter, characters, actor, key, index))
    return not _free(sheet, key) and all(row["kind"] == "spellSlot" for row in pays)


def ready_spells(sheet: Dict[str, Any]) -> List[str]:
    """The cantrips and the prepared spells (without a prepared list, every
    spell the sheet lists), then a spell that stands only among the attacks,
    one bound to a feat and one the class always has prepared."""
    from core.ai.srd_reference import _sheet_spell_names, load_srd_reference_index

    casting = sheet.get("spellcasting") if isinstance(sheet.get("spellcasting"), dict) else {}
    spells = casting.get("spells") if isinstance(casting.get("spells"), dict) else {}
    prepared = [name for name in casting.get("preparedSpells") or [] if name]
    names = [*(spells.get("cantrips") or []), *prepared] if prepared else _sheet_spell_names(sheet)
    index, ready = load_srd_reference_index(), {}
    for name in names:
        ready.setdefault(index.resolve_key(name) or name, str(name))
    for row in sheet.get("attacksAndSpellcasting") or []:
        key = index.resolve_key(row.get("name")) if isinstance(row, dict) else None
        if key:
            ready.setdefault(key, str(row["name"]))
    bound = [grant.get("spell") for feat in sheet.get("feats") or [] if isinstance(feat, dict)
             for grant in feat.get("grantedSpells") or [] if isinstance(grant, dict)]
    for key in [*bound, *(_always_prepared(sheet) if casting else [])]:
        if key in index.entries:
            ready.setdefault(key, index.entries[key]["name"])
    return list(ready.values())


def _slots(sheet: Dict[str, Any]) -> Dict[int, Tuple[int, int]]:
    from core.combat.resolver import _resource_snapshot

    casting = sheet.get("spellcasting")
    if not isinstance(casting, dict) or not isinstance(casting.get("spellSlots"), dict):
        return {}
    found = {level: _resource_snapshot(sheet, "spellSlot", "level%d" % level) for level in range(1, 10)}
    return {level: counts for level, counts in found.items() if counts}


def ready_with_a_slot(sheet: Any, intent: Dict[str, Any]) -> Optional[str]:
    """The name of the levelled spell this cast names, when the sheet has it
    ready and has a slot left that fits, of the level the cast names if it
    names one; else None, also for a spell that takes no Action or Bonus
    Action."""
    from core.ai.srd_reference import load_srd_reference_index
    from core.ai.srd_roll_contracts import _slot_level

    if not isinstance(sheet, dict) or intent.get("action") != "cast":
        return None
    try:
        index = load_srd_reference_index()
    except (OSError, ValueError):
        return None  # without the rulebook nothing is sure
    key = index.resolve_key(intent.get("ability") or intent.get("spellName"))
    level = index.entries[key]["level"] if key in index.entries else 0
    if level and str(index.entries[key]["casting_time"]).split(" or ")[0] not in ("Action", "Bonus Action"):
        return None
    if not level:
        return None
    try:
        bound = _slot_level(intent, intent.get("requiresPlayerInput") or {}, sheet.get("name"))
        slots = _slots(sheet)
    except (TypeError, ValueError, OverflowError):
        # An unreadable count cannot support the optional line. Leave the
        # resolver's own resource and payment checks alone.
        return None
    if not any(rank >= level and (bound is None or rank == bound) and now > 0
               for rank, (now, _most) in slots.items()):
        return None
    try:
        ready = {index.resolve_key(name) for name in ready_spells(sheet)}
    except (OSError, TypeError, ValueError, AttributeError):
        return None
    if key not in ready:
        return None
    return index.entries[key]["name"]


def _own_slot(intent: Dict[str, Any], owner: Any) -> Optional[int]:
    from core.ai.srd_roll_contracts import _spent_slot_level

    return _spent_slot_level({"resources": [row for row in intent.get("resources") or [] if isinstance(row, dict)]}, owner)


def _rulebook_spell(name: Any) -> bool:
    from core.ai.srd_reference import load_srd_reference_index

    try:
        return bool(load_srd_reference_index().resolve_key(name))
    except (OSError, ValueError):
        return False


def _names_a_cast(sheet: Dict[str, Any], owner: Any, intent: Dict[str, Any]) -> bool:
    """True when the plan's ability is a rulebook spell that the actor casts."""
    from core.ai.srd_reference import _sheet_spell_names, load_srd_reference_index
    from core.combat.resolver import _sheet_can_cast

    try:
        index = load_srd_reference_index()
    except (OSError, ValueError):
        return False
    key = index.resolve_key(intent.get("ability") or intent.get("spellName"))
    if key is None or index.entries[key].get("level") is None:
        return False
    rows = intent.get("resources") if isinstance(intent.get("resources"), list) else []
    own = {row.get("kind") for row in rows if isinstance(row, dict) and row.get("owner") == owner}
    if key in _PLAIN_ACTS and not (
            index.resolve_key(intent.get("spellName")) == key or intent.get("slotLevel") or "spellSlot" in own
            or any(_listed(name, key, index) for name in _sheet_spell_names(sheet)) or key in _always_prepared(sheet)):
        return False
    # Who has no spells and no slots, but a trait or a feature that names this one, is refused as a caster: left as planned.
    return (_sheet_can_cast(sheet) or bool(own.intersection(PAID_WITHOUT_A_SLOT))
            or not any(field not in ("equipment", "attacksAndSpellcasting") and _names(row, key) for field, row in _rows(sheet)))


def read_spells_as_casts(batch: Any, encounter: Dict[str, Any], characters: Dict[str, Any]) -> Any:
    """A hero's or a companion's plan with the action "adjudicated" that names
    a rulebook spell, and no row of the attack list, becomes a "cast": every
    check of a cast then applies to it. The rest of the plan stays."""
    from core.managers.combat_state import combatant_by_id

    for intent in (batch.get("intents") if isinstance(batch, dict) else None) or []:
        if not isinstance(intent, dict) or intent.get("action") != "adjudicated" or intent.get("abilityRow") is not None:
            continue
        actor = combatant_by_id(encounter, intent.get("actorId")) or {}
        sheet = (characters or {}).get(actor.get("name"))
        if actor.get("type") in ("player", "npc") and isinstance(sheet, dict) and _names_a_cast(sheet, actor["name"], intent):
            intent["action"] = "cast"
    return batch


def score_own_row(encounter: Dict[str, Any], characters: Dict[str, Any], intent: Dict[str, Any]) -> bool:
    """Turn a companion's or a foe's cast or attack without an outcome into
    the attack of its one row of that name, on ``intent`` itself."""
    from core.ai.srd_reference import normalize_rule_name
    from core.ai.srd_roll_contracts import is_spell_attack
    from core.combat.resolver import (
        _living_opponent_ids, _raw_combatant_sheet, attack_row, attack_row_refs, is_executable_attack, is_save_row,
        player_attack_view)
    from core.managers.combat_state import combatant_by_id, resolve_creature_controller

    actor = combatant_by_id(encounter, intent.get("actorId"))
    if (actor is None or intent.get("action") not in ("cast", "attack")
            or (intent["action"] == "attack" and intent.get("mode") != "adjudicated")
            or resolve_creature_controller(actor, encounter.get("combatState")) != "actor_agent"
            or any(intent.get(field) for field in ("targets", "effects", "save", "requiresPlayerInput"))
            or not isinstance(intent.get("resources") or [], list)
            or any(not isinstance(row, dict) or row.get("kind") not in ("spellSlot", "ammunition")
                   for row in intent.get("resources") or [])
            or intent.get("targetId") not in _living_opponent_ids(encounter, actor)):
        return False
    actor_id = actor["combatantId"]
    sheet = player_attack_view(encounter, actor, _raw_combatant_sheet(encounter, characters, actor))
    wanted = normalize_rule_name(intent.get("ability") or intent.get("spellName"))
    ref = intent.get("abilityRow")
    row = attack_row(sheet, ref, actor_id)
    if is_executable_attack(row) and not is_save_row(row) and (
            intent["action"] == "attack" or normalize_rule_name(row.get("name")) == wanted):
        found = [{"rowRef": ref, "name": row.get("name")}]
    elif ref is not None and intent["action"] == "attack":
        return False  # a save ability, or no row at all: the checks that exist answer it
    else:
        found = [row for row in attack_row_refs(sheet, actor_id, keep=lambda row: not is_save_row(row))
                 if wanted and normalize_rule_name(row["name"]) == wanted]
    if len(found) != 1:
        return False
    slot = any(row["kind"] == "spellSlot" for row in intent.get("resources") or [])
    if _rulebook_spell(found[0]["name"]):
        if not is_spell_attack({"ability": found[0]["name"]}, on_cast=True):
            return False  # a save, or no roll at all: the row does not say so
    elif actor.get("type") == "npc" and attack_row(sheet, found[0]["rowRef"], actor_id).get("type") == "spell":
        return False  # no field of a companion's sheet says how this one strikes
    elif intent["action"] == "attack" and slot:
        return False  # a weapon with a slot spent on it: what that slot does is not on the row
    if intent["action"] == "cast":
        intent["oneSwing"] = True
    intent.update(mode="known", action="attack", ability=found[0]["name"], abilityRow=found[0]["rowRef"],
                  resources=[row for row in intent.get("resources") or [] if row["kind"] == "spellSlot"])
    # The dice decide now: the plan's own words may tell another end.
    for field in ("description", "targets", "effects", "save", "spellName", "slotLevel"):
        intent.pop(field, None)
    return True


def own_spell_attack(encounter: Dict[str, Any], characters: Dict[str, Any],
                     intent: Dict[str, Any]) -> Optional[Tuple[Dict[str, Any], Dict[str, Any]]]:
    """(the cast as code scores it, its spell entry) when a companion casts a
    recorded spell attack from their own spell list at one opponent and the
    plan states no outcome; None otherwise. The entry is the player's own
    (player_spell_attack_entry). ``intent`` is not changed."""
    from core.combat.resolver import _living_opponent_ids, player_spell_attack_entry
    from core.managers.combat_state import combatant_by_id, resolve_creature_controller

    actor = combatant_by_id(encounter, intent.get("actorId"))
    targets = intent.get("targets") or []
    if (actor is None or intent.get("action") not in ("cast", "attack")
            or (intent["action"] == "attack" and intent.get("abilityRow") is not None)
            or resolve_creature_controller(actor, encounter.get("combatState")) != "actor_agent"
            or intent.get("save") or intent.get("requiresPlayerInput")
            or not isinstance(targets, list) or len(targets) > 1
            # A stated number is the planner's own ruling, a miss (0) too.
            or any(not isinstance(row, dict) or "hpDelta" in row for row in targets)):
        return None
    plan = deepcopy(intent)
    plan.update(mode="adjudicated", action="cast", ability=intent.get("ability") or intent.get("spellName"))
    spell = player_spell_attack_entry(encounter, characters, plan)
    if (spell is None or spell["targetId"] not in _living_opponent_ids(encounter, actor)
            or not _is_paid_for(encounter, characters, plan, actor)):
        return None
    target = combatant_by_id(encounter, spell["targetId"])
    # The dice decide now: the plan's own words may tell another end, and what
    # the spell leaves on whom it strikes needs the hit.
    for field in ("description", "abilityRow", "attackMode", "attackModeReason"):
        plan.pop(field, None)
    plan.update(targetId=spell["targetId"], targets=[])
    if plan.get("resources"):
        plan["resources"] = [row for row in plan["resources"] if row.get("kind") != "spellSlot" or _spends(row)]
    for op in plan.get("effects") or []:
        if op.get("op", "add") == "add" and (op.get("combatantId") == target["combatantId"]
                                             or op.get("owner") == target.get("name")):
            op["applyOn"] = "hit"
    return plan, spell


def score_own_spell(encounter: Dict[str, Any], characters: Dict[str, Any], intent: Dict[str, Any]) -> bool:
    """Write own_spell_attack's cast on ``intent`` itself, before it is paid."""
    found = own_spell_attack(encounter, characters, intent)
    if found is None:
        return False
    intent.clear()
    intent.update(found[0])
    return True


def settle_row_spell(encounter: Dict[str, Any], characters: Dict[str, Any],
                     intent: Dict[str, Any]) -> Optional[Tuple[str, Dict[str, Any]]]:
    """The slot of a levelled spell that a companion or a foe casts as a row
    of its attack list: the one the plan states, else the lowest that fits.
    Returns what settle_cast returns. A creature without any such slot casts
    it as its own ability; a spell that lasts is paid only as the plan says,
    for its later attacks are free."""
    from core.ai.srd_reference import load_srd_reference_index
    from core.combat.resolver import _raw_combatant_sheet, attack_row
    from core.managers.combat_state import combatant_by_id, resolve_creature_controller

    actor = combatant_by_id(encounter, intent.get("actorId"))
    if (actor is None or intent.get("action") != "attack" or intent.get("mode", "known") != "known"
            or resolve_creature_controller(actor, encounter.get("combatState")) != "actor_agent"):
        return None
    sheet = _raw_combatant_sheet(encounter, characters, actor)
    row = attack_row(sheet, intent.get("abilityRow"), actor["combatantId"])
    try:
        index = load_srd_reference_index()
    except (OSError, ValueError):
        return None
    key = index.resolve_key((row or {}).get("name"))
    base = index.entries[key]["level"] if key else 0
    owner = actor.get("name")
    others = [other for other in intent.get("resources") or []
              if isinstance(other, dict) and other.get("kind") in PAID_WITHOUT_A_SLOT]
    slots = {level: counts for level, counts in _slots(sheet).items() if level >= base and counts[1] > 0}
    if not base or others:
        return None
    if not slots:
        intent["resources"] = []
        return None
    stated = _own_slot(intent, owner)
    if stated not in slots:
        if _free(sheet, key) or _lasts(index.entries[key]):
            return None
        stated = next((level for level, (left, _most) in slots.items() if left > 0), min(slots))
    if slots[stated][0] <= 0:
        message = "overspend rejected: %s spellSlot level%d (0-1)" % (owner, stated)
        return message, {"violations": [message], "castRefused": "noSlot", "retryable": True}
    intent["resources"] = [{"owner": owner, "kind": "spellSlot", "name": "level%d" % stated, "delta": -1}]
    intent["oneSwing"] = True
    return None


def settle_cast(encounter: Dict[str, Any], characters: Dict[str, Any], intent: Dict[str, Any],
                human: bool = False, asked_level: Optional[int] = None) -> Optional[Tuple[str, Dict[str, Any]]]:
    """Check one planned cast; a missing payment is written onto ``intent``.
    Returns None, or (what the planner is told, its typed feedback)."""
    from core.ai.srd_reference import load_srd_reference_index
    from core.ai.srd_roll_contracts import _typed_slot_level
    from core.managers.combat_state import combatant_by_id

    if intent.get("action") != "cast" or intent.get("abilityRow") is not None:
        return None
    request = intent.get("requiresPlayerInput") if isinstance(intent.get("requiresPlayerInput"), dict) else None
    if request and request.get("kind") == "choice":
        return None
    actor = combatant_by_id(encounter, intent.get("actorId")) or {}
    owner = actor.get("name")
    sheet = (characters or {}).get(owner)
    if actor.get("type") not in ("player", "npc") or not isinstance(sheet, dict):
        return None
    try:
        index = load_srd_reference_index()
    except (OSError, ValueError):
        return None  # without the rulebook nothing is sure
    key = index.resolve_key(intent.get("ability") or intent.get("spellName"))
    if key is None:
        return None
    resources = intent.get("resources") or []
    if not isinstance(resources, list):
        return None
    spell = index.entries[key]
    one_round_cast = human and not request and _one_round_cast(spell)
    if not human or one_round_cast:  # a slot row that spends nothing is no payment
        resources = [row for row in resources
                     if not isinstance(row, dict) or row.get("kind") != "spellSlot" or _spends(row)]
    kinds = {row.get("kind") for row in resources if isinstance(row, dict)}
    if kinds.intersection(PAID_WITHOUT_A_SLOT) or (
            not one_round_cast and (human or _lasts(spell)) and _runs(encounter, characters, key, index)):
        return None
    if not _known(sheet, key, index):
        ready = ready_spells(sheet)
        if ready:
            message = ("%s does not have the spell %s and cannot cast it; the spells ready on the sheet are: %s; "
                       % (owner, spell["name"], ", ".join(ready)))
        else:
            message = "%s does not have the spell %s and cannot cast it; no spell is ready on the sheet; " % (
                owner, spell["name"])
        if human:
            message += ("cast another only when it is plainly what the player meant, else return the player's intent "
                        "with empty targets, resources and effects and requiresPlayerInput {kind:'choice', prompt} "
                        "saying so and asking what they do instead.")
        else:
            message += "choose one of these or another listed action." if ready else "choose another listed action."
        return message, {"violations": [message], "castRefused": "notListed", "retryable": True}

    base = spell["level"]
    if request or not base or "spellSlot" in kinds or _free(sheet, key) or _lasts(spell):
        return None
    typed = _typed_slot_level(intent, None)
    slots = _slots(sheet)
    lowest = max(base, typed or 0)
    level = asked_level if asked_level is not None else next(
        (level for level, (left, _most) in slots.items() if level >= lowest and left > 0), None)
    if level is None or slots.get(level, (0, 0))[0] <= 0:
        shown = level or next((n for n, (_left, most) in slots.items() if n >= lowest and most), lowest)
        left, most = slots.get(shown, (0, 0))
        message = "overspend rejected: %s spellSlot level%d (%d-1)" % (owner, shown, left)
        feedback = {"violations": [message], "castRefused": "noSlot", "retryable": True}
        if human:
            feedback["playerResourceRefusal"] = [{"owner": owner, "kind": "spellSlot", "name": "level%d" % shown,
                                                  "before": left, "max": most, "need": 1, "actor": owner}]
        return message, feedback
    intent["resources"] = [*resources, {"owner": owner, "kind": "spellSlot", "name": "level%d" % level, "delta": -1}]
    if intent.get("slotLevel") is not None:
        intent["slotLevel"] = level
    return None
