# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""Effects V2 runtime coordinator.

Models classify intent and propose mechanics.  Code owns identity, time,
application, removal, notification delivery, and crash-safe replay.
"""

from copy import deepcopy
import os

from core.ai.effects_agent import (EffectsAgentContractError, classification_from_object,
                                    classify_effect)
from core.effects.clock import scalar_from_calendar
from core.effects.effective import effective_sheet
from core.effects.lifecycle import apply_effect_ops, plan_expirations, plan_rest_clears
from core.effects.model import effect_identity
from core.effects.outbox import build_message, delivered_ids, notification_id
from core.managers.effects_state import (
    campaign_effects_migrated,
    effects_state_transaction,
    load_effects_state,
)
from updates.update_character_info import (
    _update_character_info_unlocked,
    _get_character_update_lock,
    detect_character_role,
    fuzzy_match_character_name,
    get_character_path,
    normalize_character_name,
    read_sheet_waiting,
    update_character_info,
    wait_for_sheet_lease,
)
from utils.encoding_utils import safe_json_load
from utils.enhanced_logger import info, warning
from utils.file_operations import safe_write_json


class EffectsRuntimeError(RuntimeError):
    """A declarative effect operation could not be completed safely."""


class NoActiveEffect(EffectsRuntimeError):
    """removeEffect named no effect or condition active on the sheet (#1549)."""


class CharacterProposalDropped(EffectsRuntimeError):
    """T079 gave no usable required proposal within its bounded tries (#855)."""

    def __init__(self, owner):
        super().__init__("required character proposal was not prepared")
        self.owner = owner


def _resolve_character(character_name):
    party = safe_json_load("party_tracker.json") or {}
    resolved = character_name
    role = detect_character_role(resolved)
    path = get_character_path(resolved, role)
    if not os.path.exists(path):
        matched = fuzzy_match_character_name(resolved, party)
        resolved = matched or normalize_character_name(str(resolved))
        role = detect_character_role(resolved)
        path = get_character_path(resolved, role)
    sheet = safe_json_load(path)
    if not isinstance(sheet, dict):
        raise EffectsRuntimeError("character sheet could not be loaded")
    return resolved, role, path, sheet


def _world_scalar(party=None):
    party = party if isinstance(party, dict) else safe_json_load("party_tracker.json")
    if not isinstance(party, dict):
        raise EffectsRuntimeError("party tracker could not be loaded")
    return scalar_from_calendar(party.get("worldConditions") or {})


def _remove_operation(result, sheet):
    requested = result.get("remove") or {}
    requested_id = requested.get("effectId")
    requested_name = requested.get("name")
    matches = [
        effect
        for effect in sheet.get("temporaryEffects", []) or []
        if isinstance(effect, dict)
        and (
            (requested_id and effect.get("effectId") == requested_id)
            or (not requested_id and requested_name and effect.get("name") == requested_name)
        )
    ]
    if not matches:
        raise EffectsRuntimeError("effect removal did not identify an active effect")
    # Several records of one name are the same effect (an earlier double
    # classification); ending it ends them all.
    return [
        {"op": "remove", "effectId": effect.get("effectId"), "name": effect.get("name")}
        for effect in matches
    ]


def update_character_with_effects(
    character_name,
    changes,
    party_tracker_data=None,
    action_context=None,
    affects=None,
    casting_resource=None,
    post_combat=None,
    opening_hold=None,
    *, helped_retry=False,
):
    """Classifier-first T078 -> T079 character update for a migrated campaign.

    ``post_combat`` (#1730): the completed fight's encounter id when this
    update comes from the automatic post-combat pass; only recovery commits.
    ``opening_hold`` (#1827): a dict that records whether a declared opening
    cast's payment was held for the cast; a campaign not yet converted pays.
    """
    if not campaign_effects_migrated():
        # Explicit recovery fallback for campaigns whose automatic conversion
        # was blocked.  Normal converted campaigns never execute this path.
        success = update_character_info(
            character_name, changes, action_context=action_context,
            affects=affects,
            casting_resource=casting_resource,
            post_combat=post_combat,
        )
        # #1730: a post-combat recovery adds no effect.
        if success and post_combat is None:
            from updates.update_character_effects import update_character_effects

            update_character_effects(character_name, changes)
        return success

    resolved, role, path, _sheet = _resolve_character(character_name)
    with _get_character_update_lock(resolved, role):
        # #1253 (#202 A1): a busy sheet or read waits (with a status line); it never refuses.
        with wait_for_sheet_lease(path, resolved):
            sheet = read_sheet_waiting(path, resolved, load=safe_json_load)
            if not isinstance(sheet, dict):
                raise EffectsRuntimeError("character sheet became unavailable")
            classifier = _lazy_classifier(resolved, changes, sheet, _world_scalar(party_tracker_data))
            success = _update_character_info_unlocked(
                resolved,
                changes,
                character_role=role,
                managed_effect_operation=classifier,
                action_context=action_context,
                affects=affects,
                casting_resource=casting_resource,
                post_combat=post_combat,
                opening_hold=opening_hold,
                **({"helped_retry": True} if helped_retry is True else {}),
            )
    if success and classifier.cast and not (opening_hold or {}).get("held"):
        from core.managers.concentration_runtime import record_cast

        record_cast(*classifier.cast)
    # Rest-bound effects end only through the typed rest action, which runs
    # the effect lifecycle with its own kind; this update's wording never
    # decides that a rest happened (#855).
    return success


def _classifier_mode():
    """D-COST-8 (#193): "merged" (T079's effectChange is the classification) or "separate" (T078)."""
    import model_config
    mode = model_config.EFFECTS_CLASSIFIER_MODE
    return mode if mode in ("merged", "separate") else "merged"


class _lazy_classifier:
    """T078 on demand: the T079 loop calls this with each parsed delta.

    The classifier runs only when the update model flagged an effect change
    ("effectChange": true, alone for an effect-only change). A plain {} is
    "no change" and is not classified (D-COST-6). One T078 result is kept
    across T079 reissues. A pure number change never pays for the classifier.
    """

    def __init__(self, character_name, changes, sheet, now_scalar):
        self._name = character_name
        self._changes = changes
        self._sheet = sheet
        self._now = now_scalar
        self.result = None
        self.operation = None
        self.skipped = False
        self.cast = None  # CN: (caster, spell, group, target, expiration) when the effect is a concentration

    def __call__(self, updates, effect_flag):
        # D-COST-6 (#193): only a T079 answer that flags an effect change is classified; a {} answer
        # ("no change") no longer costs a T078 call.
        merged = _classifier_mode() == "merged"
        fresh = False
        if self.result is None and merged and effect_flag is not None:
            # D-COST-8 (#193): T079's effectChange is the classification itself, checked against T078's
            # contract and finalized the same way; no T078 call. A contract error raises for T079's loop.
            if not isinstance(effect_flag, dict):
                raise EffectsAgentContractError(
                    "effectChange must be the effect object {operation, effect, remove}, not %r"
                    % (effect_flag,))
            self.result = classification_from_object(effect_flag, self._name, self._changes, self._now)
            fresh = True
        elif self.result is None and not merged and effect_flag:
            self.result = classify_effect(
                self._name, self._changes, effective_sheet(self._sheet), self._now
            )
            fresh = True
        if fresh:
            if self.result["operation"] == "add":
                effect = self.result["effect"]
                # CN: the classifier states the caster; the record joins the caster's
                # group for this spell (another target of one cast) or starts one.
                caster = str(effect.pop("caster", "") or "").strip() or self._name
                if effect.get("concentration") is True:
                    from core.managers.concentration_runtime import group_for

                    group = group_for(caster, effect.get("name"))
                    effect["concentrationId"] = group
                    self.cast = (caster, effect.get("name"), group, self._name, effect.get("expiration"))
                self.operation = [{"op": "add", "effect": effect}]
            elif self.result["operation"] == "remove":
                self.operation = _remove_operation(self.result, self._sheet)
            self.skipped = False
        elif self.result is None:
            self.skipped = True
            info(
                f"T078 skipped for {self._name}: the update model reported no effect change",
                category="effects_tracking",
            )
        return self.operation


def _resolve_effect_reference(effects, *, effect_id=None, name=None):
    """Reconcile explicit structured identity without reading narrative prose."""
    candidates = [effect for effect in effects if isinstance(effect, dict)]
    if effect_id:
        id_matches = [
            effect
            for effect in candidates
            if effect.get("effectId") == effect_id
        ]
        if id_matches:
            if name and any(effect.get("name") != name for effect in id_matches):
                return []
            return id_matches
    if name:
        return [effect for effect in candidates if effect.get("name") == name]
    return []


def _condition_reference(sheet, *, effect_id=None, name=None):
    """The stated condition a removeEffect reference names, or None (typed values compared, no prose).

    A DM may end a grapple or a poisoning with removeEffect although a
    condition is a sheet fact, not a temporary effect; the structured intent
    is honoured by ending the condition the sheet actually states.
    """
    from core.nql import stats as nql_stats

    listed = [c for c in sheet.get("condition_affected") or [] if isinstance(c, str)]
    single = sheet.get("condition") if isinstance(sheet.get("condition"), str) else None
    stated = {c.casefold() for c in listed} | ({single.casefold()} if single and single != "none" else set())
    for reference in (effect_id, name):
        if isinstance(reference, str) and reference.strip().casefold() in stated:
            return reference.strip().casefold()
    return None


def _end_condition(sheet, condition):
    """The sheet with one stated condition ended; the engine's view (status, speed) refreshed."""
    from core.nql import stats as nql_stats

    updated = deepcopy(sheet)
    updated["condition_affected"] = [c for c in updated.get("condition_affected") or []
                                     if not (isinstance(c, str) and c.casefold() == condition)]
    if isinstance(updated.get("condition"), str) and updated["condition"].casefold() == condition:
        updated["condition"] = updated["condition_affected"][0] if updated["condition_affected"] else "none"
    if condition == "exhaustion":
        updated[nql_stats.EXHAUSTION_FIELD] = 0  # ending exhaustion clears every level
    problem = nql_stats.refresh(updated)
    if problem:
        warning(f"STATES: {sheet.get('name', '?')}: condition {condition!r} ended on the sheet; engine view not refreshed ({problem})",
                category="character_updates")
    else:
        info(f"STATES: {sheet.get('name', '?')}: removeEffect named the condition {condition!r}; ended on the sheet",
             category="character_updates")
    return updated


def _named_group_safe(sheet, path, named):
    from core.managers.fight_effect_release import named_groups_safe

    if not any(e.get("concentrationId") for e in named):
        return True
    party = safe_json_load("party_tracker.json")
    if not isinstance(party, dict):
        return False
    try:
        return named_groups_safe(sheet, path, named, party, _world_scalar(party))
    except (ValueError, TypeError):
        return False


def _apply_named_cure(sheet, path, condition):
    """Apply the extra exact-ID removals only when the whole named cure is safe."""
    from core.managers.fight_effect_release import PROTECTED, conditions, named_fight_grants, named_grants_safe

    named = named_fight_grants(sheet, condition)
    if any(conditions(e) & (PROTECTED - {condition}) for e in named):
        raise NoActiveEffect("removeEffect found no active effect to end")
    try:
        safe = named and named_grants_safe(sheet, named, _world_scalar())
    except (EffectsRuntimeError, ValueError, TypeError):
        safe = False
    if safe and _named_group_safe(sheet, path, named):
        updated = apply_effect_ops(sheet, [{"op": "remove", "effectId": e["effectId"]} for e in named])
        if all(updated.get(k) == sheet.get(k) for k in ("hitPoints", "maxHitPoints")):
            return _end_condition(updated, condition), any(e.get("concentrationId") for e in named)
    return _end_condition(sheet, condition), False


def remove_effect(character_name, *, effect_id=None, name=None, reason="removed"):
    """Deterministically remove one uniquely identified active effect."""
    if not campaign_effects_migrated():
        raise EffectsRuntimeError(
            "removeEffect is unavailable until the campaign effects conversion completes"
        )
    resolved, _role, path, sheet = _resolve_character(character_name)
    matches = _resolve_effect_reference(
        sheet.get("temporaryEffects", []) or [], effect_id=effect_id, name=name
    )
    condition = None if matches else _condition_reference(sheet, effect_id=effect_id, name=name)
    if not matches and condition is None:
        raise NoActiveEffect("removeEffect found no active effect to end")
    operations = [
        {"op": "remove", "effectId": item.get("effectId"), "name": item.get("name")}
        for item in matches
    ]
    with _get_character_update_lock(resolved):
        # #202 A2: a busy sheet or read waits (with a status line); it never refuses.
        with wait_for_sheet_lease(path, resolved):
            current = read_sheet_waiting(path, resolved, load=safe_json_load)
            if not isinstance(current, dict):
                raise EffectsRuntimeError("character sheet became unavailable")
            if condition:
                matches = _resolve_effect_reference(
                    current.get("temporaryEffects") or [], effect_id=effect_id, name=name
                )
                condition = None if matches else _condition_reference(current, effect_id=effect_id, name=name)
                if not matches and condition is None:
                    raise NoActiveEffect("removeEffect found no active effect to end")
                operations = [{"op": "remove", "effectId": e.get("effectId"), "name": e.get("name")} for e in matches]
            updated = _apply_named_cure(current, path, condition)[0] if condition else apply_effect_ops(current, operations)
            if not safe_write_json(path, updated):
                raise EffectsRuntimeError("effect removal could not be persisted")
    if condition:
        return {"owner": resolved, "effectId": condition, "name": condition, "reason": reason}
    effect = matches[0]
    _end_concentration_group(matches, reason)
    return {
        "owner": resolved,
        "effectId": effect.get("effectId"),
        "name": effect.get("name"),
        "reason": reason,
    }


def prepare_remove_effect(character_name, *, effect_id=None, name=None, reason="removed", base_sheet=None):
    """Freeze the exact sheet mutation for one v2 travel sibling. `base_sheet`
    is an earlier same-character sibling's frozen after (#1549)."""
    if not campaign_effects_migrated():
        raise EffectsRuntimeError(
            "removeEffect is unavailable until the campaign effects conversion completes"
        )
    resolved, role, path, sheet = _resolve_character(character_name)
    if base_sheet is not None:
        sheet = deepcopy(base_sheet)
    matches = _resolve_effect_reference(
        sheet.get("temporaryEffects", []) or [], effect_id=effect_id, name=name
    )
    condition = None if matches else _condition_reference(sheet, effect_id=effect_id, name=name)
    if not matches and condition is None:
        raise NoActiveEffect("removeEffect found no active effect to end")
    operations = [
        {"op": "remove", "effectId": item.get("effectId"), "name": item.get("name")}
        for item in matches
    ]
    # The whole sheet is frozen: ending an effect also changes the numbers
    # the engine holds for it (armor class, maximum and current hit points).
    after, named_group = (_apply_named_cure(sheet, path, condition) if condition
                          else (apply_effect_ops(sheet, operations), False))
    effect = {"effectId": condition, "name": condition} if condition else matches[0]
    return {
        **({"namedGroupCondition": condition} if named_group else {}),
        "kind": "removeEffect",
        "owner": resolved,
        "role": role,
        "path": path,
        "before": deepcopy(sheet),
        "after": after,
        "effectId": effect.get("effectId"),
        "name": effect.get("name"),
        "reason": reason,
        "concentration_groups": sorted({m.get("concentrationId") for m in matches if m.get("concentrationId")}),
    }


def _end_concentration_group(matches, reason):
    """CN: ending one effect of a concentration spell ends the spell everywhere (the caster stopped)."""
    from core.managers.concentration_runtime import end_group

    for group in sorted({m.get("concentrationId") for m in matches if isinstance(m, dict) and m.get("concentrationId")}):
        removed = [m.get("effectId") for m in matches if m.get("concentrationId") == group]
        end_group(group, f"ended by the DM: {reason}", except_effect_id=removed[0] if len(removed) == 1 else None)


def prepare_character_update(character_name, changes, party_tracker_data=None, affects=None, casting_resource=None,
                             base_sheet=None, reserved_ids=None, action_context=None, post_combat=None,
                             *, helped_retry=False):
    """Freeze required T078/T079 output and advisory sheet corrections. `base_sheet`
    is an earlier same-character sibling's frozen after (#1549)."""
    resolved, role, _path, sheet = _resolve_character(character_name)
    if base_sheet is not None:
        sheet = deepcopy(base_sheet)
    classifier = _lazy_classifier(resolved, changes, sheet, _world_scalar(party_tracker_data))
    receipt = _update_character_info_unlocked(
        resolved,
        changes,
        character_role=role,
        managed_effect_operation=classifier,
        prepare_only=True,
        structural_reissue=True,
        affects=affects,
        casting_resource=casting_resource,
        base_sheet=base_sheet,
        reserved_ids=reserved_ids,
        action_context=action_context,
        **({"helped_retry": True} if helped_retry is True else {}),
        post_combat=post_combat,
    )
    if not isinstance(receipt, dict):
        raise CharacterProposalDropped(resolved)
    try:
        from core.validation.character_validator import AICharacterValidator

        validation = AICharacterValidator().validate_and_correct_character_smart_with_result(
            deepcopy(receipt["after"]), before=deepcopy(receipt["before"]), max_attempts=1
        )
        receipt["after"] = validation.data
        receipt["advisory_validation"] = {
            "status": "accepted" if validation.success else "fallback",
            "error": None if validation.success else str(validation.error or "unavailable"),
        }
    except Exception as exc:
        receipt["advisory_validation"] = {
            "status": "attempted_unavailable",
            "error": type(exc).__name__,
        }
    receipt["effect_proposal"] = classifier.result or {"operation": "none", "effect": {}, "remove": {}}
    receipt["concentration_cast"] = list(classifier.cast) if classifier.cast else None
    return receipt


def apply_staged_character_update(receipt):
    """Apply or recognize one exact prepared character sheet."""
    with _get_character_update_lock(receipt["owner"], receipt.get("role")):
        # #202 A3: a busy sheet or read waits (with a status line); it never refuses.
        with wait_for_sheet_lease(receipt["path"], receipt["owner"]):
            current = read_sheet_waiting(receipt["path"], receipt["owner"], load=safe_json_load)
            if current == receipt["after"]:
                return "already_committed"
            if current != receipt["before"]:
                return "blocked_conflict"
            if not safe_write_json(receipt["path"], receipt["after"]):
                raise EffectsRuntimeError("character update could not be persisted")
    if receipt.get("concentration_cast"):
        from core.managers.concentration_runtime import record_cast

        record_cast(*receipt["concentration_cast"])
    return "committed"


def apply_staged_remove_effect(receipt):
    """Apply or recognize a frozen exact removeEffect sheet value."""
    with _get_character_update_lock(receipt["owner"], receipt.get("role")):
        # #202 A4: a busy sheet or read waits (with a status line); it never refuses.
        with wait_for_sheet_lease(receipt["path"], receipt["owner"]):
            current = read_sheet_waiting(receipt["path"], receipt["owner"], load=safe_json_load)
            if not isinstance(current, dict):
                raise EffectsRuntimeError("character sheet became unavailable")
            if current == receipt["after"]:
                return "already_committed"
            if current != receipt["before"]:
                return "blocked_conflict"
            condition = receipt.get("namedGroupCondition")
            if condition:
                from core.managers.fight_effect_release import named_fight_grants

                if not _named_group_safe(current, receipt["path"], named_fight_grants(current, condition)):
                    return "blocked_conflict"
            if not safe_write_json(receipt["path"], deepcopy(receipt["after"])):
                raise EffectsRuntimeError("effect removal could not be persisted")
    if receipt.get("concentration_groups"):
        from core.managers.concentration_runtime import end_group

        for group in receipt["concentration_groups"]:
            end_group(group, f"ended by the DM: {receipt.get('reason')}", except_effect_id=receipt.get("effectId"))
    return "committed"


def _party_sheets(party):
    sheets = {}
    paths = {}
    names = list(party.get("partyMembers", []) or [])
    names.extend(
        npc.get("name") for npc in party.get("partyNPCs", []) or [] if isinstance(npc, dict)
    )
    for name in names:
        try:
            resolved, _role, path, sheet = _resolve_character(name)
        except EffectsRuntimeError:
            continue
        sheets[resolved] = sheet
        paths[resolved] = path
    return sheets, paths


def _queue_expiration_records(plans):
    """Persist plans before sheet mutation; repeated calls are idempotent."""
    with effects_state_transaction() as state:
        outbox = state.setdefault("outbox", [])
        known = {record.get("notificationId") for record in outbox if isinstance(record, dict)}
        for plan in plans:
            notice_id = notification_id(
                plan.get("owner"),
                plan.get("effectId") or plan.get("name"),
                plan.get("reason"),
            )
            if notice_id in known:
                continue
            outbox.append(
                {
                    "notificationId": notice_id,
                    "status": "planned",
                    "owner": plan.get("owner"),
                    "path": plan.get("path"),
                    "operation": {
                        "op": "remove",
                        "effectId": plan.get("effectId"),
                        "identity": plan.get("identity"),
                        "name": plan.get("name"),
                    },
                    "text": plan.get("text")
                    or "%s: %s (%s)" % (plan.get("owner"), plan.get("name"), plan.get("reason")),
                }
            )
            known.add(notice_id)


def _apply_outbox_records(paths):
    state = load_effects_state()
    for record in state.get("outbox", []) or []:
        if not isinstance(record, dict) or record.get("status") in (
            "applied",
            "delivered",
        ):
            continue
        owner = record.get("owner")
        path = record.get("path") or paths.get(owner)
        if not path:
            try:
                _resolved, _role, path, _sheet = _resolve_character(owner)
            except EffectsRuntimeError:
                path = None
        if not path:
            continue
        # #202 A5: a busy sheet or read waits (with a status line); it never refuses.
        with wait_for_sheet_lease(path, owner):
            sheet = read_sheet_waiting(path, owner, load=safe_json_load)
            if not isinstance(sheet, dict):
                raise EffectsRuntimeError("effect owner sheet became unavailable")
            updated = apply_effect_ops(sheet, [record.get("operation")])
            if not safe_write_json(path, updated):
                raise EffectsRuntimeError("expired effect could not be persisted")
        with effects_state_transaction() as current:
            for candidate in current.get("outbox", []) or []:
                if candidate.get("notificationId") == record.get("notificationId"):
                    candidate["status"] = "applied"


def _engine_expirations(sheets, now_scalar):
    """Remove plans for the owned timed effects the engine clock says are due.

    One ``advance time`` request over the party decides what ended (the
    engine's order and its ended_conditions record with the numbers each
    effect was giving). The removal itself goes through the outbox like any
    other expiry, so a crash between the decision and the write replays
    safely; the note text carries the engine's before/after numbers.
    """
    from core.nql import effects as nql_effects

    outcome = nql_effects.advance(sheets, now_scalar)
    if not outcome.ok:
        warning(
            "[Effects Engine] time advance left to the next turn: %s" % outcome.reason,
            category="effects_tracking",
        )
        return []
    plans = []
    for item in outcome.ended:
        effect = item.effect
        plans.append(
            {
                "owner": item.owner,
                "op": "remove",
                "effectId": effect.get("effectId"),
                "identity": effect_identity(effect),
                "name": effect.get("name"),
                "reason": "expired",
                "effect": deepcopy(effect),
                "text": nql_effects.ended_text(item, outcome.sheets.get(item.owner) or {}),
            }
        )
    return plans


def _legacy_rest_clears(rest_kind):
    """On a campaign whose effects conversion is refused or postponed, the typed
    rest kind clears the legacy tracker's rest-bound modifiers for the party
    (#855: never from rest words in update prose)."""
    from updates.process_effect_expirations import process_rest_effects

    party = safe_json_load("party_tracker.json") or {}
    names = list(party.get("partyMembers", []) or [])
    names.extend(
        npc.get("name") for npc in party.get("partyNPCs", []) or [] if isinstance(npc, dict)
    )
    for name in names:
        if isinstance(name, str) and name:
            process_rest_effects(name, rest_kind)


def process_effect_lifecycle(conversation_history=None, rest_kind=None):
    """Apply due expirations/rest clears and return one exactly-once DM note."""
    if not campaign_effects_migrated():
        if rest_kind in ("short_rest", "long_rest"):
            _legacy_rest_clears(rest_kind)
        return None
    history = conversation_history if isinstance(conversation_history, list) else []
    party = safe_json_load("party_tracker.json") or {}
    sheets, paths = _party_sheets(party)
    now_scalar = _world_scalar(party)
    plans = plan_expirations(sheets, now_scalar)
    # What helps a roll that the player still has to make lasts until it is made.
    from core.managers import checks_runtime

    plans.extend(_engine_expirations(checks_runtime.lasting_for_rolls(sheets, now_scalar, rest=bool(rest_kind)), now_scalar))
    if rest_kind in ("short_rest", "long_rest"):
        for owner, sheet in sheets.items():
            plans.extend(plan_rest_clears(owner, sheet, rest_kind))
    for plan in plans:
        if isinstance(plan, dict):
            plan["path"] = paths.get(plan.get("owner"))
    _queue_expiration_records(plans)
    _apply_outbox_records(paths)
    # CN: a caster who became incapacitated loses the spell; a record whose
    # effects all ended (expiry, rest) is cleared. Both queue through the outbox.
    from core.managers.concentration_runtime import sweep

    if sweep():
        _apply_outbox_records(paths)
    already_in_history = delivered_ids(history)
    state = load_effects_state()
    pending = [
        record
        for record in state.get("outbox", []) or []
        if record.get("status") == "applied"
        and record.get("notificationId") not in already_in_history
        and record.get("notificationId") not in state.get("deliveredNotifications", [])
    ]
    return build_message(pending)


def acknowledge_effect_notifications(conversation_history):
    """Acknowledge only notices proven durable in conversation history."""
    proven = delivered_ids(conversation_history)
    if not proven or not campaign_effects_migrated():
        return
    with effects_state_transaction() as state:
        delivered = state.setdefault("deliveredNotifications", [])
        for notice_id in sorted(proven):
            if notice_id not in delivered:
                delivered.append(notice_id)
        for record in state.get("outbox", []) or []:
            if record.get("notificationId") in proven:
                record["status"] = "delivered"
        # Delivered records cannot fire again: their effects are gone and a
        # restored older timeline brings its own manifest copy. Bound the live
        # manifest so long campaigns do not grow without limit.
        delivered_records = [
            record
            for record in state.get("outbox", []) or []
            if isinstance(record, dict) and record.get("status") == "delivered"
        ]
        retained_delivered = delivered_records[-200:]
        state["outbox"] = [
            record
            for record in state.get("outbox", []) or []
            if not isinstance(record, dict) or record.get("status") != "delivered"
        ] + retained_delivered
        state["deliveredNotifications"] = delivered[-1000:]
