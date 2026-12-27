# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""Agentic combat turn orchestration with deterministic commit boundaries."""

from collections.abc import Mapping
from copy import deepcopy
import json
import logging
import random
import re
import time
from types import MappingProxyType

from core.ai.combat_diagnostics import record_combat_diagnostic
from utils.player_labels import combat_recovery_notice
from core.combat import (
    CombatIntentError,
    CombatPlayerInputRequired,
    PersistedPrerollSource,
    resolve_effect_clock_window,
    resolve_claimed_window,
)
from core.combat.attacks import UNARMED_STRIKE_ROW, attack_sequence, is_flat_attack
from core.combat.bonus_actions import (
    OFF_HAND_ATTACK,
    SECOND_WIND,
    bonus_action_names,
    bonus_action_problem,
    bonus_action_label,
    bonus_cast,
    hit_spell_bonus,
    hit_spell_can_follow,
    hit_spell_line,
    hit_spell_rider,
    item_bonus_owner,
    second_wind_pool,
    two_bonus_actions,
    type_bonus_spells,
    type_feature_starts,
    type_hit_spells,
    types_hit_spell,
    waits_for_hit,
    which_bonus_action,
)
from core.combat.listed_casts import read_spells_as_casts
from core.combat.pipeline import (
    CombatBonusAttackRollRequired, CombatSpellRollDue, _intent_for_actor, _ordered_intents, _raise_bonus_problem,
    _resolve_bonus_action,
)
from core.combat.resolver import (
    DeterministicRollSource,
    _action_entries,
    _ammunition_row,
    _sheet_combatants,
    adjudicated_weapon,
    bind_named_weapon,
    player_attack_view,
    declared_heal,
    feature_heal_key,
    intent_feature_name,
    pool_heal_options,
    spent_heal_pool,
    open_player_spell_attack,
    auto_hit_damage,
    open_player_spell_auto_hit,
    open_player_spell_save,
    open_player_weapon_attack,
    player_spell_attack_entry,
    player_spell_auto_hit_entry,
    player_spell_save_entry,
    player_great_weapon,
    player_weapon_attack_dice,
    player_ammunition_refusal,
    player_weapon_attack_entry,
    player_weapon_attack_score,
    attack_damage_riders,
    critical_rider,
    sneak_attack_rider,
    is_attack_roll_action,
    spell_attack_violations,
    attack_row,
    json_ref,
    sent_row_lists,
    stale_row_refs,
    validate_intent,
    weapon_attack_sheet_entry,
)
from core.effects.riders import hit_spells, rider_for
from core.managers.combat_state import (
    combatant_by_id,
    ensure_combat_state,
    has_left_fight,
    is_combatant_targetable,
    is_hostile,
    is_turn_eligible,
    left_by_resolution,
    normalize_npc_voice_intents,
    resolve_creature_controller,
    valid_pending_delivery,
)
from core.managers.combat_transaction import (
    HeroYieldPending,
    answer_hero_yield,
    CombatPreconditionChanged,
    CombatTransactionError,
    WorldFocusProofChanged,
    append_pending_player_input,
    ask_occurrence,
    check_identity,
    keep_retry_faces,
    mark_rider_reask,
    live_exchanges,
    mark_pending_game_roll,
    apply_staged_turn,
    capture_target_records,
    claim_turn,
    repair_combat_second_wind_pools,
    enter_effect_clock,
    inspect_recovery,
    read_combat_companion_ids,
    record_delivery_narration,
    record_narration_attempt,
    record_pending_player_request,
    scored_target_ac_baselines,
    stage_events,
    write_pending_stats,
    write_weapon_attack,
)
from utils.encoding_utils import normalize_typography_deep, safe_json_load
from utils.capture.live_provider_call import LiveProviderCompletedError, LiveProviderSuperseded, _limit_envelope
from utils.transient_filesystem import ReadOnlySaveStop


_LOGGER = logging.getLogger(__name__)


class CombatTurnPaused(RuntimeError):
    """No mutation occurred; the same durable turn may be retried or resumed.
    ``player_message`` is the DM's words; ``card`` is a code-issued roll's dice
    record, shown as a system record under ``card_id`` (#1118, D-1118-8 D)."""

    def __init__(self, technical_message, player_message=None, card=None, card_id=None, *, player_notice=None):
        super().__init__(technical_message)
        self.player_message = player_message
        self.player_notice = player_notice  # Display only, never part of the DM's narration.
        self.card = card
        self.card_id = card_id


def _phase_paused(technical_message, record):
    """The pause for an open code-issued roll phase: the DM's lead and its card."""
    return CombatTurnPaused(technical_message, player_message=record.get("lead") or None,
                            card=record.get("cardShown") or record.get("card"), card_id=record.get("cardId"))


def _batch_targets(batch):
    """(actorId, combatantId) for every id an intent batch targets: each
    intent's targetId and targets[], and its bonusAction's targetId and
    targets[]. Typed fields only."""
    out = []
    intents = batch.get("intents") if isinstance(batch, dict) else None
    for intent in intents if isinstance(intents, list) else []:
        if not isinstance(intent, dict):
            continue
        actor_id = intent.get("actorId")
        bonus = intent.get("bonusAction")
        for part in (intent, bonus if isinstance(bonus, dict) else {}):
            if isinstance(part.get("targetId"), str):
                out.append((actor_id, part["targetId"]))
            targets = part.get("targets")
            for entry in targets if isinstance(targets, list) else []:
                if isinstance(entry, dict) and isinstance(entry.get("combatantId"), str):
                    out.append((actor_id, entry["combatantId"]))
    return out


def _ensure_targeted_sheets(encounter_path, encounter, batch, characters,
                            character_paths, pending, invocation_claim=None):
    """#1447: a ``statsPending`` observer (a present person with no sheet
    yet) that this batch targets gets its sheet before anything validates
    or resolves the batch: the existing load_or_create_npc (T035 when no
    sheet exists), once per creature per fight. Its stats are written to
    the encounter and the sheet joins ``characters`` and
    ``character_paths``. Returns (encounter, names built). When the build
    fails the intent is corrected; the creature stays an observer."""
    from core.generators.combat_builder import _roll_initiative, load_or_create_npc

    built = []
    for actor_id, target_id in _batch_targets(batch):
        creature = combatant_by_id(encounter, target_id)
        if not isinstance(creature, dict) or creature.get("statsPending") is not True:
            continue
        name = creature.get("name")
        if creature.get("sheetBuildFailedAt") is None:
            loaded = None
            try:
                loaded = load_or_create_npc(name)
            except Exception as exc:
                _LOGGER.warning("Sheet build for %s failed: %s", name, exc)
            if loaded:
                sheet, sheet_path = loaded
                stats = {
                    "currentHitPoints": sheet.get("hitPoints", 10),
                    "maxHitPoints": sheet.get("maxHitPoints", 10),
                    "armorClass": sheet.get("armorClass", 10),
                    "initiative": _roll_initiative(sheet, sheet_backed=True),
                }
                encounter = write_pending_stats(
                    encounter_path, pending["turnId"], target_id, stats, sheet_path,
                    invocation_claim=invocation_claim,
                )
                character_paths[name] = str(sheet_path)
                characters[name] = safe_json_load(str(sheet_path)) or deepcopy(sheet)
                built.append(name)
                continue
            encounter = write_pending_stats(
                encounter_path, pending["turnId"], target_id,
                invocation_claim=invocation_claim,
            )
        raise CombatIntentError(
            "%s (%s) can't be acted on right now: no character sheet could be made "
            "for them. Leave them out of targetId, targets and bonusAction this "
            "turn; keep the rest of the batch. For the player, ask with a "
            "requiresPlayerInput choice instead of choosing for them." % (name, target_id),
            actor_id,
            {"retryable": True},
        )
    return encounter, built


def _load_characters(character_paths, context_sheets=None):
    characters = deepcopy(context_sheets or {})
    for name, path in (character_paths or {}).items():
        value = safe_json_load(path)
        if not isinstance(value, dict):
            raise CombatTurnPaused("Could not load character state for %s" % name)
        characters[name] = value
    return characters


def _fresh_rolls(encounter):
    cache = encounter.get("preroll_cache") or {}
    return PersistedPrerollSource(cache.get("rolls", ""), encounter)


def _all_non_player(encounter, actor_ids):
    actors = [combatant_by_id(encounter, actor_id) for actor_id in actor_ids]
    state = encounter.get("combatState") or {}
    return bool(actors) and all(
        actor and resolve_creature_controller(actor, state) == "actor_agent"
        for actor in actors
    )


def _window_kind(encounter, actor_ids):
    actors = [combatant_by_id(encounter, actor_id) for actor_id in (actor_ids or [])]
    if not actors:
        return "clock"
    state = encounter.get("combatState") or {}
    return (
        "player"
        if any(
            actor and resolve_creature_controller(actor, state) == "human"
            for actor in actors
        )
        else "npc"
    )


def _is_human_controlled(encounter, actor):
    return bool(actor) and resolve_creature_controller(
        actor,
        (encounter or {}).get("combatState") or {},
    ) == "human"


def _immutable_voice_intents(npc_voice_intents):
    """Copy once at the coordinator boundary, then reuse unchanged on retries."""
    if not npc_voice_intents:
        # No advisory this turn (a solo party, or no companion lines) is the
        # normal case, not a malformed envelope.
        return MappingProxyType({})
    canonical_voice_intents, _replaced, _residual = normalize_typography_deep(
        npc_voice_intents
    )
    normalized = normalize_npc_voice_intents(canonical_voice_intents)
    if normalized is None:
        _LOGGER.warning("Combat voice advisory envelope was invalid and omitted")
        return MappingProxyType({})
    actors = {
        actor_id: MappingProxyType(dict(row))
        for actor_id, row in normalized["actors"].items()
    }
    return MappingProxyType(
        {
            "contractVersion": normalized["contractVersion"],
            "sourceBeatId": normalized["sourceBeatId"],
            "actors": MappingProxyType(actors),
        }
    )


def _diagnostic_context_counts(spell_references):
    if not isinstance(spell_references, dict):
        return 0, 0
    candidates = spell_references.get("capabilityCandidates") or {}
    candidate_count = sum(
        len(values) for values in candidates.values() if isinstance(values, list)
    ) if isinstance(candidates, dict) else 0
    rule_count = len(spell_references.get("ruleReferences") or []) + len(
        spell_references.get("spellReferences") or {}
    )
    return candidate_count, rule_count


def _provider_failure_class(exc):
    """#1515: the typed class a contract error carries from where it was
    raised; any other failure is a provider error. Never the message's words."""
    from core.ai.combat_agent import CombatAgentContractError

    if isinstance(exc, CombatAgentContractError):
        return exc.failure_class
    return "provider_error"


def _resolution_failure_class(exc):
    if isinstance(exc, CombatIntentError):
        if isinstance(getattr(exc, "feedback", None), dict) and exc.feedback.get(
            "rulesDrift"
        ):
            return "rules_drift_reject"
        return "intent_validation_error"
    return "mechanical_resolution_error"


def _rendered_rows(rows):
    """K1: legalRows [{rowRef, name}] as correction text, or ''."""
    if not isinstance(rows, list):
        return ""
    return ", ".join(
        "%s %s" % (json.dumps(row.get("rowRef"), sort_keys=True), json.dumps(row.get("name")))
        for row in rows if isinstance(row, dict) and isinstance(row.get("rowRef"), dict)
    )


def _intent_correction(exc, batch=None):
    """Build narrow retry guidance from a deterministic intent rejection."""
    feedback = (
        getattr(exc, "feedback", {})
        if isinstance(getattr(exc, "feedback", None), dict)
        else {}
    )
    instruction = "Return a corrected full ordered intent batch."
    legal_actions = feedback.get("legalActions")
    save_ability = feedback.get("saveAbility")
    if isinstance(save_ability, dict) and save_ability.get("name"):
        # MS-a: the rejected entry is a listed save ability, not an attack
        # roll; the correction gives the adjudicated shape, not a bite.
        conditions = [
            str(name)
            for name in (save_ability.get("conditions") or [])
            if isinstance(name, str) and name
        ]
        instruction = (
            "Return a corrected full ordered intent batch. For the rejected "
            "actor, %r is a save ability, not a known attack: resubmit it "
            "with mode 'adjudicated', abilityRow %s, ability %r, save {type:%r, dc:%s, "
            "halfOnSave:%s}, targets [{combatantId, hpDelta}] (hpDelta 0 when "
            "it only imposes conditions; code rolls its listed damage dice)"
            % (
                save_ability["name"],
                json.dumps(save_ability.get("rowRef"), sort_keys=True),
                save_ability["name"],
                save_ability.get("type"),
                save_ability.get("dc"),
                "true" if save_ability.get("halfOnSave") else "false",
            )
        )
        if conditions:
            instruction += (
                " and effects [{op:'add', owner or combatantId, "
                "applyOn:'failedSave', effect:{name:%r, conditions:%s}}]"
                % (save_ability["name"], json.dumps(conditions))
            )
        instruction += "; or choose a listed known attack (its rowRef as abilityRow) instead."
    elif feedback.get("recharging"):
        # MS-b: the ability waits for its recharge die; name the rest.
        rendered = _rendered_rows(feedback.get("legalRows"))
        instruction = (
            "Return a corrected full ordered intent batch. For the rejected "
            "actor, %r is recharging (it returns on a d6 at the start of that "
            "actor's turn; the creature's recharge record shows it as spent): "
            "do not declare it this turn. Use another listed action%s or a "
            "defensive action."
            % (feedback.get("recharging"), (" (%s)" % rendered) if rendered else "")
        )
    elif _rendered_rows(feedback.get("legalRows")):
        # K1: the row is named by its listed rowRef, never by its name.
        instruction = (
            "Return a corrected full ordered intent batch. For the rejected "
            "attack, set abilityRow to exactly one listed rowRef from "
            "legalRows (%s) and ability to that row's name; ability is display "
            "text, never an ability score or skill."
        ) % _rendered_rows(feedback.get("legalRows"))
    elif isinstance(legal_actions, list) and legal_actions:
        rendered = [
            str(action).strip()
            for action in legal_actions
            if isinstance(action, str) and action.strip()
        ]
        if rendered:
            instruction = (
                "Return a corrected full ordered intent batch. For the rejected "
                "known attack, set ability to exactly one of legalActions "
                "(%s); ability is the listed weapon/action name, never an "
                "ability score or skill."
            ) % ", ".join(rendered)
    if isinstance(feedback.get("playerChargeRefusal"), list) and feedback["playerChargeRefusal"]:
        # H3b: the player keeps agency over a refused item use.
        items = ", ".join(
            "%s (%s)" % (r.get("name"), r.get("reason"))
            for r in feedback["playerChargeRefusal"] if isinstance(r, dict)
        )
        instruction = (
            "Return a corrected full ordered intent batch. The rules engine "
            "refused the PLAYER's item use: %s. Nothing was spent. Never choose "
            "another action for the player and never resolve a null action: "
            "return the player's intent with empty targets, resources and "
            "effects and requiresPlayerInput {kind:'choice', prompt} where the "
            "prompt narrates the attempt failing (the item flares with no effect "
            "or stays dark, and the bearer remembers it is spent) and asks what "
            "they do instead. If the refusal is only the count and the item's "
            "text costs less per use (one casting, all its darts or targets "
            "included), you may instead re-declare the SAME item use at that "
            "per-use cost. Keep every other intent exactly as given."
            % items
        )
    resource_refusals = feedback.get("playerResourceRefusal")
    if isinstance(resource_refusals, list) and resource_refusals:
        # #671: the player's spend the rules engine refused, by the numbers.
        spends = ", ".join(
            "%s %s, %s left" % (r.get("kind"), r.get("name"), r.get("before")) if r.get("max") is None
            else "%s %s, %s of %s left" % (r.get("kind"), r.get("name"), r.get("before"), r.get("max"))
            for r in resource_refusals if isinstance(r, dict)
        )
        instruction = (
            "Return a corrected full ordered intent batch. The rules engine "
            "refused the PLAYER's spend: %s. Nothing was spent. Never choose "
            "another action for the player and never resolve a null action: "
            "return the player's intent with empty targets, resources and "
            "effects and requiresPlayerInput {kind:'choice', prompt} saying it "
            "cannot be used and asking what they do instead. Keep every other "
            "intent exactly as given."
            % spends
        )
    limits = feedback.get("featureHealLimits")
    option_rows = [r for r in limits if isinstance(r, dict) and "options" in r] if isinstance(limits, list) else []
    if option_rows:
        # F1: the spent pool's options, by name (or Divine Spark's one other target).
        instruction += (
            " For the rejected actor, %s. Heal only as that allows, naming the option in featureName, "
            "or spend nothing; for the player, return the intent with empty targets, resources and "
            "effects and requiresPlayerInput {kind:'choice', prompt} saying so and asking what they do "
            "instead." % _feature_heal_option_fact(option_rows[0])
        )
    elif isinstance(limits, list) and limits:
        # #669: the typed limits of a class-feature heal, by the numbers.
        rendered = "; ".join(
            "%s at most %s (HP %s/%s)" % (r.get("combatantId"), r.get("allowed"), r.get("hpBefore"), r.get("max"))
            if r.get("combatantId") is not None else "no target named, so at most 0"
            for r in limits if isinstance(r, dict)
        )
        feature = next((r.get("ability") for r in limits if isinstance(r, dict) and r.get("ability")), "the feature")
        instruction += (
            " For the rejected actor, %s restores only creatures at or below half their HP maximum, and none "
            "above half: %s. A target whose limit is 0 cannot be chosen. If no target can be healed, spend "
            "nothing; for the player, return the intent with empty targets, resources and effects and "
            "requiresPlayerInput {kind:'choice', prompt} saying so and asking what they do instead."
            % (feature, rendered)
        )
    removals = feedback.get("removalRefusals")
    if isinstance(removals, list) and removals:
        # #725: why each remove op was refused, and the one re-rule.
        named = []
        for refusal in removals:
            if not isinstance(refusal, dict):
                continue
            if refusal.get("reason") == "mustUseOwner":
                # Refused before any match was tried, so the effect may be real:
                # ask to resend it with the owner, not to drop it (review-946-r0).
                named.append("a remove op for %s uses owner %r, never combatantId: resend it with "
                             "owner %r and the same effect or condition."
                             % (refusal.get("combatantId"), refusal.get("owner"), refusal.get("owner")))
            else:
                current = ", ".join(str(name) for name in refusal.get("currentEffects") or [] if name)
                named.append("%s has no effect or condition named %r (current effects: %s): there is "
                             "nothing to remove; drop that remove op."
                             % (refusal.get("owner") or refusal.get("combatantId"),
                                refusal.get("reference"), current or "none"))
        if named:
            instruction += (
                " " + " ".join(named) + " Keep the rest of the action as given. If your next "
                "batch still carries a remove op for this actor that cannot be matched, code drops "
                "it as ruled and resolves the rest."
            )
    keep_targets = feedback.get("keepTargets")
    if isinstance(keep_targets, list) and keep_targets:
        # R1: the stated hit stays; only playerRoll is corrected.
        instruction += (
            " Keep the rejected actor's targets and hpDelta exactly as given (%s); correct only "
            "playerRoll." % json.dumps(keep_targets, sort_keys=True)
        )
    bonus_names = feedback.get("bonusActionNames")
    bonus_problem = feedback.get("bonusActionProblem")
    if isinstance(bonus_names, list) and isinstance(bonus_problem, str):
        # R2: the rejected actor's typed Bonus Actions (bonusActionNames) and
        # what was wrong with the one given.
        if feedback.get("bonusActionNameRefused") is True:
            instruction += (
                " For the rejected actor, bonusAction.featureName must be exactly one of %s; otherwise "
                "leave bonusAction out and keep the Action as given."
                % (", ".join(repr(str(name)) for name in bonus_names) or "none (it has no Bonus Action)")
            )
        else:
            instruction += (
                " For the rejected actor, correct only its bonusAction (%s) and keep the Action as given."
                % bonus_problem
            )
    if feedback.get("multiRollRequest"):
        instruction += (
            " requiresPlayerInput must ask for exactly one next roll or "
            "choice. Ask only for the earliest unresolved roll and use one "
            "exact spellName; a later pass may request the next roll."
        )
    legal_targets = feedback.get("legalTargets")
    if isinstance(legal_targets, list):
        rendered_targets = [
            str(target).strip()
            for target in legal_targets
            if isinstance(target, str) and target.strip()
        ]
        if rendered_targets:
            instruction += (
                " For the rejected actor, targetId must be exactly one of "
                "legalTargets (%s), or choose a non-attack action."
                % ", ".join(rendered_targets)
            )
            if feedback.get("targetDown") is True:
                instruction += (
                    " The creatures list shows HP at the start of this window;"
                    " code resolves your intents in order with this round's"
                    " dice, so the rejected target is at 0 HP by the time the"
                    " rejected actor acts BECAUSE of the earlier intents in"
                    " your own batch. That is not a contradiction of creatures"
                    " and not a reason to move any other actor: redirecting"
                    " earlier attacks onto the legal target changes the"
                    " projection and drops that target instead, which repeats"
                    " this rejection. Keep every earlier intent exactly as"
                    " given and change only the rejected actor."
                )
        else:
            instruction += (
                " No legalTargets remain; the rejected actor must choose a "
                "non-attack action."
            )
    correction = {
        "error": str(exc),
        "actorId": getattr(exc, "actor_id", None),
        "details": feedback,
        "instruction": instruction,
    }
    intents = batch.get("intents") if isinstance(batch, dict) else None
    rejected_actor_id = getattr(exc, "actor_id", None)
    if isinstance(intents, list) and isinstance(rejected_actor_id, str):
        rejected_index = next(
            (
                index
                for index, intent in enumerate(intents)
                if isinstance(intent, dict)
                and intent.get("actorId") == rejected_actor_id
            ),
            None,
        )
        if rejected_index:
            validated_prefix = [
                deepcopy(intent)
                for intent in intents[:rejected_index]
                if isinstance(intent, dict)
            ]
            if len(validated_prefix) == rejected_index:
                correction["validatedIntents"] = validated_prefix
                correction["instruction"] += (
                    " Reuse validatedIntents unchanged for those earlier "
                    "actors; correct the rejected actor and regenerate only "
                    "the unvalidated remainder."
                )
    return correction


def _asked_slot_level(encounter, batch, actor_id, request):
    """#942: the slot level a player's roll request asks its dice at, read as
    the roll audit reads it (the own slot the cast spends, then its typed
    slotLevel); None for anything but a cast, or no level."""
    from core.ai import srd_roll_contracts
    actor = combatant_by_id(encounter, actor_id) if isinstance(actor_id, str) else None
    intents = batch.get("intents") if isinstance(batch, dict) else None
    intent = next((item for item in intents or []
                   if isinstance(item, dict) and item.get("actorId") == actor_id), None)
    if actor is None or intent is None or intent.get("action") != "cast":
        return None
    level = srd_roll_contracts._slot_level(intent, request if isinstance(request, dict) else {},
                                           actor.get("name"))
    return level if type(level) is int and 1 <= level <= 9 else None


def _sole_human(encounter, pending):
    """The exchange names no caster, so the window must identify just one player."""
    humans = [actor for actor in encounter.get("creatures") or []
              if actor.get("combatantId") in (pending.get("actorIds") or [])
              and _is_human_controlled(encounter, actor)]
    return humans[0] if len(humans) == 1 else None


def _asked_ready_spell(encounter, characters, batch, actor_id, request, *, pending=None):
    """The spell the planner's own question stands in the way of: the player's
    cast came back as a question of kind choice, while their sheet has the
    spell ready with a slot left (its name), else None. Typed fields only: the
    question may be right for another reason, so it is never taken back."""
    from core.combat.listed_casts import ready_with_a_slot

    actor = combatant_by_id(encounter, actor_id) if isinstance(actor_id, str) else None
    intents = batch.get("intents") if isinstance(batch, dict) else None
    intent = next((item for item in intents or []
                   if isinstance(item, dict) and item.get("actorId") == actor_id), None)
    if (actor is None or intent is None or not _is_human_controlled(encounter, actor)
            or (pending is not None and actor is not _sole_human(encounter, pending))
            or not isinstance(request, dict) or request.get("kind") != "choice"
            or request != intent.get("requiresPlayerInput")):
        return None
    return ready_with_a_slot((characters or {}).get(actor.get("name")), intent)


def _asked_save_dc(request):
    """Item 10 (r2): the typed dc of a player save request, or None."""
    if not isinstance(request, dict) or str(request.get("phase") or "").strip().lower() != "save":
        return None
    dc = request.get("dc")
    return dc if type(dc) is int and dc > 0 else None


def _check_asked_save_dc(batch, corrected_actors):
    """Item 10 (r2): the player's save is scored at the DC it was asked at
    (playerRoll.requestedDc, typed when the request was made). A save.dc that
    differs goes back once per actor as a correction naming the asked DC;
    after that the engine scores the asked DC and journals the difference."""
    for intent in (batch.get("intents") if isinstance(batch, dict) else None) or []:
        if not isinstance(intent, dict) or intent.get("actorId") in corrected_actors:
            continue
        roll = intent.get("playerRoll")
        asked = roll.get("requestedDc") if isinstance(roll, dict) else None
        save = intent.get("save")
        if type(asked) is not int or not isinstance(save, dict) or save.get("dc") == asked:
            continue
        raise CombatIntentError(
            "the player's save was asked at DC %d; set save.dc to %d (not %r)" % (asked, asked, save.get("dc")),
            intent.get("actorId"),
            {"askedSaveDc": asked, "retryable": True},
        )


def _check_asked_slot_level(encounter, pending, batch):
    """#942 (D-942-1 A): the roll the player just answered was asked at a slot
    level (the previous exchange's requestedSlotLevel), so the human's cast
    spends an own slot of that level; another level is a correction and the
    player's dice stay. An exchange saved without the field checks nothing."""
    from core.ai import srd_roll_contracts
    exchanges = live_exchanges(pending)
    previous = exchanges[-2] if len(exchanges) >= 2 and isinstance(exchanges[-2], dict) else {}
    asked = previous.get("requestedSlotLevel")
    if type(asked) is not int:
        return
    for intent in (batch.get("intents") if isinstance(batch, dict) else None) or []:
        if not isinstance(intent, dict) or intent.get("action") != "cast":
            continue
        actor = combatant_by_id(encounter, intent.get("actorId"))
        if not _is_human_controlled(encounter, actor):
            continue
        spent = srd_roll_contracts._spent_slot_level(intent, actor.get("name"))
        if spent is not None and spent != asked:
            raise CombatIntentError(
                "the player's dice for %s were rolled for a level%d slot; spend a level%d slot, "
                "not level%d" % (intent.get("ability") or "the spell", asked, asked, spent),
                intent.get("actorId"), {"askedSlotLevel": asked})


def _each_die_ask(request, terms):
    """Code's ask again for an open typed roll that got too few or too many
    numbers, in the words of the auto-hit spell's (#652): "One number for each
    die, please: two d8s for healing, or I can roll them.\""""
    dice = " and ".join(_spoken_dice(count, sides) for count, sides in terms)
    purpose = _GAME_ROLL_PURPOSE.get(str(request.get("requestedPhase") or "").strip().casefold())
    asked = "%s%s" % (dice, " " + purpose if purpose else "")
    if sum(count for count, _sides in terms) == 1:
        return "One number, please: %s, or I can roll it." % asked
    return "One number for each die, please: %s, or I can roll them." % asked


def _ask_again_for_each_die(pending, text):
    """Bare numbers for the model's open typed roll, but not one for each die
    (a total, say): the player is asked again at no call, and the ask stays
    open as it was. T096 could only copy them, and a true copy that is short or
    long is no answer it can mend. Any other line goes on as before."""
    exchanges = live_exchanges(pending)
    asked = exchanges[-1] if exchanges else {}
    terms = _roll_die_terms(asked.get("requestedRoll")) if asked.get("dmRequest") else None
    if (terms and isinstance(text, str) and _FACE_LIST.match(text)
            and len(re.findall(r"\d+", text)) != sum(count for count, _sides in terms)):
        raise CombatTurnPaused("The open roll wants one number for each die",
                               player_message=_each_die_ask(asked, terms))


def _checked_retry_faces(request, answer):
    """A stopped answer can retain only the exact dice its live ask requested."""
    faces = answer.get("retryFaces")
    if (not isinstance(faces, list) or not faces or not request.get("dmRequest")
            or answer.get("dmRequest") or answer.get("rolledBy") or answer.get("verifiedWeaponFaces")):
        return None
    terms = _roll_die_terms(request.get("requestedRoll"))
    if terms and len(faces) == len(terms) and all(
        isinstance(group, list) and len(group) == count and count > 0
        and all(type(face) is int and 1 <= face <= sides for face in group)
        for group, (count, sides) in zip(faces, terms)
    ):
        return faces
    return None


def _check_answered_roll_faces(encounter_path, encounter, pending, batch, voice_intents=None, reply=None,
                                correction=None):
    """3b (D-KW-8): the faces of the roll the player just answered are a typed
    field, playerRoll={phase, faces: one list per die term}; code never reads
    them from the player's sentence. The model copies the player's numbers;
    when the game rolled them (#877) code writes them from the stored faces.
    When the player asked the game to roll in their own words, the model
    returns playerRoll={gameRolls: true}: code rolls the request's typed dice
    once, records them, and returns _GAME_ROLL_RERULE so T096 rules again with
    them (#1118, D-1118-1). They are checked against the typed request (the
    previous exchange's requestedRoll): a wrong shape is a correction, a face
    the die cannot show asks the player again, and a playerRoll with no typed
    request behind it is dropped. Too few or too many numbers are the player's
    too: they are asked again, in code's words (_each_die_ask). The engine
    scores a checked save (resolver)."""
    exchanges = live_exchanges(pending)
    previous = exchanges[-2] if len(exchanges) >= 2 and isinstance(exchanges[-2], dict) else {}
    last = exchanges[-1] if exchanges and isinstance(exchanges[-1], dict) else {}
    terms = (_roll_die_terms(previous.get("requestedRoll"))
             if previous.get("dmRequest") and not last.get("dmRequest") else None)
    retry_faces = _checked_retry_faces(previous, last)
    phase = previous.get("requestedPhase")
    phase = phase.strip().lower() if isinstance(phase, str) else None
    for intent in (batch.get("intents") if isinstance(batch, dict) else None) or []:
        if not isinstance(intent, dict):
            continue
        actor = combatant_by_id(encounter, intent.get("actorId"))
        if not terms or not _is_human_controlled(encounter, actor):
            intent.pop("playerRoll", None)
            continue
        if last.get("verifiedWeaponFaces") and previous.get("weaponRoll"):
            intent["playerRoll"] = {"phase": phase, "faces": deepcopy(last["verifiedWeaponFaces"])}
        elif retry_faces:
            intent["playerRoll"] = {"phase": phase, "faces": deepcopy(retry_faces)}
        elif last.get("rolledBy") == "game" and isinstance(last.get("rolledFaces"), list):
            intent["playerRoll"] = {"phase": phase, "faces": deepcopy(last["rolledFaces"])}
        roll = intent.get("playerRoll")
        if roll is None:
            continue
        if isinstance(roll, dict) and roll.get("gameRolls") is True and "rolledBy" in last:
            # An answer already marked as rolled is never rolled again: with
            # its faces they were filled above; without them it is dropped.
            intent.pop("playerRoll", None)
            continue
        if isinstance(roll, dict) and roll.get("gameRolls") is True:
            # #1118 (D-1118-1): the typed answer that the game rolls this
            # request. It is rolled once: an answered request (rolledBy above)
            # already holds its faces. When the mark writes nothing, the turn
            # changed on disk since it was loaded: T096 rules again from it too,
            # never from this ruling made without the dice.
            faces = _roll_terms(terms)
            if mark_pending_game_roll(encounter_path, pending.get("turnId"), last.get("playerInput"), faces,
                                      invocation_claim=(reply or {}).get("invocation_claim"),
                                      expected_ask=ask_occurrence(pending, answered=True)):
                _show_game_roll(previous, faces)
            return _GAME_ROLL_RERULE
        faces = roll.get("faces") if isinstance(roll, dict) else None
        shaped = (
            isinstance(faces, list)
            and len(faces) == len(terms)
            and all(
                isinstance(group, list) and len(group) == count and all(type(face) is int for face in group)
                for group, (count, _sides) in zip(faces, terms)
            )
        )
        numbers = (sum(len(group) for group in faces)
                   if isinstance(faces, list) and all(isinstance(group, list) for group in faces) else 0)
        if (isinstance(faces, list) and all(group == [] for group in faces)
                and intent.get("requiresPlayerInput")):
            # No dice came with the line, and the reply asks for them (or something else) again.
            intent.pop("playerRoll")
            continue
        # The planner may have miscopied a good answer: it is corrected once before the player is asked.
        told = isinstance(correction, dict) and isinstance((correction.get("details") or {}).get("playerRoll"), dict)
        miscounted = told and numbers > 0 and numbers != sum(count for count, _sides in terms)
        labelled = phase is None or str(roll.get("phase") or "").strip().lower() == phase
        hit = _stated_hit(intent)
        if (shaped and not labelled and hit
                and all(1 <= face <= sides for group, (_count, sides) in zip(faces, terms) for face in group)):
            # R1: the requested faces are there and the intent states a hit;
            # only the phase label is wrong, so the hit stands as answered.
            record_combat_diagnostic(
                record_type="window_outcome",
                callsite="T096",
                outcome="answered_roll_phase_relabelled",
                encounter_id=encounter.get("encounterId"),
                turn_id=pending.get("turnId"),
                revision=(encounter.get("combatState") or {}).get("revision"),
                round_number=(encounter.get("combatState") or {}).get("round"),
                window_kind="player",
                actor_count=len(pending.get("actorIds") or []),
            )
        elif not miscounted and not (shaped and labelled):
            feedback = {"playerRoll": {"requestedRoll": previous.get("requestedRoll"), "phase": phase}}
            if hit and phase == "damage":
                # R1: a damage roll answers a hit already ruled; the correction
                # is about playerRoll only, so the stated hit rides along and a
                # retry that drops it can be held to it.
                feedback["keepTargets"] = hit
            raise CombatIntentError(
                "playerRoll must hold the player's faces for the requested %s%s: the phase and one "
                "list of integers per die term, in order"
                % (previous.get("requestedRoll"), " (%s)" % phase if phase else ""),
                intent.get("actorId"),
                feedback,
            )
        for group, (_count, sides) in zip(faces, terms):
            if not miscounted and all(1 <= face <= sides for face in group):
                continue
            # C2b (#1118, D-1118-4 A): the typed request is kept (re-stored
            # first, as the player saw it); the DM says the numbers do not fit
            # and asks again in its own words, which then replace the shown ask.
            restore = dict(
                requested_die=previous.get("requestedDie"),
                requested_phase=previous.get("requestedPhase"),
                npc_voice_intents=voice_intents,
                requested_roll=previous.get("requestedRoll"),
                requested_check=previous.get("requestedCheck"),
                requested_slot_level=previous.get("requestedSlotLevel"),
                requested_dc=previous.get("requestedDc"),
                attack_binding=previous.get("attackBinding"),
                weapon_roll=previous.get("weaponRoll"),
                dice_refused=True,
                timeout_seconds=None,
            )
            message = (_each_die_ask(previous, terms) if miscounted
                       else str(previous.get("dmRequest") or "").strip())
            if restore["attack_binding"] is not None:
                restore["expected_pending"] = pending
                restore["invocation_claim"] = (reply or {}).get("invocation_claim")
                restore["character_paths"] = (reply or {}).get("character_paths")
            saved = record_pending_player_request(encounter_path, pending.get("turnId"), message, **restore)
            asked = {"label": phase or "roll", "phase": phase,
                     "dice": [{"count": count, "sides": die} for count, die in terms], "eachDie": False}
            reworded = None if miscounted else _open_roll_reply(
                encounter, pending, str(last.get("playerInput") or ""), asked, reply, follow_up=False, unfitting=True)
            if reworded is not None:
                message = reworded
                if saved is not None:
                    restore["expected_pending"] = saved
                record_pending_player_request(encounter_path, pending.get("turnId"), message, **restore)
            record_combat_diagnostic(
                record_type="window_outcome",
                callsite="T096",
                outcome="player_roll_rejected",
                encounter_id=encounter.get("encounterId"),
                turn_id=pending.get("turnId"),
                revision=(encounter.get("combatState") or {}).get("revision"),
                round_number=(encounter.get("combatState") or {}).get("round"),
                window_kind="player",
                actor_count=len(pending.get("actorIds") or []),
            )
            raise CombatTurnPaused(
                "Player supplied a face outside the typed roll request",
                player_message=message,
            )
        roll["phase"] = phase
        roll["requestedRoll"] = previous.get("requestedRoll")
        asked_dc = previous.get("requestedDc")
        if phase == "save" and type(asked_dc) is int:
            # Item 10 (r2): the save is scored at the DC it was asked at.
            roll["requestedDc"] = asked_dc
        else:
            roll.pop("requestedDc", None)


def _answered_rolls(pending, kept=None):
    """#1111: this turn's answered model roll requests, oldest first. A request
    exchange carries the typed requestedRoll (a code phase's ask carries only
    requestedDie and is never counted); the next exchange answers it when dice
    came in with it. Faces are the game's stored rolledFaces, else the player's
    faces 3b accepted on an earlier attempt of this window (``kept``, by answer
    index), else None: bare numbers or the dice tray's line, or an answer read
    in an earlier window (``diceRead``).
    Any other line, a question say, leaves the request open, and so do dice
    that did not fit it (``diceRefused``): T096 may ask for the same dice again."""
    exchanges = pending.get("playerExchanges") if isinstance(pending, dict) else None
    exchanges = exchanges if isinstance(exchanges, list) else []
    answered = []
    for index in range(1, len(exchanges)):
        request, answer = exchanges[index - 1], exchanges[index]
        if not isinstance(request, dict) or not isinstance(answer, dict):
            continue
        if request.get("withdrawn") is True or answer.get("withdrawn") is True or not request.get("dmRequest"):
            continue
        if index < len(exchanges) - 1 and _checked_retry_faces(request, answer):
            # A different action followed the stop. Even a bare numeric answer is no longer owed.
            continue
        terms = _roll_die_terms(request.get("requestedRoll"))
        if not terms:
            continue
        if answer.get("rolledBy") == "game" and isinstance(answer.get("rolledFaces"), list):
            faces, source = deepcopy(answer["rolledFaces"]), "game"
        else:
            faces, source = deepcopy(answer.get("verifiedWeaponFaces") or (kept or {}).get(index)), "player"
            said = str(answer.get("playerInput") or "")
            if (faces is None and answer.get("diceRead") is not True
                    and not (_FACE_LIST.match(said) or _TRAY_SENTENCE.match(said))):
                continue
            if answer.get("diceRefused") is True:
                continue
        phase = str(request.get("requestedPhase") or "").strip().casefold()
        answered.append({"phase": phase, "requestedRoll": request.get("requestedRoll"),
                         "terms": [list(term) for term in terms], "faces": faces, "source": source})
        if request.get("weaponRoll"):
            answered[-1]["weaponRoll"] = deepcopy(request["weaponRoll"])
    return answered


def _keep_accepted_faces(pending, batch, kept):
    """#1111: remember the player's faces 3b accepted for the answered request,
    by the answer's index, so a correction retry that drops them keeps them."""
    exchanges = pending.get("playerExchanges") if isinstance(pending, dict) else None
    if not isinstance(exchanges, list) or not exchanges:
        return
    for intent in (batch.get("intents") if isinstance(batch, dict) else None) or []:
        roll = intent.get("playerRoll") if isinstance(intent, dict) else None
        if isinstance(roll, dict) and roll.get("requestedRoll") and isinstance(roll.get("faces"), list):
            kept[len(exchanges) - 1] = deepcopy(roll["faces"])


def _keep_answered_roll(batch, encounter, pending, kept=None):
    """#1111 (option A): a player roll request that a roll already answered
    this turn asks for again is never shown. Matched on the typed phase and
    die terms; a request beyond what the intent can use (its typed attacks for
    an attack or damage roll, else one) is the repeat. The answer's faces go
    into playerRoll; an intent that states no outcome, or an answer whose
    faces code never had, gets one correction naming them instead. Returns
    the kept records."""
    answered = _answered_rolls(pending, kept)
    if not answered:
        return []
    records = []
    for intent in (batch or {}).get("intents", []) or []:
        if not isinstance(intent, dict):
            continue
        actor = combatant_by_id(encounter, intent.get("actorId"))
        request = intent.get("requiresPlayerInput")
        if (not isinstance(actor, dict) or not _is_human_controlled(encounter, actor)
                or not isinstance(request, dict) or request.get("kind") != "roll"):
            continue
        phase = str(request.get("phase") or "").strip().casefold()
        terms = _roll_die_terms(request.get("die"))
        same = [item for item in answered
                if item["phase"] == phase and terms and item["terms"] == [list(term) for term in terms]]
        attacks = intent.get("attacks")
        allowed = (attacks if _roll_request_purpose(request) in ("attack", "damage")
                   and type(attacks) is int and attacks >= 1 else 1)
        if len(same) < allowed:
            continue
        latest = same[-1]
        stated = bool(intent.get("targets")) or bool(intent.get("effects"))
        if latest["faces"] is None or not stated:
            known = (": %s" % " and ".join(str(face) for group in latest["faces"] for face in group)
                     if latest["faces"] is not None else "")
            raise CombatIntentError(
                "The %s roll (%s) was already answered this turn%s. Rule it from that answer "
                "(targets with hpDelta, 0 on a miss; the faces in playerRoll) and do not ask "
                "the player for it again." % (phase or "requested", latest["requestedRoll"], known),
                intent.get("actorId"),
                {"answeredRoll": {"phase": phase, "requestedRoll": latest["requestedRoll"],
                                  "faces": deepcopy(latest["faces"])},
                 "retryable": True},
            )
        intent.pop("requiresPlayerInput", None)
        intent["playerRoll"] = {"phase": phase, "requestedRoll": latest["requestedRoll"],
                                "faces": deepcopy(latest["faces"])}
        records.append({"actorId": intent.get("actorId"), "phase": phase,
                        "requestedRoll": latest["requestedRoll"], "source": latest["source"]})
    return records


def _weapon_target(intent):
    if intent.get("targetId"):
        return intent["targetId"]
    targets = intent.get("targets")
    if isinstance(targets, list) and len(targets) == 1 and isinstance(targets[0], dict):
        return targets[0].get("combatantId")
    return None


def _bind_weapon_answer(intent, pending, answered):
    """Only the same actor and target can use a weapon receipt. A later
    declaration can omit the row, but cannot replace one already rolled."""
    target = _weapon_target(intent)
    last = next((x for x in reversed(live_exchanges(pending)) if x.get("codeWeaponDamage")), {})
    native = last.get("codeWeaponDamage")
    answered_row = next((a["weaponRoll"] for a in reversed(answered) if a.get("weaponRoll")), None)
    bound = native or answered_row or next(
        (x["weaponRoll"] for x in reversed(live_exchanges(pending)) if x.get("weaponRoll")), None)
    if (not isinstance(bound, dict) or bound.get("actorId") != intent["actorId"]
            or not isinstance(bound.get("abilityRow"), dict) or not bound.get("targetId")
            or target and bound["targetId"] != target):
        return
    if not target and not intent.get("targets"):
        intent["targetId"] = bound["targetId"]
    if not intent.get("abilityRow") or intent.get("attacks", 1) == 1:
        intent["abilityRow"] = deepcopy(bound["abilityRow"])
    if bound is answered_row and "keptFaces" in bound and bound["abilityRow"] == intent["abilityRow"]:
        # The recovery card was the missing damage term. A repeated T096
        # request cannot replace that answer with another full roll.
        request = intent.get("requiresPlayerInput")
        if _roll_request_purpose(request) == "damage":
            intent.pop("requiresPlayerInput")
        if not intent.get("targets"):
            intent["targets"] = [{"combatantId": bound["targetId"], "hpDelta": 0}]
    if native and native["abilityRow"] == intent["abilityRow"]:
        proof = deepcopy(native)
        # Older game receipts kept the faces beside the proof.
        if "damage" not in proof and last.get("rolledBy") == "game" and last.get("rolledFaces"):
            proof["damageFaces"] = deepcopy(last["rolledFaces"][0])
        intent["codeWeaponDamage"] = proof
        if proof.get("hitSpell"):
            # Divine Smite, cast on this hit and rolled with it, is paid and dealt with it.
            intent["bonusAction"] = deepcopy(proof["hitSpell"])


def _attach_answered_rolls(batch, encounter, pending, kept=None):
    """#1111: the human intent carries this turn's answered dice with faces as
    a typed record (answeredRolls), so its adjudicated event records the dice
    the ruling used. A save is left out: a scored save records its own.
    #1666: riderRolls, the rider dice split from the answer, come only from
    here; a model-written one is dropped."""
    answered = [item for item in _answered_rolls(pending, kept)
                if item["faces"] is not None and item["phase"] != "save"]
    riders = _rider_answers(pending)
    for intent in (batch or {}).get("intents", []) or []:
        if isinstance(intent, dict):
            intent.pop("riderRolls", None)
            intent.pop("answeredRolls", None)
            intent.pop("codeWeaponDamage", None)
        actor = combatant_by_id(encounter, intent.get("actorId")) if isinstance(intent, dict) else None
        if isinstance(actor, dict) and _is_human_controlled(encounter, actor) and intent.get("mode") == "adjudicated":
            if answered:
                intent["answeredRolls"] = [
                    {"purpose": _roll_request_purpose({"phase": item["phase"]}) or item["phase"],
                     "terms": deepcopy(item["terms"]), "faces": deepcopy(item["faces"]), "source": item["source"],
                     **({"weaponRoll": item["weaponRoll"]} if "weaponRoll" in item else {})}
                    for item in answered
                ]
            if intent.get("action") == "attack":
                _bind_weapon_answer(intent, pending, answered)
            if riders:
                intent["riderRolls"] = deepcopy(riders)


def _stated_hit(intent):
    """R1: copies of the intent's targets that take damage (an int hpDelta
    below 0), or None."""
    targets = intent.get("targets") if isinstance(intent, dict) else None
    hit = [
        deepcopy(target)
        for target in (targets if isinstance(targets, list) else [])
        if isinstance(target, dict) and type(target.get("hpDelta")) is int and target["hpDelta"] < 0
    ]
    return hit or None


def _keep_stated_hit(batch, correction):
    """R1 (never lose a stated hit): a damage roll's playerRoll correction
    carries the hit the rejected intent stated (keepTargets, set only for a
    damage request). A retry that answers it with no hit for that actor is
    asked once more; a second such retry gets the model's own earlier hit
    back instead of committing the answered damage on nobody."""
    details = correction.get("details") if isinstance(correction, dict) else None
    if not isinstance(details, dict):
        return
    keep = details.get("keepTargets")
    asked = details.get("playerRoll")
    actor_id = correction.get("actorId")
    if not keep or not isinstance(asked, dict) or not isinstance(actor_id, str):
        return
    for intent in (batch.get("intents") if isinstance(batch, dict) else None) or []:
        if not isinstance(intent, dict) or intent.get("actorId") != actor_id or _stated_hit(intent):
            continue
        if not details.get("keptHitAsked"):
            raise CombatIntentError(
                "the answered %s damage roll belongs to the hit stated before the correction: keep "
                "this intent's targets and hpDelta exactly as given and correct only playerRoll"
                % (asked.get("requestedRoll") or "requested"),
                actor_id,
                {"playerRoll": deepcopy(asked), "keepTargets": deepcopy(keep), "keptHitAsked": True},
            )
        intent["targets"] = deepcopy(keep)
        record_combat_diagnostic(
            record_type="window_outcome",
            callsite="T096",
            outcome="answered_roll_hit_kept",
        )


def _reconcile_validated_prefix(batch, correction):
    """#435: the intents the last correction validated are kept as validated.

    A corrected batch takes the correction's validatedIntents (by actorId) in
    their validated order, then the model's intents for every other actor in
    the model's order: a validated actor the model changed or dropped gets its
    validated intent back. Only the latest correction locks; the rejected
    actor and the remainder stay the model's. The batch is then validated
    and resolved in full as before."""
    validated = correction.get("validatedIntents") if isinstance(correction, dict) else None
    intents = batch.get("intents") if isinstance(batch, dict) else None
    if not isinstance(validated, list) or not validated or not isinstance(intents, list):
        return batch
    if not all(isinstance(intent, dict) and isinstance(intent.get("actorId"), str) for intent in validated):
        return batch
    locked = {intent["actorId"] for intent in validated}
    remainder = [
        intent for intent in intents
        if not (isinstance(intent, dict) and intent.get("actorId") in locked)
    ]
    reconciled = [deepcopy(intent) for intent in validated] + remainder
    if reconciled != intents:
        _LOGGER.info("#435: kept %d validated intent(s) from the correction", len(validated))
    batch = dict(batch)
    batch["intents"] = reconciled
    return batch


def _apply_trusted_spell_durations(batch, spell_references, now_scalar=None):
    """Overlay exact fixed SRD durations onto matching provider effects.

    The provider still chooses whether an effect exists and its targets. This
    only prevents a spell listed in spellActionIndex from silently degrading to
    the resolver's encounter-only default when the model omits duration fields.
    """
    if (
        not isinstance(batch, dict)
        or not isinstance(spell_references, dict)
        or type(now_scalar) is not int
    ):
        return batch
    from core.effects.clock import display_iso_from_scalar, fixed_duration_seconds
    from core.effects.lifecycle import enter_combat_effect

    # Every spell on a window actor's sheet is listed there, so a cast keeps
    # its fixed SRD duration whether or not the player's words named it.
    references = spell_references.get("spellActionIndex")
    if not isinstance(references, list):
        return batch
    trusted = {}
    for reference in references:
        if not isinstance(reference, dict):
            continue
        name = reference.get("name")
        parsed = fixed_duration_seconds(reference.get("duration"))
        if isinstance(name, str) and name.strip() and parsed:
            trusted[name.strip().casefold()] = (
                parsed,
                reference.get("duration").strip(),
            )
    if not trusted:
        return batch

    def trusted_duration(effect_name):
        # The effect name is matched only as a whole value. A display name
        # such as "Aid (2nd-level)" takes its duration from the intent's
        # typed spell fields below, never from reading the name (D-KW-7).
        if not isinstance(effect_name, str):
            return None
        return trusted.get(effect_name.strip().casefold())

    normalized = deepcopy(batch)
    intents = [intent for intent in normalized.get("intents") or [] if isinstance(intent, dict)]
    for intent in intents + [cast for cast in map(bonus_cast, intents) if cast]:
        intent_duration = None
        for field in ("spellName", "spell", "ability", "action"):
            value = intent.get(field)
            if not isinstance(value, str):
                continue
            intent_duration = trusted.get(value.strip().casefold())
            if intent_duration:
                break
        for operation in intent.get("effects") or []:
            if (
                not isinstance(operation, dict)
                or operation.get("op") != "add"
                or not isinstance(operation.get("effect"), dict)
            ):
                continue
            effect = operation["effect"]
            name = effect.get("name")
            duration = trusted_duration(name) or intent_duration
            if not duration:
                continue
            (duration_kind, duration_seconds), display_duration = duration
            effect["durationKind"] = duration_kind
            effect["duration"] = display_duration
            effect["expiration"] = display_iso_from_scalar(
                now_scalar + duration_seconds
            )
            operation["effect"] = enter_combat_effect(effect, now_scalar)
    return normalized


def _set_combat_retry_status():
    try:
        from core.managers.status_manager import status_manager

        status_manager.update_progress("The DM is checking the ruling...")
    except Exception:
        pass


def _require_current_invocation(invocation_claim):
    if invocation_claim is None:
        return
    from core.combat.invocation import require_current_invocation

    require_current_invocation(invocation_claim)


def _same_item_spent(events, refusals):
    """True when the resolved events spend, through the engine, an item the
    player's refused use named (the same owner and item, by value)."""
    wanted = {(r.get("owner"), r.get("name")) for r in refusals or [] if isinstance(r, dict)}
    return any(
        isinstance(resource, dict) and resource.get("kind") == "charges" and resource.get("engine") is True
        and (resource.get("owner"), resource.get("name")) in wanted
        for event in events or [] if isinstance(event, dict)
        for resource in event.get("resources") or []
    )


def _feature_heal_option_fact(row):
    """F1: a refused pool heal's rule, said plainly: the pool's options the
    actor has, none, or Divine Spark's one other target."""
    if row.get("target"):
        return "%s heals exactly one other creature, never the caster" % row.get("ability")
    if row.get("options"):
        return "%s heals only as %s" % (row.get("pool"), " or ".join(row["options"]))
    return "%s has no heal option" % row.get("pool")


def _same_feature_used(events, limits):
    """#669: True when the resolved events still use the class feature the
    refused heal named, by the same actor (the typed featureName, else the
    ability, read by feature_heal_key as the resolver matched it), or (F1)
    still spend the refused pool."""
    wanted = {(r.get("actorId"), feature_heal_key(r.get("ability")))
              for r in limits or [] if isinstance(r, dict)}
    pools = {(r.get("actorId"), feature_heal_key(r.get("pool")))
             for r in limits or [] if isinstance(r, dict) and r.get("pool")}
    return any(
        isinstance(event, dict)
        and ((event.get("actorId"), feature_heal_key(intent_feature_name(event.get("intent")))) in wanted
             or any((event.get("actorId"), feature_heal_key(resource.get("name"))) in pools
                    for resource in event.get("resources") or []
                    if isinstance(resource, dict) and resource.get("kind") == "featureUse"))
        for event in events or []
    )


def _pause_for_refused_feature_heal(encounter_path, pending, limits, voice_intents):
    """#669: the player's feature heal broke its typed limit and the correction
    chose another action instead of asking. Record the DM's question on the
    pending turn and pause, as H3b does for a refused item use."""
    parts = []
    for limit in limits or []:
        if not isinstance(limit, dict):
            continue
        _LOGGER.info("FH: paused for the player: %s limited to %s for %s",
                     limit.get("ability"), limit.get("allowed"), limit.get("combatantId"))
        if "options" in limit:
            parts.append(_feature_heal_option_fact(limit))
            continue
        if limit.get("combatantId") is None:
            parts.append("%s has no target it can heal" % limit.get("ability"))
            continue
        parts.append("%s can restore at most %s to that target (HP %s of %s)" % (
            limit.get("ability"), limit.get("allowed"), limit.get("hpBefore"), limit.get("max")))
    message = "%s. Nothing was spent. What do you do instead?" % (
        "; ".join(parts) or "That healing cannot be used that way")
    record_pending_player_request(
        encounter_path,
        pending.get("turnId"),
        message,
        npc_voice_intents=voice_intents,
    )
    raise CombatTurnPaused(
        "The player's feature heal broke its limit; waiting for the player's choice",
        player_message=message,
    )


def _pause_for_refused_item(encounter_path, pending, refusals, voice_intents):
    """H3b fail-safe: the player's item use was refused and the correction did
    not ask the player. Record the DM's question on the pending turn and pause:
    nothing is staged, the round does not fire, and the player chooses again."""
    facts = {
        "short": "it does not hold enough charges for that",
        "destroyed": "it was destroyed when its last charge was spent",
        "clock": "its charges cannot be counted right now (the game clock could not be read)",
        "unavailable": "the rules engine is not answering right now",
    }
    parts = []
    for refusal in refusals or []:
        if not isinstance(refusal, dict) or not refusal.get("name"):
            continue
        _LOGGER.info("H3b: paused for the player: %s refused (%s)", refusal.get("name"), refusal.get("reason"))
        parts.append("Your %s does not answer: %s" % (
            refusal["name"], facts.get(refusal.get("fact"), "it cannot be used right now")))
    message = "%s. Nothing was spent. What do you do instead?" % (
        "; ".join(parts) or "That item cannot be used right now")
    record_pending_player_request(
        encounter_path,
        pending.get("turnId"),
        message,
        npc_voice_intents=voice_intents,
    )
    raise CombatTurnPaused(
        "The player's item use was refused; waiting for the player's choice",
        player_message=message,
    )


def _harmed_by(encounter, intent):
    """The combatants a player's plan would harm, from its typed fields only:
    (by the Action, by the bonusAction). A question to the player, a heal and
    help harm no one."""
    from core.ai.srd_roll_contracts import lists_damage

    request = intent.get("requiresPlayerInput")
    request = request if isinstance(request, dict) else {}
    if request.get("kind") == "choice":
        return [], []
    rows = [row for row in intent.get("targets") or [] if isinstance(row, dict)]
    harms = bool(is_attack_roll_action(intent) or intent.get("save")
                 or _roll_request_purpose(request) in ("attack", "damage")
                 or intent.get("action") == "cast" and lists_damage(intent))
    named = [intent.get("targetId")] if harms else []
    named += [row.get("combatantId") for row in rows if harms or declared_heal(row) < 0]
    bonus = intent.get("bonusAction")
    bonus = bonus if isinstance(bonus, dict) else {}
    second = [bonus.get("targetId")] if bonus.get("featureName") == OFF_HAND_ATTACK or bonus.get("cast") else []
    return tuple([found for found in dict.fromkeys(item for item in ids if isinstance(item, str))
                  if found != intent.get("actorId") and combatant_by_id(encounter, found)]
                 for ids in (named, second))


def _names_joined(encounter, ids, word):
    names = [_spoken_name(combatant_by_id(encounter, item).get("name")) for item in ids]
    return (" %s " % word).join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


def _out_of_reach_question(encounter, ids):
    """The question when the player's target is down or has left the fight."""
    left = [item for item in ids if has_left_fight(combatant_by_id(encounter, item))
            or left_by_resolution(combatant_by_id(encounter, item))]
    down = [item for item in ids if item not in left]
    facts = ["%s %s." % (_names_joined(encounter, group, "and"), one if len(group) == 1 else many)
             for group, one, many in ((down, "is already down", "are already down"),
                                      (left, "has left the fight", "have left the fight")) if group]
    return "%s Who is your target instead?" % " ".join(facts)


def _check_player_target(encounter_path, encounter, characters, pending, batch, first_aims, voice_intents):
    """The player's target is checked before any die is asked, and only the
    player changes it. A target already down or gone, or a plan that moves from
    the target of the answered roll or of this window's first plan to another,
    is asked back: nothing is rolled or spent and the turn stays open. An area
    spell goes ahead while one of its targets stands. Returns the plan's aims."""
    actor_id = (pending.get("actorIds") or [None])[0]
    intent = next((item for item in (batch.get("intents") if isinstance(batch, dict) else None) or []
                   if isinstance(item, dict) and item.get("actorId") == actor_id), None)
    actor = combatant_by_id(encounter, actor_id)
    if intent is None or not _is_human_controlled(encounter, actor):
        return first_aims
    aims, second = _harmed_by(encounter, intent)
    fallen = [item for item in aims if not is_combatant_targetable(combatant_by_id(encounter, item))]
    if not is_attack_roll_action(intent) and len(fallen) < len(aims):
        fallen = []
    fallen += [item for item in second if item not in fallen
               and not is_combatant_targetable(combatant_by_id(encounter, item))]
    question = _out_of_reach_question(encounter, fallen) if fallen else None
    if question is None and aims:
        from core.nql.class_conditions import attack_action_count

        exchanges = live_exchanges(pending)
        answered = exchanges[-2] if len(exchanges) > 1 else {}
        rolled = (answered.get("weaponRoll") or {}).get("targetId")
        before = [[rolled] if combatant_by_id(encounter, rolled) else [], first_aims]
        if answered and attack_action_count(characters.get(actor.get("name")) or {}) > 1:
            before = []  # the next attack of the same action may go to another
        for meant in before:
            if meant and not set(meant) & set(aims):
                question = "Do you mean %s?" % _names_joined(encounter, [*meant, *aims], "or")
                break
    if question is None:
        return first_aims or aims
    _LOGGER.info("Target check: paused for the player: plan aims at %s, before %s", aims + second, first_aims)
    record_pending_player_request(encounter_path, pending.get("turnId"), question, npc_voice_intents=voice_intents)
    raise CombatTurnPaused("The player's target is asked back", player_message=question)


def _pause_for_refused_resource(encounter_path, pending, refusals, voice_intents):
    """#671 fail-safe: the player's spell slot, feature use, item or ammunition
    (#968) was refused (none left) and the correction did not ask the player. Record the code's question
    on the pending turn and pause: nothing is staged, the round does not fire,
    and the player chooses again."""
    parts = []
    for refusal in refusals or []:
        if not isinstance(refusal, dict) or not refusal.get("name"):
            continue
        _LOGGER.info("#671: paused for the player: %s %s refused (%s of %s)", refusal.get("kind"),
                     refusal.get("name"), refusal.get("before"), refusal.get("max"))
        name = str(refusal["name"])
        count = ("%s of %s" % (refusal.get("before"), refusal.get("max"))
                 if refusal.get("max") is not None else "%s left" % refusal.get("before"))
        level = name[len("level"):] if refusal.get("kind") == "spellSlot" and name.startswith("level") else ""
        # Review-966 F11: name the sheet the pool belongs to when it is not the
        # actor's own. F8: a pool with some left says how much the spend needs.
        owner = refusal.get("owner")
        actor = refusal.get("actor")
        other = isinstance(owner, str) and isinstance(actor, str) and owner != actor
        before, need = refusal.get("before"), refusal.get("need")
        short = type(before) is int and before > 0 and type(need) is int
        if refusal.get("kind") in ("item", "ammunition"):
            # #968: a potion or arrows, by count; another sheet's stock is named. An engine
            # refusal of a stock the sheet shows (before >= need) reads as none left.
            who = "%s has" % owner if other else "You have"
            if short and before < need:
                parts.append("%s only %s %s left; this needs %s" % (who, before, name, need))
            else:
                parts.append("%s no %s left" % (who, name))
        elif level.isdigit():
            who = "%s has" % owner if other else "You have"
            if short:
                parts.append("%s only %s level %s spell slot%s left (%s); this needs %s"
                             % (who, before, level, "" if before == 1 else "s", count, need))
            else:
                parts.append("%s no level %s spell slot left (%s)" % (who, level, count))
        else:
            pool = "%s's %s" % (owner, name) if other else name
            if short:
                parts.append("%s has only %s left (%s); this needs %s" % (pool, before, count, need))
            else:
                parts.append("%s has no uses left (%s)" % (pool, count))
    message = "%s. Nothing was spent. What do you do instead?" % (
        "; ".join(parts) or "That cannot be used right now")
    record_pending_player_request(
        encounter_path,
        pending.get("turnId"),
        message,
        npc_voice_intents=voice_intents,
    )
    raise CombatTurnPaused(
        "The player's spend was refused; waiting for the player's choice",
        player_message=message,
    )


def _typed_roll(request):
    """The full typed dice of a roll request ("1d8+1d6"), or None."""
    if not isinstance(request, dict) or request.get("kind") != "roll":
        return None
    terms = _roll_die_terms(request.get("die"))
    return "+".join("%dd%d" % term for term in terms) if terms else None


def _request_text(request):
    if not isinstance(request, dict):
        return "I need one more detail before resolving that action. What do you do?"
    prompt = request.get("prompt")
    if isinstance(prompt, str) and prompt.strip():
        return prompt.strip()
    reason = request.get("reason")
    die = request.get("die")
    if isinstance(reason, str) and reason.strip() and isinstance(die, str) and die.strip():
        return "Please roll %s for %s." % (die.strip(), reason.strip())
    if isinstance(reason, str) and reason.strip():
        return "I need one more choice before resolving that action: %s." % reason.strip()
    typed = _typed_roll(request)
    if typed:
        # #1606: a roll asked with no words of its own still reads as the DM
        # asking for dice; the line comes from the request's typed fields.
        named = next((request[field].strip() for field in ("spellName", "weaponName")
                      if isinstance(request.get(field), str) and request[field].strip()), "")
        phase = request.get("phase")
        phase = phase.strip() if isinstance(phase, str) else ""
        rolled_for = " ".join(part for part in (named, phase) if part)
        return "Roll %s%s, or I can roll it for you." % (typed, " for your %s" % rolled_for if rolled_for else "")
    return "I need one more detail before resolving that action. What do you do?"


def _authoritative_requested_die(request):
    """The request's typed main die (#853): the first term of its die, so
    "1d8+1d6" stores "1d8". Its phase is typed beside it and checked against
    it (_validate_roll_request_phase); the request text is never read."""
    if not isinstance(request, dict):
        return None
    return str(request.get("die") or "").strip().lower().split("+", 1)[0].strip() or None


_OFFERED_ACTION_NOTE = (
    "Note: when the original player action only accepts the suggestion "
    '(such as "send it" or "go ahead"), rule the suggestion. When it says anything else, '
    "rule what it says alone and leave the suggestion out."
)


_READY_SPELL_LINE = "By your sheet, %s is ready and you have a spell slot left for it."


def _still_ready(encounter, characters, pending, exchange):
    """Use the sheets loaded for this pass. The exchange names no caster,
    so only a single human in this window can confirm the earlier offer."""
    from core.combat.listed_casts import ready_with_a_slot

    actor = _sole_human(encounter, pending)
    if actor is None:
        return False
    sheet = (characters or {}).get(actor.get("name"))
    cast = {"action": "cast", "ability": exchange["readySpell"], "slotLevel": exchange.get("requestedSlotLevel")}
    return ready_with_a_slot(sheet, cast) == exchange["readySpell"]


def _composed_player_input(pending, fallback, *, encounter=None, characters=None):
    """Render the complete retained action/clarification chain for T096."""
    exchanges = pending.get("playerExchanges") if isinstance(pending, dict) else None
    if not isinstance(exchanges, list) or not exchanges:
        return str(fallback or "")
    lines = []
    live_seen = False
    for index, exchange in enumerate(exchanges):
        if not isinstance(exchange, dict):
            continue
        if exchange.get("withdrawn") is True:
            # #1118 r4: the typed withdrawal; its asks and rolls are moot.
            withdrawn_text = str(exchange.get("playerInput") or "").strip()
            if withdrawn_text:
                lines.append("Withdrawn player action: %s" % withdrawn_text)
            continue
        player_text = str(exchange.get("playerInput") or "").strip()
        request_text = str(exchange.get("dmRequest") or "").strip()
        if player_text:
            if not lines:
                label = "Original player action"
            elif not live_seen:
                label = "Player action"
            else:
                label = "Player follow-up"
            lines.append("%s: %s" % (label, player_text))
            # #2147: the declared action the game offered back, when the
            # player answered the offer with typed words (claim_turn). It
            # stands behind those words, so it never speaks against them.
            offered_text = str(exchange.get("offeredAction") or "").strip()
            if offered_text:
                lines += ["Suggestion the game had shown the player before that: %s" % offered_text,
                          _OFFERED_ACTION_NOTE]
        if exchange.get("rolledBy") == "game" and isinstance(exchange.get("rolledFaces"), list):
            # #1118: the game's roll is a record beside the player's own words.
            asked = exchanges[index - 1] if index and isinstance(exchanges[index - 1], dict) else {}
            lines.append(_game_roll_line(asked, exchange["rolledFaces"]))
        if request_text:
            asked_dc = exchange.get("requestedDc")
            if type(asked_dc) is int and asked_dc > 0:
                request_text = "%s (save DC %d)" % (request_text, asked_dc)
            if isinstance(exchange.get("readySpell"), str) and (
                    encounter is None or _still_ready(encounter, characters, pending, exchange)):
                # A question that denied the slot against the sheet was repeated from this record.
                request_text = _join_ask(request_text, _READY_SPELL_LINE % exchange["readySpell"])
            lines.append("DM requested: %s" % request_text)
        live_seen = live_seen or bool(player_text or request_text)
    return "\n".join(lines) or str(fallback or "")


def _pending_actor_names(encounter, pending):
    pending_ids = set((pending or {}).get("actorIds") or [])
    return [
        creature.get("name")
        for creature in encounter.get("creatures", []) or []
        if isinstance(creature, dict)
        and creature.get("combatantId") in pending_ids
        and isinstance(creature.get("name"), str)
    ]


def _audit_batch_spell_roll_requests(batch, encounter, characters):
    """Audit player spell dice without blocking unverified rule profiles."""
    from core.ai.srd_roll_contracts import audit_spell_roll_request

    audits = []
    for intent in (batch or {}).get("intents", []) or []:
        if not isinstance(intent, dict) or not isinstance(
            intent.get("requiresPlayerInput"), dict
        ):
            continue
        actor = combatant_by_id(encounter, intent.get("actorId"))
        if not isinstance(actor, dict) or not _is_human_controlled(encounter, actor):
            continue
        audit = audit_spell_roll_request(
            intent,
            (characters or {}).get(actor.get("name")) or {},
        )
        audits.append(audit)
        # Numeric spell modifiers (including class-feature modifiers) are
        # deliberately not enforced here. The verified sidecar owns only dice
        # count, sides, and level scaling; broader feature enforcement remains
        # a future typed-contract task.
        if audit.get("status") == "rules_drift_reject":
            raise CombatIntentError(
                (
                    "%s requested %s for %s/%s; verified SRD guidance requires %s"
                    % (
                        audit.get("spellName") or "Spell",
                        audit.get("actual") or "unknown dice",
                        audit.get("contractKey") or "unknown_spell",
                        audit.get("phase") or "unknown_phase",
                        audit.get("expected") or "the typed contract dice",
                    )
                ),
                intent.get("actorId"),
                {"rulesDrift": audit},
            )
    return audits


def _sheet_item_and_action_names(sheet):
    """The whole names of everything the sheet lists as an item or action,
    case-folded: equipment item names and the attack/action rows the engine
    scores."""
    names = set()
    for item in (sheet or {}).get("equipment", []) or []:
        if isinstance(item, dict):
            names.add(str(item.get("item_name") or item.get("name") or "").strip().casefold())
    for entry in _action_entries(sheet or {}):
        if isinstance(entry, dict):
            names.add(str(entry.get("name") or "").strip().casefold())
    names.discard("")
    return names


def _validate_player_weapon_question(batch, encounter, characters):
    """#263 (item 4): a player question about a weapon names it in the typed
    weaponName, the exact item or action name from the player's sheet. A name
    the sheet does not list goes back to the model as a correction instead of
    reaching the player. A request with no weaponName (an improvised or
    picked-up weapon) is the model's adjudication and is not checked. Neither
    the request's wording nor the player's words are read."""
    for intent in (batch or {}).get("intents", []) or []:
        if not isinstance(intent, dict):
            continue
        actor = combatant_by_id(encounter, intent.get("actorId"))
        request = intent.get("requiresPlayerInput")
        if (
            not isinstance(actor, dict)
            or not _is_human_controlled(encounter, actor)
            or not isinstance(request, dict)
        ):
            continue
        weapon = request.get("weaponName")
        if not isinstance(weapon, str) or not weapon.strip():
            continue
        sheet = player_attack_view(encounter, actor, (characters or {}).get(actor.get("name")))
        names = _sheet_item_and_action_names(sheet)
        if weapon.strip().casefold() in names:
            continue
        raise CombatIntentError(
            (
                "The sheet has no %s; ask about the weapon the player is actually "
                "using, or leave weaponName out if the player is using something "
                "not on their sheet."
            )
            % weapon.strip(),
            intent.get("actorId"),
            {"retryable": True, "issue": "263", "weaponName": weapon.strip()},
        )


def _bind_weapon_rows(batch, encounter, characters, unresolved, refused_humans=None):
    """Allow one correction per human per exchange. Keep the row requirement
    separate from this limit so removing a name cannot free a damage delta."""
    for intent in (batch or {}).get("intents") or []:
        if not isinstance(intent, dict) or intent.get("mode") != "adjudicated":
            continue
        actor_id = intent.get("actorId")
        if not isinstance(actor_id, str):
            continue
        bound, problem = bind_named_weapon(encounter, characters, intent, actor_id in unresolved)
        if problem:
            unresolved.add(actor_id)
            actor = combatant_by_id(encounter, actor_id) or {}
            if (problem.get("weaponRowAmbiguous") is True and refused_humans is not None
                    and _is_human_controlled(encounter, actor)):
                if actor_id in refused_humans:
                    raise CombatPlayerInputRequired(
                        "weaponRowAmbiguous", actor_id, {"request": {"kind": "choice"}})
                refused_humans.add(actor_id)
            raise CombatIntentError(
                "%s has no listed attack at abilityRow %s (ability %r)"
                % (actor.get("name"), json_ref(intent.get("abilityRow")), intent.get("ability")),
                actor_id, problem)
        if bound is not intent:
            intent["abilityRow"] = bound["abilityRow"]


def _guard_unarmed_damage(batch, encounter, characters):
    """Hand back an incompatible ruling; the player's open turn spends nothing."""
    for intent in (batch or {}).get("intents", []) or []:
        if not isinstance(intent, dict) or intent.get("action") != "attack":
            continue
        roll = intent.get("playerRoll")
        if isinstance(roll, dict) and roll.get("phase") == "attack" and roll.get("requestedRoll"):
            # The faces were checked before takeover. Keep them for adjudication.
            continue
        actor_id = intent.get("actorId")
        actor = combatant_by_id(encounter, actor_id)
        if not actor or actor.get("type") != "player" or not _is_human_controlled(encounter, actor):
            continue
        sheet = player_attack_view(encounter, actor, characters.get(actor.get("name")))
        entry = attack_row(sheet, intent.get("abilityRow"), actor_id)
        if not (is_flat_attack(entry) and entry.get("type") == "melee"
                and str(entry.get("name", "")).strip().casefold() == UNARMED_STRIKE_ROW.casefold()):
            continue
        request = intent.get("requiresPlayerInput")
        targets = intent.get("targets")
        asks_damage = (isinstance(request, dict) and request.get("kind") == "roll"
                       and _roll_request_purpose(request) == "damage")
        states_delta = isinstance(targets, list) and any(
            isinstance(target, dict) and "hpDelta" in target for target in targets
        )
        if asks_damage or states_delta:
            choice = request if isinstance(request, dict) and request.get("kind") == "choice" else {"kind": "choice"}
            raise CombatPlayerInputRequired(
                "The player's turn needs additional input", actor_id, {"request": choice}
            )


def _validate_flat_damage_request(batch, encounter, characters):
    """#1337: a flat-damage row (damageDice "flat", such as an Unarmed Strike)
    has no damage die; the engine scores its damage. A player damage roll
    asked for the attack the intent's abilityRow names goes back to the model
    as a correction. A spell's request (spellName) is not checked. Runs
    before the last attempt only: there the useless ask passes and the engine
    still scores the flat damage. The request's wording is never read."""
    for intent in (batch or {}).get("intents", []) or []:
        if not isinstance(intent, dict):
            continue
        actor = combatant_by_id(encounter, intent.get("actorId"))
        request = intent.get("requiresPlayerInput")
        if (
            intent.get("abilityRow") is None
            or not isinstance(actor, dict)
            or not _is_human_controlled(encounter, actor)
            or not isinstance(request, dict)
            or request.get("kind") != "roll"
            or _roll_request_purpose(request) != "damage"
            or (isinstance(request.get("spellName"), str) and request["spellName"].strip())
        ):
            continue
        sheet = player_attack_view(encounter, actor, (characters or {}).get(actor.get("name")))
        entry = attack_row(sheet, intent.get("abilityRow"), actor.get("combatantId"))
        if not is_flat_attack(entry):
            continue
        raise CombatIntentError(
            (
                "%s deals flat damage that the engine scores; do not ask for a "
                "damage roll. Resolve the attack with the d20 you have."
            )
            % (entry.get("name") or "This attack"),
            intent.get("actorId"),
            {"retryable": True, "issue": "1337", "abilityRow": intent.get("abilityRow")},
        )


def _damage_is_dice(intent, sheet, actor_id):
    """#1606 (D-652b-2): whether typed data says the intent's damage is dice,
    and the name to give the player. A cast's spell (ability, then spellName)
    is dice when its roll contract lists evidence dice (every no_player_roll
    contract lists none); a weapon row the abilityRow names is dice unless it
    is flat (#1337). Neither typed: not dice. A contract table that cannot be
    read logs once and reads as not dice: the check stays off for casts and
    the turn goes on."""
    if intent.get("action") == "cast":
        from core.ai import srd_roll_contracts

        try:
            contracts = srd_roll_contracts.load_spell_roll_contracts().get("contracts") or {}
        except (OSError, TypeError, ValueError, srd_roll_contracts.SpellRollContractError) as exc:
            srd_roll_contracts.log_unavailable("srd_spell_roll_contracts", exc)
            return False, None
        for field in ("ability", "spellName"):
            name = intent.get(field)
            if not isinstance(name, str) or not name.strip():
                continue
            contract = contracts.get(srd_roll_contracts._canonical_key(name))
            if isinstance(contract, dict):
                return bool(contract.get("evidenceDice")), name.strip()
    entry = attack_row(sheet, intent.get("abilityRow"), actor_id) if intent.get("abilityRow") else None
    if isinstance(entry, dict):
        return not is_flat_attack(entry), entry.get("name") or intent.get("ability")
    return False, None


def _has_code_weapon_damage(pending, intent, sheet):
    """A completed native swing does not need a second damage request."""
    exchanges = (pending or {}).get("playerExchanges")
    actors = (pending or {}).get("actorIds")
    if (intent.get("action") != "attack"
            or not isinstance(actors, list) or not actors or intent.get("actorId") != actors[0]
            or not isinstance(exchanges, list) or len(exchanges) < 2):
        return False
    ask, answer = exchanges[-2:]
    if not isinstance(ask, dict) or not isinstance(answer, dict):
        return False
    if (ask.get("withdrawn", False) is not False or answer.get("withdrawn", False) is not False
            or not isinstance(ask.get("dmRequest"), str) or not ask["dmRequest"] or "requestedRoll" in ask
            or ask.get("requestedPhase") not in ("attack", "damage")
            or "dmRequest" in answer):
        return False
    proof = answer.get("codeWeaponDamage")
    target = intent.get("targetId")
    targets = intent.get("targets")
    if (not isinstance(proof, dict) or proof.get("actorId") != intent.get("actorId")
            or not target or proof.get("targetId") != target
            or proof.get("abilityRow") != intent.get("abilityRow")
            or type(proof.get("critical")) is not bool
            or not isinstance(targets, list) or len(targets) != 1
            or not isinstance(targets[0], dict) or targets[0].get("combatantId") != target
            or (intent.get("attacks") is not None
                and (type(intent["attacks"]) is not int or intent["attacks"] != 1))):
        return False
    row = attack_row(sheet, proof.get("abilityRow"), proof["actorId"])
    if row is None or row != proof.get("rowAtOpen"):
        return False
    if ask.get("requestedPhase") == "attack":
        return proof.get("hit") is False
    try:
        count, sides = player_weapon_attack_dice({"phase": "damage", "critical": proof["critical"]}, row)
    except ValueError:
        return False
    total = proof.get("damage")
    if type(total) is int and count <= total <= count * sides:
        return True
    faces = answer.get("rolledFaces")
    return (
        answer.get("rolledBy") == "game" and ask.get("requestedDie") == "%dd%d" % (count, sides)
        and isinstance(faces, list) and len(faces) == 1
        and isinstance(faces[0], list) and len(faces[0]) == count
        and all(type(face) is int and 1 <= face <= sides for face in faces[0])
    )


def _validate_unrolled_player_damage(batch, encounter, characters, pending, kept=None):
    """#1606 (D-652b-1 A): the player's adjudicated intent that states damage
    (a target's hpDelta below 0) from dice nobody rolled this turn goes back
    to the model as a correction asking for them, when typed data says the
    damage is dice (_damage_is_dice). An answered damage roll this turn (the
    player's faces, unknown faces or the game's roll) lets it stand. Runs
    before the last attempt only: there the ruling passes as today. The
    attempt loop runs it until it fires once (damage_asked): the next batch
    stands, whatever it looks like. Dice in the player's own line leave no
    typed record, so they are never asked for twice, and this check never
    ends a turn."""
    answered = _answered_rolls(pending, kept)
    for intent in (batch or {}).get("intents", []) or []:
        if not isinstance(intent, dict) or intent.get("mode") != "adjudicated":
            continue
        actor = combatant_by_id(encounter, intent.get("actorId"))
        if (
            not isinstance(actor, dict)
            or not _is_human_controlled(encounter, actor)
            or intent.get("requiresPlayerInput")
            or _stated_hit(intent) is None
        ):
            continue
        spell = next((intent[f].strip() for f in ("spellName", "ability")
                      if intent.get("action") == "cast" and isinstance(intent.get(f), str) and intent[f].strip()), "")
        if any(_roll_request_purpose({"phase": item["phase"], "spellName": spell}) == "damage" for item in answered):
            continue
        sheet = (characters or {}).get(actor.get("name"))
        if intent.get("abilityRow") is not None:
            sheet = player_attack_view(encounter, actor, sheet)
        dice, name = _damage_is_dice(intent, sheet, actor.get("combatantId"))
        if not dice or _has_code_weapon_damage(pending, intent, sheet):
            continue
        raise CombatIntentError(
            (
                "%s's %s states damage, and no damage roll was answered this turn. If the player's "
                "own words gave these dice, keep the hit. If not, ask for them: "
                "set requiresPlayerInput {kind: roll, phase: damage, the die, spellName for a spell, "
                "and prompt: the one line the DM says to the player at the table, naming the dice "
                "and offering to roll them}, and state targets once the roll comes back."
            )
            % (actor.get("name") or intent.get("actorId"), name),
            intent.get("actorId"),
            {"retryable": True, "issue": "1606"},
        )


def _attack_roll_answered(intent, answered):
    """Whether one of this turn's answered rolls is the intent's d20."""
    spell = next((intent[f].strip() for f in ("spellName", "ability")
                  if intent.get("action") == "cast" and isinstance(intent.get(f), str) and intent[f].strip()), "")
    return any(_roll_request_purpose({"phase": item["phase"], "spellName": spell}) == "attack" for item in answered)


def _spell_rolls_due(batch, encounter, pending, kept, corrected):
    """{actorId: "correct" | "ask"}: the player casts a spell attack at an
    enemy, states no hit points, and nobody rolled its d20 this turn. The
    first such answer goes back to the model; for an actor in ``corrected``
    code asks for the d20, so the cast is never spent on nothing and the turn
    never stops on it. Typed fields only."""
    from core.ai.srd_roll_contracts import is_spell_attack

    answered = _answered_rolls(pending, kept)
    due = {}
    for intent in (batch or {}).get("intents", []) or []:
        if not isinstance(intent, dict) or intent.get("mode") != "adjudicated" or intent.get("action") != "cast":
            continue
        actor = combatant_by_id(encounter, intent.get("actorId"))
        target = combatant_by_id(encounter, intent.get("targetId"))
        targets = intent.get("targets") if isinstance(intent.get("targets"), list) else []
        if (
            isinstance(actor, dict)
            and _is_human_controlled(encounter, actor)
            and isinstance(target, dict)
            and is_hostile(target)
            and not any(isinstance(row, dict) and type(row.get("hpDelta")) is int for row in targets)
            and is_spell_attack(intent, on_cast=True)
            and not _attack_roll_answered(intent, answered)
        ):
            due[intent["actorId"]] = "ask" if intent["actorId"] in corrected else "correct"
    return due


def _validate_attack_outcome(batch, encounter, characters, pending, kept=None):
    """#1781: the player's adjudicated attack whose d20 was answered this turn
    goes back to the model when the reply states no outcome and asks for
    nothing: no target with an hpDelta, no effect, no request. hitLead is a lead
    for later and is never read. Same bound as #1606's: one correction per
    attempt loop, the next batch stands, and this check never ends a turn."""
    answered = _answered_rolls(pending, kept)
    for intent in (batch or {}).get("intents", []) or []:
        if not isinstance(intent, dict) or intent.get("mode") != "adjudicated":
            continue
        actor = combatant_by_id(encounter, intent.get("actorId"))
        targets = intent.get("targets") if isinstance(intent.get("targets"), list) else []
        if (
            not isinstance(actor, dict)
            or not _is_human_controlled(encounter, actor)
            or intent.get("requiresPlayerInput")
            or intent.get("effects")
            or any(isinstance(target, dict) and type(target.get("hpDelta")) is int for target in targets)
            or not is_attack_roll_action(intent)
        ):
            continue
        if not _attack_roll_answered(intent, answered):
            continue
        raise CombatIntentError(
            (
                "%s's attack roll is answered, and this reply neither states its outcome nor asks for the "
                "next roll. Rule it from the roll. On a hit, set requiresPlayerInput {kind: roll, phase: damage, "
                "the die, spellName for a spell, and prompt: the one line the DM says to the player at the table, "
                "naming the dice and offering to roll them}. On a miss, list the target with hpDelta 0."
            )
            % (actor.get("name") or intent.get("actorId")),
            intent.get("actorId"),
            {"retryable": True, "issue": "1781"},
        )


def _validate_feature_names(batch, encounter, characters):
    """8b: a heal paid with a class feature's pooled use (POOL_HEALS) names
    its option in the typed featureName, exactly as the actor's featureNames
    list it (the options its sheet qualifies for). A missing or unlisted name
    goes back to the model as a correction; the ability's wording is not
    read. A pool with no option for the actor is the resolver's refusal."""
    for intent in (batch or {}).get("intents", []) or []:
        if not isinstance(intent, dict):
            continue
        actor = combatant_by_id(encounter, intent.get("actorId"))
        sheet = (characters or {}).get((actor or {}).get("name"))
        pool, _spends = spent_heal_pool(encounter, intent)
        if pool is None or not any(declared_heal(entry) > 0 for entry in intent.get("targets") or []
                                   if isinstance(entry, dict)):
            continue
        options = [option["name"] for option in pool_heal_options(sheet, pool)]
        name = intent.get("featureName")
        if not options or (isinstance(name, str) and name.strip() in options):
            continue
        raise CombatIntentError(
            "%s pays for this heal: set featureName to %s, the option used"
            % (pool, " or ".join(repr(option) for option in options)),
            intent.get("actorId"),
            {"retryable": True, "featureNames": options},
        )


def _validate_bonus_actions(batch, encounter, characters):
    """R2: an intent's typed bonusAction names one of the actor's
    bonusActionNames (its sheet's class features whose SRD activation is a
    Bonus Action), checked before any roll is asked. While the intent still
    asks the player for a roll, the checks that need the answer wait (R3:
    Second Wind at full hit points and the Off-hand Attack are checked now)."""
    for intent in (batch or {}).get("intents", []) or []:
        if not isinstance(intent, dict) or intent.get("bonusAction") is None:
            continue
        actor = combatant_by_id(encounter, intent.get("actorId"))
        sheet = (characters or {}).get((actor or {}).get("name"))
        bonus = intent["bonusAction"]
        asked = intent.get("requiresPlayerInput")
        if _is_human_controlled(encounter, actor) and not (isinstance(asked, dict) and asked.get("kind") == "choice"):
            question = two_bonus_actions(intent, sheet)
            if question:
                raise CombatPlayerInputRequired("Two Bonus Actions in one turn", intent.get("actorId"),
                                                {"request": {"kind": "choice", "prompt": question}})
            if bonus_cast(intent):
                # On copies: what cannot be paid is refused before any roll.
                _resolve_bonus_action(deepcopy(encounter), deepcopy(characters), actor, "human", intent, bonus,
                                      "bonus-spell-check", DeterministicRollSource({}))
        controller = resolve_creature_controller(actor, encounter.get("combatState"))
        owner = item_bonus_owner(encounter, characters, actor, bonus)
        problem = bonus_action_problem(
            sheet, bonus, intent=intent, encounter=encounter,
            asking=isinstance(intent.get("requiresPlayerInput"), dict), controller=controller, owner=owner,
        )
        _raise_bonus_problem(sheet, bonus, intent.get("actorId"), problem, controller, owner)


def _score_own_rows(batch, encounter, characters):
    """What a companion or a foe attacks with, by spell or by weapon, is
    scored by code when the plan states no outcome: a row of the attack list
    (score_own_row), else a companion's listed spell (score_own_spell)."""
    from core.combat.listed_casts import score_own_row, score_own_spell

    for intent in (batch or {}).get("intents", []) or []:
        if not isinstance(intent, dict):
            continue
        _drop_asked_attack_roll(encounter, intent)
        ruled = _without_stated_attack(intent)
        if ruled is not None and (score_own_row(encounter, characters, ruled)
                                  or score_own_spell(encounter, characters, ruled)):
            intent.clear()
            intent.update(ruled)
        elif not score_own_row(encounter, characters, intent):
            score_own_spell(encounter, characters, intent)


def _without_stated_attack(intent):
    """A copy of an attack spell at one target without the hit points and the
    save the plan states, or None when it states neither. The copy counts only
    where the game scores the attack itself, a companion's or a foe's with an
    attack record; otherwise the plan stands as it is."""
    from core.ai.srd_roll_contracts import is_spell_attack

    targets = intent.get("targets") or []
    if (intent.get("mode") != "adjudicated"
            or not (intent.get("action") == "cast"
                    or (intent.get("action") == "attack" and intent.get("abilityRow") is None))
            or not is_spell_attack(intent, on_cast=True)
            or not isinstance(targets, list) or len(targets) > 1
            or any(not isinstance(row, dict) for row in targets)):
        return None
    stated = any("hpDelta" in row for row in targets)
    if not stated and not intent.get("save"):
        return None
    named = targets[0].get("combatantId") if targets else None
    if named is not None and intent.get("targetId") not in (None, named):
        return None
    ruled = deepcopy(intent)
    ruled.pop("save", None)
    ruled.update(targetId=intent.get("targetId") or named, targets=[])
    return ruled


def _drop_asked_attack_roll(encounter, intent):
    """A plan that asks the player for the dice of a companion's or a foe's
    attack and states no outcome is read as if it had not asked: those dice
    are the game's. A request on anything else stays and is sent back."""
    from core.ai.srd_roll_contracts import is_spell_attack

    request = intent.get("requiresPlayerInput")
    actor = combatant_by_id(encounter, intent.get("actorId"))
    if (not isinstance(actor, dict) or _is_human_controlled(encounter, actor)
            or not isinstance(request, dict) or request.get("kind") != "roll"
            or not intent.get("targetId") or intent.get("save")):
        return
    spell = request.get("spellName") or (intent.get("ability") if intent.get("action") == "cast" else None)
    if request.get("phase") and _roll_request_purpose(dict(request, spellName=spell)) not in ("attack", "damage"):
        return
    if intent.get("action") == "attack":
        unstated = not intent.get("targets") and not intent.get("effects")
    else:
        unstated = (intent.get("action") == "cast" and is_spell_attack(intent, on_cast=True)
                    and not any(isinstance(row, dict) and "hpDelta" in row for row in intent.get("targets") or []))
    if unstated:
        del intent["requiresPlayerInput"]


def _settle_casts(batch, encounter, characters, pending):
    """A cast is one the caster's own sheet carries, and a levelled one is
    paid (core/combat/listed_casts.py), before any roll is asked for."""
    from core.combat.listed_casts import settle_cast, settle_row_spell

    exchanges = live_exchanges(pending)
    asked = exchanges[-2].get("requestedSlotLevel") if len(exchanges) >= 2 and isinstance(exchanges[-2], dict) else None
    for intent in (batch or {}).get("intents", []) or []:
        if not isinstance(intent, dict):
            continue
        human = _is_human_controlled(encounter, combatant_by_id(encounter, intent.get("actorId")))
        problem = settle_cast(encounter, characters, intent, human,
                              asked if human and type(asked) is int else None)
        if problem is None and not human:
            problem = settle_row_spell(encounter, characters, intent)
        if problem is not None:
            raise CombatIntentError(problem[0], intent.get("actorId"), problem[1])


def _refuse_unrolled_hit_spell(batch, encounter, characters):
    """A spell cast right after a hit (Divine Smite) needs the hit code scores.
    On an attack code does not roll it is refused as a bonusAction this actor
    does not have, unless the reply still asks the player something, or the
    hit was scored before the stored plan had to be ruled again."""
    for intent in (batch or {}).get("intents", []) or []:
        if (isinstance(intent, dict) and waits_for_hit(intent.get("bonusAction"))
                and (intent.get("requiresPlayerInput") or {}).get("kind") != "choice"
                and not (intent.get("codeWeaponDamage") or {}).get("hitSpell")):
            intent["bonusAction"].pop("cast")
            _validate_bonus_actions(dict(batch, intents=[intent]), encounter, characters)


def _check_sent_rows(batch, sent_rows, encounter, characters):
    """K1 (2.1): each abilityRow names the row sent at that position in this
    request; a row that changed since (a value compare, no digest) is
    corrected with the actor's current rows."""
    for actor_id, problem, rows in stale_row_refs(batch, sent_rows, encounter, characters):
        raise CombatIntentError(
            problem, actor_id, {"violations": [problem], "legalRows": rows, "retryable": True})


def _validate_attack_count(batch, encounter, characters):
    """R3 (F3): the player's attack states no more attacks than the sheet's
    Attack action makes with that weapon (attack_sequence: Extra Attack, a
    typed count; #1762: a party character's count from its class and level).
    A second weapon's swing is the Off-hand Attack bonusAction, not a second
    attack of the Action."""
    from core.nql.class_conditions import attack_action_count
    for intent in (batch or {}).get("intents", []) or []:
        if not isinstance(intent, dict) or intent.get("action") != "attack":
            continue
        attacks = intent.get("attacks")
        actor = combatant_by_id(encounter, intent.get("actorId"))
        if type(attacks) is not int or attacks <= 1 or actor is None or not _is_human_controlled(encounter, actor):
            continue
        sheet = player_attack_view(encounter, actor, (characters or {}).get(actor.get("name")))
        allowed = len(attack_sequence(sheet or {},
                                      selected=attack_row(sheet, intent.get("abilityRow"), actor.get("combatantId")),
                                      num_attacks=actor.get("numAttacks"), sequence=actor.get("multiattackSequence")))
        allowed = max(allowed, attack_action_count(sheet or {}))
        if attacks <= allowed:
            continue
        problem = "%s's Attack action makes %d attack%s this turn; attacks %d is more." % (
            actor.get("name") or actor.get("combatantId"), allowed, "" if allowed == 1 else "s", attacks)
        if OFF_HAND_ATTACK in bonus_action_names(sheet):
            problem += (" The swing with the other Light weapon in hand is the bonus action: set attacks to %d and "
                        "put it in bonusAction {featureName:'%s', abilityRow: that weapon's listed rowRef, "
                        "ability: its name, targetId}." % (allowed, OFF_HAND_ATTACK))
        else:
            problem += " Set attacks to %d." % allowed
        raise CombatIntentError(
            problem,
            intent.get("actorId"),
            {"violations": [problem], "attackCount": {"stated": attacks, "allowed": allowed}, "retryable": True},
        )


def _single_spell_target(intent):
    """Require targetId and targets, when both supplied, to agree."""
    target = intent.get("targetId")
    listed = intent.get("targets")
    if listed not in (None, []):
        if not isinstance(listed, list) or len(listed) != 1 or not isinstance(listed[0], dict):
            return None
        if target is not None and target != listed[0].get("combatantId"):
            return None
        target = listed[0].get("combatantId")
    if not isinstance(target, str) or not target or target == intent.get("actorId"):
        return None
    return target


def _other_spell_saver(intent, encounter):
    """One other creature owns this recorded spell's save, even if the
    planner put the caster in saverId. Leave mixed or competing asks alone."""
    request = intent.get("requiresPlayerInput")
    if (intent.get("action") != "cast" or intent.get("mode") != "adjudicated"
            or not isinstance(request, dict) or request.get("kind") != "roll"
            or str(request.get("phase") or "").strip().lower() != "save"
            or intent.get("bonusAction") or intent.get("playerRoll") or intent.get("abilityRow")):
        return None
    target = _single_spell_target(intent)
    if target is None:
        return None
    creature = combatant_by_id(encounter, target)
    if not creature or _is_human_controlled(encounter, creature):
        return None
    saver = request.get("saverId")
    if isinstance(saver, str) and saver.strip() not in ("", target, intent.get("actorId")):
        return None
    from core.ai import srd_spell_saves
    status, spell, _ = srd_spell_saves.lookup(intent.get("ability"))
    # One listed target does not prove that the caster is outside an area.
    # Only verified single-creature contracts qualify, including for correction.
    if status != "recorded" or spell["contractKey"] not in ("sacred_flame", "inflict_wounds"):
        return None
    for part in (request, intent):
        if part.get("spellName") and srd_spell_saves.lookup(part["spellName"])[1] != spell:
            return None
    return target


def _bind_spell_save_targets(batch, encounter, bindings):
    """A correction may drop the ask entirely or replace it with damage.
    Bind before any preview, including when another actor needs correction."""
    intents = batch.get("intents") if isinstance(batch, dict) else None
    if not isinstance(intents, list) or batch.get("stateVersion") != encounter["combatState"]["revision"]:
        return
    for actor_id, (ability, target_id) in bindings.items():
        matches = [i for i in intents if isinstance(i, dict) and i.get("actorId") == actor_id]
        if (len(matches) != 1 or matches[0].get("action") != "cast"
                or matches[0].get("ability") != ability or _single_spell_target(matches[0]) != target_id):
            raise CombatPlayerInputRequired(
                "non_player_save", actor_id, {"request": {"kind": "choice"}})
    for intent in intents:
        if not isinstance(intent, dict) or not isinstance(intent.get("actorId"), str):
            continue
        actor_id = intent["actorId"]
        if actor_id in bindings or not _is_human_controlled(encounter, combatant_by_id(encounter, actor_id)):
            continue
        target = _other_spell_saver(intent, encounter)
        if target:
            bindings[actor_id] = (intent["ability"], target)


def _validate_player_input_request_ownership(batch, encounter, corrected_saves=None):
    """A player roll request with phase 'save' names the creature making the
    save in the typed saverId. The player is only asked for their own save:
    another creature's save goes in the intent's save field, where code rolls
    it. Nothing is read from the request's wording."""
    for intent in (batch or {}).get("intents", []) or []:
        if not isinstance(intent, dict):
            continue
        actor = combatant_by_id(encounter, intent.get("actorId"))
        request = intent.get("requiresPlayerInput")
        if (
            not isinstance(actor, dict)
            or not _is_human_controlled(encounter, actor)
            or not isinstance(request, dict)
            or request.get("kind") != "roll"
            or str(request.get("phase") or "").strip().lower() != "save"
        ):
            continue
        other = _other_spell_saver(intent, encounter)
        if other and corrected_saves is not None:
            actor_id = intent["actorId"]
            if actor_id in corrected_saves:
                raise CombatPlayerInputRequired(
                    "non_player_save", actor_id, {"request": {"kind": "choice"}})
            corrected_saves.add(actor_id)
        saver = other or request.get("saverId")
        if not isinstance(saver, str) or not saver.strip():
            raise CombatIntentError(
                "a requiresPlayerInput roll with phase 'save' must set saverId, the "
                "combatantId of the creature making the save",
                intent.get("actorId"),
                {"requestOwnership": "missing_saver"},
            )
        if saver.strip() == actor.get("combatantId"):
            continue
        creature = combatant_by_id(encounter, saver.strip())
        name = str((creature or {}).get("name") or saver.strip())
        raise CombatIntentError(
            (
                "requiresPlayerInput cannot ask the player to make %s's "
                "saving throw; declare the target save in the intent so "
                "code rolls it, and ask only for any player-owned damage roll"
            )
            % name,
            intent.get("actorId"),
            {
                "requestOwnership": "non_player_save",
                "nonPlayerCombatantId": saver.strip(),
            },
        )


# #853: the labels a non-spell player roll may name; a spell names its own
# typed phase (data/srd_spell_roll_contracts.json).
_ROLL_PHASES = ("attack", "damage", "healing", "save", "check")
_ROLL_TERM = re.compile(r"(\d*)d(4|6|8|10|12|20|100)")


def _roll_die_terms(die):
    """``[(count, sides), ...]`` for a typed die such as "1d8" or "1d8+1d6"
    (rider dice join the main die with +, main die first), or None."""
    terms = []
    for part in str(die or "").strip().lower().split("+"):
        match = _ROLL_TERM.fullmatch(part.strip())
        if match is None:
            return None
        terms.append((int(match.group(1) or 1), int(match.group(2))))
    return terms


def _spell_phase_purpose(spell_name, phase):
    """The typed purpose of a spell's contract phase, or None."""
    try:
        from core.ai import srd_roll_contracts

        key = srd_roll_contracts._canonical_key(spell_name)
        contracts = srd_roll_contracts.load_spell_roll_contracts().get("contracts") or {}
    except Exception:
        return None
    contract = contracts.get(key) if key else None
    phases = contract.get("phases") if isinstance(contract, dict) else None
    for entry in phases if isinstance(phases, list) else []:
        if isinstance(entry, dict) and entry.get("id") == phase:
            return entry.get("purpose")
    return None


def _roll_request_purpose(request):
    """The typed purpose of a player roll request (#853): the spell's
    contract phase purpose when a spell is named, else the plain label,
    else None. The phase is read stripped and casefolded; the request text
    is never read."""
    if not isinstance(request, dict):
        return None
    phase = request.get("phase").strip().casefold() if isinstance(request.get("phase"), str) else ""
    spell = request.get("spellName").strip() if isinstance(request.get("spellName"), str) else ""
    # A spell names its contract phase; a plain label keeps its own rule
    # even with a spell named (an ambiguous contract has no phases).
    return ((_spell_phase_purpose(spell, phase) if spell else None)
            or (phase if phase in _ROLL_PHASES else None))


def _validate_roll_request_phase(batch, encounter):
    """#853: a player roll request names its phase and its die as typed
    fields, and the two agree: an attack's main die is 1d20 (2d20 with
    advantage or disadvantage), and damage or healing never uses a d20. The
    phase is kept casefolded. The request text is never read."""
    for intent in (batch or {}).get("intents", []) or []:
        if not isinstance(intent, dict):
            continue
        actor = combatant_by_id(encounter, intent.get("actorId"))
        request = intent.get("requiresPlayerInput")
        if (
            not isinstance(actor, dict)
            or not _is_human_controlled(encounter, actor)
            or not isinstance(request, dict)
            or request.get("kind") != "roll"
        ):
            continue
        phase = request.get("phase").strip().casefold() if isinstance(request.get("phase"), str) else ""
        if phase and request.get("phase") != phase:
            request["phase"] = phase
        spell = request.get("spellName").strip() if isinstance(request.get("spellName"), str) else ""
        terms = _roll_die_terms(request.get("die"))
        purpose = _roll_request_purpose(request)
        problem = None
        if not phase:
            problem = ("requiresPlayerInput roll needs phase: the spell's typed phase, "
                       "or 'attack', 'damage', 'healing', 'save' or 'check'")
        elif not spell and phase not in _ROLL_PHASES:
            problem = ("requiresPlayerInput phase %r must be 'attack', 'damage', 'healing', 'save' or 'check'"
                       % phase)
        elif terms is None:
            problem = ("requiresPlayerInput roll needs die: dice only, such as '1d20', '2d6' or "
                       "'1d8+1d6' (main die first), with no flat bonus")
        elif purpose == "attack" and (
            terms[0][1] != 20 or terms[0][0] not in (1, 2) or any(sides == 20 for _count, sides in terms[1:])
        ):
            problem = ("requiresPlayerInput phase %r is an attack roll: its main die must be 1d20 "
                       "(2d20 with advantage or disadvantage), not %s" % (phase, request.get("die")))
        elif purpose in ("damage", "healing") and any(sides == 20 for _count, sides in terms):
            problem = "requiresPlayerInput phase %r cannot use a d20 (%s)" % (phase, request.get("die"))
        if problem:
            raise CombatIntentError(
                problem,
                intent.get("actorId"),
                {"rollRequest": {"phase": phase or None, "die": request.get("die"),
                                 "spellName": spell or None}},
            )


# Item 3: the player's plain melee weapon swing, or (D-HC-1) ammunition shot.
# Code holds the dice (the DM's
# lead asks, a dice card records them; the terminal line is the [ROLL] tag),
# takes bare typed numbers on the fast path (D-KW-1/D-KW-2; the tray sentence
# is D-KW-2's exact generated form until the typed tray payload ships, D-KW-14's
# sunset, #1116), and scores the swing; any other
# answer is read by T126 (#1118).
_ROLL_NUMBERS = re.compile(r"^\s*(\d{1,3})(?:[\s,]+(\d{1,3}))?\s*$")
# #879: a Great Weapon Fighting swing takes each damage die (a critical 2d6 is 4).
_FACE_LIST = re.compile(r"^\s*\d{1,3}(?:[\s,]+\d{1,3})*\s*$")
# #249: the browser cannot send a blank line, so "roll" asks the game to roll,
# and its dice tray inserts a whole sentence ("I rolled a 14 on a d20.", or
# "I rolled a 5 on a d8 and a 3 on a d8. My damage dice add up to 8.").
_LET_THE_GAME_ROLL = {"roll", "roll for me", "you roll"}


def _lets_the_game_roll(text):
    """The exact words that ask the game to roll (#249, #830, #877)."""
    return isinstance(text, str) and text.strip().rstrip(".!").casefold() in _LET_THE_GAME_ROLL


# #1118: the typed re-rule value of _check_answered_roll_faces: the game
# rolled the open request's dice, so T096 rules the turn again with them.
_GAME_ROLL_RERULE = "game_roll_rerule"


def _roll_terms(terms):
    """The game's faces for typed die terms [(count, sides), ...]: one list
    per term, in order (#877). The one roller for a request the game rolls."""
    rng = random.SystemRandom()
    return [[rng.randint(1, sides) for _ in range(count)] for count, sides in terms]


def _game_roll_line(request, faces):
    """The record of the game's roll for a DM request, from typed fields only
    (the request exchange's requestedRoll, or a code phase's requestedDie, and
    requestedPhase; its prose is never read): "Game roll for the DM's request (damage): 4 and 2 on the
    2d6." T096 reads it beside the player's words (#1118); the player's card is
    _game_roll_card (#1777)."""
    terms = _roll_die_terms((request or {}).get("requestedRoll") or (request or {}).get("requestedDie")) or []
    if len(terms) != len(faces):
        terms = [None] * len(faces)
    parts = []
    for group, term in zip(faces, terms):
        rolled = " and ".join(str(face) for face in group)
        if term is not None:
            count, sides = term
            rolled = "%s on the %s" % (rolled, "d%d" % sides if count == 1 else "%dd%d" % (count, sides))
        parts.append(rolled)
    phase = (request or {}).get("requestedPhase")
    asked = " (%s)" % phase.strip() if isinstance(phase, str) and phase.strip() else ""
    return "Game roll for the DM's request%s: %s." % (asked, " and ".join(parts))


# #1777: what a DM says a die was for, by typed phase. requestedPhase is stored as given and the
# model can supply it, so a phase outside this list is left off and its words never reach the card.
_GAME_ROLL_PURPOSE = {"attack": "to hit", "damage": "for damage", "healing": "for healing",
                      "save": "for your save", "check": "for your check"}
_DICE_WORDS = ("two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve")


def _spoken_count(count):
    """Two or more as a DM says it: "three"; past twelve the count stays a number."""
    return _DICE_WORDS[count - 2] if count - 2 < len(_DICE_WORDS) else str(count)


def _spoken_dice(count, sides):
    """Dice as a DM says them: "d8", "three d4s"; past twelve the count stays a number."""
    if count == 1:
        return "d%d" % sides
    return "%s d%ds" % (_spoken_count(count), sides)


def _spoken_faces(faces):
    """Faces as a DM reads them out: "5", "3 and 2", "3, 4 and 1"."""
    faces = [str(face) for face in faces]
    return " and ".join(faces) if len(faces) < 3 else "%s and %s" % (", ".join(faces[:-1]), faces[-1])


def _game_roll_card(request, faces):
    """The player's card for the game's roll (#1777), in the DM's words, from the typed fields
    _game_roll_line reads: "I rolled your three d4s for damage: 3, 4 and 1." T096 reads that line and
    never this. It gives no total: the faces are not the damage until the ruling adds the rest."""
    request = request or {}
    terms = _roll_die_terms(request.get("requestedRoll") or request.get("requestedDie")) or []
    if len(terms) != len(faces) or any(len(group) != term[0] for group, term in zip(faces, terms)):
        return "I rolled that for you: %s." % _spoken_faces([face for group in faces for face in group])
    phase = str(request.get("requestedPhase") or "").strip().casefold()
    if len(terms) > 1:
        rolled = " and ".join("%s on the %s" % (_spoken_faces(group), _spoken_dice(*term))
                              for group, term in zip(faces, terms))
        return "I rolled your %sdice: %s." % (phase + " " if phase in _GAME_ROLL_PURPOSE else "", rolled)
    purpose = _GAME_ROLL_PURPOSE.get(phase)
    return "I rolled your %s%s: %s." % (_spoken_dice(*terms[0]), " " + purpose if purpose else "",
                                        _spoken_faces(faces[0]))


def _weapon_game_card(weapon, phase, values, count, die):
    """The player's card for the game's roll of a code phase (#1777), in _game_roll_card's voice:
    "I rolled your d20 to hit with your Longsword: 14.", "I rolled your d8 for Longsword damage: 5.\""""
    dice, rolled = _spoken_dice(count, die), _spoken_faces(values)
    if phase == "attack":
        return "I rolled your %s to hit with your %s: %s." % (dice, weapon, rolled)
    return "I rolled your %s for %s %s: %s." % (dice, weapon, phase, rolled)


def _show_game_roll(request, faces):
    """Show the player the game's roll at once, as a system card (#1118)."""
    from core.managers.checks_runtime import _show_check_receipt

    _show_check_receipt(_game_roll_card(request, faces))


def _game_roll_answer(pending, text):
    """#877: the answer to the open typed roll request when the player types
    the exact D-KW-1 line: the faces per die term, rolled by _roll_terms.
    "answered" when the last exchange already holds the game's roll and
    the DM has not asked again (a resumed turn re-sending "roll"). None
    for any other line, or when no typed request is open: the line then
    goes to the DM as today. It writes no sentence for the player."""
    if not _lets_the_game_roll(text):
        return None
    exchanges = live_exchanges(pending)
    if not exchanges:
        return None
    last = exchanges[-1]
    if last.get("rolledBy") == "game" and not last.get("dmRequest"):
        return "answered"
    terms = _roll_die_terms(last.get("requestedRoll")) if last.get("dmRequest") else None
    if not terms:
        return None
    return _roll_terms(terms)
_TRAY_DIE = r"a (\d{1,3}) on a d(\d{1,3})"
_TRAY_SENTENCE = re.compile(
    r"^\s*I rolled %s(?:(?:, | and )%s)*\.(?: My damage dice add up to \d{1,4}\.)?\s*$" % (_TRAY_DIE, _TRAY_DIE),
    re.IGNORECASE,
)


def _tray_faces(text, record, entry):
    """The values the dice tray sent for the open phase, "invalid" when its
    dice are not the ones asked for, None when the line is not a tray answer.
    #1750: the typed dice sent with the line (tray_roll) come first; a client
    that sends only the tray sentence is still read from it until the hosted
    client ships the typed payload."""
    from core.managers import tray_roll

    dice = tray_roll.take(text)
    if dice is None:
        if not _TRAY_SENTENCE.match(text):
            return None
        dice = [(int(face), int(die)) for face, die in re.findall(_TRAY_DIE, text, re.IGNORECASE)]
    count, sides = player_weapon_attack_dice(record, entry)
    wanted = 20 if record.get("phase") == "attack" else sides
    totals = []
    for rider_count, rider_sides in reversed(_rider_terms(record)):
        # #1666: dice are matched to their terms by size; of two dice of one
        # size the first is the weapon's, so a rider takes the last of its size.
        taken = [index for index, (_face, die) in enumerate(dice) if die == rider_sides][-rider_count:]
        if len(taken) != rider_count or any(not 1 <= dice[index][0] <= rider_sides for index in taken):
            return "invalid"
        group = [dice[index][0] for index in taken]
        rider = record["damageRiders"][-1 - len(totals)]
        totals.insert(0, group if rider.get("sneakAttack") and len(group) > 1 else sum(group))
        dice = [item for index, item in enumerate(dice) if index not in taken]
    if len(dice) != count or any(die != wanted or not 1 <= face <= die for face, die in dice):
        return "invalid"
    return [face for face, _die in dice] + totals


_DUPLICATE_SUFFIX_RE = re.compile(r"_(\d+)\b")


def _spoken_name(name):
    """A combatant name as the player reads it: the engine keeps duplicate
    monsters apart as "Bandit Sentry_2"; the request says "Bandit Sentry 2"."""
    return _DUPLICATE_SUFFIX_RE.sub(r" \1", str(name or ""))


_ENGINE_LABEL_RE = re.compile(r" \([^()]*\)$")


def _spoken_weapon(record, entry):
    """The weapon as the player reads it (#860): genesis labels an engine row
    "Longsword (Strength)" to keep a weapon's attacks apart; the request says
    "Longsword". record["ability"] keeps the row's full name (K1: the row
    itself is found by record["abilityRow"])."""
    name = str(record.get("ability") or "")
    if isinstance(entry, dict) and entry.get("engine") is True:
        return _ENGINE_LABEL_RE.sub("", name)
    return name


def _rider_terms(record):
    """#1666: the (count, sides) of each damage rider the open damage phase
    asks for, in order; none at any other phase."""
    if record.get("phase") != "damage":
        return []
    return [_roll_die_terms(rider.get("die"))[0] for rider in record.get("damageRiders") or []]


def _rider_answers(pending):
    """#1666: the rider dice answered this turn, oldest first."""
    return [deepcopy(answer) for exchange in live_exchanges(pending)
            for answer in exchange.get("riderAnswers") or [] if isinstance(answer, dict)]


def _weapon_question(encounter, characters, intent):
    """Normalize before repeat detection and publication. Preserve the DM's
    own question only when its typed dice already fit the swing."""
    request = intent.get("requiresPlayerInput")
    purpose = _roll_request_purpose(request)
    if (purpose not in ("attack", "damage") or request.get("kind") != "roll"
            or intent.get("action") != "attack" or not intent.get("abilityRow")):
        return None
    aimed = _weapon_target(intent)
    targets = intent.get("targets") or []
    target = combatant_by_id(encounter, aimed)
    attack = None
    if purpose == "damage":
        attack = next((a for a in reversed(intent.get("answeredRolls") or [])
                       if a["purpose"] == "attack"
                       and a.get("weaponRoll", {}).get("targetId", aimed) == aimed
                       and a.get("weaponRoll", {}).get("abilityRow", intent["abilityRow"]) == intent["abilityRow"]), None)
    record = adjudicated_weapon(encounter, characters, intent, target, attack,
                                _fresh_rolls(encounter) if attack else None)
    if not record:
        return None
    proof = {k: record[k] for k in ("actorId", "targetId", "abilityRow", "mode")}
    if purpose == "attack" and not intent.get("codeWeaponDamage"):
        return proof
    row = record["rowAtOpen"]
    if record.get("hit") is False or is_flat_attack(row) or intent.get("codeWeaponDamage"):
        if "hit" in record or intent.get("codeWeaponDamage"):
            intent.pop("requiresPlayerInput")
            if not targets:
                intent["targets"] = [{"combatantId": aimed, "hpDelta": 0}]
        return None
    proof["critical"] = record.get("critical", False)
    die = "%dd%d" % player_weapon_attack_dice(record, row)
    if _typed_roll(request) != die:
        intent["requiresPlayerInput"] = {"kind": "roll", "phase": "damage", "die": die,
                                          "weaponName": _spoken_weapon(record, row)}
    return proof


def _rider_offer(encounter, characters, pending, batch, actor_id, request, weapon_roll=None):
    """#1666: the riders code asks for beside T096's damage ask, or None. T096
    never gets the rider's die in an ask or its face in an answer: its ask is
    the main die, code adds its own sentence when showing it, and the answer is
    split before T096 runs. Typed fields only. With no single typed target the
    game rolls the rider when the hit is ruled."""
    actor = combatant_by_id(encounter, actor_id)
    if (not isinstance(actor, dict) or not _is_human_controlled(encounter, actor)
            or not isinstance(request, dict) or request.get("kind") != "roll"
            or _roll_request_purpose(request) != "damage" or not _typed_roll(request)):
        return None
    intent = next((item for item in (batch or {}).get("intents", []) or []
                   if isinstance(item, dict) and item.get("actorId") == actor_id
                   and (weapon_roll or isinstance(item.get("requiresPlayerInput"), dict))), None)
    if intent is None or not is_attack_roll_action(intent):
        return None
    aimed = {entry.get("combatantId") for entry in intent.get("targets") or [] if isinstance(entry, dict)}
    if isinstance(intent.get("targetId"), str):
        aimed.add(intent["targetId"])
    target = combatant_by_id(encounter, next(iter(aimed))) if len(aimed) == 1 else None
    if not isinstance(target, dict):
        return None
    held = _rider_answers(pending)
    riders = [{"label": rider["label"], "die": rider["die"], "combatantId": target.get("combatantId")}
              for rider in attack_damage_riders(encounter, characters, actor_id, target)
              if not any(item.get("label") == rider["label"] and item.get("combatantId") == target.get("combatantId")
                         for item in held)]
    # The weapon question has already scored this swing. Double both
    # groups once from that same verdict, never from the proposed die.
    if (weapon_roll and weapon_roll["targetId"] == target["combatantId"]
            and not weapon_roll.get("keptFaces") and not any(item.get("sneakAttack") for item in held)):
        sheet = characters.get(actor["name"])
        row = attack_row(sheet, weapon_roll["abilityRow"], actor_id)
        sneak = sneak_attack_rider(sheet, row, weapon_roll["mode"]) if row else None
        if sneak:
            riders.insert(0, dict(sneak, combatantId=target["combatantId"],
                                  abilityRow=weapon_roll["abilityRow"], rowAtOpen=row))
    if weapon_roll and weapon_roll.get("critical"):
        riders = [critical_rider(r) for r in riders]
    if not riders:
        return None
    named = next((request[field].strip() for field in ("spellName", "weaponName")
                  if isinstance(request.get(field), str) and request[field].strip()), None)
    return {"riders": riders, "mainName": named}


def _rider_each(terms, riders):
    """" die" when a term has two or more dice: the ask then wants every die."""
    all_terms = list(terms) + [_roll_die_terms(rider["die"])[0] for rider in riders]
    return " die" if any(count > 1 for count, _sides in all_terms) else ""


def _rider_sentence(offer, terms):
    """#1666: code's own sentence after T096's ask, whose words it never edits."""
    riders = offer["riders"]
    if riders[0].get("sneakAttack") and len(terms) == 1:
        entry = riders[0]["rowAtOpen"]
        return _rider_ask({"damageRiders": riders, "ability": entry["name"]}, entry,
                          *terms[0], bool(_rider_each(terms, riders)))
    return "Roll %s too, one number for each%s." % (
        " and ".join("%s for %s" % (rider["die"], rider["label"]) for rider in riders), _rider_each(terms, riders))


def _rider_reask(offer, terms):
    """#1666: code's ask again when the answer does not fit. T096 is not called:
    a bare total cannot be split, and taking it as the main die would add the
    rider to a sum that may already hold it."""
    riders = offer["riders"]
    name = offer.get("mainName")
    parts = ["%s for %s" % ("+".join("%dd%d" % term for term in terms), "your %s" % name if name else "the damage")]
    parts += ["%s for %s" % (rider["die"], rider["label"]) for rider in riders]
    return "One number for each%s, please: %s, or I can roll them." % (_rider_each(terms, riders), " and ".join(parts))


def _open_rider_offer(pending):
    """#1666: (request exchange, offer, main terms) of the open rider ask, or None."""
    exchanges = live_exchanges(pending)
    last = exchanges[-1] if exchanges else None
    if not isinstance(last, dict) or not last.get("dmRequest") or not isinstance(last.get("riderOffer"), dict):
        return None
    terms = _roll_die_terms(last.get("requestedRoll"))
    return (last, last["riderOffer"], terms) if terms else None


def _faces_by_term(numbers, terms):
    """One list of faces per term from numbers in term order, else "invalid":
    exactly one number per die, each one the die can show."""
    if len(numbers) != sum(count for count, _sides in terms):
        return "invalid"
    faces, start = [], 0
    for count, sides in terms:
        group = numbers[start:start + count]
        if any(type(face) is not int or not 1 <= face <= sides for face in group):
            return "invalid"
        faces.append(group)
        start += count
    return faces


def _tray_term_faces(text, terms):
    """The dice tray's answer as one list of faces per term, "invalid" when its
    dice are not the ones asked for, None when the line is not a tray answer.
    Dice match their terms by size, and of two of one size the first is the main
    die's, so a rider takes the last of its size, as in _tray_faces."""
    from core.managers import tray_roll

    dice = tray_roll.take(text)
    if dice is None:
        if not _TRAY_SENTENCE.match(text):
            return None
        dice = [(int(face), int(die)) for face, die in re.findall(_TRAY_DIE, text, re.IGNORECASE)]
    faces = []
    for count, sides in reversed(terms):
        taken = [index for index, (_face, die) in enumerate(dice) if die == sides][-count:]
        if len(taken) != count or any(not 1 <= dice[index][0] <= sides for index in taken):
            return "invalid"
        faces.insert(0, [dice[index][0] for index in taken])
        dice = [item for index, item in enumerate(dice) if index not in taken]
    return "invalid" if dice else faces


def _rider_game_rolls(encounter_path, pending, last, offer, terms, line, spoken=None, receipt=None,
                      invocation_claim=None):
    """The game rolls the open rider ask's dice, main and rider. The player's card
    shows all of them; the stored request, which T096 reads, keeps the main dice.
    #2399: the roll is stored only for the ask it was drawn for, and the
    ``receipt`` line and the card are shown only when it is stored."""
    from core.managers.checks_runtime import _show_check_receipt

    riders = offer["riders"]
    main = _roll_terms(terms)
    rolled = _roll_terms([_roll_die_terms(rider["die"])[0] for rider in riders])
    answers = [dict(rider, faces=faces, source="game") for rider, faces in zip(riders, rolled)]
    if mark_pending_game_roll(encounter_path, pending.get("turnId"), line, main, spoken=spoken, rider_answers=answers,
                              invocation_claim=invocation_claim, expected_ask=ask_occurrence(pending)):
        if receipt:
            _show_check_receipt(receipt)
        dice = ["%dd%d" % term for term in terms] + [rider["die"] for rider in riders]
        _show_game_roll(dict(last, requestedRoll="+".join(dice)), main + rolled)


def _answer_rider_offer(encounter_path, encounter, pending, text, invocation_claim=None):
    """#1666: take the answer to an open rider ask before T096 runs, so T096 gets
    the main faces and never the rider's. True when the line is answered, False
    when there is no open offer or the line goes to T096 as today; a line that
    does not fit is asked again by code, at no call. With T126 down, the first
    unread line is asked again and the second is rolled by the game, which says
    so: the player is never left at the ask, and the unread words stay away from
    T096, which could read the rider's face in them."""
    from core.ai.roll_answer import read_roll_answer, request_payload

    opened = _open_rider_offer(pending)
    if opened is None:
        return False
    last, offer, terms = opened
    riders = offer["riders"]
    all_terms = list(terms) + [_roll_die_terms(rider["die"])[0] for rider in riders]
    text = text if isinstance(text, str) else ""
    if not text.strip() or _lets_the_game_roll(text):
        _rider_game_rolls(encounter_path, pending, last, offer, terms, text, invocation_claim=invocation_claim)
        return True
    if _FACE_LIST.match(text):
        faces = _faces_by_term([int(value) for value in re.findall(r"\d+", text)], all_terms)
    else:
        faces = _tray_term_faces(text, all_terms)
    if faces is None:
        answer = read_roll_answer(request_payload(
            offer.get("mainName") or "damage", last.get("requestedPhase") or "damage",
            [{"count": count, "sides": sides} for count, sides in all_terms], True,
            _join_ask(last.get("dmRequest"), _rider_sentence(offer, terms)), text))
        if answer.get("readerUnavailable"):
            _phase_diagnostic(encounter, pending, "T126", answer["readerUnavailable"])
            if last.get("riderReasked") is True:
                _rider_game_rolls(encounter_path, pending, last, offer, terms, "", spoken=text,
                                  receipt="I couldn't read your roll, so I rolled it for you.",
                                  invocation_claim=invocation_claim)
                return True
            if not mark_rider_reask(encounter_path, pending.get("turnId"), invocation_claim=invocation_claim,
                                    expected_ask=ask_occurrence(pending)):
                # #2399: the ask changed since it was read; the line takes the ordinary path.
                return False
            faces = "invalid"
        elif answer.get("kind") == "let_game_roll":
            _rider_game_rolls(encounter_path, pending, last, offer, terms, text, invocation_claim=invocation_claim)
            return True
        elif answer.get("kind") == "faces":
            values = answer.get("values") or []
            flat = [face for group in values for face in group]
            faces = _faces_by_term(flat, all_terms)
        else:
            return False
    if faces == "invalid":
        raise CombatTurnPaused("The rider roll is waiting for the player", player_message=_rider_reask(offer, terms))
    answers = [dict(rider, faces=group, source="player") for rider, group in zip(riders, faces[len(terms):])]
    append_pending_player_input(
        encounter_path, pending.get("turnId"),
        " ".join(str(face) for group in faces[:len(terms)] for face in group),
        timeout_seconds=None, spoken=text, rider_answers=answers,
        verified_faces=faces[:len(terms)] if last.get("weaponRoll") else None,
        invocation_claim=invocation_claim, expected_ask=ask_occurrence(pending),
    )
    return True


def _rider_ask(record, entry, count, sides, each_die):
    """#1666: the ask for the weapon's dice and each rider's, as the DM says it."""
    extras = ["%s for %s" % (rider["die"], rider["label"]) for rider in record["damageRiders"]]
    weapon = _spoken_weapon(record, entry)
    return "Roll %dd%d for your %s%s and %s, one number for each%s." % (
        count, sides, "off-hand " if record.get("bonusAttack") is True else "", weapon, " and ".join(extras),
        " die" if each_die else "")


def _rider_tail(riders):
    """#1666: the riders' dice as the receipt shows them."""
    return "".join("; %s %s = %d %s" % (rider["label"], rider["die"], sum(rider["faces"]), rider["damageType"])
                   for rider in riders if rider.get("faces"))


def _is_auto_hit(record):
    """#652: the open phase is an auto-hit spell's (Magic Missile)."""
    spell = record.get("spell")
    return isinstance(spell, dict) and spell.get("type") == "auto_hit"


def _scored_cast(pending):
    """#652: the completed roll phase of an auto-hit spell, or None. Code holds
    that cast and its dice, so T096's ruling decides the other actors only."""
    record = (pending or {}).get("weaponAttack")
    return record if isinstance(record, dict) and record.get("ready") is True and _is_auto_hit(record) else None


def _scored_cast_line(encounter, characters, record):
    """#652: the game's total beside the dice in T096's input, so the later
    actors fit what the darts really did. Typed fields only. T096's reply check
    refuses a batch without the caster, so the line asks for that row too,
    though code drops it."""
    spell = record["spell"]
    damage = auto_hit_damage(encounter, characters, record, record["faces"]["damageFaces"])[1]
    return ("Game scored %s: %d %s damage to %s. Return every required actor as usual: the caster's intent "
            "with hpDelta %d and no new roll request, and the other actors ruled from that result." % (
                spell.get("name"), damage, spell.get("damageType"), record.get("targetName"), -damage))


def _without_scored_caster(batch, pending):
    """#652: the reply's intent for the caster is dropped unread, so no damage,
    new ask or description it states can reach the player or the event."""
    record = _scored_cast(pending)
    intents = batch.get("intents") if isinstance(batch, dict) else None
    if record is None or not isinstance(intents, list):
        return batch
    batch = dict(batch)
    batch["intents"] = [intent for intent in intents
                        if not (isinstance(intent, dict) and intent.get("actorId") == record.get("actorId"))]
    return batch


def _with_scored_caster(batch, pending):
    """#652: the cast the phase opened on goes back at the head of the order,
    where the takeover found it, once the other actors have passed the checks."""
    record = _scored_cast(pending)
    if record is None or not isinstance(batch, dict) or not isinstance(batch.get("intents"), list):
        return batch
    batch = dict(batch)
    batch["intents"] = [deepcopy(record["batch"]["intents"][0])] + batch["intents"]
    return batch


def _wants_each_die(record, count):
    """#879 (owner D-879-1): a Great Weapon Fighting damage roll of two or more
    dice asks for each die; the flag was read when the damage was asked for.
    #652: an auto-hit spell asks for each die, as the game adds per die: a lone
    total is refused, since it could already hold the bonus."""
    if _is_auto_hit(record):
        return True
    return (record.get("phase") == "damage" and record.get("greatWeapon") is True
            and not isinstance(record.get("spell"), dict) and count >= 2)


def _roll_card(record, entry):
    """The dice card of the open phase (#1118, D-1118-8 D): a record of what is
    rolled, for what, and what code already scored; never an ask (the DM's
    lead asks). Also stores record["dice"] and, for a damage roll, the card as
    the player is shown it, record["cardShown"] (#1706)."""
    count, sides = player_weapon_attack_dice(record, entry)
    record["dice"] = "+".join("%dd%d" % term for term in [(count, sides)] + _rider_terms(record))
    record.pop("cardShown", None)
    if record.get("phase") == "attack":
        why = (
            " (%s from %s)" % (record.get("mode"), ", ".join(record.get("modeSources") or []))
            if count == 2 else ""
        )
        card = "%s attack on %s: %dd20%s" % (
            _phase_weapon(record, entry), _spoken_name(record.get("targetName")), count, why,
        )
        main = record.get("mainSwing") if isinstance(record.get("mainSwing"), dict) else {}
        if record.get("bonusAttack") is True and type(main.get("attackTotal")) is int:
            # R3: the Action's code-scored swing comes first.
            card = "%s %s, %s vs AC %s. %s" % (
                main.get("spokenWeapon") or main.get("ability"),
                "critical hit" if main.get("critical") else "hit" if main.get("hit") else "miss",
                main.get("attackTotal"), main.get("targetAC"), card)
        return card
    spell = record.get("spell") if isinstance(record.get("spell"), dict) else {}
    if spell.get("type") == "save":
        # #723: the saves are scored first; the card states each one.
        save = spell.get("save") or {}
        verdicts = []
        for result in save.get("results") or []:
            verdicts.append("%s %s (%s save %s vs DC %s%s)" % (
                _spoken_name(result.get("name")), "succeeds" if result.get("success") else "fails",
                str(save.get("type") or "").capitalize(), result.get("total"), save.get("dc"),
                {"half": ", half damage", "none": ", no damage"}.get(result.get("effect"), ""),
            ))
        head = "%s: %s." % (record.get("ability"), "; ".join(verdicts))
        # #1706: the shown card says the damage is still to roll; the card
        # itself (joined into the ask) keeps its words.
        record["cardShown"] = "%s Damage to roll: %dd%d, as one total" % (head, count, sides)
        return "%s Damage: %dd%d, the total" % (head, count, sides)
    if _is_auto_hit(record):
        # #652: every dart hits, so there is no attack to state.
        record["cardShown"] = "%s on %s: %d darts. Damage to roll: %dd%d, each die; the game adds %d per dart" % (
            _phase_weapon(record, entry), _spoken_name(record.get("targetName")), count, count, sides,
            spell.get("perDieBonus"))
        return record["cardShown"]
    hit = (
        "critical hit" if record.get("critical")
        else "hit, %s vs AC %s," % (record.get("attackTotal"), record.get("targetAC"))
    )
    each_die = _wants_each_die(record, count)
    head = "%s %s on %s." % (_phase_weapon(record, entry), hit, _spoken_name(record.get("targetName")))
    if _rider_terms(record):
        record["cardShown"] = "%s %s" % (head, _rider_ask(record, entry, count, sides, each_die))
        return record["cardShown"]
    record["cardShown"] = "%s Damage to roll: %dd%d, %s" % (head, count, sides, "each die" if each_die else "as one total")
    return "%s Damage: %dd%d, %s" % (head, count, sides, "each die" if each_die else "the total")


def _phase_weapon(record, entry):
    """The weapon the open phase names; R3: the Off-hand Attack says so."""
    weapon = _spoken_weapon(record, entry)
    return "Off-hand %s" % weapon if record.get("bonusAttack") is True else weapon


def _roll_lead(record, key):
    """The DM's own words for this request (#860): T096's typed rollLead or
    hitLead on the stored intent of this actor, or "" when there is none."""
    batch = record.get("batch") if isinstance(record.get("batch"), dict) else {}
    for intent in batch.get("intents") or []:
        if isinstance(intent, dict) and intent.get("actorId") == record.get("actorId"):
            value = intent.get(key)
            return value.strip() if isinstance(value, str) else ""
    return ""


def _phase_lead(record):
    """The DM's own words for the open phase (#860): T096's rollLead or hitLead.
    R3: the Off-hand Attack has none; its card is the ask."""
    if record.get("bonusAttack") is True:
        return ""
    spell = record.get("spell") if isinstance(record.get("spell"), dict) else {}
    if _is_auto_hit(record):
        # #652: the game's own words, as T096's could tell the player to add
        # what the game adds; hitLead and rollLead are never read here.
        count, sides = _roll_die_terms(spell.get("damageDice"))[0]
        return "Your %s darts streak toward %s. Roll %s, or I can roll them for you." % (
            _spoken_count(count), _spoken_name(record.get("targetName")), _spoken_dice(count, sides))
    key = "hitLead" if record.get("phase") == "damage" and spell.get("type") != "save" else "rollLead"
    return _roll_lead(record, key)


def _auto_hit_sum(encounter, characters, record, values):
    """#652: (per die bonus, what the dice come to) as the player's cards say it,
    from the one sum the event also uses."""
    raw, damage, traits = auto_hit_damage(encounter, characters, record, values)
    words = [_TRAIT_WORDS.get(trait, trait) for trait in traits]
    return record["spell"].get("perDieBonus"), "%d%s" % (raw, ", %s: %d" % (", ".join(words), damage) if words else "")


def _cantrip_bonus(record):
    """The modifier code adds to a cantrip's damage (Agonizing Blast), else 0."""
    spell = record.get("spell") if isinstance(record.get("spell"), dict) else {}
    return spell.get("damageBonus") or 0 if spell.get("slotLevel") is None else 0


def _damage_receipt(record, entry, values, count, sides, added=""):
    """#1706: the player's scored spell damage roll, shown as a system record
    (player output only, as the game roll's own line); the DM narrates it
    without the numbers. A weapon's damage is shown once scored (#1721)."""
    rolled = "%dd%d = %d" % (count, sides, sum(values))
    if count > 1 and len(values) == count:
        rolled = "%dd%d = %s = %d" % (count, sides, " + ".join(str(value) for value in values), sum(values))
    bonus = _cantrip_bonus(record)
    if bonus:
        faces = values if len(values) == count else [sum(values)]
        rolled = "%dd%d%+d = %s %s %d = %d" % (count, sides, bonus, " + ".join(str(value) for value in faces),
                                               "+" if bonus > 0 else "-", abs(bonus), max(0, sum(values) + bonus))
    spell = record.get("spell") if isinstance(record.get("spell"), dict) else {}
    target = "" if spell.get("type") == "save" else " on %s" % _spoken_name(record.get("targetName"))
    return "%s damage%s: %s%s%s." % (_phase_weapon(record, entry), target, rolled, added,
                                     _rider_tail(record.get("damageRiders") or []))


_TRAIT_WORDS = {"resistance": "resistant", "vulnerability": "vulnerable", "immunity": "immune"}


def _sneak_receipt(sneak, dice, rolled):
    text = dice
    bonus = sneak["rawDamage"] - rolled - sneak["rolled"]
    if bonus:
        text += ", %+d bonus" % bonus
    return text + ", Sneak Attack %s = %d, total = %d %s" % (
        sneak["die"], sneak["rolled"], sneak["rawDamage"], sneak["damageType"])


def _scored_damage_line(scored, target_id, encounter, characters, off_hand=False):
    """#1721: the player's weapon hit as scored, from the typed journal only:
    the damage roll row (value, faces, facesTreated) and the swing (damage,
    rawDamage, damageTraits). The bonus is the swing's raw damage less the
    dice; it is never worked out here. None when no player damage was rolled."""
    row = next((roll for roll in scored.get("rolls") or []
                if isinstance(roll, dict) and roll.get("purpose") == "damage" and "source" in roll
                and "damageRider" not in roll), None)
    swing = next((swing for swing in (scored.get("outcome") or {}).get("swings") or []
                  if isinstance(swing, dict) and swing.get("hit") is True), None)
    if row is None or swing is None or type(row.get("value")) is not int:
        return None
    rolled, faces, treated = row["value"], row.get("faces") or [], row.get("facesTreated")
    dice = "%s = %d" % (row.get("die"), rolled)
    if treated:
        dice = "%s = %s, Great Weapon Fighting %s = %d" % (
            row.get("die"), " + ".join(str(face) for face in faces), " + ".join(str(face) for face in treated), rolled)
    elif len(faces) > 1:
        dice = "%s = %s = %d" % (row.get("die"), " + ".join(str(face) for face in faces), rolled)
    damage = int(swing.get("damage") or 0)
    raw = swing.get("rawDamage", damage)
    text = dice
    sneak = scored["outcome"].get("sneakAttack")
    if sneak:
        text = _sneak_receipt(sneak, dice, rolled)
    elif raw != rolled:
        text += ", %+d bonus = %d" % (raw - rolled, raw)
    traits = [_TRAIT_WORDS.get(trait, trait) for trait in swing.get("damageTraits") or []]
    if traits:
        text += ", %s: %d" % (", ".join(traits), damage)
    name = str(swing.get("ability") or "")
    entry = weapon_attack_sheet_entry(encounter, characters, {"actorId": scored.get("actorId"), "ability": name})
    weapon = _spoken_weapon({"ability": name}, entry)
    target = combatant_by_id(encounter, target_id)
    on = " on %s" % _spoken_name(target.get("name")) if isinstance(target, dict) else ""
    for rider in swing.get("damageRiders") or []:
        text += "; %s %s = %d %s" % (rider["label"], rider["die"], rider["rolled"], rider["damageType"])
        words = [_TRAIT_WORDS.get(trait, trait) for trait in rider.get("damageTraits") or []]
        if words:
            text += ", %s: %d" % (", ".join(words), rider["damage"])
    return "%s%s damage%s%s: %s." % ("Off-hand " if off_hand else "", weapon, on,
                                     " (critical)" if swing.get("critical") is True else "", text)


def _scored_damage_lines(events, encounter, characters):
    """#1721: one line per player weapon hit in the committed events; spells
    keep their own lines. #1666: a hit T096 ruled gets one line per rider, so
    its dice never change HP with nothing on screen. Reads the events only."""
    lines = []
    for event in events or []:
        if not isinstance(event, dict):
            continue
        outcome = event.get("outcome") or {}
        if outcome.get("scoredBy") == "code" and "spellAttack" not in outcome and "spellSave" not in outcome:
            scored = dict(event, outcome=outcome)
            line = _scored_damage_line(scored, (event.get("intent") or {}).get("targetId"), encounter, characters)
            lines.append(line)
            if line is None:
                # An Unarmed Strike rolls no damage of its own: the smite's dice, which the game rolled, get their line.
                lines.extend(_rider_line(encounter, event["intent"].get("targetId"), rider)
                             for swing in outcome.get("swings") or [] for rider in swing.get("damageRiders") or []
                             if rider["label"] in hit_spells())
        bonus = event.get("bonusAction")
        if isinstance(bonus, dict) and bonus.get("featureName") == OFF_HAND_ATTACK:
            scored = dict(bonus, actorId=event.get("actorId"))
            lines.append(_scored_damage_line(scored, bonus.get("targetId"), encounter, characters, off_hand=True))
        if outcome.get("scoredBy") != "code":
            lines.extend(_ruled_damage_lines(event, encounter, characters))
            for rider in outcome.get("damageRiders") or []:
                lines.append(_rider_line(encounter, rider.get("combatantId"), rider))
    return [line for line in lines if line]


def _rider_line(encounter, target_id, rider):
    target = combatant_by_id(encounter, target_id) or {}
    return "%s %s = %d %s on %s." % (rider["label"], rider["die"], rider["rolled"], rider["damageType"],
                                     _spoken_name(target.get("name")))


def _ruled_damage_lines(event, encounter, characters):
    """#2127: a player hit T096 ruled (no code score) gets one receipt line per
    target that lost hit points, so damage never changes HP with nothing on
    screen. The amount is the damage code dealt where that is not the ruled
    hpDelta, else the ruled hpDelta, else (no ruled delta, or a saved target
    the resolver halved) the HP lost.
    Typed fields only: the actor's type, the outcome targets, the intent."""
    actor = combatant_by_id(encounter, event.get("actorId"))
    if not isinstance(actor, dict) or actor.get("type") != "player":
        return []
    outcome = event.get("outcome") or {}
    intent = event.get("intent") if isinstance(event.get("intent"), dict) else {}
    ruled = {row.get("combatantId"): row.get("hpDelta") for row in intent.get("targets") or []
             if isinstance(row, dict)}
    name = str(intent.get("ability") or "")
    entry = weapon_attack_sheet_entry(encounter, characters, {"actorId": event.get("actorId"), "ability": name})
    weapon = _spoken_weapon({"ability": name}, entry) or str(outcome.get("kind") or "attack").capitalize()
    lines = []
    for record in outcome.get("targets") or []:
        if not isinstance(record, dict):
            continue
        before, after = record.get("hpBefore"), record.get("hpAfter")
        sneak = outcome.get("sneakAttack")
        if sneak and sneak["combatantId"] == record.get("combatantId"):
            target = combatant_by_id(encounter, record["combatantId"])
            base = sneak["rawDamage"] - sneak["rolled"]
            row = sneak.get("weapon")
            text = (_sneak_receipt(sneak, "%s = %d" % (row["die"], row["value"]), row["value"])
                    if row else _sneak_receipt(sneak, str(base), base))
            traits = [_TRAIT_WORDS.get(t, t) for t in sneak["damageTraits"]]
            if traits:
                text += ", %s: %d" % (", ".join(traits), sneak["damage"])
            lines.append("%s damage on %s%s: %s." % (
                weapon, _spoken_name(target.get("name")), " (critical)" if sneak.get("critical") else "", text))
            continue
        if type(before) is not int or type(after) is not int or after >= before:
            continue
        delta = -record["damage"] if "damage" in record else ruled.get(record.get("combatantId"))
        # A saved target took the resolver's halved damage, not the ruled delta.
        amount = (-delta if type(delta) is int and delta < 0 and record.get("saved") is not True
                  else before - after)
        target = combatant_by_id(encounter, record.get("combatantId")) or {}
        lines.append("%s damage on %s: %d, as ruled." % (weapon, _spoken_name(target.get("name")), amount))
    return lines


def _low_ammunition_lines(events, encounter, characters):
    """Player receipts only. Cross-check the final spend against the committed sheet."""
    from core.nql import genesis

    latest = {}
    for event in events or []:
        if not isinstance(event, dict) or not isinstance(event.get("resources"), list):
            continue
        actor_id = event.get("actorId")
        if not isinstance(actor_id, str) or not actor_id:
            continue
        actor = combatant_by_id(encounter, actor_id)
        if not _is_human_controlled(encounter, actor) or actor.get("type") != "player":
            continue
        owner = actor.get("name")
        if not isinstance(owner, str) or not owner:
            continue
        for row in event["resources"]:
            if not isinstance(row, dict) or row.get("kind") != "ammunition" or row.get("owner") != owner:
                continue
            stock = row.get("name")
            if isinstance(stock, str) and stock:
                latest[actor_id, stock] = row

    for (_, stock), row in latest.items():
        before, delta, after = row.get("before"), row.get("delta"), row.get("after")
        if not all(type(n) is int for n in (before, delta, after)):
            continue
        if delta >= 0 or not 0 <= after <= 2 or before + delta != after:
            continue
        owner = row["owner"]
        sheet = (characters or {}).get(owner)
        if not isinstance(sheet, dict) or sheet.get("name") != owner or not isinstance(sheet.get("ammunition"), list):
            continue
        gaps = []
        rows = genesis.ammunition_rows(sheet, gaps)
        spent = next((item for _, item in rows if item["name"] == stock), None)
        if gaps or not spent or spent["quantity"] != after:
            continue
        # Another usable stack makes a single stack's count misleading.
        others = dict(sheet, ammunition=[item for _, item in rows if item is not spent])
        if _ammunition_row(others, {"ammunitionType": spent.get("catalog_id")}) is None:
            yield "%s: %s left: %d." % (owner, stock, after)


def _show_scored_damage(events, encounter, characters, before):
    """The round's receipts, to the player only. ``before`` is the sheets as
    they stood ahead of the commit: a Rage begins first and ends last."""
    from core.effects.features import fight_lines
    from core.managers.checks_runtime import _show_check_receipt
    began, over = fight_lines(events, encounter, before, characters)
    for line in began:
        _show_check_receipt(line)
    for line in _scored_damage_lines(events, encounter, characters):
        _show_check_receipt(line)
    for line in _low_ammunition_lines(events, encounter, characters):
        _show_check_receipt(line)
    for line in over:
        _show_check_receipt(line)


def _join_ask(lead, card):
    """The ask as one text, for T096's dmRequest and T126's ``asked``."""
    return "%s %s" % (lead, card) if lead else card


def _weapon_attack_prompt(record, entry):
    """Write the open phase's ask on the record: the DM's ``lead``, the dice
    ``card`` under a fresh ``cardId``, and ``prompt``, their join (#1118,
    D-1118-8 D: the DM asks, code keeps the dice). Returns the prompt."""
    from core.managers.checks_runtime import new_message_id

    record["lead"] = _phase_lead(record)
    record["card"] = _roll_card(record, entry)
    record["cardId"] = new_message_id()
    record["prompt"] = _join_ask(record["lead"], record["card"])
    return record["prompt"]


def _rebuild_ask(record, entry):
    """A phase saved before #1118 has only ``prompt``: its lead and card are
    rebuilt from typed fields (never by splitting the prompt); it has no
    cardId until the next write that sets one."""
    if isinstance(record.get("card"), str):
        return
    record["lead"] = _phase_lead(record)
    record["card"] = _roll_card(record, entry)


def _fitting_values(values, record, entry):
    """The values when they fit the open phase's dice, else "invalid": each die,
    each d20, or one total (#879). The one fit compare for typed numbers and
    T126's faces."""
    count, sides = player_weapon_attack_dice(record, entry)
    riders = _rider_terms(record)
    if riders:
        # #1890: every die typed, the weapon's then each rider's in order (a
        # rider doubled on a critical has two), each within its sides, is
        # folded to today's form: the weapon's dice, then one total per rider.
        # The length differs from the two forms below unless every rider has
        # one die, where the fold changes nothing. A weapon total with each
        # rider die is not read: its length can equal dice-plus-totals.
        rider_dice = sum(term[0] for term in riders)
        if len(values) == count + rider_dice and all(1 <= value <= sides for value in values[:count]):
            tail, totals = list(values[count:]), []
            for rider_count, rider_sides in riders:
                term_faces, tail = tail[:rider_count], tail[rider_count:]
                if not all(1 <= value <= rider_sides for value in term_faces):
                    break
                # Keep individual Sneak Attack faces when supplied, even
                # though older rider terms are represented by their totals.
                rider = record["damageRiders"][len(totals)]
                totals.append(term_faces if rider.get("sneakAttack") and len(term_faces) > 1 else sum(term_faces))
            else:
                return list(values[:count]) + totals
        # #1666: one number per term: the weapon's total (or its dice), then
        # each rider's. Great Weapon Fighting still needs the weapon's dice.
        main, extra = values[:-len(riders)], values[-len(riders):]
        each = len(main) == count and all(1 <= value <= sides for value in main)
        total = len(main) == 1 and count <= main[0] <= count * sides
        fits = ((each or (total and not _wants_each_die(record, count))) and len(extra) == len(riders)
                and all(term[0] <= value <= term[0] * term[1] for value, term in zip(extra, riders)))
    elif _wants_each_die(record, count):
        fits = len(values) == count and all(1 <= value <= sides for value in values)
    elif record.get("phase") == "attack":
        fits = len(values) == count and all(1 <= value <= 20 for value in values)
    else:
        fits = len(values) == 1 and count <= values[0] <= count * sides
    return list(values) if fits else "invalid"


def _term_values(faces, record, entry):
    """T126's faces, one list per dice term, as the values of the open phase,
    else "invalid". #1666: a rider's term is one more list."""
    riders = _rider_terms(record)
    if len(faces) == 1:
        return _fitting_values(faces[0], record, entry)
    if not riders or len(faces) != 1 + len(riders):
        return "invalid"
    count, _sides = player_weapon_attack_dice(record, entry)
    if any(r.get("sneakAttack") for r in record["damageRiders"]) and len(faces[0]) == count and all(
            len(group) == size for group, (size, _) in zip(faces[1:], riders)):
        return _fitting_values([face for group in faces for face in group], record, entry)
    main = list(faces[0]) if _wants_each_die(record, count) else [sum(faces[0])]
    return _fitting_values(main + [sum(term) for term in faces[1:]], record, entry)


def _parse_weapon_roll(text, record, entry):
    """[] for a blank line or "roll" (the game rolls), the typed values when
    they fit the open phase, "invalid" for numbers that do not, None for
    anything else."""
    if text is None:
        return None
    if not text.strip() or _lets_the_game_roll(text):
        return []
    count, _sides = player_weapon_attack_dice(record, entry)
    if _wants_each_die(record, count) or _rider_terms(record):
        if not _FACE_LIST.match(text):
            return _tray_faces(text, record, entry)
        return _fitting_values([int(value) for value in re.findall(r"\d+", text)], record, entry)
    match = _ROLL_NUMBERS.match(text)
    if not match:
        return _tray_faces(text, record, entry)
    return _fitting_values([int(group) for group in match.groups() if group is not None], record, entry)


def _roll_already_answered(pending):
    """True when an earlier exchange this turn carries the typed request for a
    d20 (``requestedDie`` "d20", "1d20" or "2d20") and the player has answered
    it. The request text is never read (#852)."""
    exchanges = live_exchanges(pending)
    for exchange in exchanges[:-1]:
        if not isinstance(exchange, dict):
            continue
        count, marker, sides = str(exchange.get("requestedDie") or "").strip().lower().partition("d")
        if marker and sides == "20" and (count == "" or count.isdigit()):
            return True
    return False


def _request_is_the_swings(request):
    """#880: True when the code-issued roll may supersede the intent's own
    request: none, a roll with no phase, or a roll whose typed purpose is
    the swing's attack or damage. Any other roll, or a choice, is the
    model's to ask (Second Wind's heal before the swing)."""
    if not request:
        # None or an empty object: the pipeline reads both as no request.
        return True
    if not isinstance(request, dict) or request.get("kind") != "roll":
        return False
    phase = request.get("phase")
    if not (isinstance(phase, str) and phase.strip()):
        return True
    return _roll_request_purpose(request) in ("attack", "damage")


def _bound_second_wind(bonus, actor_id):
    """A bound swing can carry a completed, typed Second Wind for its actor."""
    if not isinstance(bonus, dict) or bonus.get("featureName") != SECOND_WIND or "item" in bonus:
        return False
    targets = bonus.get("targets")
    if not isinstance(targets, list) or len(targets) != 1 or not isinstance(targets[0], dict):
        return False
    target = targets[0]
    rolled = target.get("rolled", bonus.get("rolled"))
    return target.get("combatantId") == actor_id and type(rolled) is int and 1 <= rolled <= 10


def _unrolled_second_wind(bonus, actor_id):
    """#2400: the Second Wind the model declares beside its d20 ask before the
    player rolls the d10: for the actor alone, with no face and no heal yet."""
    return (isinstance(bonus, dict) and set(bonus) <= {"featureName", "targets", "description"}
            and bonus.get("featureName") == SECOND_WIND
            and bonus.get("targets") == [{"combatantId": actor_id}]
            and isinstance(bonus.get("description", ""), str))


def _second_wind_kept(at_open, bonus, actor_id, asked=False):
    """#2400: ``bonus``, the swing's bonusAction now, keeps the one bound at the
    ask (``at_open``): the same completed Second Wind, or none; at the ask
    (``asked``) the same unrolled one; after the answer, the unrolled one with
    the answer's own d10 face for the same actor."""
    if bonus == at_open:
        return (bonus is None or _bound_second_wind(bonus, actor_id)
                or asked and _unrolled_second_wind(bonus, actor_id))
    return not asked and _unrolled_second_wind(at_open, actor_id) and _bound_second_wind(bonus, actor_id)


def _attack_binding_at_ask(encounter, characters, pending, batch, actor_id, request):
    """Bind a listed single swing when the model's own d20 ask is shown."""
    if not isinstance(request, dict) or request.get("phase") != "attack" or not _typed_roll(request):
        return None
    if (pending.get("actorIds") or [None])[0] != actor_id:
        return None
    intents = batch.get("intents") or []
    intent = intents[0] if intents else None
    if not isinstance(intent, dict) or intent.get("actorId") != actor_id:
        return None
    if intent.get("action") != "attack":
        return {"kind": "other"}
    if intent.get("abilityRow") is None:
        return {"kind": "rowless"}
    actor = combatant_by_id(encounter, actor_id)
    if not _is_human_controlled(encounter, actor):
        return {"kind": "other"}
    if type(intent.get("attacks")) is int and intent["attacks"] > 1:
        # The attack-count validator already ran before the pipeline asked.
        return {"kind": "other"}

    target_id = intent.get("targetId")
    bonus = intent.get("bonusAction")
    resources = intent.get("resources")
    if (
        not isinstance(target_id, str)
        or not target_id
        or intent.get("targets") != [{"combatantId": target_id}]
        or intent.get("attackMode", "normal") not in ("normal", "advantage", "disadvantage")
        or any(intent.get(key) for key in ("effects", "save", "handOver"))
    ):
        return {"kind": "other"}
    swing = {
        "actorId": actor_id,
        "mode": "adjudicated",
        "action": "attack",
        "abilityRow": deepcopy(intent["abilityRow"]),
        "targetId": target_id,
    }
    if isinstance(intent.get("description"), str):
        swing["description"] = intent["description"]
    if bonus is not None:
        sheet = characters.get(actor.get("name"))
        unrolled = _unrolled_second_wind(bonus, actor_id)
        if not unrolled and not _bound_second_wind(bonus, actor_id):
            return {"kind": "other"}
        pool = second_wind_pool(sheet)
        # An unrolled Second Wind is checked as asking: its heal comes with the answer.
        if pool is None or pool[1] < 1 or bonus_action_problem(
            sheet, bonus, intent=intent, encounter=encounter, actor_id=actor_id, asking=unrolled,
        ):
            return {"kind": "other"}
        swing["bonusAction"] = deepcopy(bonus)
        if isinstance(resources, list):
            spend = {"owner": actor.get("name"), "kind": "featureUse", "name": SECOND_WIND, "delta": -1}
            resources = [item for item in resources if not isinstance(item, dict)
                         or any(item.get(key) != value for key, value in spend.items())]
    candidate = dict(swing, attacks=intent.get("attacks"), resources=resources,
                     attackMode=intent.get("attackMode"))
    entry = player_weapon_attack_entry(encounter, characters, candidate)
    valid, _ = validate_intent(encounter, characters, swing, strict=False)
    if entry is None or not valid:
        return {"kind": "other"}
    swing["ability"] = entry["name"]
    record = open_player_weapon_attack(encounter, characters, candidate, entry, _fresh_rolls(encounter))
    terms = _roll_die_terms(_typed_roll(request))
    if terms == [(1, 20)] and "attackMode" not in intent and record["mode"] in ("advantage", "disadvantage"):
        # #2400: the DM's typed 1d20 against the typed conditions' mode is a
        # ruling of the other side; the two cancel, so the d20 asked is scored.
        record["mode"] = "normal"
        record["modeSources"] = record["modeSources"] + ["DM ruling"]
    if terms != [player_weapon_attack_dice(record, entry)]:
        if "attackMode" not in intent:
            # The ordinary answered-roll path keeps the dice asked without a mode pin.
            return {"kind": "rowless"}
        return {"kind": "unproved"}
    if bonus is not None:
        record["bonusAtOpen"] = deepcopy(bonus)
    record["boundRequest"] = True
    return {"kind": "weapon", "intent": swing, "record": record}


def _saved_bound_intent(record, ask=None):
    """Return the canonical intent only for a complete, typed binding or phase."""
    if not isinstance(record, dict) or record.get("boundRequest") is not True:
        return None
    if ask is None:
        batch = record.get("batch")
        intents = batch.get("intents") if isinstance(batch, dict) else None
        intent = intents[0] if isinstance(intents, list) and intents else None
    else:
        intent = ask["attackBinding"].get("intent")
    entry, faces, sources = record.get("rowAtOpen"), record.get("faces"), record.get("sources")
    if not all(isinstance(value, dict) for value in (intent, entry, faces, sources)):
        return None
    actor_id, target_id, row = record.get("actorId"), record.get("targetId"), record.get("abilityRow")
    bonus = intent.get("bonusAction")
    if (
        not isinstance(actor_id, str) or not actor_id
        or not isinstance(target_id, str) or not target_id
        or not isinstance(record.get("targetName"), str) or not record["targetName"]
        or not isinstance(row, dict) or row.get("combatantId") != actor_id
        or type(row.get("index")) is not int or row["index"] < 0
        or record.get("spell") is not None or record.get("bonusAttack") is not None
        or record.get("mode") not in ("normal", "advantage", "disadvantage")
        or not isinstance(record.get("modeSources"), list)
        or any(not isinstance(reason, str) for reason in record["modeSources"])
        or any(record.get(key) != intent.get(key) for key in ("actorId", "abilityRow", "targetId", "ability"))
        or not isinstance(entry.get("name"), str) or entry["name"] != record.get("ability")
        or intent.get("action") != "attack" or intent.get("mode") != "adjudicated"
        or any(intent.get(key) for key in ("targets", "effects", "resources", "handOver", "requiresPlayerInput"))
        or not _second_wind_kept(record.get("bonusAtOpen"), bonus, actor_id, asked=ask is not None)
        or any(key in record and not isinstance(record[key], str)
               for key in ("lead", "card", "cardShown", "cardId", "prompt"))
        or "greatWeapon" in record and type(record["greatWeapon"]) is not bool
    ):
        return None
    phase = record.get("phase")
    attack_terms = player_weapon_attack_dice(dict(record, phase="attack"), entry)
    if ask is not None and (
        phase != "attack" or ask.get("requestedPhase") != "attack"
        or _roll_die_terms(ask.get("requestedRoll")) != [attack_terms]
    ):
        return None
    if ask is None or "attack" in faces:
        kept = faces.get("attack")
        if (not isinstance(kept, list) or len(kept) != attack_terms[0]
                or any(type(face) is not int or not 1 <= face <= 20 for face in kept)
                or sources.get("attack") not in ("player", "game")):
            return None
    if ask is None and (
        type(record.get("hit")) is not bool or type(record.get("critical")) is not bool
        or type(record.get("attackKept")) is not int or record["attackKept"] not in faces["attack"]
        or type(record.get("attackTotal")) is not int or type(record.get("targetAC")) is not int
    ):
        return None
    bonus_dice = faces.get("bonusDice", [])
    if not isinstance(bonus_dice, list) or any(
        not isinstance(die, dict) or type(die.get("value")) is not int
        or not isinstance(die.get("die"), str) or not _roll_die_terms(die["die"])
        or not 1 <= die["value"] <= _roll_die_terms(die["die"])[0][1]
        for die in bonus_dice
    ):
        return None
    riders = record.get("damageRiders", [])
    if not isinstance(riders, list) or any(not isinstance(rider, dict) for rider in riders):
        return None
    ready = record.get("ready") is True
    rider_terms = []
    for rider in riders:
        terms = _roll_die_terms(rider.get("die"))
        if (not terms or len(terms) != 1 or terms[0][0] < 1
                or any(not isinstance(rider.get(key), str) or not rider[key].strip()
                       for key in ("label", "damageType"))):
            return None
        number, die_sides = terms[0]
        rider_terms.append((number, die_sides))
        if ready:
            rolled = rider.get("faces")
            if not isinstance(rolled, list) or any(type(face) is not int for face in rolled):
                return None
            if not (len(rolled) == 1 and number <= rolled[0] <= number * die_sides
                    or len(rolled) == number and all(1 <= face <= die_sides for face in rolled)):
                return None
        elif "faces" in rider:
            return None
    if phase == "attack":
        if ask is None and (not ready or type(record.get("critical")) is not bool):
            return None
        return intent if "damage" not in faces and "damageFaces" not in faces else None
    if phase != "damage" or type(record.get("critical")) is not bool or record.get("hit") is not True:
        return None
    try:
        count, sides = player_weapon_attack_dice(record, entry)
    except (IndexError, KeyError, TypeError, ValueError):
        return None
    if count < 1:
        return None
    if not ready:
        if (_roll_die_terms(record.get("dice")) != [(count, sides)] + rider_terms
                or "damage" in faces or "damageFaces" in faces):
            return None
    else:
        total, rolled = faces.get("damage"), faces.get("damageFaces")
        if type(total) is not int or not count <= total <= count * sides or sources.get("damage") not in ("player", "game"):
            return None
        if "damageFaces" in faces and (
            not isinstance(rolled, list) or len(rolled) != count
            or any(type(face) is not int or not 1 <= face <= sides for face in rolled)
            or sum(rolled) != total
        ):
            return None
    return intent


def _saved_attack_binding(request):
    binding = request.get("attackBinding")
    terms = _roll_die_terms(request.get("requestedRoll"))
    if (isinstance(binding, dict) and request.get("dmRequest")
            and request.get("requestedPhase") == "attack"
            and terms and terms[0] in ((1, 20), (2, 20))):
        if binding.get("kind") in ("rowless", "other") and binding == {"kind": binding["kind"]}:
            return binding
        if binding.get("kind") == "weapon" and _saved_bound_intent(binding.get("record"), ask=request) is not None:
            return binding
    return {"kind": "unproved"}


def _answered_attack_binding(pending):
    """Find the latest live model d20 ask. Older answers cannot open a new swing."""
    exchanges = live_exchanges(pending)
    for request in reversed(exchanges[:-1]):
        if "attackBinding" in request:
            binding = _saved_attack_binding(request)
            if binding.get("kind") == "weapon" and (
                request is not exchanges[-2] or exchanges[-1].get("dmRequest")
            ):
                return {"kind": "unproved"}
            return binding
        if not (request.get("dmRequest") and request.get("requestedPhase") == "attack"
                and _roll_die_terms(request.get("requestedRoll"))):
            continue
        # An older unbound ask keeps the ordinary answered-roll path.
        return None
    return None


def _attack_choice(record=None, *, resume_damage=False):
    choice = dict(record or {}, boundRequest=True, needsChoice=True)
    if not resume_damage:
        choice["ready"] = True
    return choice


def _attack_choice_pause():
    return CombatTurnPaused("Bound attack requires a choice", player_message=_request_text({"kind": "choice"}))


def _pause_attack_choice(encounter_path, pending, record=None, invocation_claim=None, *, resume_damage=False,
                         character_paths=None, bound_proof=None):
    """Keep the original exchanges and faces while the player chooses again."""
    write_weapon_attack(
        encounter_path, pending.get("turnId"), _attack_choice(record, resume_damage=resume_damage),
        expected_pending=pending,
        invocation_claim=invocation_claim,
        character_paths=character_paths,
        bound_proof=bound_proof,
    )
    raise _attack_choice_pause()


def _bound_attack_entry(encounter, characters, record, intent):
    actor = combatant_by_id(encounter, record.get("actorId"))
    if not _is_human_controlled(encounter, actor):
        return None
    if any(record.get(key) != intent.get(key) for key in ("actorId", "abilityRow", "targetId")):
        return None
    bonus = intent.get("bonusAction")
    at_open = record.get("bonusAtOpen")
    if not (_second_wind_kept(at_open, bonus, record.get("actorId"), asked=True)
            or _second_wind_kept(at_open, bonus, record.get("actorId"))):
        return None
    if bonus is not None:
        pool = second_wind_pool(characters.get(actor.get("name")))
        if pool is None or pool[1] < 1:
            return None
    entry = weapon_attack_sheet_entry(encounter, characters, record, check_open=True)
    if entry is None or entry != player_weapon_attack_entry(encounter, characters, intent):
        return None
    return entry


def _player_weapon_takeover(encounter, characters, pending, batch, kept=None):
    """(record, entry) when the window opens with the human player's plain
    melee weapon swing or ammunition shot (D-HC-1), a cast of a recorded spell attack (#672), of a
    recorded save spell, save first (#723), or of an auto-hit spell (#652); None keeps today's path. The other
    intents are checked the way resolution checks them, so a bad one still
    goes to the normal correction before any roll is asked for."""
    actor_ids = pending.get("actorIds") or []
    state = encounter.get("combatState") or {}
    first = combatant_by_id(encounter, actor_ids[0]) if actor_ids else None
    if first is None or resolve_creature_controller(first, state) != "human":
        return None
    intents = _ordered_intents(batch, state.get("revision"))
    intent = intents[0] if intents and isinstance(intents[0], dict) else None
    if intent is None or intent.get("actorId") != actor_ids[0] or intent.get("mode") != "adjudicated":
        return None
    other_save = _other_spell_saver(intent, encounter)
    if other_save and _answered_rolls(pending, kept):
        # A previous answer could be this spell's damage. Do not reopen its dice.
        return None
    if not other_save and not _request_is_the_swings(intent.get("requiresPlayerInput")):
        # #880: the intent carries another roll or a choice; the model's
        # path shows it, and the swing is asked for after it.
        return None
    roll = intent.get("playerRoll") or {}
    answered = isinstance(roll, dict) and roll.get("phase") == "attack" and roll.get("requestedRoll")
    if _roll_already_answered(pending) and not answered:
        return None
    swing = intent
    if answered:
        # Only replace a plain one-target ruling for the checked attack die.
        targets = intent.get("targets")
        if not isinstance(targets, list) or len(targets) != 1 or not isinstance(targets[0], dict):
            return None
        target_id = targets[0].get("combatantId")
        if not target_id or (intent.get("targetId") and intent["targetId"] != target_id):
            return None
        swing = dict(intent, targets=[], targetId=target_id)
    entry = player_weapon_attack_entry(encounter, characters, swing)
    if answered and not (is_flat_attack(entry) and entry.get("name") == UNARMED_STRIKE_ROW):
        return None
    spell = None
    record = None
    refusal = player_ammunition_refusal(encounter, characters, intent) if entry is None else None
    if refusal is not None:
        # D-HC-1: a shot with no ammunition of its typed kind left is refused
        # with the typed #968 record, so the model asks what the player does
        # instead; it never falls to a spend by the ammunition's name.
        raise CombatIntentError(
            "overspend rejected: %s ammunition for %s (none left)"
            % (refusal.get("owner"), refusal.get("ability")),
            intent.get("actorId"),
            {"violations": ["overspend rejected: %s ammunition for %s (none left)"
                            % (refusal.get("owner"), refusal.get("ability"))],
             "playerResourceRefusal": [refusal], "retryable": True},
        )
    if entry is None:
        spell = player_spell_attack_entry(encounter, characters, intent)
        if spell is None:
            save_spell = player_spell_save_entry(encounter, characters, intent)
            # The saves are scored now from a fresh copy of the persisted
            # prerolls (nothing is consumed until the window commits).
            record = (open_player_spell_save(encounter, characters, intent, save_spell, _fresh_rolls(encounter))
                      if save_spell is not None else None)
            if record is None and not other_save:
                auto_hit = player_spell_auto_hit_entry(encounter, characters, intent)
                record = (open_player_spell_auto_hit(encounter, characters, intent, auto_hit)
                          if auto_hit is not None else None)
            if record is None:
                return None
        elif spell_attack_violations(encounter, characters, intent, spell):
            # A cast whose slot or effects would not resolve keeps today's
            # path, where the normal correction answers it.
            return None
    for index, actor_id in enumerate(actor_ids[1:], start=1):
        other = _intent_for_actor(intents, index, actor_id)
        actor = combatant_by_id(encounter, actor_id)
        if actor is None or not is_turn_eligible(actor):
            continue
        other["stateVersion"] = state.get("revision")
        mode = other.get("mode", "known")
        valid, rejection = validate_intent(encounter, characters, other, strict=mode == "known")
        if not valid:
            raise CombatIntentError(rejection.get("reason", "Intent rejected"), actor_id, dict(rejection))
    if len(intents) != len(actor_ids):
        raise CombatIntentError("Intent batch contains actors outside the claimed window")
    if record is not None:
        entry = weapon_attack_sheet_entry(encounter, characters, record)
    elif spell is not None:
        record = open_player_spell_attack(encounter, characters, intent, spell, _fresh_rolls(encounter))
        entry = weapon_attack_sheet_entry(encounter, characters, record)
    else:
        spell_waits = waits_for_hit(intent.get("bonusAction"))
        if spell_waits and entry.get("type") != "melee":
            return None
        record = open_player_weapon_attack(encounter, characters, swing, entry, _fresh_rolls(encounter))
        if spell_waits:
            record["hitSpell"] = deepcopy(intent["bonusAction"])
        if answered:
            count, sides = player_weapon_attack_dice(record, entry)
            if _roll_die_terms(roll["requestedRoll"]) != [(count, sides)]:
                return None
            record["faces"]["attack"] = list(roll["faces"][0])
            last = live_exchanges(pending)[-1]
            record["sources"]["attack"] = "game" if last.get("rolledBy") == "game" else "player"
            record["batch"] = batch
            _score_weapon_d20(encounter, characters, record, entry)
            record["ready"] = True
    record["batch"] = deepcopy(batch)
    for stored in record["batch"].get("intents") or []:
        # Code asks for this swing's dice; the model's own request (if any)
        # is superseded by the code-issued roll phase.
        if isinstance(stored, dict) and stored.get("actorId") == record["actorId"]:
            stored.pop("requiresPlayerInput", None)
            if waits_for_hit(stored.get("bonusAction")):
                stored.pop("bonusAction")  # it waits on the record (hitSpell) for the hit
            if other_save:
                stored.pop("rollLead", None)
    if record.get("ready") is not True:
        record["prompt"] = _weapon_attack_prompt(record, entry)
    return record, entry


def _phase_kind(record):
    """The diagnostics name of a code-issued roll phase."""
    spell = record.get("spell") if isinstance(record, dict) else None
    if isinstance(spell, dict):
        return {"save": "spell_save", "auto_hit": "spell_auto_hit"}.get(spell.get("type"), "spell_attack")
    if isinstance(record, dict) and record.get("bonusAttack") is True:
        return "off_hand_attack"
    return "weapon_attack"


def _open_off_hand_phase(encounter_path, encounter, characters, pending, batch, signal, main_swing=None,
                         voice_intents=None):
    """R3: the code-issued roll phase for the player's Off-hand Attack (owner:
    code asks its d20, then its damage, after the Action). It stores the batch
    the Action resolved from and the Action's completed code swing (if any),
    so the window resolves from the dice with no second model pass. Returns
    the open phase record (its lead, card and cardId)."""
    request = signal.request
    phase_intent = {"actorId": signal.actor_id, "ability": request.get("ability"),
                    "abilityRow": deepcopy(request.get("abilityRow")), "targetId": request.get("targetId")}
    entry = weapon_attack_sheet_entry(encounter, characters, phase_intent)
    record = open_player_weapon_attack(encounter, characters, phase_intent, entry, _fresh_rolls(encounter))
    record["bonusAttack"] = True
    if request.get("sneakAttackUsed"):
        record["sneakAttackUsed"] = True
    record["batch"] = deepcopy(batch)
    if isinstance(main_swing, dict):
        record["mainSwing"] = {key: deepcopy(value) for key, value in main_swing.items()
                               if key not in ("batch", "prompt", "dice", "lead", "card", "cardShown", "cardId")}
        record["mainSwing"]["spokenWeapon"] = _spoken_weapon(
            main_swing, weapon_attack_sheet_entry(encounter, characters, main_swing))
    record["prompt"] = _weapon_attack_prompt(record, entry)
    write_weapon_attack(
        encounter_path,
        pending.get("turnId"),
        record,
        player_message=record["prompt"],
        requested_die=record.get("dice"),
        npc_voice_intents=voice_intents,
        requested_phase=record.get("phase"),
        timeout_seconds=None,
    )
    record_combat_diagnostic(
        record_type="window_outcome",
        callsite="T096",
        outcome="off_hand_attack_opened",
        encounter_id=encounter.get("encounterId"),
        turn_id=pending.get("turnId"),
        revision=(encounter.get("combatState") or {}).get("revision"),
        round_number=(encounter.get("combatState") or {}).get("round"),
        window_kind="player",
        actor_count=len(pending.get("actorIds") or []),
    )
    return record


def _batch_with_hit_spell(record):
    """The stored batch, with the spell that waited for the hit (Divine Smite)
    as the turn's Bonus Action: the engine pays it with the turn, never before."""
    batch = deepcopy(record.get("batch"))
    if record.get("hitSpell"):
        batch["intents"][0]["bonusAction"] = deepcopy(record["hitSpell"])
    return batch


def _resolve_ready_phase(encounter_path, encounter, characters, pending, character_paths=None,
                         invocation_claim=None):
    """Item 3: resolve the window from a completed code-issued roll phase,
    with the batch the model gave when the phase opened (no second T096
    pass). Returns (pending, events, roll_consumption, preview_characters, captured);
    events is None after a fallback, when the model rules the window."""
    ready_attack = pending.get("weaponAttack")
    bound = ready_attack.get("boundRequest") is True
    if bound:
        intent = _saved_bound_intent(ready_attack)
        if intent is None or _bound_attack_entry(encounter, characters, ready_attack, intent) is None:
            _pause_attack_choice(encounter_path, pending, ready_attack, invocation_claim)
    captured = capture_target_records(encounter_path, encounter, characters, character_paths)
    try:
        rolls = _fresh_rolls(encounter)
        events, _preview_encounter, preview_characters = resolve_claimed_window(
            encounter,
            characters,
            pending,
            _batch_with_hit_spell(ready_attack),
            rolls,
            durable_owners=frozenset(character_paths or ()),
            companion_ids=read_combat_companion_ids(),
        )
        roll_consumption = rolls.consumption()
        record_combat_diagnostic(
            record_type="window_outcome",
            callsite="T096",
            outcome="%s_scored" % _phase_kind(ready_attack),
            encounter_id=encounter.get("encounterId"),
            turn_id=pending.get("turnId"),
            revision=(encounter.get("combatState") or {}).get("revision"),
            round_number=(encounter.get("combatState") or {}).get("round"),
            window_kind="player",
            actor_count=len(pending.get("actorIds") or []),
        )
        return pending, events, roll_consumption, preview_characters, captured
    except CombatBonusAttackRollRequired as signal:
        # R3: the Action's swing is scored; code asks the Off-hand Attack's dice.
        record = _open_off_hand_phase(
            encounter_path, encounter, characters, pending, ready_attack.get("batch"), signal,
            main_swing=ready_attack,
        )
        raise _phase_paused("Code-issued off-hand roll is waiting for the player", record)
    except (CombatIntentError, IndexError, TypeError, ValueError):
        if bound:
            _pause_attack_choice(encounter_path, pending, ready_attack, invocation_claim)
        # Fail forward: the stored batch no longer resolves, so the model
        # rules the window from the exchanges, which keep the typed faces.
        pending = write_weapon_attack(
            encounter_path, pending.get("turnId"), None, keep_damage_receipt=True,
        )
        record_combat_diagnostic(
            record_type="window_outcome",
            callsite="T096",
            outcome="%s_fallback" % _phase_kind(ready_attack),
            encounter_id=encounter.get("encounterId"),
            turn_id=pending.get("turnId"),
            revision=(encounter.get("combatState") or {}).get("revision"),
            round_number=(encounter.get("combatState") or {}).get("round"),
            window_kind="player",
            actor_count=len(pending.get("actorIds") or []),
        )
        return pending, None, None, None, None


def _phase_request(record, entry):
    """The typed open roll of a code phase, as T126 and the re-ask read it."""
    count, sides = player_weapon_attack_dice(record, entry)
    phase = record.get("phase")
    return {"label": _phase_weapon(record, entry), "phase": phase,
            "dice": [{"count": count, "sides": 20 if phase == "attack" else sides}]
            + [{"count": term[0], "sides": term[1]} for term in _rider_terms(record)],
            "eachDie": _wants_each_die(record, count)}


def _open_phase_roll(record):
    """#1811: the typed roll of an open code phase, from the record's own dice."""
    terms = _roll_die_terms(record.get("dice"))
    if not terms:
        return None
    count, attack = terms[0][0], record.get("phase") == "attack"
    roll = {"kind": "phase", "label": _phase_weapon(record, None), "phase": record.get("phase"),
            "dice": [{"count": term[0], "sides": term[1]} for term in terms],
            "eachDie": bool(_wants_each_die(record, count) or _rider_terms(record) or (attack and count > 1))}
    for die, rider in zip(roll["dice"][1:], record.get("damageRiders") or []):
        die["name"] = rider.get("label")
    if record.get("targetName"):
        roll["target"] = _spoken_name(record["targetName"])
    if attack and count > 1 and record.get("mode"):
        roll["mode"] = record["mode"]
    return roll


def _open_ask_roll(last):
    """#1811: the typed roll of the model's open ask, its riders after the main dice. Each die is a face
    T096 must copy or a rider code splits off, so a line takes one number for each."""
    terms = _roll_die_terms(last.get("requestedRoll"))
    if not terms:
        return None
    offer = last.get("riderOffer") if isinstance(last.get("riderOffer"), dict) else {}
    riders = offer.get("riders") or []
    dice = [{"count": term[0], "sides": term[1]} for term in terms]
    for rider in riders:
        count, sides = _roll_die_terms(rider["die"])[0]
        dice.append({"count": count, "sides": sides, "name": rider["label"]})
    phase = last.get("requestedPhase")
    roll = {"kind": "ask", "label": offer.get("mainName") or phase or "roll", "phase": phase, "dice": dice,
            "eachDie": sum(die["count"] for die in dice) > 1}
    # Keep the ask's dice and riders. Only a validated binding identifies
    # the weapon, target and which of two d20s counts.
    binding = _saved_attack_binding(last)
    if binding["kind"] == "weapon":
        record = binding["record"]
        roll.update(label=_phase_weapon(record, None), target=_spoken_name(record["targetName"]),
                    mode=record["mode"])
    elif phase == "check":
        check = check_identity(last.get("requestedCheck"))
        if check:
            skill = check["skill"].replace("-", " ").title().replace(" Of ", " of ")
            roll.update(label="%s (%s)" % (check["checkAbility"].title(), skill), namedCheck=True)
    if last.get("requestedDc") is not None:
        roll["dc"] = last["requestedDc"]
    return roll


def combat_card_purpose(phase, *, allow_check=False):
    """Return a public roll purpose and its existing receipt label, or None.

    A saved DM ask retains the phase id but may lack the spell key.
    Only use a contract id when every definition agrees on its purpose.
    """
    phase = phase.strip().casefold() if isinstance(phase, str) else ""
    if not phase:
        return None
    if phase == "check" and allow_check:
        return phase, _GAME_ROLL_PURPOSE[phase]
    if phase not in _ROLL_PHASES:
        try:
            from core.ai.srd_roll_contracts import load_spell_roll_contracts

            purposes = {item["purpose"] for contract in load_spell_roll_contracts()["contracts"].values()
                        for item in contract.get("phases", []) if item["id"] == phase}
        except Exception:
            return None
        if len(purposes) != 1:
            return None
        phase = purposes.pop()
    if phase in ("attack", "damage"):
        return phase, _GAME_ROLL_PURPOSE[phase]
    return None


def open_roll_request(pending):
    """The typed roll the next combat line answers, or None (#1811): the open code
    phase, else the model's ask on the last live exchange. A question is no roll."""
    record = pending.get("weaponAttack") if isinstance(pending, dict) else None
    if isinstance(record, dict) and record.get("needsChoice") is True and record.get("ready") is True:
        return None
    if isinstance(record, dict) and "boundRequest" in record and _saved_bound_intent(record) is None:
        return None
    if isinstance(record, dict) and record.get("ready") is not True and isinstance(record.get("dice"), str):
        return _open_phase_roll(record)
    exchanges = live_exchanges(pending)
    last = exchanges[-1] if exchanges else None
    return _open_ask_roll(last) if isinstance(last, dict) and last.get("dmRequest") else None


def _main_swing_facts(record):
    """R3: the Action's scored, uncommitted swing at the off-hand phase, as typed facts."""
    main = record.get("mainSwing") if record.get("bonusAttack") is True else None
    if not isinstance(main, dict):
        return None
    return {"weapon": main.get("spokenWeapon") or main.get("ability"),
            "target": _spoken_name(main.get("targetName")), "hit": main.get("hit") is True,
            "critical": main.get("critical") is True, "attackTotal": main.get("attackTotal"),
            "targetAC": main.get("targetAC")}


def _phase_diagnostic(encounter, pending, callsite, outcome, **extra):
    record_combat_diagnostic(
        record_type="window_outcome",
        callsite=callsite,
        outcome=outcome,
        encounter_id=encounter.get("encounterId"),
        turn_id=pending.get("turnId"),
        revision=(encounter.get("combatState") or {}).get("revision"),
        round_number=(encounter.get("combatState") or {}).get("round"),
        window_kind="player",
        actor_count=len(pending.get("actorIds") or []),
        **extra,
    )


_DROP_ROLL = object()


def _keeps_the_open_roll(intent, ask, request, record, follows):
    """An answer at an open roll that is not typed as a roll (a "choice") may
    stand beside the roll's card unless its typed fields tell of something the
    open turn does not hold: a result, a payment or an effect, another phase or
    other dice, another action, weapon or target. ``follows``: it types the
    spell that joins the landed hit. The prompt itself is never judged."""
    record = record or {}
    plan = next((row for row in (record.get("batch") or {}).get("intents") or []
                 if isinstance(row, dict) and row.get("actorId") == record.get("actorId")), {})
    rows = intent.get("targets")
    if any(isinstance(row, dict) and row.get("hpDelta") is not None
           for row in (rows if isinstance(rows, list) else [])) and rows != plan.get("targets"):
        return False
    if any(intent.get(key) and intent[key] != plan.get(key) for key in ("effects", "playerRoll")):
        return False
    if not follows and (intent.get("resources") and intent["resources"] != plan.get("resources")
                        or intent.get("bonusAction") and not (plan.get("bonusAction") or record.get("hitSpell"))):
        return False
    if ask.get("phase") and ask["phase"] != request.get("phase"):
        return False
    if ask.get("die") and [tuple(term) for term in _roll_die_terms(ask["die"]) or []] != [
            (die["count"], die["sides"]) for die in request.get("dice") or []]:
        return False
    if any(intent.get(key) and plan.get(key) and intent[key] != plan[key] for key in ("action", "abilityRow")):
        return False
    if intent.get("targetId") and record.get("targetId") and intent["targetId"] != record["targetId"]:
        return False
    names = {str(name).strip().casefold() for name in (record.get("ability"), plan.get("ability"), request.get("label")) if name}
    return not record or not intent.get("ability") or str(intent["ability"]).strip().casefold() in names


def _open_roll_reply(encounter, pending, line, request, reply, *, follow_up, unfitting=False,
                     reader_unavailable=False, main_swing=None, allow_drop=False, landed=False, followed_by=None,
                     record=None):
    """Item 2 (#1118, D-1118-4 A): the re-ask in the DM's own words. One
    words-only T096 call (correction openRollReply) answers the player's line
    and asks again for the same open roll; code keeps the request, and only
    the player intent's requiresPlayerInput prompt is used, whatever its kind
    (_keeps_the_open_roll for one that is no roll). Returns that text,
    stripped, or None: the caller then shows the stored request again. Where
    the caller allows it (the main-hand code phase), the DM may instead give
    the roll up with the typed dropRoll on the player's intent: _DROP_ROLL is
    returned and the caller acts on it as on a T126 decline (#1118 r4). A
    dropRoll the caller did not allow, or one after a ``landed`` hit, returns
    None: the hit stands (D-1118-10 as changed 2026-12-23). An intent of the
    player that types the spell cast right after a hit is added to the
    ``followed_by`` list where the caller gives one."""
    from core.combat.invocation import InvocationSupersededError
    from utils.capture.live_provider_call import LiveProviderSuperseded

    if not isinstance(reply, dict) or reply.get("intent_provider") is None:
        return None
    open_reply = dict(request)
    if unfitting:
        open_reply["unfitting"] = True
    if reader_unavailable:
        open_reply["readerUnavailable"] = True
    if main_swing:
        open_reply["mainSwing"] = main_swing
    if allow_drop:
        open_reply["dropAllowed"] = True
    provider_input = _composed_player_input(pending, line, encounter=encounter, characters=reply.get("characters"))
    if follow_up:
        # A code phase never stores the line it is answering.
        provider_input = "\n".join(part for part in (provider_input, "Player follow-up: %s" % line) if part)
    kwargs = {"spell_references": reply.get("spell_references"),
              "correction": {"openRollReply": open_reply}}
    voice_actors = (reply.get("voice_intents") or {}).get("actors", {})
    if voice_actors:
        kwargs["npc_voice_intents"] = voice_actors
    try:
        _require_current_invocation(reply.get("invocation_claim"))
        batch = reply["intent_provider"](encounter, reply.get("characters"), pending, provider_input, **kwargs)
        _require_current_invocation(reply.get("invocation_claim"))
    except (InvocationSupersededError, ReadOnlySaveStop, LiveProviderSuperseded, LiveProviderCompletedError):
        raise
    except Exception as exc:
        _LOGGER.warning("Open-roll reply failed; the stored request is shown again: %s", type(exc).__name__)
        _phase_diagnostic(encounter, pending, "T096", "open_roll_reply_failed", error_code=exc.__class__.__name__)
        return None
    # The open plan was read this way too: the same spell under the label "adjudicated" is no other action.
    read_spells_as_casts(batch, encounter, reply.get("characters"))
    text = None
    ignored = 0
    for intent in (batch.get("intents") if isinstance(batch, dict) else None) or []:
        if (followed_by is not None and isinstance(intent, dict) and types_hit_spell(intent)
                and _is_human_controlled(encounter, combatant_by_id(encounter, intent.get("actorId")))):
            followed_by.append(intent)
        if (isinstance(intent, dict) and intent.get("dropRoll") is True
                and _is_human_controlled(encounter, combatant_by_id(encounter, intent.get("actorId")))):
            if allow_drop and not landed:
                _phase_diagnostic(encounter, pending, "T096", "open_roll_dropped")
                return _DROP_ROLL
            # dropRoll without dropAllowed (the off-hand dice, D-1118-9 D; a
            # DM-requested roll) is a contract defect, and after a landed hit
            # it is mostly a question misread. The roll stays open and the
            # stored request is shown again: a reply written as a drop never
            # reaches the player.
            _phase_diagnostic(encounter, pending, "T096", "open_roll_drop_ignored")
            return None
        ask = intent.get("requiresPlayerInput") if isinstance(intent, dict) else None
        if (text is None and isinstance(ask, dict)
                and isinstance(ask.get("prompt"), str) and ask["prompt"].strip()
                and _is_human_controlled(encounter, combatant_by_id(encounter, intent.get("actorId")))
                and (ask.get("kind") == "roll" or _keeps_the_open_roll(
                    intent, ask, request, record, followed_by is not None and types_hit_spell(intent)))):
            text = ask["prompt"].strip()
        else:
            ignored += 1
    if ignored:
        _phase_diagnostic(encounter, pending, "T096", "open_roll_reply_intent_ignored", intents=ignored)
    if text is None:
        _LOGGER.warning("Open-roll reply carried no prompt; the stored request is shown again")
        _phase_diagnostic(encounter, pending, "T096", "open_roll_reply_failed", error_code="missing_prompt")
    return text


def _score_weapon_d20(encounter, characters, record, entry):
    hit, critical, kept, total, ac = player_weapon_attack_score(encounter, characters, record, entry)
    record.update({"hit": hit, "critical": critical, "attackKept": kept,
                   "attackTotal": total, "targetAC": ac})
    marked = attack_damage_riders(encounter, characters, record.get("actorId"),
                                  combatant_by_id(encounter, record.get("targetId"))) if hit else []
    # A mark cast this turn, before the attack, is on the target when it hits.
    cast = bonus_cast(((record.get("batch") or {}).get("intents") or [None])[0])
    if (hit and cast and rider_for(cast, None)
            and record["batch"]["intents"][0]["bonusAction"]["targetId"] == record.get("targetId")):
        marked.append(dict(rider_for(cast, None), sourceCombatantId=record.get("actorId")))
    # Divine Smite, declared with the attack: its dice join a hit; a miss drops it, and nothing is paid.
    if hit and record.get("hitSpell"):
        marked.append(hit_spell_rider(encounter, characters, record["hitSpell"]))
    elif not hit:
        record.pop("hitSpell", None)
    if hit and not record.get("sneakAttackUsed") and not record.get("spell"):
        actor = combatant_by_id(encounter, record.get("actorId"))
        sneak = sneak_attack_rider((characters or {}).get(actor.get("name")), entry, record.get("mode"))
        if sneak:
            marked.insert(0, sneak)
    if critical:
        # #1890: marked once, doubled on a critical; every reader of the
        # card, the tray and the commit takes the die from this record.
        marked = [critical_rider(rider) for rider in marked]
    if marked:
        record["damageRiders"] = marked
    # #1350: a flat row has no damage die; its hit is ready for the engine.
    if hit and is_flat_attack(entry):
        # #1666: no damage phase to join, so the game rolls the rider.
        for rider, faces in zip(marked, _roll_terms([_roll_die_terms(rider["die"])[0] for rider in marked])):
            rider["faces"], rider["source"] = list(faces), "game"
    return hit


def _cast_on_hit(encounter, characters, record, entry, typed, lead):
    """The player casts the spell that can follow their landed hit (Divine
    Smite): its dice join the open damage roll, and it is paid when the turn is
    scored. Returns the words beside the new dice; the question, when the turn
    already holds another Bonus Action (the next time it is typed, it takes
    that one's place); None, the stored ask again, when it is typed for another
    creature."""
    from core.managers.checks_runtime import new_message_id

    spell = hit_spell_bonus(encounter, characters, record["actorId"], record["targetId"], typed)
    if spell is None:
        return None
    intent = record["batch"]["intents"][0]
    other = intent.get("bonusAction")
    if other is not None:
        if record.get("bonusActionAsked") is not True:
            record["bonusActionAsked"] = True
            sheet = (characters or {}).get((combatant_by_id(encounter, record["actorId"]) or {}).get("name"))
            return which_bonus_action(bonus_action_label(sheet, other), spell["featureName"])
        intent.pop("bonusAction")
        record.pop("bonusAtOpen", None)
        if bonus_cast({"bonusAction": other}):
            record["damageRiders"] = [rider for rider in record.get("damageRiders") or []
                                      if rider["label"] != other["featureName"]]
    record["hitSpell"] = spell
    rider = hit_spell_rider(encounter, characters, spell)
    record["damageRiders"] = [*(record.get("damageRiders") or []),
                              critical_rider(rider) if record.get("critical") else rider]
    record["card"], record["cardId"] = _roll_card(record, entry), new_message_id()
    return lead or record.get("lead") or ""


def _finish_weapon_roll(encounter, characters, record, entry, phase):
    """Continue an accepted roll to the native damage ask or a ready phase."""
    if phase == "attack" and _score_weapon_d20(encounter, characters, record, entry) and not is_flat_attack(entry):
        record["phase"] = "damage"
        if not isinstance(record.get("spell"), dict):
            record["greatWeapon"] = player_great_weapon(encounter, characters, record, entry)
        _weapon_attack_prompt(record, entry)
        line = hit_spell_line(encounter, characters, record)
        if line:
            # For the player's eyes only: the card and the ask the models read stay as they are.
            record["cardShown"] = "%s. %s" % (record["cardShown"].rstrip("."), line)
            record["hitSpellTold"] = True
        return True
    record["ready"] = True
    for key in ("prompt", "dice", "lead", "card", "cardShown", "cardId"):
        record.pop(key, None)
    return False


def _advance_weapon_attack(encounter_path, encounter, characters, pending, text, voice_intents, reply=None):
    """Take the player's answer for the open code phase. Returns (pending, ask):
    ask is the record of the phase now open (its lead, card and cardId), None
    when the swing is ready to score; pending is None when the line goes back
    to the model as a new plan (C1: a declined roll, or no reader).

    A landed hit stands (D-1118-10 as changed 2026-12-23): once the attack's
    d20 has hit, neither T126's decline nor the DM's dropRoll takes it back,
    and the damage roll stays open. The d20 can be given up, and so can the
    dice of a cast that makes no attack roll.

    The fast path (a blank line, the D-KW-1 line, the dice tray sentence, bare
    numbers) calls no model; any other line is read by T126 (#1118). Numbers
    that do not fit, and any line that is not an answer, keep the phase open
    and get the DM's words-only reply (item 2), so the window is never re-ruled
    (F4)."""
    from core.ai.roll_answer import read_roll_answer, request_payload
    from core.managers.checks_runtime import _show_check_receipt, new_message_id

    record = deepcopy(pending["weaponAttack"])
    bound = record.get("boundRequest") is True
    write_options = {}
    if bound:
        intent = _saved_bound_intent(record)
        write_options = {
            "expected_pending": pending,
            "invocation_claim": (reply or {}).get("invocation_claim"),
            "character_paths": (reply or {}).get("character_paths"),
            "bound_proof": (record, intent),
        }
    # K1 (P-3): a row changed since the phase opened closes it like a row that is gone.
    if bound:
        entry = _bound_attack_entry(encounter, characters, record, intent) if intent is not None else None
    else:
        entry = weapon_attack_sheet_entry(encounter, characters, record, check_open=True)
    off_hand = record.get("bonusAttack") is True
    landed = record.get("hit") is True
    if entry is None:
        if bound:
            _pause_attack_choice(encounter_path, pending, record, write_options["invocation_claim"])
        write_weapon_attack(encounter_path, pending.get("turnId"), None, timeout_seconds=None)
        return None, None
    _rebuild_ask(record, entry)
    request = _phase_request(record, entry)
    values = _parse_weapon_roll(text, record, entry)
    reader_unavailable = False
    kind = None
    if values is None and isinstance(text, str):
        answer = read_roll_answer(request_payload(request["label"], request["phase"], request["dice"],
                                                  request["eachDie"], record.get("prompt"), text))
        kind = answer.get("kind")
        if answer.get("readerUnavailable"):
            reader_unavailable = True
            _phase_diagnostic(encounter, pending, "T126", answer["readerUnavailable"])
        if kind == "let_game_roll":
            values = []
        elif kind == "faces":
            faces = answer.get("values") or []
            values = _term_values(faces, record, entry)
        elif off_hand:
            # R3, D-1118-9 D: the off-hand dice stay open on any other line.
            values = "other"
        elif (kind == "decline" and not landed) or reader_unavailable:
            # C1: the line is a new plan, or could not be read: it goes back to
            # T096 to rule, so a failing reader never walls the player at the
            # roll (D-1118-7 A as clarified under D-KW-16, D-1118-9 D).
            values = None
        else:
            values = "other"
    if values is None and off_hand:
        raise _phase_paused("Code-issued off-hand roll is waiting for the player", record)
    if values is None:
        if bound and kind != "decline":
            _pause_attack_choice(encounter_path, pending, record, write_options["invocation_claim"],
                                 resume_damage=True, character_paths=write_options["character_paths"],
                                 bound_proof=write_options["bound_proof"])
        if bound:
            write_options.pop("bound_proof")
        write_weapon_attack(encounter_path, pending.get("turnId"), None, timeout_seconds=None,
                            withdraw=kind == "decline", **write_options)
        return None, None
    if values == "invalid" and _is_auto_hit(record):
        # #652: code's own re-ask, at no call: T096's could say to add the bonus.
        count, sides = player_weapon_attack_dice(record, entry)
        raise CombatTurnPaused("Code-issued roll is waiting for the player",
                               player_message="One number for each die, please: %s, or I can roll them."
                               % _spoken_dice(count, sides))
    if values in ("invalid", "other"):
        spell_can_follow = hit_spell_can_follow(encounter, characters, record) is not None
        followed_by = [] if landed else None
        lead = _open_roll_reply(
            encounter, pending, text or "", request, reply, follow_up=True,
            unfitting=values == "invalid", reader_unavailable=reader_unavailable,
            main_swing=_main_swing_facts(record),
            allow_drop=not off_hand and not bound and not spell_can_follow, landed=landed, followed_by=followed_by,
            record=record,
        )
        if followed_by and not record.get("hitSpell"):
            # Words about a smite that cannot follow are not shown: the stored ask is.
            lead = _cast_on_hit(encounter, characters, record, entry, followed_by[0], lead) if spell_can_follow else None
        if lead is _DROP_ROLL and not bound:
            # The DM's typed dropRoll: as a T126 decline, the line goes back
            # to T096 as a new plan and nothing is scored; the drop reply's
            # own words are never shown, only the new plan's turn speaks.
            write_weapon_attack(encounter_path, pending.get("turnId"), None, timeout_seconds=None,
                                withdraw=True)
            return None, None
        if lead is None or lead is _DROP_ROLL:
            if bound:
                # The reader may have waited on a stale row even when it did
                # not supply a replacement prompt.
                write_weapon_attack(encounter_path, pending.get("turnId"), record, **write_options)
            # The stored request again; a card with no lead beside it is its
            # own new record each time, so every line gets a visible answer.
            raise CombatTurnPaused(
                "Code-issued roll is waiting for the player",
                player_message=record.get("lead") or None, card=record.get("cardShown") or record.get("card"),
                card_id=record.get("cardId") if record.get("lead") else None,
            )
        record["lead"] = lead
        record["prompt"] = _join_ask(lead, record["card"])
        record.setdefault("cardId", new_message_id())
        write_weapon_attack(
            encounter_path, pending.get("turnId"), record,
            player_message=record["prompt"], requested_die=record.get("dice"),
            npc_voice_intents=voice_intents, requested_phase=record.get("phase"),
            timeout_seconds=None, **write_options,
        )
        raise _phase_paused("Code-issued roll is waiting for the player", record)
    phase = record["phase"]
    count, sides = player_weapon_attack_dice(record, entry)
    riders = _rider_terms(record)
    rolled = None
    game_card = None
    if values:
        source = "player"
        rider_faces = [value if isinstance(value, list) else [value]
                       for value in values[-len(riders):]] if riders else []
        values = values[:-len(riders)] if riders else values
    else:
        die = 20 if phase == "attack" else sides
        terms = _roll_terms([(count, die)] + riders)
        values, rider_faces = terms[0], terms[1:]
        source, rolled = "game", [list(term) for term in terms]
        # #1666: with a rider the card is _game_roll_card's multi-die form; the
        # rider is named on the damage line once the hit is scored.
        game_card = (_game_roll_card({"requestedRoll": "+".join("%dd%d" % term for term in [(count, die)] + riders),
                                      "requestedPhase": phase}, terms)
                     if riders else _weapon_game_card(_phase_weapon(record, entry), phase, values, count, die))
        if _is_auto_hit(record):
            game_card += " With %d per dart, that makes %s." % _auto_hit_sum(encounter, characters, record, values)
        elif phase == "damage" and _cantrip_bonus(record):
            bonus = _cantrip_bonus(record)
            game_card += " With %d for Agonizing Blast, that makes %d." % (
                bonus, max(0, sum(values) + bonus) + sum(sum(term) for term in rider_faces))
    for faces, rider in zip(rider_faces, record.get("damageRiders") or []):
        rider["faces"], rider["source"] = list(faces), source
    if phase == "attack":
        record["faces"][phase] = values
    else:
        # #879: the total stays an int (spell and older readers); the faces are
        # kept beside it whenever they are known (tray, game roll, each die).
        record["faces"][phase] = sum(values)
        if len(values) == count:
            record["faces"]["damageFaces"] = list(values)
    record["sources"][phase] = source
    record.pop("needsChoice", None)
    is_open = _finish_weapon_roll(encounter, characters, record, entry, phase)
    # The player's own words are the answer; a game roll is typed beside them.
    pending = write_weapon_attack(
        encounter_path, pending.get("turnId"), record,
        player_message=record["prompt"] if is_open else None,
        requested_die=record["dice"] if is_open else None,
        answer=(text or "").strip(), rolled_faces=rolled,
        npc_voice_intents=voice_intents,
        requested_phase=record.get("phase") if is_open else None,
        timeout_seconds=None, **write_options,
    )
    if game_card is not None:
        _show_check_receipt(game_card)
    elif phase == "damage" and isinstance(record.get("spell"), dict):
        # #1721: a weapon's damage is shown once the hit is scored.
        added = ", plus %d per dart = %s" % _auto_hit_sum(encounter, characters, record, values) if _is_auto_hit(record) else ""
        _show_check_receipt(_damage_receipt(record, entry, values, count, sides, added))
    return pending, (record if is_open else None)


def _defend_intent(encounter, actor_id):
    """#146: the typed Defend of a held actor. Its description is only shown
    if the narration call fails, so it reads as the DM's line."""
    name = (combatant_by_id(encounter, actor_id) or {}).get("name")
    who = name.strip() if isinstance(name, str) and name.strip() else "The enemy"
    return {
        "actorId": actor_id,
        "mode": "known",
        "action": "defend",
        "description": "%s hangs back, guard raised." % who,
    }


def _defend_batch(encounter, pending):
    revision = (encounter.get("combatState") or {}).get("revision")
    return {
        "stateVersion": revision,
        "intents": [_defend_intent(encounter, actor_id) for actor_id in pending.get("actorIds", [])],
    }


# Refused planner replies for the player's turn, separate from automatic actors' holds.
PLAYER_TURN_REFUSALS = 6


def _counts_for_player(exc, encounter, pending, batch):
    actor_id = getattr(exc, "actor_id", None)
    intents = batch.get("intents")
    if actor_id is None and isinstance(exc, TypeError) and isinstance(intents, list):
        # Iterating scalar targets/resources can fail before an actor-specific
        # refusal is built. Keep the normal batch correction for that actor.
        for intent in intents:
            if isinstance(intent, dict) and any(
                    intent.get(key) and type(intent[key]) in (bool, int, float) for key in ("targets", "resources")):
                actor_id = intent.get("actorId")
                break
    actors = pending.get("actorIds") or []
    if actor_id in actors:
        return _is_human_controlled(encounter, combatant_by_id(encounter, actor_id))
    return not _all_non_player(encounter, actors)


def _actors_to_hold(exc, encounter, pending, held_actors):
    """#146: who a refusal at the bound holds to a Defend: the automatic actor
    it names, or, naming none, every actor of an all-automatic window. A human
    is never held, and an actor already held is not held again, so a Defend
    that is itself refused takes the normal path."""
    actor_ids = pending.get("actorIds") or []
    actor_id = getattr(exc, "actor_id", None)
    if actor_id is None:
        named = list(actor_ids) if _all_non_player(encounter, actor_ids) else []
    else:
        actor = combatant_by_id(encounter, actor_id)
        named = [actor_id] if actor_id in actor_ids and actor and not _is_human_controlled(encounter, actor) else []
    return [held for held in named if held not in held_actors]


def _hold_actors(batch, held_actors, encounter, pending):
    """#146: each held actor's intents give way to one typed Defend at its
    place in the pending order, so what it declared is neither spent nor
    applied. Every other actor keeps its intent."""
    intents = batch.get("intents") if isinstance(batch, dict) else None
    if not held_actors or not isinstance(intents, list):
        return batch
    kept = [intent for intent in intents
            if not (isinstance(intent, dict) and intent.get("actorId") in held_actors)]
    for index, actor_id in enumerate(pending.get("actorIds") or []):
        if actor_id in held_actors:
            kept.insert(min(index, len(kept)), _defend_intent(encounter, actor_id))
    batch = dict(batch)
    batch["intents"] = kept
    return batch


def _deterministic_narration(events):
    """Return a truthful last-resort narration from already-committed events."""
    descriptions = []
    for event in events or []:
        if not isinstance(event, dict):
            continue
        description = (event.get("intent") or {}).get("description")
        if not description:
            description = (event.get("outcome") or {}).get("description")
        if isinstance(description, str) and description.strip():
            descriptions.append(description.strip())
    if descriptions:
        return " ".join(descriptions)
    return "The committed combat actions resolve, and the battle continues."


def _deliver_committed_turn(
    encounter_path,
    encounter,
    narrator,
    fallback_player_input,
    deterministic_narration=None,
    narration_diagnostics=None,
    characters=None,
    max_narration_attempts=3,
    invocation_claim=None,
):
    """Generate, validate, persist, and return a pending narration receipt."""
    from core.combat.invocation import InvocationSupersededError
    from core.ai.combat_narration import (
        build_scene_dossier,
        party_scene_time,
        progressive_narration_feedback,
    )

    state = ensure_combat_state(encounter)
    delivery = state.get("pendingDelivery")
    if not valid_pending_delivery(delivery):
        raise CombatTurnPaused("Committed combat events have no delivery receipt")
    events = deepcopy(delivery["events"])
    history_input = str(
        delivery.get("historyInput") or fallback_player_input or ""
    )
    narration = delivery.get("narration")
    used_fallback = delivery.get("narrationFallback")
    if not isinstance(narration, str) or not narration.strip():
        dossier = build_scene_dossier(
            encounter, events, characters, scene_time=party_scene_time()
        )
        voice_envelope = normalize_npc_voice_intents(
            delivery.get("npcVoiceIntents")
        )
        if voice_envelope is not None:
            dossier["npcVoiceIntents"] = voice_envelope["actors"]
        elif delivery.get("npcVoiceIntents") is not None:
            _LOGGER.warning(
                "Committed combat voice advisory was invalid and was omitted"
            )
            record_combat_diagnostic(
                record_type="window_outcome",
                callsite="T097",
                outcome="voice_advisory_invalid",
                encounter_id=encounter.get("encounterId"),
                turn_id=delivery.get("turnId"),
                revision=state.get("revision"),
                round_number=state.get("round"),
                actor_count=len(events or []),
            )
        attempts = list(delivery.get("narrationAttempts") or [])
        max_attempts = max(3, min(int(max_narration_attempts or 3), 12))
        if deterministic_narration:
            narration = deterministic_narration
            used_fallback = True
        else:
            def _is_completed_invalid_attempt(attempt):
                if not isinstance(attempt, dict):
                    return False
                status = attempt.get("status")
                violations = set(attempt.get("violations") or [])
                if status == "rejected":
                    return True
                if status == "parse_error":
                    return "response_parse_error" in violations
                if status == "contract_error":
                    return bool(
                        violations.intersection(
                            {
                                "response_contract_error",
                                "narration_coverage_error",
                            }
                        )
                    )
                return False

            completed_attempts = [
                attempt
                for attempt in attempts
                if _is_completed_invalid_attempt(attempt)
            ]
            request_number = 0
            while (
                (not isinstance(narration, str) or not narration.strip())
                and len(completed_attempts) < max_attempts
            ):
                request_number += 1
                model_attempt = len(completed_attempts) + 1
                record_attempt = len(attempts) + 1
                if request_number > 1 or model_attempt > 1:
                    _set_combat_retry_status()
                correction = (
                    progressive_narration_feedback(completed_attempts[-1], dossier)
                    if completed_attempts
                    else None
                )
                if isinstance(narration_diagnostics, dict):
                    narration_diagnostics.clear()
                disposition = "completed_invalid"
                try:
                    _require_current_invocation(invocation_claim)
                    narrated = narrator(
                        encounter,
                        events,
                        history_input,
                        scene_dossier=dossier,
                        correction=correction,
                        attempt=model_attempt,
                    )
                    _require_current_invocation(invocation_claim)
                    if isinstance(narrated, tuple):
                        candidate, narrator_fallback = narrated
                    else:
                        candidate, narrator_fallback = narrated, False
                    candidate = str(candidate or "").strip()
                    if narrator_fallback or not candidate:
                        attempt_status = "contract_error"
                        failure_class = "response_contract_error"
                        error_code = "EmptyNarrationCandidate"
                        lint = {
                            "reject": [failure_class],
                            "warnings": [],
                        }
                    else:
                        narration = candidate
                        used_fallback = False
                        record_combat_diagnostic(
                            record_type="call_attempt",
                            callsite="T097",
                            outcome=(
                                "narration_success"
                                if model_attempt == 1
                                else "narration_corrected"
                            ),
                            provider=(narration_diagnostics or {}).get("provider"),
                            model=(narration_diagnostics or {}).get("model"),
                            encounter_id=encounter.get("encounterId"),
                            turn_id=delivery.get("turnId"),
                            revision=(encounter.get("combatState") or {}).get("revision"),
                            round_number=(encounter.get("combatState") or {}).get("round"),
                            window_kind=_window_kind(
                                encounter,
                                [
                                    event.get("actorId")
                                    for event in events
                                    if isinstance(event, dict)
                                ],
                            ),
                            actor_count=len(events or []),
                            attempt=model_attempt,
                            correction=model_attempt > 1,
                            elapsed_ms=(narration_diagnostics or {}).get("elapsed_ms"),
                            committed_events=len(events or []),
                        )
                        break
                except (InvocationSupersededError, ReadOnlySaveStop, LiveProviderCompletedError):
                    # A completed refusal ends the fight window; the delivery
                    # stays pending and is narrated on resume (#1087).
                    raise
                except Exception as exc:
                    candidate = str(getattr(exc, "candidate", "") or "")
                    failure_class = str(
                        getattr(exc, "failure_class", "unexpected_internal_error")
                    )
                    if failure_class == "provider_error":
                        disposition = "provider_retry"
                    elif failure_class == "response_parse_error":
                        attempt_status = "parse_error"
                    elif failure_class in {
                        "response_contract_error",
                        "narration_coverage_error",
                    }:
                        attempt_status = "contract_error"
                    else:
                        disposition = "internal_retry"
                    error_code = exc.__class__.__name__
                    lint = {
                        "reject": [failure_class],
                        "warnings": [],
                    }
                    from core.ai.api_client import is_wall_cut

                    if is_wall_cut(exc):
                        # #1981 S3 O1: a wall cut is not sent again (one long try is the limit): no narration try follows; the loop's fallback.
                        break
                if disposition != "completed_invalid":
                    record_combat_diagnostic(
                        record_type="call_attempt",
                        callsite="T097",
                        outcome=failure_class,
                        provider=(narration_diagnostics or {}).get("provider"),
                        model=(narration_diagnostics or {}).get("model"),
                        encounter_id=encounter.get("encounterId"),
                        turn_id=delivery.get("turnId"),
                        revision=(encounter.get("combatState") or {}).get("revision"),
                        round_number=(encounter.get("combatState") or {}).get("round"),
                        window_kind=_window_kind(
                            encounter,
                            [
                                event.get("actorId")
                                for event in events
                                if isinstance(event, dict)
                            ],
                        ),
                        actor_count=len(events or []),
                        attempt=model_attempt,
                        correction=model_attempt > 1,
                        elapsed_ms=(narration_diagnostics or {}).get("elapsed_ms"),
                        failure_class=failure_class,
                        error_code=error_code,
                        committed_events=len(events or []),
                        violation_codes=lint["reject"],
                    )
                    continue
                _require_current_invocation(invocation_claim)
                try:
                    encounter = record_narration_attempt(
                        encounter_path,
                        delivery["deliveryId"],
                        record_attempt,
                        attempt_status,
                        candidate=candidate,
                        violations=lint["reject"],
                        warnings=lint["warnings"],
                        invocation_claim=invocation_claim,
                    )
                except CombatPreconditionChanged:
                    # Preserve the invocation-owner terminal when a destructive
                    # request wins the race into the transaction authority.
                    _require_current_invocation(invocation_claim)
                    raise
                delivery = (encounter.get("combatState") or {}).get(
                    "pendingDelivery"
                ) or delivery
                attempts = list(delivery.get("narrationAttempts") or [])
                completed_attempts = [
                    attempt
                    for attempt in attempts
                    if _is_completed_invalid_attempt(attempt)
                ]
                record_combat_diagnostic(
                    record_type="call_attempt",
                    callsite="T097",
                    outcome=failure_class,
                    provider=(narration_diagnostics or {}).get("provider"),
                    model=(narration_diagnostics or {}).get("model"),
                    encounter_id=encounter.get("encounterId"),
                    turn_id=delivery.get("turnId"),
                    revision=(encounter.get("combatState") or {}).get("revision"),
                    round_number=(encounter.get("combatState") or {}).get("round"),
                    window_kind=_window_kind(
                        encounter,
                        [
                            event.get("actorId")
                            for event in events
                            if isinstance(event, dict)
                        ],
                    ),
                    actor_count=len(events or []),
                    attempt=model_attempt,
                    correction=model_attempt > 1,
                    elapsed_ms=(narration_diagnostics or {}).get("elapsed_ms"),
                    failure_class=failure_class,
                    error_code=error_code,
                    committed_events=len(events or []),
                    violation_codes=lint["reject"],
                )
            if not isinstance(narration, str) or not narration.strip():
                narration = "The committed combat result is safely recorded."
                used_fallback = True
                record_combat_diagnostic(
                    record_type="window_outcome",
                    callsite="T097",
                    outcome="narration_fallback",
                    encounter_id=encounter.get("encounterId"),
                    turn_id=delivery.get("turnId"),
                    revision=(encounter.get("combatState") or {}).get("revision"),
                    round_number=(encounter.get("combatState") or {}).get("round"),
                    window_kind=_window_kind(
                        encounter,
                        [
                            event.get("actorId")
                            for event in events
                            if isinstance(event, dict)
                        ],
                    ),
                    actor_count=len(events or []),
                    committed_events=len(events or []),
                    deterministic_fallback=True,
                )
        _require_current_invocation(invocation_claim)
        try:
            encounter = record_delivery_narration(
                encounter_path,
                delivery["deliveryId"],
                narration,
                used_fallback,
                invocation_claim=invocation_claim,
            )
        except CombatPreconditionChanged:
            # A true transaction conflict remains a transaction fault. A
            # superseded claim must reach the invocation owner unchanged.
            _require_current_invocation(invocation_claim)
            raise
        delivery = (encounter.get("combatState") or {}).get("pendingDelivery") or delivery
    return {
        "encounter": encounter,
        "events": deepcopy(events),
        "narration": str(delivery.get("narration") or narration),
        "narrationFallback": bool(delivery.get("narrationFallback")),
        "deliveryId": delivery.get("deliveryId"),
        "historyInput": history_input,
        "displayPrefix": str(delivery.get("displayPrefix") or ""),
    }


def execute_agentic_turn(
    encounter_path,
    actor_ids,
    character_paths,
    context_sheets,
    player_input,
    spell_references=None,
    delivery_context=None,
    max_intent_attempts=3,
    max_narration_attempts=3,
    intent_provider=None,
    narrator=None,
    npc_voice_intents=None,
    invocation_claim=None,
    weapon_roll_text=None,
    yield_answer=None,
):
    """Choose, resolve, commit, then narrate one persisted actor window.

    The call is restart-safe. A staged turn is replayed without any provider;
    an un-staged claim regenerates intents against the same revision. A
    provider failure visibly continues the same logical turn; it never consumes
    the player's turn or invents an NPC action. A reply the rules refuse earns
    corrections up to a bound; past it, the refused automatic actor alone takes
    a typed Defend so the fight moves (#146). The player's intent is never
    replaced.
    """
    immutable_voice_intents = _immutable_voice_intents(npc_voice_intents)
    from core.combat.invocation import InvocationSupersededError
    narrator_is_default = narrator is None
    narration_diagnostics = {} if narrator_is_default else None
    intent_provider_name = "custom"
    intent_model_name = "custom"
    if intent_provider is None or narrator is None:
        from core.ai.combat_agent import (
            combat_role_identity,
            request_narration_candidate,
            request_intent_batch,
        )
        if intent_provider is None:
            intent_provider = request_intent_batch
            try:
                intent_provider_name, intent_model_name = combat_role_identity("intent")
            except Exception:
                intent_provider_name, intent_model_name = "unknown", "unknown"
        if narrator is None:
            default_narrator = request_narration_candidate

            def _diagnostic_narrator(
                encounter_value,
                events_value,
                input_value,
                scene_dossier=None,
                correction=None,
                attempt=1,
            ):
                return default_narrator(
                    encounter_value,
                    events_value,
                    input_value,
                    scene_dossier,
                    correction=correction,
                    attempt=attempt,
                    diagnostics=narration_diagnostics,
                )

            narrator = _diagnostic_narrator
    if not narrator_is_default:
        custom_narrator = narrator

        def _compatible_custom_narrator(
            encounter_value,
            events_value,
            input_value,
            scene_dossier=None,
            correction=None,
            attempt=1,
        ):
            return custom_narrator(encounter_value, events_value, input_value)

        narrator = _compatible_custom_narrator

    # Reject the wrong pipeline before recovery inspection can become a turn
    # claim. This keeps the public coordinator safe even when called outside
    # combat_manager's persisted-mode guard.
    encounter = safe_json_load(encounter_path)
    if not isinstance(encounter, dict):
        pause = CombatTurnPaused("Could not load the combat encounter")
        pause.start_failure = ("preflight", type(pause))
        raise pause
    ensure_combat_state(encounter)
    if (encounter.get("combatState") or {}).get("pipelineMode") != "agentic":
        raise CombatTurnPaused("Cannot run the agentic pipeline on a legacy combat encounter")

    combat_now_scalar = None
    try:
        from core.effects.clock import scalar_from_calendar
        from core.managers.effects_state import campaign_effects_migrated

        if campaign_effects_migrated():
            party = safe_json_load("party_tracker.json") or {}
            combat_now_scalar = scalar_from_calendar(
                party.get("worldConditions") or {}
            )
            enter_effect_clock(
                encounter_path,
                character_paths,
                combat_now_scalar,
            )
            encounter = safe_json_load(encounter_path)
    except (InvocationSupersededError, ReadOnlySaveStop, LiveProviderCompletedError, LiveProviderSuperseded):
        raise
    except Exception as exc:
        pause = CombatTurnPaused(
            "Could not establish the recoverable combat effect clock: %s" % exc
        )
        pause.start_failure = ("effect_clock", type(exc))
        raise pause from exc

    try:
        recovery = inspect_recovery(encounter_path)
    except CombatTransactionError as exc:
        exc.start_failure = ("inspect", type(exc))
        raise
    if recovery["action"] == "pause_invalid_delivery":
        raise CombatTurnPaused(
            "Combat recovery is paused because the committed narration "
            "receipt is invalid. Restore a known-good save before continuing."
        )
    if recovery["action"] == "pause_untimed_incapacitation":
        raise CombatTurnPaused(
            "Combat remains paused because every living combatant is "
            "incapacitated and no timed effect can advance. Restore or load "
            "a save before continuing."
        )
    if recovery["action"] == "pause_recovery_conflict":
        raise CombatTurnPaused(
            str(
                (recovery.get("recoveryConflict") or {}).get("playerMessage")
                or combat_recovery_notice()
            )
        )
    if yield_answer is not None:
        question, confirmed = yield_answer
        if list(actor_ids) != (recovery.get("pendingTurn") or {}).get("actorIds"):
            raise HeroYieldPending()
        encounter, pending = answer_hero_yield(
            encounter_path, question, confirmed, player_input, invocation_claim,
        )
        if confirmed is True:
            recovery = {"action": "apply_staged_events", "pendingTurn": pending}
    elif (recovery.get("pendingTurn") or {}).get("stage") == "yield_pending":
        raise HeroYieldPending()
    if recovery["action"] == "deliver_committed_events":
        recovered_characters = _load_characters(character_paths, context_sheets)
        delivered = _deliver_committed_turn(
            encounter_path,
            encounter,
            narrator,
            player_input,
            narration_diagnostics=narration_diagnostics,
            characters=recovered_characters,
            max_narration_attempts=max_narration_attempts,
            invocation_claim=invocation_claim,
        )
        delivered.update(
            {
                "characters": recovered_characters,
                "recovered": True,
                "recoveredDelivery": True,
            }
        )
        return delivered
    if recovery["action"] == "apply_staged_events":
        pending = recovery["pendingTurn"]
        before = _load_characters(character_paths, context_sheets)
        committed, characters = apply_staged_turn(
            encounter_path,
            character_paths,
            pending.get("turnId"),
            invocation_claim=invocation_claim,
        )
        _show_scored_damage(
            committed["combatState"]["pendingDelivery"]["events"], committed, characters, before,
        )
        delivered = _deliver_committed_turn(
            encounter_path,
            committed,
            narrator,
            player_input,
            narration_diagnostics=narration_diagnostics,
            characters=characters,
            max_narration_attempts=max_narration_attempts,
            invocation_claim=invocation_claim,
        )
        delivered.update({
            "characters": characters,
            "recovered": True,
            "recoveredDelivery": False,
        })
        return delivered

    if yield_answer is not None:
        # The replacement is already the claim's sole live input.
        immutable_voice_intents = _immutable_voice_intents(None)
    elif recovery["action"] == "regenerate_intent":
        pending = recovery["pendingTurn"]
        encounter = safe_json_load(encounter_path)
        if not isinstance(encounter, dict):
            raise CombatTurnPaused("Could not reload the pending encounter")
        if actor_ids and list(actor_ids) != pending.get("actorIds"):
            raise CombatTurnPaused("Requested actors do not match the pending turn")
        weapon_answered = False
        open_attack = pending.get("weaponAttack")
        saved_asks = [exchange for exchange in live_exchanges(pending) if "attackBinding" in exchange]
        binding = _saved_attack_binding(saved_asks[-1]) if saved_asks else None
        if (binding is not None and binding.get("kind") == "weapon" and isinstance(open_attack, dict)
                and "boundRequest" not in open_attack
                and _unrolled_second_wind(binding["record"].get("bonusAtOpen"), binding["record"].get("actorId"))):
            # #2400: the answer dropped the Second Wind asked with the d20, so
            # main's path took the swing over unbound; read the ask as main does.
            binding = {"kind": "other"}
        tagged = "weaponAttack" in pending and (
            isinstance(open_attack, dict) and "boundRequest" in open_attack
            or binding is not None and binding.get("kind") not in ("rowless", "other")
        )
        waiting_for_choice = (isinstance(open_attack, dict) and open_attack.get("needsChoice") is True
                              and open_attack.get("ready") is True)
        if tagged and not waiting_for_choice:
            original = binding.get("record") if binding else None
            if (_saved_bound_intent(open_attack) is None
                    or binding is not None and binding.get("kind") != "weapon"
                    or original is not None and any(open_attack.get(key) != original.get(key)
                        for key in ("actorId", "abilityRow", "targetId", "rowAtOpen", "mode", "bonusAtOpen"))):
                _pause_attack_choice(encounter_path, pending,
                                     open_attack if isinstance(open_attack, dict) else None, invocation_claim)
        if waiting_for_choice:
            from core.ai.roll_answer import read_roll_answer, request_payload

            terms = next((terms for exchange in reversed(live_exchanges(pending))
                          if exchange.get("requestedPhase") == "attack"
                          and (terms := _roll_die_terms(exchange.get("requestedRoll"))) in ([(1, 20)], [(2, 20)])), [])
            dice = [{"count": count, "sides": sides} for count, sides in terms]
            message = _request_text({"kind": "choice"})
            if not player_input:
                raise _attack_choice_pause()
            try:
                answer = read_roll_answer(request_payload(
                    "attack", "attack", dice, terms == [(2, 20)], message, player_input,
                ))
            except LiveProviderCompletedError as exc:
                raise _attack_choice_pause() from exc
            if answer.get("kind") != "decline" and not answer.get("readerUnavailable"):
                raise _attack_choice_pause()
            pending = write_weapon_attack(
                encounter_path, pending.get("turnId"), None, withdraw=True,
                expected_pending=pending, invocation_claim=invocation_claim,
            )
            open_attack = None
        if isinstance(open_attack, dict) and open_attack.get("ready") is not True:
            # Item 3, #1118: the answer to a code-issued roll phase. The fast
            # path takes a blank line, the D-KW-1 line and bare numbers; any
            # other line is read by T126 (_advance_weapon_attack).
            phase_characters = _load_characters(character_paths, context_sheets)
            advanced, ask = _advance_weapon_attack(
                encounter_path,
                encounter,
                phase_characters,
                pending,
                weapon_roll_text if weapon_roll_text is not None else player_input,
                None,
                reply={"intent_provider": intent_provider, "characters": phase_characters,
                       "spell_references": spell_references, "invocation_claim": invocation_claim,
                       "voice_intents": immutable_voice_intents, "character_paths": character_paths},
            )
            if ask is not None:
                raise _phase_paused("Code-issued weapon roll is waiting for the player", ask)
            weapon_answered = advanced is not None
            encounter = safe_json_load(encounter_path)
            pending = deepcopy((encounter.get("combatState") or {}).get("pendingTurn"))
        exchanges = live_exchanges(pending)
        # A busy write can leave the bound ask and its answer in the journal.
        # Retry that exchange before accepting another line for the turn.
        retrying_bound_answer = (
            open_attack is None and len(exchanges) >= 2 and not exchanges[-1].get("dmRequest")
            and _saved_attack_binding(exchanges[-2]).get("kind") == "weapon"
        )
        from core.combat.down_scene import is_go_on
        retrying_faces = (len(exchanges) >= 2 and is_go_on(player_input)
                          and _checked_retry_faces(exchanges[-2], exchanges[-1]))
        if (not weapon_answered and not retrying_bound_answer and not retrying_faces
                and not _all_non_player(encounter, pending.get("actorIds", []))):
            if exchanges and "attackBinding" in exchanges[-1]:
                if _saved_attack_binding(exchanges[-1]).get("kind") == "unproved":
                    _pause_attack_choice(encounter_path, pending, invocation_claim=invocation_claim)
            rider_line = weapon_roll_text if weapon_roll_text is not None else player_input
            if not _answer_rider_offer(encounter_path, encounter, pending, rider_line,
                                       invocation_claim=invocation_claim):
                game_roll = _game_roll_answer(pending, player_input)
                if isinstance(game_roll, list):
                    # #877: the open typed request decides that this line
                    # answers it; the game rolls its full dice.
                    if mark_pending_game_roll(encounter_path, pending.get("turnId"), player_input, game_roll,
                                              invocation_claim=invocation_claim,
                                              expected_ask=ask_occurrence(pending)):
                        asked = live_exchanges(pending)[-1]
                        _show_game_roll(asked, game_roll)
                elif game_roll is None:
                    _ask_again_for_each_die(pending, player_input)
                    append_pending_player_input(
                        encounter_path,
                        pending.get("turnId"),
                        player_input,
                        timeout_seconds=None,
                        invocation_claim=invocation_claim,
                        expected_ask=ask_occurrence(pending),
                    )
            encounter = safe_json_load(encounter_path)
            pending = deepcopy((encounter.get("combatState") or {}).get("pendingTurn"))
        persisted_voice_intents = normalize_npc_voice_intents(
            pending.get("npcVoiceIntents") if isinstance(pending, dict) else None
        )
        immutable_voice_intents = _immutable_voice_intents(
            persisted_voice_intents
        )
    else:
        initial_player_input = (
            None if _all_non_player(encounter, actor_ids) else player_input
        )
        try:
            repair_combat_second_wind_pools(
                encounter_path, encounter, actor_ids, character_paths,
                invocation_claim=invocation_claim,
            )
        except CombatPreconditionChanged:
            raise
        except CombatTransactionError as exc:
            _LOGGER.warning("Second Wind pool repair skipped: %s", exc)
        try:
            encounter, pending = claim_turn(
                encounter_path,
                actor_ids,
                player_input=initial_player_input,
                invocation_claim=invocation_claim,
            )
        except CombatTransactionError as exc:
            if recovery["action"] == "continue":
                exc.start_failure = ("claim", type(exc))
            raise

    characters = _load_characters(character_paths, context_sheets)
    persisted_context = (
        delivery_context if isinstance(delivery_context, dict) else {}
    )
    persisted_context.setdefault("historyInput", player_input)
    if pending.get("clockOnly") is True:
        try:
            events, _preview_encounter, _preview_characters = (
                resolve_effect_clock_window(encounter, characters, pending)
            )
        except CombatIntentError as exc:
            raise CombatTurnPaused(str(exc)) from exc
        stage_events(
            encounter_path,
            pending["turnId"],
            events,
            delivery_context=persisted_context,
            character_paths=character_paths,
            character_preconditions=characters,
            character_postconditions=_preview_characters,
            invocation_claim=invocation_claim,
        )
        committed, committed_characters = apply_staged_turn(
            encounter_path,
            character_paths,
            pending["turnId"],
            invocation_claim=invocation_claim,
        )
        delivered = _deliver_committed_turn(
            encounter_path,
            committed,
            narrator,
            player_input,
            deterministic_narration=(
                # #1894 K-b: the standoff's own line; the clock text otherwise.
                "Nobody on either side can act, so the fight ends in a standoff."
                if any((event.get("intent") or {}).get("action") == "endStandoff"
                       for event in committed["combatState"]["pendingDelivery"]["events"])
                else
                "Every combatant is momentarily unable to act. Ongoing "
                "effects run their course as the next round begins."
            ),
            narration_diagnostics=narration_diagnostics,
            characters=committed_characters,
            max_narration_attempts=max_narration_attempts,
            invocation_claim=invocation_claim,
        )
        delivered.update({
            "characters": committed_characters,
            "recovered": False,
            "recoveredDelivery": False,
        })
        return delivered
    attack_sheets = dict(characters)
    for name, cid in _sheet_combatants(encounter).items():
        if name in characters:
            attack_sheets[name] = player_attack_view(encounter, combatant_by_id(encounter, cid), characters[name])
    provider_characters = attack_sheets
    try:
        from core.effects.effective import effective_sheet
        from core.managers.effects_state import campaign_effects_migrated

        if campaign_effects_migrated():
            provider_characters = {
                name: effective_sheet(sheet)
                if isinstance(sheet, dict) and name in (character_paths or {})
                else deepcopy(sheet)
                for name, sheet in attack_sheets.items()
            }
    except Exception:
        provider_characters = attack_sheets
    events = None
    roll_consumption = None
    _preview_characters = None
    world_focus = None
    captured_targets = None
    ready_attack = pending.get("weaponAttack")
    scored_cast = _scored_cast(pending)
    if isinstance(ready_attack, dict) and ready_attack.get("ready") is True and scored_cast is None:
        # Item 3: the swing's dice are in; resolve the window with the batch
        # the model gave when the roll phase opened (no second T096 pass).
        pending, events, roll_consumption, _preview_characters, captured_targets = _resolve_ready_phase(
            encounter_path, encounter, characters, pending, character_paths, invocation_claim,
        )
    provider_player_input = _composed_player_input(pending, player_input, encounter=encounter, characters=characters)
    if scored_cast is not None:
        # #652: darts always land, so T096 rules the rest of the window after
        # the dice, knowing what they did (the owner's call-cut rule).
        provider_player_input = "%s\n%s" % (
            provider_player_input, _scored_cast_line(encounter, characters, scored_cast))
    if events is None and not _all_non_player(encounter, pending.get("actorIds", [])):
        try:
            from core.ai.combat_agent import build_contextual_spell_payload

            spell_references = build_contextual_spell_payload(
                provider_characters,
                actor_names=_pending_actor_names(encounter, pending),
                encounter_context=(spell_references or {}).get("encounterContext"),
            )
        except Exception:
            # The deterministic enrichment is optional. The durable action
            # chain itself still prevents clarification context loss.
            pass
    correction = None
    rules_drift_seen = False
    player_charge_refusal = None
    player_resource_refusal = None
    feature_heal_limits = None
    feature_heal_player = False
    removal_refused_actors = set()
    asked_dc_corrected = set()
    damage_asked = False
    outcome_asked = False
    # Whose cast went back because the sheet does not carry it: once per actor.
    casts_returned = set()
    hero_cast_returned = False
    # The player's casts sent back once for a spell attack without its d20.
    spell_rolls_corrected = set()
    unresolved_weapons = {x["weaponRowRequiredFor"] for x in live_exchanges(pending)
                          if isinstance(x.get("weaponRowRequiredFor"), str)}
    refused_weapon_humans = set()
    corrected_saves = set()
    save_targets = {}
    window_kind = _window_kind(encounter, pending.get("actorIds", []))
    capability_count, rule_count = _diagnostic_context_counts(spell_references)
    attempt_number = 0
    game_roll_rerule = False
    # #1251: the provider's own batches rejected in this window, compared by
    # typed value; one returned again ends the window as the ceiling does,
    # unless #146 holds the actor it names.
    rejected_batches = []
    player_refusals = 0
    # #1945: the failures (failure class, exception class, message) since the
    # last pass whose batch got past the provider; one returned again ends the
    # window as the ceiling does.
    window_failures = set()
    # #146: replies the rules refused this window (not provider failures, not
    # #1606's ask), the actors held to a Defend, and the batch the next pass
    # reuses with no provider call.
    refused_replies = 0
    held_actors = set()
    held_batch = None
    # #1111: the player's faces 3b accepted this window, by answer index.
    accepted_faces = {}
    # Whom the player's first plan of this window would harm.
    first_aims = []
    while events is None:
        reused_batch, held_batch = held_batch, None
        if game_roll_rerule:
            # #1118: T096 rules again with the game's roll; that pass is not
            # a failed attempt and shows no "checking the ruling" status.
            game_roll_rerule = False
        elif reused_batch is None:
            attempt_number += 1
            if attempt_number > 1:
                _set_combat_retry_status()
        started = time.monotonic()
        batch = None
        provider_batch = None
        try:
            _require_current_invocation(invocation_claim)
            intent_kwargs = {
                "spell_references": spell_references,
                "correction": correction,
            }
            # T105: pass the immutable NPC-voice advisory map (built once at the
            # coordinator boundary) unchanged on every intent attempt/correction.
            voice_actors = immutable_voice_intents.get("actors", {})
            if voice_actors:
                intent_kwargs["npc_voice_intents"] = voice_actors
            # K1 (P-2): the saved rows behind the lists this request sends (the
            # sent sheets may be their effective views, same positions), kept
            # for the reply's value check.
            sent_rows = sent_row_lists(encounter, characters)
            if reused_batch is not None:
                # #146: the pass after a hold: the same reply, no provider call.
                batch = deepcopy(reused_batch)
            else:
                batch = intent_provider(
                    encounter,
                    provider_characters,
                    pending,
                    provider_player_input,
                    **intent_kwargs,
                )
            provider_batch = deepcopy(batch) if isinstance(batch, dict) else None
            _require_current_invocation(invocation_claim)
            batch = _apply_trusted_spell_durations(
                type_hit_spells(type_feature_starts(type_bonus_spells(
                    read_spells_as_casts(batch, encounter, characters), encounter, characters), encounter,
                    characters), encounter, characters),
                spell_references,
                now_scalar=combat_now_scalar,
            )
            batch = _reconcile_validated_prefix(batch, correction)
            # #146: before the checks below, which would refuse the old intent.
            batch = _hold_actors(batch, held_actors, encounter, pending)
            batch = _without_scored_caster(batch, pending)
        except (InvocationSupersededError, ReadOnlySaveStop, LiveProviderCompletedError):
            # A completed refusal cannot heal by re-sending: it ends the fight
            # window and the pending turn is kept for resume (#1087).
            raise
        except Exception as exc:
            # Keep the same persisted logical operation alive. Provider/network
            # failure is correction input, never authority to invent an NPC
            # action or refuse the player's action after an arbitrary count.
            correction = {
                "error": "Combat intent provider was unavailable: %s" % exc,
                "instruction": "Retry the same full ordered intent batch.",
            }
            failure_class = _provider_failure_class(exc)
            record_combat_diagnostic(
                record_type="call_attempt",
                callsite="T096",
                outcome=failure_class,
                provider=intent_provider_name,
                model=intent_model_name,
                encounter_id=encounter.get("encounterId"),
                turn_id=pending.get("turnId"),
                revision=(encounter.get("combatState") or {}).get("revision"),
                round_number=(encounter.get("combatState") or {}).get("round"),
                window_kind=window_kind,
                actor_count=len(pending.get("actorIds") or []),
                attempt=attempt_number,
                correction=attempt_number > 1,
                elapsed_ms=(time.monotonic() - started) * 1000,
                failure_class=failure_class,
                error_code=exc.__class__.__name__,
                capability_candidates=capability_count,
                rule_references=rule_count,
            )
            failure = (failure_class, type(exc), str(exc))
            from core.ai.api_client import is_wall_cut

            # #1981 S3 O1: a wall cut is not sent again (one long try is the limit): the window ends now, as on a repeat.
            if failure in window_failures or is_wall_cut(exc):
                # #1945: a failure this window already had, with no batch past
                # the provider since. Asking again cannot heal it: the window
                # ends, the turn kept (#1251). #2069 (OWNER D-TURN-1a): as a
                # repeat stop with its own line. A stop that came meanwhile wins.
                _require_current_invocation(invocation_claim)
                record_combat_diagnostic(
                    record_type="window_outcome",
                    callsite="T096",
                    outcome="repeated_failure",
                    encounter_id=encounter.get("encounterId"),
                    turn_id=pending.get("turnId"),
                    revision=(encounter.get("combatState") or {}).get("revision"),
                    round_number=(encounter.get("combatState") or {}).get("round"),
                    attempt=attempt_number,
                    failure_class=failure_class,
                    error_code=exc.__class__.__name__,
                )
                raise LiveProviderCompletedError(
                    "T096",
                    _limit_envelope(
                        "repeated_failure",
                        "T096",
                        {"_request_provider": intent_provider_name, "model": intent_model_name},
                    ),
                ) from exc
            window_failures.add(failure)
            continue

        # #1945: this pass's batch got past the provider; earlier failures no
        # longer count as repeats.
        window_failures.clear()
        if player_resource_refusal and not any(
            isinstance(intent, dict)
            and _is_human_controlled(encounter, combatant_by_id(encounter, intent.get("actorId")))
            and isinstance(intent.get("requiresPlayerInput"), dict)
            and intent["requiresPlayerInput"].get("kind") == "choice"
            for intent in ((batch.get("intents") if isinstance(batch, dict) else None) or [])
        ):
            # #671 (D-671-1 A): the re-rule after the player's refused spend did
            # not ask the player; code asks, before any takeover, roll request
            # or resolution.
            _pause_for_refused_resource(encounter_path, pending, player_resource_refusal,
                                        immutable_voice_intents)
        if hero_cast_returned and not any(
            isinstance(intent, dict)
            and _is_human_controlled(encounter, combatant_by_id(encounter, intent.get("actorId")))
            and (intent.get("action") == "cast" or (isinstance(intent.get("requiresPlayerInput"), dict)
                                                    and intent["requiresPlayerInput"].get("kind") == "choice"))
            for intent in ((batch.get("intents") if isinstance(batch, dict) else None) or [])
        ):
            # The player's spell is not on the sheet and the re-rule chose
            # another act for them: code asks, as above.
            _pause_for_refused_resource(encounter_path, pending, [], immutable_voice_intents)

        weapon_rolls = {}
        try:
            binding = _answered_attack_binding(pending) if isinstance(batch, dict) else None
            if binding and binding.get("kind") == "unproved":
                _pause_attack_choice(encounter_path, pending, invocation_claim=invocation_claim)
            bound = binding is not None and binding.get("kind") == "weapon"
            if bound:
                record = deepcopy(binding["record"])
                if (pending.get("actorIds") or [None])[0] != record["actorId"]:
                    _pause_attack_choice(encounter_path, pending, record, invocation_claim)
                intents = _ordered_intents(batch, (encounter.get("combatState") or {}).get("revision"))
                original_answer = _intent_for_actor(intents, 0, record["actorId"])
                bound_intent = binding["intent"]
                if _unrolled_second_wind(record.get("bonusAtOpen"), record["actorId"]):
                    # #2400: the Second Wind asked with the d20 takes the answer's
                    # own d10 face; an answer without one takes main's path.
                    rolled = original_answer.get("bonusAction")
                    if _second_wind_kept(record["bonusAtOpen"], rolled, record["actorId"]):
                        bound_intent = dict(bound_intent, bonusAction=deepcopy(rolled))
                    else:
                        binding, bound = None, False
            if bound:
                swing = deepcopy(bound_intent)
                if "playerRoll" in original_answer:
                    swing["playerRoll"] = original_answer["playerRoll"]
                intents[0] = swing
            else:
                first_aims = _check_player_target(encounter_path, encounter, characters, pending, batch,
                                                  first_aims, immutable_voice_intents)
            _bind_spell_save_targets(batch, encounter, save_targets)
            # #1447: a sheetless observer the batch targets gets its sheet
            # (one build per fight) before any check or resolution reads it.
            encounter, built = _ensure_targeted_sheets(
                encounter_path, encounter, batch, characters, character_paths,
                pending, invocation_claim,
            )
            for name in built:
                provider_characters[name] = deepcopy(characters[name])
            # K1 (2.1): a replied row position must still hold the row that was sent.
            # A bound row is checked against its original ask below.
            _check_sent_rows(dict(batch, intents=intents[1:]) if bound else batch,
                             sent_rows, encounter, characters)
            # #942: pass 2 spends the slot the answered roll was asked at.
            _check_asked_slot_level(encounter, pending, batch)
            # R1: a retry answering a damage roll's playerRoll correction keeps
            # the stated hit (before the faces check, which re-carries it).
            _keep_stated_hit(batch, correction)
            # 3b: the answered roll's typed faces fit the typed request.
            if _check_answered_roll_faces(
                encounter_path, encounter, pending, batch, immutable_voice_intents,
                correction=correction, reply={"intent_provider": intent_provider, "characters": provider_characters,
                       "spell_references": spell_references, "invocation_claim": invocation_claim,
                       "voice_intents": immutable_voice_intents, "character_paths": character_paths},
            ) == _GAME_ROLL_RERULE:
                record_combat_diagnostic(
                    record_type="window_outcome",
                    callsite="T096",
                    outcome="game_roll_rerule",
                    provider=intent_provider_name,
                    model=intent_model_name,
                    encounter_id=encounter.get("encounterId"),
                    turn_id=pending.get("turnId"),
                    revision=(encounter.get("combatState") or {}).get("revision"),
                    round_number=(encounter.get("combatState") or {}).get("round"),
                    window_kind=window_kind,
                    actor_count=len(pending.get("actorIds") or []),
                    attempt=attempt_number,
                )
                encounter = safe_json_load(encounter_path)
                if not isinstance(encounter, dict):
                    raise CombatTurnPaused("Could not reload the pending encounter")
                pending = deepcopy((encounter.get("combatState") or {}).get("pendingTurn"))
                provider_player_input = _composed_player_input(
                    pending, player_input, encounter=encounter, characters=characters)
                correction = None
                game_roll_rerule = True
                # The re-rule answers a new input (the game's roll).
                rejected_batches = []
                player_refusals = 0
                refused_replies = 0
                refused_weapon_humans.clear()
                corrected_saves.clear()
                save_targets.clear()
                continue
            _keep_accepted_faces(pending, batch, accepted_faces)
            # A native takeover can persist the other actors' intents now.
            # Replace all provider roll claims before either path can use them.
            _attach_answered_rolls(batch, encounter, pending, accepted_faces)
            _score_own_rows(batch, encounter, characters)
            _bind_weapon_rows(batch, encounter, characters, unresolved_weapons,
                              refused_weapon_humans)
            # Item 10 (r2): the answered save keeps the DC it was asked at.
            _check_asked_save_dc(batch, asked_dc_corrected)
            # R2: a bonusAction outside the actor's bonusActionNames is
            # corrected before any roll is asked.
            _validate_bonus_actions(batch, encounter, characters)
            # R3 (F3): a second weapon's swing is the Off-hand Attack, not attacks 2.
            _validate_attack_count(batch, encounter, characters)
            _settle_casts(batch, encounter, characters, pending)
            write_options = {}
            if bound:
                request, answer = live_exchanges(pending)[-2:]
                groups = accepted_faces.get(len(pending.get("playerExchanges") or []) - 1)
                if groups is not None:
                    record["faces"]["attack"] = list(groups[0])
                    record["sources"]["attack"] = "game" if answer.get("rolledBy") == "game" else "player"
                entry = _bound_attack_entry(encounter, characters, record, bound_intent)
                if entry is None or _roll_die_terms(request.get("requestedRoll")) != [
                    player_weapon_attack_dice(record, entry)
                ]:
                    _pause_attack_choice(encounter_path, pending, record, invocation_claim)
                if groups is None:
                    message = request["dmRequest"]
                    record_pending_player_request(
                        encounter_path, pending.get("turnId"), message,
                        requested_die=request.get("requestedDie"), requested_phase="attack",
                        requested_roll=request["requestedRoll"], attack_binding=binding,
                        expected_pending=pending, invocation_claim=invocation_claim,
                        character_paths=character_paths,
                    )
                    raise CombatTurnPaused("Bound attack awaits its faces", player_message=message)
                spell = original_answer.get("bonusAction")
                if (waits_for_hit(spell) and spell["targetId"] == record["targetId"]
                        and bound_intent.get("bonusAction") is None):
                    # Declared with the d20's answer: checked as on any plan, then it waits for the hit.
                    _validate_bonus_actions(dict(batch, intents=[original_answer]), encounter, characters)
                    record["hitSpell"] = deepcopy(spell)
                intents[0] = deepcopy(bound_intent)
                record["batch"] = deepcopy(batch)
                _finish_weapon_roll(encounter, characters, record, entry, "attack")
                takeover = record, entry
                write_options = {
                    "expected_pending": pending,
                    "invocation_claim": invocation_claim,
                    "character_paths": character_paths,
                    "bound_proof": (record, bound_intent),
                }
            else:
                takeover = _player_weapon_takeover(encounter, characters, pending, batch, accepted_faces)
            if takeover is not None:
                # Item 3: the player's plain melee swing. Code asks for the
                # d20 now; the dice, not another model pass, finish the window.
                record, _entry = takeover
                roll_lead = _roll_lead(record, "rollLead")
                written = write_weapon_attack(
                    encounter_path,
                    pending.get("turnId"),
                    record,
                    player_message=record.get("prompt"),
                    roll_lead=roll_lead if roll_lead == record.get("lead") else None,
                    requested_die=record.get("dice"),
                    npc_voice_intents=immutable_voice_intents,
                    requested_phase=record.get("phase"),
                    timeout_seconds=None, **write_options,
                )
                record_combat_diagnostic(
                    record_type="call_attempt",
                    callsite="T096",
                    outcome=(
                        "weapon_attack_answered" if record.get("ready") and not record.get("spell")
                        else "spell_save_no_damage" if record.get("ready") is True
                        else "%s_opened" % _phase_kind(record)
                    ),
                    provider=intent_provider_name,
                    model=intent_model_name,
                    encounter_id=encounter.get("encounterId"),
                    turn_id=pending.get("turnId"),
                    revision=(encounter.get("combatState") or {}).get("revision"),
                    round_number=(encounter.get("combatState") or {}).get("round"),
                    window_kind=window_kind,
                    actor_count=len(pending.get("actorIds") or []),
                    attempt=attempt_number,
                    correction=attempt_number > 1,
                    elapsed_ms=(time.monotonic() - started) * 1000,
                    capability_candidates=capability_count,
                    rule_references=rule_count,
                    intents=len(batch.get("intents") or []) if isinstance(batch, dict) else None,
                )
                if record.get("ready") is not True:
                    raise _phase_paused("Code-issued weapon roll is waiting for the player", record)
                # #723: every target saved against a spell that does nothing
                # on a save, so no roll is asked: the window resolves now. A
                # fallback sends this batch down today's path below.
                pending, events, roll_consumption, _preview_characters, captured_targets = _resolve_ready_phase(
                    encounter_path, encounter, characters, written, character_paths, invocation_claim,
                )
                if events is not None:
                    continue
            _refuse_unrolled_hit_spell(batch, encounter, characters)
            _guard_unarmed_damage(batch, encounter, characters)
            _validate_player_input_request_ownership(batch, encounter, corrected_saves)
            for item in batch.get("intents") or []:
                if isinstance(item, dict) and isinstance(item.get("actorId"), str):
                    weapon_rolls[item["actorId"]] = _weapon_question(encounter, characters, item)
            if attempt_number < max(2, int(max_intent_attempts or 3)):
                # The last attempt lets a genuine question through rather than
                # leave the player's turn without an answer.
                _validate_player_weapon_question(batch, encounter, characters)
                _validate_flat_damage_request(batch, encounter, characters)
                if not damage_asked:
                    _validate_unrolled_player_damage(batch, encounter, characters, pending, accepted_faces)
                if not outcome_asked:
                    _validate_attack_outcome(batch, encounter, characters, pending, accepted_faces)
                _validate_feature_names(batch, encounter, characters)
            _validate_roll_request_phase(batch, encounter)
            for kept_roll in _keep_answered_roll(batch, encounter, pending, accepted_faces):
                record_combat_diagnostic(
                    record_type="window_outcome",
                    callsite="T096",
                    outcome="answered_roll_kept",
                    provider=intent_provider_name,
                    model=intent_model_name,
                    encounter_id=encounter.get("encounterId"),
                    turn_id=pending.get("turnId"),
                    revision=(encounter.get("combatState") or {}).get("revision"),
                    round_number=(encounter.get("combatState") or {}).get("round"),
                    window_kind=window_kind,
                    actor_count=len(pending.get("actorIds") or []),
                    attempt=attempt_number,
                )
            try:
                roll_audits = _audit_batch_spell_roll_requests(
                    batch,
                    encounter,
                    provider_characters,
                )
            except Exception:
                # The SRD sidecar is a fail-open advisory boundary. Loader,
                # filesystem, or unexpected contract bugs must not enter the
                # model correction budget or prevent an otherwise valid turn.
                roll_audits = [{"status": "rules_contract_unavailable"}]
            for audit in roll_audits:
                audit_status = audit.get("status")
                if audit_status in {
                    "rules_drift_unchecked_ambiguous",
                    "rules_drift_unchecked_no_profile",
                    "rules_contract_unavailable",
                }:
                    record_combat_diagnostic(
                        record_type="window_outcome",
                        callsite="T096",
                        outcome=audit_status,
                        provider=intent_provider_name,
                        model=intent_model_name,
                        encounter_id=encounter.get("encounterId"),
                        turn_id=pending.get("turnId"),
                        revision=(encounter.get("combatState") or {}).get("revision"),
                        round_number=(encounter.get("combatState") or {}).get("round"),
                        window_kind=window_kind,
                        actor_count=len(pending.get("actorIds") or []),
                        rule_references=rule_count,
                        rules_contract_key=audit.get("contractKey"),
                        rules_contract_version=audit.get("version"),
                    )
                elif audit_status == "verified_match" and rules_drift_seen:
                    record_combat_diagnostic(
                        record_type="window_outcome",
                        callsite="T096",
                        outcome="rules_drift_corrected",
                        provider=intent_provider_name,
                        model=intent_model_name,
                        encounter_id=encounter.get("encounterId"),
                        turn_id=pending.get("turnId"),
                        revision=(encounter.get("combatState") or {}).get("revision"),
                        round_number=(encounter.get("combatState") or {}).get("round"),
                        window_kind=window_kind,
                        actor_count=len(pending.get("actorIds") or []),
                        rule_references=rule_count,
                        recovered=True,
                        rules_contract_key=audit.get("contractKey"),
                        rules_contract_version=audit.get("version"),
                    )
            batch = _with_scored_caster(batch, pending)
            rolls = _fresh_rolls(encounter)
            window_options = {
                # #669: a correction that still breaks the limit is clamped.
                "clamp_feature_heals": feature_heal_limits is not None,
                # #725: this actor's refused remove op was re-ruled once.
                "drop_removals_for": frozenset(removal_refused_actors),
                # #145: a hand-over moves only between sheets the commit writes.
                "durable_owners": frozenset(character_paths or ()),
                "companion_ids": read_combat_companion_ids(),
                "spell_rolls_due": _spell_rolls_due(batch, encounter, pending, accepted_faces, spell_rolls_corrected),
            }
            world_focus = ({"paths": character_paths, "casts": [], "outside": {}}
                           if invocation_claim is not None and character_paths
                           and ready_attack is None and pending.get("weaponAttack") is None
                           else None)
            captured_targets = capture_target_records(encounter_path, encounter, characters, character_paths)
            events, _preview_encounter, _preview_characters = resolve_claimed_window(
                encounter, characters, pending, batch, rolls, world_focus=world_focus, **window_options,
            )
            roll_consumption = rolls.consumption()
            record_combat_diagnostic(
                record_type="call_attempt",
                callsite="T096",
                outcome=(
                    "success_first_attempt"
                    if attempt_number == 1
                    else "success_after_correction"
                ),
                provider=intent_provider_name,
                model=intent_model_name,
                encounter_id=encounter.get("encounterId"),
                turn_id=pending.get("turnId"),
                revision=(encounter.get("combatState") or {}).get("revision"),
                round_number=(encounter.get("combatState") or {}).get("round"),
                window_kind=window_kind,
                actor_count=len(pending.get("actorIds") or []),
                attempt=attempt_number,
                correction=attempt_number > 1,
                elapsed_ms=(time.monotonic() - started) * 1000,
                capability_candidates=capability_count,
                rule_references=rule_count,
                intents=len(batch.get("intents") or []) if isinstance(batch, dict) else None,
            )
            if player_charge_refusal and not _same_item_spent(events, player_charge_refusal):
                # H3b fail-safe: the correction chose an action for the
                # player instead of asking (re-declaring the same item at a
                # cost the engine accepted is the player's own choice).
                # Nothing is staged; the round waits for the player.
                _pause_for_refused_item(encounter_path, pending, player_charge_refusal,
                                        immutable_voice_intents)
            if feature_heal_player and not _same_feature_used(events, feature_heal_limits):
                # #669: the correction chose another action for the player.
                _pause_for_refused_feature_heal(encounter_path, pending, feature_heal_limits,
                                                immutable_voice_intents)
            break
        except CombatBonusAttackRollRequired as signal:
            # R3: the batch resolves up to the player's Off-hand Attack; code
            # asks its dice now and resolves this batch when they are in.
            record = _open_off_hand_phase(
                encounter_path, encounter, characters, pending, batch, signal,
                voice_intents=immutable_voice_intents,
            )
            raise _phase_paused("Code-issued off-hand roll is waiting for the player", record)
        except CombatPlayerInputRequired as exc:
            request = exc.feedback.get("request", {})
            binding = _attack_binding_at_ask(encounter, characters, pending, batch, exc.actor_id, request)
            if binding and binding.get("kind") == "unproved":
                _pause_attack_choice(encounter_path, pending, invocation_claim=invocation_claim)
            record_combat_diagnostic(
                record_type="call_attempt",
                callsite="T096",
                outcome="player_input_required",
                provider=intent_provider_name,
                model=intent_model_name,
                encounter_id=encounter.get("encounterId"),
                turn_id=pending.get("turnId"),
                revision=(encounter.get("combatState") or {}).get("revision"),
                round_number=(encounter.get("combatState") or {}).get("round"),
                window_kind=window_kind,
                actor_count=len(pending.get("actorIds") or []),
                attempt=attempt_number,
                correction=attempt_number > 1,
                elapsed_ms=(time.monotonic() - started) * 1000,
                capability_candidates=capability_count,
                rule_references=rule_count,
                intents=len(batch.get("intents") or []) if isinstance(batch, dict) else None,
            )
            typed_roll = _typed_roll(request)
            player_message = _request_text(request)
            require_row = (exc.actor_id in refused_weapon_humans and isinstance(request, dict)
                           and request.get("kind") == "choice")
            weapon_roll = exc.feedback.get("weaponRoll") or weapon_rolls.get(exc.actor_id)
            offer = _rider_offer(encounter, characters, pending, batch, exc.actor_id, request, weapon_roll)
            ready_spell = _asked_ready_spell(encounter, characters, batch, exc.actor_id, request, pending=pending)
            shown = player_message
            if offer:
                extra = _rider_sentence(offer, _roll_die_terms(typed_roll))
                shown = extra if offer["riders"][0].get("sneakAttack") else _join_ask(player_message, extra)
            record_pending_player_request(
                encounter_path,
                pending.get("turnId"),
                player_message,
                requested_die=_authoritative_requested_die(request),
                requested_phase=request.get("phase") if isinstance(request, dict) else None,
                npc_voice_intents=immutable_voice_intents,
                requested_roll=typed_roll,
                requested_check=request if typed_roll else None,
                requested_slot_level=_asked_slot_level(encounter, batch, exc.actor_id, request),
                requested_dc=_asked_save_dc(request),
                ready_spell=ready_spell,
                rider_offer=offer,
                weapon_roll=weapon_roll,
                verified_faces=accepted_faces.get(len(pending.get("playerExchanges") or []) - 1),
                attack_binding=binding,
                weapon_row_required_for=exc.actor_id if require_row else None,
                expected_pending=pending if binding is not None or require_row else None,
                invocation_claim=invocation_claim if binding is not None or require_row else None,
                character_paths=character_paths,
            )
            raise CombatTurnPaused(
                "Combat resolution requires more player input",
                player_message=shown,
                player_notice=_READY_SPELL_LINE % ready_spell if ready_spell else None,
            ) from exc
        except (CombatIntentError, IndexError, TypeError, ValueError) as exc:
            refused = (getattr(exc, "feedback", None) or {}).get("playerChargeRefusal") \
                if isinstance(getattr(exc, "feedback", None), dict) else None
            if refused and player_charge_refusal:
                # H3b fail-safe: the correction repeated the refused use.
                _pause_for_refused_item(encounter_path, pending, refused, immutable_voice_intents)
            if refused:
                player_charge_refusal = refused
            resource_refused = (getattr(exc, "feedback", None) or {}).get("playerResourceRefusal") \
                if isinstance(getattr(exc, "feedback", None), dict) else None
            if resource_refused:
                player_resource_refusal = resource_refused
            heal_limits = (getattr(exc, "feedback", None) or {}).get("featureHealLimits") \
                if isinstance(getattr(exc, "feedback", None), dict) else None
            if heal_limits and feature_heal_limits is not None and exc.feedback.get("featureHealPlayer"):
                # #669: the correction repeated a feature use that restores
                # nothing; nothing is staged and the round waits for the player.
                _pause_for_refused_feature_heal(encounter_path, pending, heal_limits,
                                                immutable_voice_intents)
            if heal_limits:
                feature_heal_limits = heal_limits
                feature_heal_player = bool(exc.feedback.get("featureHealPlayer"))
            removal_refusals = (getattr(exc, "feedback", None) or {}).get("removalRefusals") \
                if isinstance(getattr(exc, "feedback", None), dict) else None
            if removal_refusals and isinstance(getattr(exc, "actor_id", None), str):
                # #725 (D-725-1 A): one re-rule per actor per window.
                removal_refused_actors.add(exc.actor_id)
            if ((getattr(exc, "feedback", None) or {}) if isinstance(getattr(exc, "feedback", None), dict)
                    else {}).get("askedSaveDc") is not None and isinstance(getattr(exc, "actor_id", None), str):
                # Item 10: one correction per actor; then the engine scores the asked DC.
                asked_dc_corrected.add(exc.actor_id)
            asked_issue = exc.feedback.get("issue") if isinstance(getattr(exc, "feedback", None), dict) else None
            asked_again = asked_issue in ("1606", "1781")
            if isinstance(exc, CombatSpellRollDue):
                spell_rolls_corrected.add(exc.actor_id)
            if asked_issue == "1606":
                # #1606: one correction per attempt loop; the next batch stands.
                damage_asked = True
            elif asked_issue == "1781":
                outcome_asked = True
            cast_refused = exc.feedback.get("castRefused") if isinstance(getattr(exc, "feedback", None), dict) else None
            cast_again = bool(cast_refused) and exc.actor_id in casts_returned
            if cast_refused:
                casts_returned.add(exc.actor_id)
                if cast_refused == "notListed" and _is_human_controlled(
                        encounter, combatant_by_id(encounter, exc.actor_id)):
                    if cast_again:
                        # Nothing is staged and the turn is kept: the player chooses again.
                        _pause_for_refused_resource(encounter_path, pending, [], immutable_voice_intents)
                    hero_cast_returned = True
            correction = _intent_correction(exc, batch=batch)
            failure_class = _resolution_failure_class(exc)
            rules_drift = (
                getattr(exc, "feedback", {}).get("rulesDrift")
                if isinstance(getattr(exc, "feedback", None), dict)
                else {}
            ) or {}
            if failure_class == "rules_drift_reject":
                rules_drift_seen = True
            record_combat_diagnostic(
                record_type="call_attempt",
                callsite="T096",
                outcome=failure_class,
                provider=intent_provider_name,
                model=intent_model_name,
                encounter_id=encounter.get("encounterId"),
                turn_id=pending.get("turnId"),
                revision=(encounter.get("combatState") or {}).get("revision"),
                round_number=(encounter.get("combatState") or {}).get("round"),
                window_kind=window_kind,
                actor_count=len(pending.get("actorIds") or []),
                attempt=attempt_number,
                correction=attempt_number > 1,
                elapsed_ms=(time.monotonic() - started) * 1000,
                failure_class=failure_class,
                error_code=exc.__class__.__name__,
                capability_candidates=capability_count,
                rule_references=rule_count,
                intents=len(batch.get("intents") or []) if isinstance(batch, dict) else None,
                rules_contract_key=rules_drift.get("contractKey"),
                rules_contract_version=rules_drift.get("version"),
            )
            # #1606, #1781: their ask is not a rejection, so #1251 never counts that batch.
            # A reused batch is already logged: only a provider's reply is new.
            logged = provider_batch is not None and not asked_again and reused_batch is None
            repeated = logged and provider_batch in rejected_batches
            refused_replies += 0 if asked_again else 1
            # #146 (D-146-3 A): past the bound a refused automatic actor Defends
            # and the fight moves. A refusal of a reused batch is already past it.
            past_bound = not asked_again and (
                repeated or reused_batch is not None or cast_again
                or refused_replies >= max(2, int(max_intent_attempts or 3))
            )
            hold = _actors_to_hold(exc, encounter, pending, held_actors) if past_bound else []
            if hold:
                held_actors.update(hold)
                held_batch = provider_batch if getattr(exc, "actor_id", None) else _defend_batch(encounter, pending)
                record_combat_diagnostic(
                    record_type="window_outcome",
                    callsite="T096",
                    outcome="automatic_actor_held",
                    provider=intent_provider_name,
                    model=intent_model_name,
                    encounter_id=encounter.get("encounterId"),
                    turn_id=pending.get("turnId"),
                    revision=(encounter.get("combatState") or {}).get("revision"),
                    round_number=(encounter.get("combatState") or {}).get("round"),
                    window_kind=window_kind,
                    actor_count=len(hold),
                    attempt=attempt_number,
                    failure_class=failure_class,
                    error_code=exc.__class__.__name__,
                )
                continue
            if logged:
                if _counts_for_player(exc, encounter, pending, batch):
                    player_refusals += 1
                if repeated or player_refusals >= PLAYER_TURN_REFUSALS:
                    faces = accepted_faces.get(len(pending.get("playerExchanges") or []) - 1)
                    if faces:
                        keep_retry_faces(encounter_path, pending, faces, invocation_claim, character_paths)
                    record_combat_diagnostic(
                        record_type="window_outcome",
                        callsite="T096",
                        outcome="repeated_rejection" if repeated else "player_turn_limit",
                        encounter_id=encounter.get("encounterId"),
                        turn_id=pending.get("turnId"),
                        revision=(encounter.get("combatState") or {}).get("revision"),
                        round_number=(encounter.get("combatState") or {}).get("round"),
                        attempt=attempt_number,
                    )
                    raise LiveProviderCompletedError(
                        "T096",
                        _limit_envelope(
                            "repeated_failure",
                            "T096",
                            {"_request_provider": intent_provider_name, "model": intent_model_name},
                        ),
                    ) from exc
                rejected_batches.append(provider_batch)
            try:
                from core.ai.combat_agent import without_missing_slots
                from core.ai.srd_reference import corrective_rule_references

                references = corrective_rule_references(
                    batch,
                    getattr(exc, "actor_id", None),
                    encounter,
                    {name: without_missing_slots(sheet) for name, sheet in provider_characters.items()},
                )
                if references:
                    correction["ruleReferences"] = references
                    correction["instruction"] += (
                        " Apply the attached SRD guidance only to the named rule."
                    )
            except Exception:
                # Reference guidance is optional. A loader/matcher problem must
                # never replace the existing safe correction/retry behavior.
                pass

    stage_options = {
        "delivery_context": persisted_context,
        "character_paths": character_paths,
        "character_preconditions": characters,
        "npc_voice_intents": immutable_voice_intents,
        "invocation_claim": invocation_claim,
    }
    completed_attack = pending.get("weaponAttack")
    if isinstance(completed_attack, dict) and completed_attack.get("boundRequest") is True:
        stage_options["expected_pending"] = pending
        stage_options["bound_proof"] = (completed_attack, _saved_bound_intent(completed_attack))
    focus = (dict(world_focus, encounterBefore=encounter, encounterAfter=_preview_encounter)
             if world_focus and world_focus["casts"] else None)
    try:
        target_ac_baselines = scored_target_ac_baselines(captured_targets, events)
        stage_events(encounter_path, pending["turnId"], events, roll_consumption=roll_consumption,
                     character_postconditions=_preview_characters, target_ac_baselines=target_ac_baselines,
                     **stage_options,
                     **({"world_focus": focus} if focus else {}))
    except WorldFocusProofChanged:
        # The stage still belongs to the same claim. Use its persisted rolls
        # and accepted batch with the ordinary resolver when proof is lost.
        rolls = _fresh_rolls(encounter)
        captured_targets = capture_target_records(encounter_path, encounter, characters, character_paths)
        try:
            events, _, _preview_characters = resolve_claimed_window(
                encounter, characters, pending, batch, rolls, **window_options,
            )
        except CombatIntentError as exc:
            raise CombatPreconditionChanged("Combat mechanics changed while intent was resolving") from exc
        stage_events(encounter_path, pending["turnId"], events, roll_consumption=rolls.consumption(),
                     character_postconditions=_preview_characters,
                     target_ac_baselines=scored_target_ac_baselines(captured_targets, events),
                     **stage_options)
    committed, committed_characters = apply_staged_turn(
        encounter_path,
        character_paths,
        pending["turnId"],
        invocation_claim=invocation_claim,
    )
    _show_scored_damage(
        committed["combatState"]["pendingDelivery"]["events"], committed, committed_characters, characters,
    )
    delivered = _deliver_committed_turn(
        encounter_path,
        committed,
        narrator,
        player_input,
        narration_diagnostics=narration_diagnostics,
        characters=committed_characters,
        max_narration_attempts=max_narration_attempts,
        invocation_claim=invocation_claim,
    )
    delivered.update({
        "characters": committed_characters,
        "recovered": False,
        "recoveredDelivery": False,
    })
    return delivered
