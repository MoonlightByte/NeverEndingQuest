# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""Prove and prepare replacement of a world concentration group in combat."""

from copy import deepcopy

from core.combat import resolver
from core.effects.lifecycle import apply_effect_ops
from core.managers import fight_effect_release as proof
from core.managers.combat_state import combatant_by_id, is_turn_eligible
from core.nql import effects as nql_effects
from core.nql.stats import CONCENTRATION_FIELD, concentration_of
from utils.encoding_utils import safe_json_load


def _group_proof(encounter, paths, actor_id, group):
    """Prove one caster and all live recipients using canonical saved sheets."""
    from core.managers.effects_runtime import _world_scalar

    try:
        party = safe_json_load("party_tracker.json")
        if not proof.active_for(encounter, party):
            return None
        caster = proof.holder_proofs(encounter, party, paths).get(actor_id)
        if not caster:
            return None
        scalar = _world_scalar(party)
    except (OSError, TypeError, ValueError):
        return None
    disk = proof._canonical_sheets({})
    if disk is None or caster["path"] not in disk:
        return None
    pointer = concentration_of(disk[caster["path"]])
    if not pointer or pointer["group"] != group or not isinstance(pointer.get("name"), str):
        return None
    if any(path != caster["path"] and (concentration_of(sheet) or {}).get("group") == group
           for path, sheet in disk.items()):
        return None
    if any(isinstance(e, dict) and e.get("concentrationId") == group
           for row in encounter.get("creatures") or [] for e in row.get("activeEffects") or []):
        return None
    holders = {}
    for path, sheet in disk.items():
        effects = sheet.get("temporaryEffects") or []
        if not isinstance(effects, list) or any(not isinstance(e, dict) for e in effects):
            return None
        members = [e for e in effects if isinstance(e, dict) and e.get("concentrationId") == group
                   and proof._live_peer(e, scalar)]
        if not members:
            continue
        ids = proof.effect_ids(effects)
        if any(e.get("authoredBy") != "classifier" or e.get("concentration") is not True
               or not isinstance(e.get("name"), str) or e["name"].casefold() != pointer["name"].casefold()
               or e.get("sourceEncounterId") or e.get("sourceCombatantId")
               or not isinstance(e.get("effectId"), str) or not e["effectId"]
               or ids[e["effectId"]] != 1 for e in members):
            return None
        name = sheet["name"]
        expected_path = proof._sheet_ref(paths.get(name))
        if name in paths and expected_path != path:
            return None
        holders[name] = {"path": path, "effects": members}
    hints = pointer.get("targets")
    if not holders or not isinstance(hints, list) or any(
            not isinstance(name, str) or name not in holders for name in hints):
        return None
    return {"actorId": actor_id, "caster": caster["holder"], "pointer": pointer, "holders": holders}, disk


def recheck(encounter, paths, casts):
    """A proof that changed before staging goes through ordinary resolution."""
    for cast in casts:
        saved = cast["proof"]
        current = _group_proof(encounter, paths, saved["actorId"], saved["pointer"]["group"])
        if current is None or current[0] != saved:
            return False
    return True


def _paid_concentration_cast(intent, actor, sheet):
    from core.ai import srd_roll_contracts as spells
    from core.ai.srd_reference import load_srd_reference_index

    resources = intent.get("resources") or []
    if intent.get("action") != "cast" or len(resources) != 1 or not isinstance(resources[0], dict):
        return False
    payment = resources[0]
    name, ability = actor.get("name"), intent.get("ability")
    if (payment.get("owner"), payment.get("kind"), payment.get("delta")) != (name, "spellSlot", -1):
        return False
    if type(payment["delta"]) is not int or not isinstance(ability, str):
        return False
    level = spells._spent_slot_level(intent, name)
    if level is None:
        return False
    slots = resolver._resource_snapshot(sheet, "spellSlot", payment["name"])
    base = spells.spell_base_level({"action": "cast", "ability": ability})
    if (base is None or level < base or not slots or not 1 <= slots[0] <= slots[1]
            or spells.slot_level_mismatch(intent, name, sheet)
            or not resolver._sheet_lists_spell(sheet.get("spellcasting") or {}, ability)):
        return False
    try:
        reference = load_srd_reference_index().reference(ability)
    except (OSError, ValueError):
        return False
    if not reference or reference["kind"] != "spell" or reference["entry"].get("concentration") is not True:
        return False
    # A foreign or restaged grant is ordinary application, even on a paid action.
    return not any(e.get("concentrationId") or e.get("sourceEncounterId") or e.get("sourceCombatantId")
                   for op in intent.get("effects") or [] if isinstance(op, dict) and op.get("op") == "add"
                   if isinstance(e := op.get("effect"), dict))


def prepare(encounter, characters, actor, intent, window):
    """Apply the old group's exact ends in a private, discardable scoring copy."""
    name, actor_id = actor.get("name"), actor.get("combatantId")
    paths = window["paths"]
    caster = characters.get(name)
    pointer = concentration_of(caster) if name in paths and isinstance(caster, dict) else None
    state = encounter.get("combatState") or {}
    if (not pointer or state.get("effectsClockExited") or proof.exit_stage(encounter) is not None
            or not _paid_concentration_cast(intent, actor, caster)):
        return None
    found = _group_proof(encounter, paths, actor_id, pointer["group"])
    if found is None or found[0]["pointer"] != pointer:
        return None
    group, disk = found
    next_characters = dict(characters)
    cleared = deepcopy(caster)
    cleared.pop(CONCENTRATION_FIELD, None)
    next_characters[name] = cleared
    outside = {}
    seated_names = {r.get("name") for r in encounter.get("creatures") or []}
    for owner, holder in group["holders"].items():
        if owner in paths:
            before = next_characters.get(owner)
        else:
            if owner in seated_names or owner in characters:
                return None
            before = (window["outside"].get(owner) or {}).get("after", disk[holder["path"]])
        if not isinstance(before, dict):
            return None
        effects = before.get("temporaryEffects") or []
        ids = proof.effect_ids(effects)
        if (any(e not in effects or ids[e["effectId"]] != 1 for e in holder["effects"])
                or any(e not in holder["effects"] for e in nql_effects.pending_effects(before))):
            return None
        if concentration_of(before) and any(proof._hp_op(e, "onRemove") for e in holder["effects"]):
            return None
        selected = [e["effectId"] for e in holder["effects"]]
        after = apply_effect_ops(before, [{"op": "remove", "effectId": eid} for eid in selected])
        if set(selected).intersection(proof.effect_ids(after.get("temporaryEffects") or [])):
            return None
        if owner in paths:
            next_characters[owner] = after
        else:
            outside[owner] = {"path": holder["path"], "before": disk[holder["path"]], "after": after}
    next_encounter = deepcopy(encounter)
    resolver._refresh_character_effect_projections(next_encounter, next_characters, before=characters)
    resolver._refresh_effect_control_flags(next_encounter, next_characters)
    if not is_turn_eligible(combatant_by_id(next_encounter, actor_id)):
        return None
    return next_encounter, next_characters, group, outside


def reconcile_new_pointer(encounter, characters, actor_id, event_id):
    """Keep the new pointer's targets only where the committed cast still holds."""
    actor = combatant_by_id(encounter, actor_id)
    caster = characters.get(actor.get("name")) if actor else None
    pointer = concentration_of(caster) if isinstance(caster, dict) else None
    if not pointer or pointer["group"] != event_id:
        return
    sources = [(name, sheet.get("temporaryEffects") or []) for name, sheet in characters.items()
               if isinstance(sheet, dict)]
    sources.extend((row.get("name") or row.get("combatantId"), row.get("activeEffects") or [])
                   for row in encounter.get("creatures") or [])
    targets = sorted({name for name, effects in sources if any(
        isinstance(e, dict) and e.get("concentrationId") == event_id
        and e.get("sourceCombatantId") == actor_id and e.get("roundsRemaining") != 0 for e in effects)})
    if targets:
        caster[CONCENTRATION_FIELD] = {**pointer, "targets": targets}
    else:
        caster.pop(CONCENTRATION_FIELD, None)
