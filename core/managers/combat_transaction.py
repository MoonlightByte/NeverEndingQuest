# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""Crash-recoverable persistence for deterministic combat turns.

The encounter file is the transaction journal.  A turn claim is persisted
before model work, resolved events are persisted before mechanical writes,
and every character/resource/effect write is absolute and replay-safe.  The
encounter receipt and cursor are committed last.

A player's answer to a DM roll request is an exchange of
``pendingTurn.playerExchanges``; when the game rolls it (#877, #1118) its
writers type ``rolledBy`` and ``rolledFaces`` beside the player's own words:
``mark_pending_game_roll`` for a DM-asked roll, ``write_weapon_attack`` for a
code-issued roll phase.
"""

from contextlib import contextmanager
from copy import deepcopy
import json
import logging
import os
import re
import threading
import time
import uuid

from utils.player_labels import combat_recovery_notice
from core.combat import (
    PersistedPrerollSource,
    apply_resolution,
    check_invariants,
    ensure_agentic_roll_reserve,
    recharge_at_turn_start,
    resolution_from_event,
)
from core.combat.resolver import settle_effect_zero_status
from core.combat.sleeper import (
    effect_states_unconscious,
    is_wake_effect,
    restore_woken_after,
    states_unconscious,
    wake_effect_id,
)
from core.effects.lifecycle import apply_effect_ops, enter_combat_effect, exit_combat_effect
from core.effects.effective import effective_sheet
from core.managers import fight_effect_release as release
from core.managers.combat_state import (
    CombatStateConflict,
    abandon_unstaged_turn,
    begin_turn,
    commit_turn,
    encounter_round,
    ensure_combat_state,
    normalize_npc_voice_intents,
    recovery_action,
    stage_turn_events,
    valid_pending_delivery,
    world_focus_pending,
    combat_provenance,
    combatant_by_id,
    join_as_hostile,
    left_by_resolution,
    normalize_status,
    participation_of,
    resolve_creature_controller,
    roster_companion_ids,
    roster_protects_join,
)
from utils.encoding_utils import safe_json_load, sanitize_dict, sanitize_text
from utils.file_operations import safe_write_json
from utils.path_transaction_lock import path_transaction_lock
from utils.state_transaction import (
    JsonSnapshot,
    ParticipantKind,
    StateTransactionCoordinator,
    TransactionBusyError,
)


_LOGGER = logging.getLogger(__name__)


class CombatTransactionError(RuntimeError):
    """The turn could not be safely persisted without risking state drift."""


class HeroYieldPending(CombatTransactionError):
    """A proposed surrender still needs the human player's decision."""


# S8: when a combat store on this thread last gave up on a holder.
_BUSY_NOTE = threading.local()


class CombatLeaseBusy(CombatTransactionError):
    """A combat participant is busy; retry without entering recovery mode."""

    retryable = True


def note_fence_busy():
    """S8: a store or a bounded take of the transition fence on this thread
    gave up on a holder past its bound. Later bounded takes on this thread
    within the bound get one try (fence_wait_seconds), so one holder costs a
    turn about 5 s, not 5 s for each step that meets it."""
    _BUSY_NOTE.at = time.monotonic()


def _store_gave_up():
    """S8: a combat store gave up on a holder past its bound. Note it on this
    thread, so a caller whose handler caught the error can keep its own wait
    for the same holder inside the same 5 s, and return the error to raise.
    Only a store that gives up notes it: a wait that later got the lock (a
    fenced completion step's 0.25 s slices) leaves no note (R9)."""
    note_fence_busy()
    return CombatLeaseBusy("Combat state is busy; retry the preserved action")


def fence_wait_seconds():
    """S8 R7: how long a bounded take of the transition fence on this thread
    may wait for a holder: one try (0 s) when a store or take on this thread
    gave up on a holder less than the bound ago, else the bound."""
    return 0.0 if combat_busy_since(0.0) else _COMBAT_WAIT_SECONDS


def combat_busy_since(started):
    """True when a combat store on this thread gave up on a holder after
    `started` (a time.monotonic() value) and less than the bound ago (S8)."""
    at = getattr(_BUSY_NOTE, "at", None)
    return at is not None and at >= started and time.monotonic() - at < _COMBAT_WAIT_SECONDS


class CombatPreconditionChanged(CombatTransactionError):
    """A staged turn was safely returned to intent resolution after drift."""

    retryable = True


class WorldFocusProofChanged(CombatPreconditionChanged):
    """The old world group no longer has complete pre-stage proof."""


# Fail-fast (S8), the owner's number: the longest a combat store waits for the
# module-transition fence and its own lock or leases together. Past it the
# store raises CombatLeaseBusy, which takes the existing combat pause.
_COMBAT_WAIT_SECONDS = 5.0


def _store_deadline(timeout_seconds):
    """S8: the one deadline a store's fence and lock share, so it never waits
    twice its bound. A store given no bound (None) gets _COMBAT_WAIT_SECONDS,
    read here at call time."""
    budget = _COMBAT_WAIT_SECONDS if timeout_seconds is None else timeout_seconds
    return time.monotonic() + max(0.0, float(budget))


def _time_left(deadline):
    return max(0.0, deadline - time.monotonic())


def _combat_coordinator(encounter_path, character_paths):
    paths = [encounter_path] + list((character_paths or {}).values())
    directories = [
        os.path.dirname(os.path.realpath(os.path.abspath(os.fspath(path))))
        for path in paths
    ]
    try:
        workspace_root = os.path.commonpath(directories)
    except ValueError as exc:
        raise CombatTransactionError(
            "Combat participants do not share a filesystem root"
        ) from exc
    return StateTransactionCoordinator(
        workspace_root=workspace_root,
        journal_root=".combat-lease-journals",
    )


def _combat_lease_participants(coordinator, encounter_path, character_paths):
    participants = [
        coordinator.lease_participant(encounter_path, ParticipantKind.ENCOUNTER)
    ]
    seen = {participants[0].canonical_path.replace("\\", "/").casefold()}
    for path in (character_paths or {}).values():
        participant = coordinator.lease_participant(path, ParticipantKind.CHARACTER)
        identity = participant.canonical_path.replace("\\", "/").casefold()
        if identity in seen:
            continue
        seen.add(identity)
        participants.append(participant)
    return participants


@contextmanager
def _combat_leases(
    encounter_path,
    character_paths,
    timeout_seconds,
    fence=None,
    note_busy=True,
):
    if fence is not None:
        # #202: a completion step waits in fenced slices; see completion_lease.
        started = time.monotonic()
        status_shown = False
        while True:
            _raise_if_completion_stopped(fence)
            entered = False
            try:
                with _combat_leases(
                    encounter_path,
                    character_paths,
                    _COMPLETION_LEASE_SLICE,
                    note_busy=False,
                ):
                    entered = True
                    yield
                return
            except CombatLeaseBusy:
                if entered:
                    raise
            status_shown = _show_completion_wait(started, status_shown)
    coordinator = _combat_coordinator(encounter_path, character_paths)
    participants = _combat_lease_participants(
        coordinator,
        encounter_path,
        character_paths,
    )
    try:
        with coordinator.ordered_leases(
            participants,
            timeout_seconds=timeout_seconds,
        ):
            yield
    except TransactionBusyError as exc:
        # A refused slice of a fenced step is not a store giving up (R9).
        busy = _store_gave_up() if note_busy else CombatLeaseBusy(
            "Combat state is busy; retry the preserved action"
        )
        raise busy from exc


def _json_fingerprint(value):
    try:
        return JsonSnapshot(True, value).digest
    except (TypeError, ValueError) as exc:
        raise CombatTransactionError(
            "Combat character state could not be fingerprinted"
        ) from exc


def _changed_field_projection(sheet, field_names):
    return {
        name: {
            "exists": name in sheet,
            "value": deepcopy(sheet.get(name)) if name in sheet else None,
        }
        for name in field_names
    }


def _character_fingerprints(
    character_paths,
    character_preconditions,
    character_postconditions,
):
    expected_names = set((character_paths or {}).keys())
    before = character_preconditions or {}
    after = character_postconditions or {}
    if any(not isinstance(name, str) or not name for name in expected_names):
        raise CombatTransactionError("Combat character roster names are invalid")
    if not expected_names.issubset(before) or not expected_names.issubset(after):
        raise CombatTransactionError(
            "Combat character fingerprints do not cover the canonical roster"
        )
    fingerprints = {}
    for name in sorted(expected_names):
        if not isinstance(before.get(name), dict) or not isinstance(
            after.get(name), dict
        ):
            raise CombatTransactionError(
                "Combat character fingerprint source is invalid"
            )
        changed_fields = sorted(
            field
            for field in set(before[name]).union(after[name])
            if before[name].get(field) != after[name].get(field)
            or (field in before[name]) != (field in after[name])
        )
        fingerprints[name] = {
            "before": _json_fingerprint(before[name]),
            "after": _json_fingerprint(after[name]),
            "changedFields": changed_fields,
            "changedBefore": _json_fingerprint(
                _changed_field_projection(before[name], changed_fields)
            ),
            "changedAfter": _json_fingerprint(
                _changed_field_projection(after[name], changed_fields)
            ),
        }
    return fingerprints


def _character_value_preconditions(
    character_paths,
    character_preconditions,
    character_postconditions,
):
    """Record only represented changed values for the typed combat route."""
    before = character_preconditions or {}
    after = character_postconditions or {}
    records = []
    mutation_index = 0
    for name in sorted((character_paths or {})):
        if not isinstance(before.get(name), dict) or not isinstance(after.get(name), dict):
            raise CombatTransactionError(
                "Combat value preconditions do not cover the canonical roster"
            )
        for field in sorted(set(before[name]).union(after[name])):
            before_exists = field in before[name]
            after_exists = field in after[name]
            before_value = deepcopy(before[name].get(field)) if before_exists else None
            after_value = deepcopy(after[name].get(field)) if after_exists else None
            if before_exists == after_exists and before_value == after_value:
                continue
            records.append(
                {
                    "mutationIndex": mutation_index,
                    "recordRef": str(character_paths[name]),
                    "ownerName": name,
                    "fieldPath": field,
                    "beforeExists": before_exists,
                    "beforeValue": before_value,
                    "afterExists": after_exists,
                    "afterValue": after_value,
                }
            )
            mutation_index += 1
    return records


def _value_at_record(character, record):
    exists = record["fieldPath"] in character
    value = deepcopy(character.get(record["fieldPath"])) if exists else None
    return exists, value


def _value_precondition_conflicts(records, characters):
    conflicts = []
    applied = []
    for record in records or []:
        character = characters.get(record.get("ownerName"))
        if not isinstance(character, dict):
            raise CombatTransactionError("Typed combat value owner is unavailable")
        current_exists, current_value = _value_at_record(character, record)
        before = (record.get("beforeExists"), record.get("beforeValue"))
        after = (record.get("afterExists"), record.get("afterValue"))
        current = (current_exists, current_value)
        if current == after:
            applied.append(record["mutationIndex"])
        elif current != before:
            conflicts.append(
                {
                    "recordRef": record["recordRef"],
                    "fieldPath": record["fieldPath"],
                    "beforeValue": deepcopy(record.get("beforeValue")),
                    "afterValue": deepcopy(record.get("afterValue")),
                    "currentValue": current_value,
                }
            )
    return conflicts, applied


def enter_recovery_conflict(encounter, pending, conflicts, applied_subset):
    """Persist the deterministic neither-before-nor-after recovery route."""
    state = ensure_combat_state(encounter)
    atom_id = "combat-atom:%s:0" % pending.get("turnId")
    state["recoveryConflict"] = {
        "conflictId": "combat-conflict:%s" % pending.get("turnId"),
        "parentTurnId": str(pending.get("turnId")),
        "atomId": atom_id,
        "appliedMutationIndexes": sorted(set(applied_subset)),
        "conflicts": deepcopy(conflicts),
        "status": "pending",
        "playerMessage": combat_recovery_notice(),
    }
    pending["stage"] = "recovery_conflict"
    atoms = pending.get("atoms")
    if not isinstance(atoms, list) or not atoms:
        atoms = [{
            "atomId": atom_id,
            "parentTurnId": str(pending.get("turnId")),
            "sequence": 0,
            "kind": "mechanical_resolution",
            "actorId": (pending.get("actorIds") or ["combat-clock"])[0],
            "status": "recovery_conflict",
            "rollIds": [],
            "eventIds": [str(event.get("eventId")) for event in pending.get("events", [])],
            "appliedMutationIndexes": sorted(set(applied_subset)),
            "receiptCommitted": False,
            "mutations": [],
        }]
        pending["atoms"] = atoms
    atoms[0]["status"] = "recovery_conflict"
    atoms[0]["appliedMutationIndexes"] = sorted(set(applied_subset))
    state["phase"] = "recovery_required"
    state["pauseReason"] = "combat_value_conflict"
    return state["recoveryConflict"]


def _validate_character_fingerprints(pending, characters, character_paths):
    fingerprints = pending.get("characterPreconditions")
    if fingerprints is None:
        # Backward compatibility for a turn staged by an older release. Its
        # absolute event values retain the prior crash-replay behavior.
        return True
    expected_names = set((character_paths or {}).keys())
    if not isinstance(fingerprints, dict) or set(fingerprints) != expected_names:
        raise CombatTransactionError(
            "Staged combat character fingerprints are invalid"
        )
    for name in expected_names:
        record = fingerprints.get(name)
        if not isinstance(record, dict) or set(record) != {
            "before",
            "after",
            "changedFields",
            "changedBefore",
            "changedAfter",
        }:
            raise CombatTransactionError(
                "Staged combat character fingerprint record is invalid"
            )
        changed_fields = record.get("changedFields")
        if (
            not isinstance(changed_fields, list)
            or changed_fields != sorted(set(changed_fields))
            or any(not isinstance(field, str) for field in changed_fields)
        ):
            raise CombatTransactionError(
                "Staged combat changed-field fingerprint is invalid"
            )
        allowed = {
            record.get("before"),
            record.get("after"),
            record.get("changedBefore"),
            record.get("changedAfter"),
        }
        if any(
            not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
            for value in allowed
        ):
            raise CombatTransactionError(
                "Staged combat character fingerprint is invalid"
            )
        current = _json_fingerprint(characters[name])
        if current in {record["before"], record["after"]}:
            continue
        # A process may die after writing this character but before committing
        # the encounter. A later unrelated transaction can then alter another
        # top-level field. Only an exact match for the fields combat changed
        # proves the combat post-image was already applied; an empty/no-op
        # projection cannot prove that and deliberately pauses instead.
        if (
            changed_fields
            and record["changedBefore"] != record["changedAfter"]
            and _json_fingerprint(
                _changed_field_projection(characters[name], changed_fields)
            )
            == record["changedAfter"]
        ):
            continue
        return False
    return True


def _return_stale_turn_to_intent(encounter, characters):
    state = ensure_combat_state(encounter)
    pending = state.get("pendingTurn")
    if not isinstance(pending, dict):
        raise CombatTransactionError("The stale combat turn is no longer pending")
    for name, character in characters.items():
        _project_character_effect_stats(encounter, name, character)
    pending["stage"] = "intent_pending"
    pending["events"] = []
    pending["retryReason"] = "character_state_changed"
    attack = pending.get("weaponAttack")
    if isinstance(attack, dict) and attack.get("boundRequest") is True:
        attack["needsChoice"] = True
    else:
        # Item 3: a returned turn goes back to the model with its exchanges.
        pending.pop("weaponAttack", None)
    pending.pop("characterPreconditions", None)
    state["phase"] = "resolving_turn"
    state.pop("pauseReason", None)


# #202: a completion lease waits in short slices so a Load, Reset or exit
# between them ends the wait; there is no deadline (D-214).
_COMPLETION_LEASE_SLICE = 0.25
_COMPLETION_LEASE_STATUS_AFTER = 1.0


def _raise_if_completion_stopped(fence):
    from core.combat.invocation import InvocationSupersededError, fence_reason_since
    from utils.transient_filesystem import raise_if_save_stopped

    reason = fence_reason_since(fence)
    if reason is not None:
        raise InvocationSupersededError("Combat completion stopped by %s" % reason)
    raise_if_save_stopped()


def _show_completion_wait(started, status_shown):
    """Show the existing wrap-up line once a completion has waited a while."""
    if not status_shown and time.monotonic() - started >= _COMPLETION_LEASE_STATUS_AFTER:
        from core.managers.status_manager import status_wrapping_up_combat

        status_wrapping_up_combat()
        return True
    return status_shown


@contextmanager
def completion_lease(encounter_path, timeout_seconds=None, fence=None):
    """Serialize and persist one idempotent combat-completion step.

    The caller performs one external side effect, records its receipt in
    ``combatState.completion``, and exits the context. If the side effect
    raises, no receipt is written and reconnect can safely retry it. Lock
    ordering is combat lease before module-refresh lock; callers must never
    acquire these in the reverse order.

    With no ``timeout_seconds`` the lease waits for another holder without a
    deadline (#202). ``fence`` is the ``fence_mark()`` taken once when the
    completion began: a Load, Reset or exit recorded after it, or a read-only
    save stop, raises before each attempt, so no receipt lands after one. The
    lock is re-entrant on its thread, so a waiter never waits on itself.
    """
    if timeout_seconds is not None:
        with path_transaction_lock(
            encounter_path,
            suffix=".combat.lock",
            timeout_seconds=timeout_seconds,
        ) as acquired:
            if acquired is None:
                raise _store_gave_up()
            encounter = _load_object(encounter_path, "encounter")
            ensure_combat_state(encounter)
            yield encounter
            _write_object(encounter_path, encounter, "combat completion receipt")
        return

    if fence is None:
        from core.combat.invocation import fence_mark

        fence = fence_mark()
    started = time.monotonic()
    status_shown = False
    while True:
        _raise_if_completion_stopped(fence)
        with path_transaction_lock(
            encounter_path,
            suffix=".combat.lock",
            timeout_seconds=_COMPLETION_LEASE_SLICE,
        ) as acquired:
            if acquired is not None:
                encounter = _load_object(encounter_path, "encounter")
                ensure_combat_state(encounter)
                yield encounter
                _write_object(encounter_path, encounter, "combat completion receipt")
                return
        status_shown = _show_completion_wait(started, status_shown)


def _load_object(path, label):
    value = safe_json_load(path)
    if not isinstance(value, dict):
        raise CombatTransactionError("Could not load %s from %s" % (label, path))
    return value


def _write_object(path, value, label):
    if not safe_write_json(path, value):
        raise CombatTransactionError("Could not persist %s to %s" % (label, path))


@contextmanager
def _invocation_commit_authority(invocation_claim, deadline=None):
    """Fence one mutation against concurrent Load/Reset supersession.

    S8: the fence waits until ``deadline`` (the store's _store_deadline; None
    is a fresh _COMBAT_WAIT_SECONDS) and then raises CombatLeaseBusy; the
    store's lock gets what is left of the same deadline."""
    if invocation_claim is None:
        yield
        return
    from core.combat.invocation import invocation_is_current
    from core.managers.campaign_manager import _party_module_transition_lock

    if deadline is None:
        deadline = _store_deadline(None)
    with _party_module_transition_lock(timeout_seconds=_time_left(deadline)) as acquired:
        if acquired is None:
            raise _store_gave_up()
        if not invocation_is_current(invocation_claim):
            raise CombatPreconditionChanged(
                "The combat invocation was superseded before mutation"
            )
        yield


def _project_character_effect_stats(encounter, name, character):
    """Refresh the encounter's character cache from an effective sheet."""
    rendered = effective_sheet(character)
    for creature in encounter.get("creatures", []) or []:
        if (
            not isinstance(creature, dict)
            or creature.get("type") not in ("player", "npc")
            or creature.get("name") != name
        ):
            continue
        for sheet_field, encounter_field in (
            ("hitPoints", "currentHitPoints"),
            ("maxHitPoints", "maxHitPoints"),
            ("armorClass", "armorClass"),
        ):
            value = rendered.get(sheet_field)
            if isinstance(value, (int, float)):
                creature[encounter_field] = int(value)


def _initial_intent_dependencies(encounter, actor_ids):
    state = ensure_combat_state(encounter)
    dependencies = []
    for actor_id in actor_ids or []:
        dependencies.append({
            "recordRef": "encounter:%s" % encounter.get("encounterId"),
            "fieldPath": "combatState.controllers.%s" % actor_id,
            "value": deepcopy((state.get("controllers") or {}).get(actor_id)),
        })
    return dependencies


def _freeze_typed_resolution(encounter, pending, events, value_preconditions, scored_dependencies=None):
    """Persist the accepted intent/roll/dependency/atom image exactly once."""
    event = events[0] if events else {}
    intent = event.get("intent") or {}
    outcome = event.get("outcome") or {}
    actor_id = str(event.get("actorId") or (pending.get("actorIds") or [""])[0])
    state = ensure_combat_state(encounter)
    scene_revision = int((encounter.get("sceneFacts") or {}).get("revision", 0))
    target_ids = []
    if intent.get("targetId"):
        target_ids.append(str(intent["targetId"]))
    for target in outcome.get("targets") or []:
        target_id = target.get("combatantId") if isinstance(target, dict) else None
        if target_id and str(target_id) not in target_ids:
            target_ids.append(str(target_id))
    dependencies = list(pending.get("intentDependencies") or [])
    if scored_dependencies is not None:
        dependencies.extend(scored_dependencies)
    elif outcome.get("targetAC") is not None:
        scored_target = _scored_outcome_target_id(outcome)
        if scored_target is not None:
            dependencies.append(_ac_dependency(encounter, scored_target, outcome["targetAC"]))
    for record in value_preconditions or []:
        dependencies.append({
            "recordRef": str(record.get("recordRef")),
            "fieldPath": str(record.get("fieldPath")),
            "value": deepcopy(record.get("beforeValue")),
        })
    roll_topology = []
    for index, roll in enumerate(event.get("rolls") or []):
        if not isinstance(roll, dict):
            continue
        purpose = str(roll.get("purpose") or "other")
        kind = purpose if purpose in {"attack", "damage", "check", "save", "initiative"} else "other"
        roll_topology.append({
            "rollId": "roll:%s:%s" % (event.get("eventId"), index),
            "kind": kind,
            "purpose": purpose,
            "actorId": actor_id,
            "controllerId": str(resolve_creature_controller(
                combatant_by_id(encounter, actor_id), state
            )),
            "die": str(roll.get("die") or ""),
            "modifierSourcePath": None,
            "dcSourcePath": None,
            "status": "persisted",
            "result": roll.get("value") if isinstance(roll.get("value"), int) else None,
        })
    pending["acceptedResolution"] = {
        "resolutionId": "resolution:%s" % pending.get("turnId"),
        "actorId": actor_id,
        "controllerRevision": int(
            ((state.get("controllers") or {}).get(actor_id) or {}).get("revision", 0)
        ),
        "actionKind": str(intent.get("action") or outcome.get("kind") or "other"),
        "capabilityRef": str(intent.get("ability")) if intent.get("ability") else None,
        "mode": str(intent.get("mode")) if intent.get("mode") else None,
        "targetIds": target_ids,
        "semanticPurpose": str(intent.get("description") or intent.get("action") or "resolve combat action"),
        "rulingKind": (
            str(intent.get("rulingKind"))
            if intent.get("rulingKind") in {"supported", "primitive", "improvised"}
            else "supported"
        ),
        "difficultyBand": str(intent.get("difficultyBand")) if intent.get("difficultyBand") else None,
        "successMeaning": str(intent.get("successMeaning") or "apply the accepted event outcome"),
        "failureMeaning": str(intent.get("failureMeaning") or "apply the accepted event outcome"),
        "continuationKind": "commit_atoms_then_deliver",
        "continuationAtomIndex": 0,
        "frozenAtCombatRevision": int(state.get("revision", 0)),
        "frozenAtSceneRevision": scene_revision,
        "rollTopology": roll_topology,
        "dependencyValues": dependencies,
    }
    mutations = [
        {
            "mutationIndex": int(record["mutationIndex"]),
            "recordRef": str(record["recordRef"]),
            "fieldPath": str(record["fieldPath"]),
            "beforeValue": deepcopy(record.get("beforeValue")),
            "afterValue": deepcopy(record.get("afterValue")),
            "applyOrder": int(record["mutationIndex"]),
        }
        for record in value_preconditions or []
    ]
    pending["atoms"] = []
    for sequence, staged_event in enumerate(events or []):
        pending["atoms"].append({
            "atomId": "combat-atom:%s:%s" % (pending.get("turnId"), sequence),
            "parentTurnId": str(pending.get("turnId")),
            "sequence": sequence,
            "kind": str((staged_event.get("outcome") or {}).get("kind") or "mechanical_resolution"),
            "actorId": str(staged_event.get("actorId") or "combat-clock"),
            "status": "staged",
            "rollIds": [item["rollId"] for item in roll_topology] if sequence == 0 else [],
            "eventIds": [str(staged_event.get("eventId"))],
            "appliedMutationIndexes": [],
            "receiptCommitted": False,
            "mutations": mutations if sequence == 0 else [],
        })
    pending["atomCursor"] = 0
    invocation = pending.get("invocation")
    if isinstance(invocation, dict):
        invocation["status"] = "accepted"


def _scored_outcome_target_id(outcome):
    """Get the resolved target of an AC score, including a miss."""
    targets = outcome.get("targets")
    if not isinstance(targets, list) or len(targets) != 1 or not isinstance(targets[0], dict):
        return None
    target_id = targets[0].get("combatantId")
    return target_id if isinstance(target_id, str) and target_id.strip() else None


def _scored_target_acs(events, include_bonus=True):
    for event in events:
        actions = (event, event.get("bonusAction") or {}) if include_bonus else (event,)
        for action in actions:
            outcome = action.get("outcome") or {}
            if outcome.get("targetAC") is not None:
                yield _scored_outcome_target_id(outcome), outcome["targetAC"]


def _read_combat_record(path):
    try:
        with open(path, encoding="utf-8") as source:
            record = json.load(source)
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def _target_records(encounter, characters, target_id):
    if target_id is None:
        return None
    targets = [creature for creature in (encounter or {}).get("creatures", []) or []
               if isinstance(creature, dict) and sanitize_text(creature.get("combatantId")) == target_id]
    if len(targets) != 1:
        return None
    target = targets[0]
    sheet = None
    if target.get("type") in ("player", "npc"):
        sheet = characters.get(sanitize_text(target.get("name")))
        if not isinstance(sheet, dict):
            return None
    return {"encounter": target, "character": sheet}


def _scored_target_ac(records):
    """Use the resolver's AC read only with a proved numeric source."""
    from core.combat.resolver import _combatant_ac

    if records is None:
        return None
    target, sheet = records["encounter"], records["character"]
    if sheet is not None:
        base_ac = sheet.get("armorClass")
    else:
        base = target.get("effectBaseStats") or {}
        base_ac = base.get("armorClass", target.get("armorClass"))
    if type(base_ac) not in (int, float):
        return None
    characters = {target.get("name"): sheet} if sheet is not None else {}
    return _combatant_ac(None, characters, target)


def _same_typed_value(before, current):
    """Preserve field types as well as values (for example, int versus bool)."""
    if type(before) is not type(current):
        return False
    if isinstance(before, dict):
        return before.keys() == current.keys() and all(
            _same_typed_value(value, current[key]) for key, value in before.items()
        )
    if isinstance(before, list):
        return len(before) == len(current) and all(
            _same_typed_value(left, right) for left, right in zip(before, current)
        )
    return before == current


def capture_target_records(encounter_path, encounter, characters, character_paths):
    """Copy durable target records before walking, and bind them to the scoring input."""
    if character_paths is None or combat_provenance(encounter) != "typed":
        return None
    durable_encounter = _read_combat_record(encounter_path)
    durable_characters = {name: _read_combat_record(path) for name, path in character_paths.items()}
    captured = {}
    for creature in encounter.get("creatures", []):
        target_id = creature.get("combatantId")
        source = _target_records(encounter, characters, target_id)
        durable = _target_records(durable_encounter, durable_characters, target_id)
        if durable is not None and _same_typed_value(sanitize_dict(durable), source):
            captured[target_id] = deepcopy(durable)
    return captured


def scored_target_ac_baselines(captured, events):
    """Select the pre-walk baselines for the targets actually scored."""
    if captured is None:
        return None
    baselines = {}
    for target_id in dict.fromkeys(target_id for target_id, _ac in _scored_target_acs(events)):
        records = captured.get(target_id)
        ac = _scored_target_ac(sanitize_dict(records))
        baselines[target_id] = {"effectiveAC": ac, "records": records} if ac is not None else None
    return baselines


def _ac_dependency(encounter, target_id, value):
    return {
        "recordRef": "encounter:%s" % encounter.get("encounterId"),
        "fieldPath": "creatures.%s.armorClass" % target_id if target_id else "creatures.armorClass",
        "value": value,
    }


def _typed_dependency_conflicts(encounter, characters, pending, events, target_ac_baselines=None,
                                durable_records=None, *, check_resources=True):
    """Compare represented mechanics inputs without relying on revision bumps."""
    from core.combat.resolver import _resource_snapshot

    state = ensure_combat_state(encounter)
    conflicts = []
    for dependency in pending.get("intentDependencies") or []:
        field_path = str(dependency.get("fieldPath") or "")
        prefix = "combatState.controllers."
        if field_path.startswith(prefix):
            actor_id = field_path[len(prefix):]
            current = deepcopy((state.get("controllers") or {}).get(actor_id))
            if current != dependency.get("value"):
                conflicts.append({
                    "recordRef": dependency.get("recordRef"),
                    "fieldPath": field_path,
                    "beforeValue": deepcopy(dependency.get("value")),
                    "currentValue": current,
                })
    # Direct callers without scoring inputs retain the old primary-event check.
    scored_targets = _scored_target_acs(events or [], include_bonus=target_ac_baselines is not None)
    if target_ac_baselines is not None:
        # The event AC may reflect an earlier write inside the scoring walk.
        scored_targets = ((target_id, None)
                          for target_id in dict.fromkeys(target_id for target_id, _ac in scored_targets))
    for target_id, before_ac in scored_targets:
        current = _target_records(encounter, characters, target_id)
        current_ac = _scored_target_ac(current)
        if target_ac_baselines is None:
            if current_ac == before_ac:
                continue
        else:
            before = target_ac_baselines.get(target_id)
            durable = _target_records(*durable_records, target_id)
            if (before is not None and current_ac is not None
                    and _same_typed_value(before["records"], durable)):
                continue
            before_ac = before["effectiveAC"] if before is not None else None
        dependency = _ac_dependency(encounter, target_id, before_ac)
        if before_ac is not None and before_ac == current_ac:
            dependency["fieldPath"] = "creatures.%s" % target_id
        conflicts.append({
            "recordRef": dependency["recordRef"],
            "fieldPath": dependency["fieldPath"],
            "beforeValue": before_ac,
            "currentValue": current_ac,
        })
    for event in (events or []) if check_resources else []:
        for resource in event.get("resources") or []:
            if not isinstance(resource, dict):
                continue
            sheet = characters.get(resource.get("owner"))
            snapshot = _resource_snapshot(
                sheet,
                resource.get("kind"),
                resource.get("name"),
            ) if isinstance(sheet, dict) else None
            current_value = snapshot[0] if snapshot is not None else None
            if current_value != resource.get("before"):
                conflicts.append({
                    "recordRef": "character:%s" % resource.get("owner"),
                    "fieldPath": "resource.%s.%s" % (
                        resource.get("kind"), resource.get("name")
                    ),
                    "beforeValue": resource.get("before"),
                    "currentValue": current_value,
                })
    return conflicts


def _player_text(value):
    return str(value or "").strip()


def _require_active_typed_encounter(encounter, state):
    if combat_provenance(encounter) != "typed":
        return
    activation = state.get("activation")
    if (
        not isinstance(activation, dict)
        or activation.get("status") != "active"
        or not activation.get("trackerActivated")
    ):
        raise CombatPreconditionChanged(
            "Typed combat activation changed before mutation"
        )


def mark_encounter_awaiting_actor(
    encounter_path,
    timeout_seconds=None,
    invocation_claim=None,
):
    """Publish the ready phase from the latest authoritative encounter image."""
    deadline = _store_deadline(timeout_seconds)
    with _invocation_commit_authority(invocation_claim, deadline), path_transaction_lock(
        encounter_path,
        suffix=".combat.lock",
        timeout_seconds=_time_left(deadline),
    ) as acquired:
        if acquired is None:
            raise _store_gave_up()
        encounter = _load_object(encounter_path, "encounter")
        state = ensure_combat_state(encounter)
        _require_active_typed_encounter(encounter, state)
        if state.get("phase") == "initializing":
            state["phase"] = "awaiting_actor"
            _write_object(encounter_path, encounter, "combat ready phase")
        return deepcopy(encounter)


def store_agentic_preroll_cache(
    encounter_path,
    preroll_cache,
    timeout_seconds=None,
    invocation_claim=None,
):
    """Persist only the typed preroll cache against the latest encounter image."""
    deadline = _store_deadline(timeout_seconds)
    with _invocation_commit_authority(invocation_claim, deadline), path_transaction_lock(
        encounter_path,
        suffix=".combat.lock",
        timeout_seconds=_time_left(deadline),
    ) as acquired:
        if acquired is None:
            raise _store_gave_up()
        encounter = _load_object(encounter_path, "encounter")
        state = ensure_combat_state(encounter)
        _require_active_typed_encounter(encounter, state)
        encounter["preroll_cache"] = deepcopy(preroll_cache)
        _write_object(encounter_path, encounter, "agentic preroll cache")
        return deepcopy(encounter)


def take_opening_action(encounter_path, timeout_seconds=5.0):
    """Offer the player's declared first action once, during round one.

    It is marked offered on the encounter before it is returned, so a resume
    never offers it again. None when there is none, it was offered, the
    encounter predates the field, a DM request is waiting for the player, or
    the encounter is busy. An unoffered declaration expires after round one.
    """
    with path_transaction_lock(
        encounter_path,
        suffix=".combat.lock",
        timeout_seconds=timeout_seconds,
    ) as acquired:
        if acquired is None:
            return None
        encounter = safe_json_load(encounter_path)
        if not isinstance(encounter, dict):
            return None
        text = encounter.get("openingAction")
        if (
            not isinstance(text, str)
            or not text.strip()
            or encounter.get("openingActionOffered") is not False
            or encounter_round(encounter) != 1
        ):
            return None
        pending = (encounter.get("combatState") or {}).get("pendingTurn")
        exchanges = live_exchanges(pending)
        if exchanges and exchanges[-1].get("dmRequest"):
            return None
        encounter["openingActionOffered"] = True
        # #2147: the player's answer to this offer is not in yet; the claim
        # that records it keeps the offered text beside a typed answer.
        encounter["openingActionAnswered"] = False
        try:
            _write_object(encounter_path, encounter, "opening action offer")
        except CombatTransactionError as exc:
            # Optional: a failed mark never ends the turn; the player is asked
            # for their action as before, and a later window may offer it.
            _LOGGER.warning("opening action not offered: %s", exc)
            return None
        return text.strip()


def repair_combat_second_wind_pools(
    encounter_path, encounter, actor_ids, character_paths, invocation_claim=None
):
    """Initialize missing pools on owned sheets before a fresh turn claim."""
    from core.combat.bonus_actions import repair_missing_second_wind_pool

    if not character_paths:
        return
    candidates = {}
    for actor_id in actor_ids:
        actor = combatant_by_id(encounter, actor_id)
        name = (actor or {}).get("name")
        path = character_paths.get(name)
        if path and repair_missing_second_wind_pool(safe_json_load(path)):
            candidates[name] = path
    if not candidates:
        return

    deadline = _store_deadline(5.0)
    with _invocation_commit_authority(invocation_claim, deadline), _combat_leases(
        encounter_path, candidates, timeout_seconds=_time_left(deadline)
    ):
        live = _load_object(encounter_path, "encounter")
        state = ensure_combat_state(live)
        if (
            state.get("revision") != (encounter.get("combatState") or {}).get("revision")
            or state.get("pendingTurn") is not None
            or state.get("pendingDelivery") is not None
        ):
            return
        for path in candidates.values():
            sheet = _load_object(path, "combat character")
            if repair_missing_second_wind_pool(sheet):
                _write_object(path, sheet, "combat character")


def claim_turn(
    encounter_path,
    actor_ids,
    turn_id=None,
    player_input=None,
    timeout_seconds=5.0,
    invocation_claim=None,
):
    """Persist a turn claim before requesting or resolving any intent."""
    deadline = _store_deadline(timeout_seconds)
    with _invocation_commit_authority(invocation_claim, deadline), path_transaction_lock(
        encounter_path,
        suffix=".combat.lock",
        timeout_seconds=_time_left(deadline),
    ) as acquired:
        if acquired is None:
            raise _store_gave_up()
        encounter = _load_object(encounter_path, "encounter")
        state = ensure_combat_state(encounter)
        pending = begin_turn(
            encounter,
            actor_ids,
            turn_id=turn_id,
            expected_revision=state["revision"],
        )
        if combat_provenance(encounter) == "typed":
            claim = invocation_claim
            pending["invocation"] = {
                "logicalInvocationId": str(
                    getattr(claim, "logical_invocation_id", None)
                    or "combat-invocation:%s" % uuid.uuid4().hex
                ),
                "attemptId": str(
                    getattr(claim, "attempt_id", None)
                    or "combat-attempt:%s" % uuid.uuid4().hex
                ),
                "generation": int(getattr(claim, "generation", 0) or 0),
                "callsite": "T096",
                "encounterId": str(encounter.get("encounterId")),
                "turnId": str(pending.get("turnId")),
                "windowId": "combat-window:%s" % pending.get("turnId"),
                "expectedCombatRevision": int(state.get("revision", 0)),
                "expectedSceneRevision": int(
                    (encounter.get("sceneFacts") or {}).get("revision", 0)
                ),
                "authorizedTransition": "intent_to_resolution",
                "status": "running",
                "supersededReason": None,
            }
            pending["intentDependencies"] = _initial_intent_dependencies(
                encounter, actor_ids
            )
        initial_input = _player_text(player_input)
        if initial_input:
            first_exchange = {"playerInput": initial_input}
            # #2147: the first answer after the declared action was offered
            # back (take_opening_action). A typed answer other than the offer
            # keeps the offered text, so T096 reads the answer against it. A
            # save from before the flag (no key) never adds it.
            if encounter.get("openingActionAnswered") is False:
                encounter["openingActionAnswered"] = True
                offered = _player_text(encounter.get("openingAction"))
                if offered and offered != initial_input:
                    first_exchange["offeredAction"] = offered
            pending["playerExchanges"] = [first_exchange]
        state.pop("pauseReason", None)
        if state.get("pipelineMode") == "agentic":
            ensure_agentic_roll_reserve(encounter, actor_ids)
            if "rechargeRolls" not in pending:
                # MS-b: recharge d6 per spent ability at the start of the
                # actor's turn, drawn from the persisted reserve and journaled
                # on the claim; the cursor advances so resolution never
                # reuses the face. A recovered claim keeps its draws.
                rolls = PersistedPrerollSource(
                    (encounter.get("preroll_cache") or {}).get("rolls", ""), encounter
                )
                pending["rechargeRolls"] = recharge_at_turn_start(encounter, actor_ids, rolls)
                if pending["rechargeRolls"]:
                    encounter.setdefault("preroll_cache", {})["consumed"] = deepcopy(
                        rolls.consumption()
                    )
        _write_object(encounter_path, encounter, "turn claim")
        return deepcopy(encounter), deepcopy(pending)


def _answer_exchange(rendered, spoken=None, rider_answers=None):
    """A new answer exchange; #1666's rider fields only when there are any."""
    exchange = {"playerInput": rendered}
    if isinstance(spoken, str) and spoken.strip():
        exchange["spokenInput"] = _player_text(spoken)
    if rider_answers:
        exchange["riderAnswers"] = deepcopy(rider_answers)
    return exchange


def append_pending_player_input(
    encounter_path,
    turn_id,
    player_input,
    timeout_seconds=5.0,
    spoken=None,
    rider_answers=None,
    invocation_claim=None,
    expected_ask=None,
    verified_faces=None,
):
    """Durably add one clarification/roll to an unresolved player turn.
    #1666: a split rider answer stores the main faces as ``player_input``, the
    player's whole line as ``spoken`` and the rider's dice as ``rider_answers``;
    T096 reads only ``playerInput``. #2399: ``expected_ask`` (ask_occurrence of
    the turn the line was read against) writes nothing once the live chain has
    moved; ``invocation_claim`` fences the write against Load/Reset. True when
    the line is stored."""
    rendered = _player_text(player_input)
    if not rendered:
        return False
    deadline = _store_deadline(timeout_seconds)
    with _invocation_commit_authority(invocation_claim, deadline), path_transaction_lock(
        encounter_path,
        suffix=".combat.lock",
        timeout_seconds=_time_left(deadline),
    ) as acquired:
        if acquired is None:
            raise _store_gave_up()
        encounter = _load_object(encounter_path, "encounter")
        state = ensure_combat_state(encounter)
        pending = state.get("pendingTurn")
        if not isinstance(pending, dict) or pending.get("turnId") != turn_id:
            raise CombatTransactionError("The pending player turn changed")
        if pending.get("stage") != "intent_pending":
            raise CombatTransactionError("The pending player turn is already staged")
        if expected_ask is not None and ask_occurrence(pending) != expected_ask:
            return False
        exchanges = pending.get("playerExchanges")
        if not isinstance(exchanges, list):
            exchanges = []
        exchanges = [item for item in exchanges if isinstance(item, dict)]
        # A retried line is not appended twice; an answer to a new DM
        # request is always its own exchange, even when its text repeats (#1118).
        if (not exchanges or exchanges[-1].get("dmRequest") or exchanges[-1].get("withdrawn") is True
                or rendered not in (exchanges[-1].get("playerInput"), exchanges[-1].get("spokenInput"))):
            exchanges.append(_answer_exchange(rendered, spoken, rider_answers))
            if verified_faces:
                exchanges[-1]["verifiedWeaponFaces"] = deepcopy(verified_faces)
        pending["playerExchanges"] = exchanges
        _write_object(encounter_path, encounter, "pending player clarification")
        return True


def mark_pending_game_roll(
    encounter_path,
    turn_id,
    player_input,
    faces,
    timeout_seconds=None,
    spoken=None,
    rider_answers=None,
    invocation_claim=None,
    expected_ask=None,
):
    """#1118: the writer of the game's roll for an open typed roll
    request: ``rolledBy`` "game" and the faces per die term, beside the
    player's own line (never a sentence written for them). Under one hold of
    the combat lock it does exactly one thing and returns which:
    "appended" when the last exchange is the DM's request (the line answers
    it), "marked" when the last exchange is this line with no roll yet (the
    line was appended by append_pending_player_input), or None (a resumed
    turn re-reading its own line: nothing is written). #2399: with
    ``expected_ask`` (ask_occurrence of the turn the dice were drawn for; for
    "marked", with the line after the ask) it is also None once the live chain
    has moved; ``invocation_claim`` fences the write against Load/Reset."""
    rendered = _player_text(player_input)
    deadline = _store_deadline(timeout_seconds)
    with _invocation_commit_authority(invocation_claim, deadline), path_transaction_lock(
        encounter_path,
        suffix=".combat.lock",
        timeout_seconds=_time_left(deadline),
    ) as acquired:
        if acquired is None:
            raise _store_gave_up()
        encounter = _load_object(encounter_path, "encounter")
        state = ensure_combat_state(encounter)
        pending = state.get("pendingTurn")
        if not isinstance(pending, dict) or pending.get("turnId") != turn_id:
            raise CombatTransactionError("The pending player turn changed")
        if pending.get("stage") != "intent_pending":
            raise CombatTransactionError("The pending player turn is already staged")
        exchanges = pending.get("playerExchanges")
        exchanges = [item for item in exchanges if isinstance(item, dict)] if isinstance(exchanges, list) else []
        last = exchanges[-1] if exchanges and exchanges[-1].get("withdrawn") is not True else None
        if expected_ask is not None and ask_occurrence(
            pending, answered=not (last is not None and last.get("dmRequest"))
        ) != expected_ask:
            return None
        if last is not None and last.get("dmRequest"):
            exchanges.append(dict(_answer_exchange(rendered, spoken, rider_answers),
                                  rolledBy="game", rolledFaces=deepcopy(faces)))
            branch = "appended"
        elif last is not None and _player_text(last.get("playerInput")) == rendered and "rolledBy" not in last:
            last["rolledBy"] = "game"
            last["rolledFaces"] = deepcopy(faces)
            branch = "marked"
        else:
            return None
        pending["playerExchanges"] = exchanges
        _write_object(encounter_path, encounter, "pending game roll")
        return branch


def mark_rider_reask(encounter_path, turn_id, timeout_seconds=None, invocation_claim=None, expected_ask=None):
    """#1666: an answer to the open rider ask could not be read and the player
    was asked again; the next unread answer is not asked again. #2399: True
    when marked; with ``expected_ask`` nothing is written once the live chain
    has moved, and ``invocation_claim`` fences the write against Load/Reset."""
    deadline = _store_deadline(timeout_seconds)
    with _invocation_commit_authority(invocation_claim, deadline), path_transaction_lock(
        encounter_path,
        suffix=".combat.lock",
        timeout_seconds=_time_left(deadline),
    ) as acquired:
        if acquired is None:
            raise _store_gave_up()
        encounter = _load_object(encounter_path, "encounter")
        pending = ensure_combat_state(encounter).get("pendingTurn")
        if not isinstance(pending, dict) or pending.get("turnId") != turn_id:
            raise CombatTransactionError("The pending player turn changed")
        if expected_ask is not None and ask_occurrence(pending) != expected_ask:
            return False
        exchanges = live_exchanges(pending)
        if exchanges and exchanges[-1].get("dmRequest"):
            exchanges[-1]["riderReasked"] = True
            _write_object(encounter_path, encounter, "rider re-ask")
            return True
        return False


def _check_pending_attack_snapshot(pending, expected):
    if expected is not None and any(
        pending.get(field) != expected.get(field)
        for field in ("turnId", "stage", "baseRevision", "actorIds", "playerExchanges", "weaponAttack")
    ):
        raise CombatPreconditionChanged("The pending player attack changed")


def keep_retry_faces(encounter_path, expected, faces, invocation_claim, character_paths):
    """Save only a checked answer, never effects or spending from the refused plan."""
    from core.managers.combat_orchestrator import _checked_retry_faces

    answer = expected["playerExchanges"][-1]
    exchanges = live_exchanges(expected)
    if (expected.get("stage") != "intent_pending" or answer.get("dmRequest") or answer.get("withdrawn")
            or answer.get("rolledBy") or answer.get("verifiedWeaponFaces") or len(exchanges) < 2
            or _checked_retry_faces(exchanges[-2], answer)):
        return
    with _player_attack_write_lock(encounter_path, None, invocation_claim, expected, character_paths):
        encounter = _load_object(encounter_path, "encounter")
        pending = ensure_combat_state(encounter).get("pendingTurn") or {}
        _check_pending_attack_snapshot(pending, expected)
        pending["playerExchanges"][-1]["retryFaces"] = deepcopy(faces)
        _write_object(encounter_path, encounter, "pending player roll")


@contextmanager
def _player_attack_write_lock(encounter_path, timeout_seconds, invocation_claim, expected, character_paths):
    # S8: one deadline for the fence and the lock or leases (#2387's shared
    # budget); the callers that pass None get _COMBAT_WAIT_SECONDS.
    deadline = _store_deadline(timeout_seconds)
    if expected is None:
        with _invocation_commit_authority(invocation_claim, deadline), path_transaction_lock(
            encounter_path, suffix=".combat.lock", timeout_seconds=_time_left(deadline),
        ) as acquired:
            if acquired is None:
                raise _store_gave_up()
            yield
        return
    with _invocation_commit_authority(invocation_claim, deadline), _combat_leases(
        encounter_path, character_paths, _time_left(deadline),
    ):
        yield


def _recheck_bound_attack(encounter_path, encounter, pending, proof, character_paths):
    """Check the saved row and live target while the encounter and sheet are leased."""
    if proof is None:
        return
    from core.managers.combat_orchestrator import _attack_choice, _attack_choice_pause, _bound_attack_entry

    record, intent = proof
    actor = combatant_by_id(encounter, record.get("actorId")) or {}
    name = actor.get("name")
    path = (character_paths or {}).get(name)
    sheet = safe_json_load(path) if path else None
    state = ensure_combat_state(encounter)
    if (
        pending.get("stage") == "intent_pending"
        and state.get("revision") == pending.get("baseRevision")
        and (pending.get("actorIds") or [None])[0] == record.get("actorId")
        and intent is not None
        and (not path or isinstance(sheet, dict))
    ):
        try:
            if _bound_attack_entry(encounter, {name: sheet} if path else {}, record, intent) is not None:
                return
        except (IndexError, KeyError, TypeError, ValueError):
            pass
    pending["weaponAttack"] = _attack_choice(record)
    _write_object(encounter_path, encounter, "pending player attack choice")
    raise _attack_choice_pause()


# #2399: the keys of an open ask. A new ask on an exchange replaces all of
# them, so no key of an earlier ask there can stand for the new one; the
# answer's own keys (playerInput, rolledBy, rolledFaces, ...) stay.
_ASK_FIELDS = ("dmRequest", "requestedDie", "requestedPhase", "requestedRoll", "requestedSlotLevel",
               "requestedDc", "riderOffer", "riderReasked", "attackBinding", "weaponRoll", "weaponRowRequiredFor",
               "requestedCheck", "rollLead", "readySpell")


def check_identity(fields):
    """A display pair only. Allow the storyteller to pair a skill with an alternate ability."""
    from core.nql.srd_stats import ABILITIES, SKILLS

    if isinstance(fields, dict):
        ability, skill = fields.get("checkAbility"), fields.get("skill")
        if ability in ABILITIES and isinstance(skill, str) and skill in SKILLS:
            return {"checkAbility": ability, "skill": skill}
    return None


def _clear_ask_fields(exchange):
    for key in _ASK_FIELDS:
        exchange.pop(key, None)


def ask_occurrence(pending, answered=False):
    """#2399: the open ask a line or a game roll is meant for, as its writer
    checks it under the lock: the live chain's length and the ask's own keys,
    the last exchange's (or, ``answered``, the one before the player's line).
    riderReasked is left out: it marks a re-ask of the same request."""
    live = live_exchanges(pending)
    position = len(live) - (2 if answered else 1)
    ask = live[position] if position >= 0 else {}
    return {"count": len(live),
            "ask": {key: deepcopy(ask[key]) for key in _ASK_FIELDS if key in ask and key != "riderReasked"}}


def record_pending_player_request(
    encounter_path,
    turn_id,
    player_message,
    requested_die=None,
    timeout_seconds=5.0,
    npc_voice_intents=None,
    requested_phase=None,
    requested_roll=None,
    requested_slot_level=None,
    requested_dc=None,
    rider_offer=None,
    attack_binding=None,
    expected_pending=None,
    invocation_claim=None,
    character_paths=None,
    weapon_roll=None,
    verified_faces=None,
    weapon_row_required_for=None,
    requested_check=None,
    dice_refused=False,
    ready_spell=None,
):
    """Persist the DM's complete question beside the action it clarifies,
    with the typed die and (#853) the typed phase of a roll request,
    (#877) its full typed dice, (#942) the slot level its dice are
    asked at, (r2 item 10) the DC a save is asked at, and (#1666) the
    rider dice code asks beside it, which stay out of the request's own
    fields because T096 reads those. ``ready_spell`` is the spell the
    question stands in the way of, when the sheet has it ready with a slot."""
    rendered = _player_text(player_message)
    with _player_attack_write_lock(encounter_path, timeout_seconds, invocation_claim,
                                   expected_pending, character_paths):
        encounter = _load_object(encounter_path, "encounter")
        state = ensure_combat_state(encounter)
        pending = state.get("pendingTurn")
        if not isinstance(pending, dict) or pending.get("turnId") != turn_id:
            raise CombatTransactionError("The pending player turn changed")
        if pending.get("stage") != "intent_pending":
            raise CombatTransactionError("The pending player turn is already staged")
        _check_pending_attack_snapshot(pending, expected_pending)
        if attack_binding and attack_binding.get("kind") == "weapon":
            _recheck_bound_attack(encounter_path, encounter, pending,
                                  (attack_binding["record"], attack_binding["intent"]), character_paths)
        exchanges = pending.get("playerExchanges")
        if not isinstance(exchanges, list) or not exchanges:
            exchanges = [{"playerInput": ""}]
        if not isinstance(exchanges[-1], dict) or exchanges[-1].get("withdrawn") is True:
            # A new ask never lands on a withdrawn exchange (#1118 r4).
            exchanges.append({"playerInput": ""})
        _clear_ask_fields(exchanges[-1])
        exchanges[-1]["dmRequest"] = rendered
        die = str(requested_die or "").strip().lower()
        if re.fullmatch(r"(?:\d+)?d(?:4|6|8|10|12|20|100)", die):
            exchanges[-1]["requestedDie"] = die
        if isinstance(requested_phase, str) and requested_phase.strip():
            exchanges[-1]["requestedPhase"] = requested_phase.strip()
        roll = str(requested_roll or "").strip().lower()
        if re.fullmatch(r"\d*d(?:4|6|8|10|12|20|100)(?:\+\d*d(?:4|6|8|10|12|20|100))*", roll):
            exchanges[-1]["requestedRoll"] = roll
            if exchanges[-1].get("requestedPhase") == "check":
                identity = check_identity(requested_check)
                if identity:
                    exchanges[-1]["requestedCheck"] = identity
        if type(requested_slot_level) is int and 1 <= requested_slot_level <= 9:
            exchanges[-1]["requestedSlotLevel"] = requested_slot_level
        if type(requested_dc) is int and requested_dc > 0:
            exchanges[-1]["requestedDc"] = requested_dc
        if isinstance(ready_spell, str) and ready_spell:
            exchanges[-1]["readySpell"] = ready_spell
        if weapon_roll:
            exchanges[-1]["weaponRoll"] = deepcopy(weapon_roll)
        if weapon_row_required_for:
            exchanges[-1]["weaponRowRequiredFor"] = weapon_row_required_for
        if verified_faces and len(exchanges) > 1 and (exchanges[-2].get("weaponRoll") or weapon_row_required_for):
            exchanges[-1]["verifiedWeaponFaces"] = deepcopy(verified_faces)
        if verified_faces:
            # The line before this ask answered the last one with dice.
            exchanges[-1]["diceRead"] = True
        if dice_refused:
            # The dice of that line did not fit the request, which stays open.
            exchanges[-1]["diceRefused"] = True
        if rider_offer:
            exchanges[-1]["riderOffer"] = deepcopy(rider_offer)
        if attack_binding is not None:
            exchanges[-1]["attackBinding"] = deepcopy(attack_binding)
        pending["playerExchanges"] = exchanges
        existing_voice_envelope = normalize_npc_voice_intents(
            pending.get("npcVoiceIntents")
        )
        if existing_voice_envelope is not None:
            pending["npcVoiceIntents"] = existing_voice_envelope
        else:
            supplied_voice_envelope = normalize_npc_voice_intents(
                npc_voice_intents
            )
            if supplied_voice_envelope is not None:
                pending["npcVoiceIntents"] = supplied_voice_envelope
        _write_object(encounter_path, encounter, "pending player request")
        return deepcopy(pending) if expected_pending is not None else None


def live_exchanges(pending):
    """The pending turn's exchanges that still count (#1118 r4): an exchange
    the player withdrew (typed ``withdrawn``) is kept for T096's record but
    is never a live ask, answer or roll to any typed reader."""
    exchanges = pending.get("playerExchanges") if isinstance(pending, dict) else None
    return [item for item in exchanges or [] if isinstance(item, dict) and item.get("withdrawn") is not True]


def write_pending_stats(
    encounter_path,
    turn_id,
    combatant_id,
    stats=None,
    sheet_ref=None,
    timeout_seconds=5.0,
    invocation_claim=None,
):
    """#1447: settle one ``statsPending`` observer while its turn is still
    being chosen. With ``stats`` (currentHitPoints, maxHitPoints, armorClass,
    initiative from the sheet just built) and ``sheet_ref`` (that sheet's
    path), the creature takes the stats, ``statsPending`` is cleared,
    ``sheetBuiltAt`` records the round, and its scene row now names the
    sheet, so later loads find it by sourceRef. Without them the build
    failed: ``sheetBuildFailedAt`` records the round and the creature stays
    pending (one build per creature per fight). Returns the written
    encounter."""
    deadline = _store_deadline(timeout_seconds)
    with _invocation_commit_authority(invocation_claim, deadline), path_transaction_lock(
        encounter_path,
        suffix=".combat.lock",
        timeout_seconds=_time_left(deadline),
    ) as acquired:
        if acquired is None:
            raise _store_gave_up()
        encounter = _load_object(encounter_path, "encounter")
        state = ensure_combat_state(encounter)
        pending = state.get("pendingTurn")
        if not isinstance(pending, dict) or pending.get("turnId") != turn_id:
            raise CombatTransactionError("The pending player turn changed")
        if pending.get("stage") != "intent_pending":
            raise CombatTransactionError("The pending player turn is already staged")
        creature = combatant_by_id(encounter, combatant_id)
        if not isinstance(creature, dict) or creature.get("statsPending") is not True:
            raise CombatTransactionError("The creature has no pending stats")
        if stats is None:
            creature["sheetBuildFailedAt"] = state.get("round")
        else:
            for key in ("currentHitPoints", "maxHitPoints", "armorClass", "initiative"):
                creature[key] = stats[key]
            creature.pop("statsPending", None)
            creature.pop("sheetBuildFailedAt", None)
            creature["sheetBuiltAt"] = state.get("round")
            for row in (encounter.get("sceneFacts") or {}).get("participants") or []:
                if isinstance(row, dict) and row.get("combatantId") == combatant_id:
                    row["sourceKind"] = "character"
                    row["sourceRef"] = str(sheet_ref)
        _write_object(encounter_path, encounter, "combat pending stats")
        return encounter


def _keep_code_weapon_damage(exchanges, record):
    """Retain the identity of a completed plain swing on its own answer."""
    if (not isinstance(record, dict) or record.get("ready") is not True
            or record.get("phase") not in ("attack", "damage") or record.get("spell") is not None
            or record.get("bonusAttack") or not isinstance(record.get("abilityRow"), dict)
            or len(exchanges) < 2):
        return
    ask, answer = exchanges[-2:]
    if (not isinstance(ask, dict) or not isinstance(answer, dict)
            or ask.get("withdrawn", False) is not False or answer.get("withdrawn", False) is not False
            or ask.get("requestedPhase") != record["phase"] or type(record.get("hit")) is not bool):
        return
    proof = {key: deepcopy(record.get(key))
             for key in ("actorId", "targetId", "abilityRow", "rowAtOpen", "critical", "hit")}
    faces = record.get("faces") or {}
    proof.update(damage=faces.get("damage"), damageFaces=deepcopy(faces.get("damageFaces")),
                 source=(record.get("sources") or {}).get("damage"))
    if record.get("hitSpell"):
        proof["hitSpell"] = deepcopy(record["hitSpell"])  # cast on this hit, its dice rolled below
    answer["codeWeaponDamage"] = proof
    if record.get("damageRiders"):
        answer["riderAnswers"] = [
            dict(deepcopy(r), combatantId=record["targetId"]) for r in record["damageRiders"] if r.get("faces")]


def write_weapon_attack(
    encounter_path,
    turn_id,
    record,
    player_message=None,
    requested_die=None,
    answer=None,
    timeout_seconds=5.0,
    npc_voice_intents=None,
    requested_phase=None,
    rolled_faces=None,
    withdraw=False,
    keep_damage_receipt=False,
    roll_lead=None,
    expected_pending=None,
    invocation_claim=None,
    character_paths=None,
    bound_proof=None,
):
    """Item 3: persist the code-issued roll phase, pendingTurn.weaponAttack.

    One optional key, absent when no code-issued roll is open: ``record``
    None removes it (the player's words go back to the model). ``answer`` is
    the player's typed reply, added to the exchange chain first, and
    ``player_message`` the next roll ask beside it, so history reads as
    a DM request does today. ``rolled_faces`` (#1118) marks the answer as the
    game's roll, typed beside the player's own words (``rolledBy`` "game" and
    the faces per term); the answer text may then be empty. ``withdraw``
    (with ``record`` None, #1118 r4) marks every exchange so far as the
    player's withdrawn action: the swing did not happen, and T096 rules only
    the lines after it. A completed swing that falls back can retain its
    typed damage receipt beside the stored game roll for #1606. ``roll_lead``
    is the planner's rollLead when ``player_message`` shows it: the player has
    read it, and the storyteller must not tell the act otherwise.
    """
    with _player_attack_write_lock(encounter_path, timeout_seconds, invocation_claim,
                                   expected_pending, character_paths):
        encounter = _load_object(encounter_path, "encounter")
        state = ensure_combat_state(encounter)
        pending = state.get("pendingTurn")
        if not isinstance(pending, dict) or pending.get("turnId") != turn_id:
            raise CombatTransactionError("The pending player turn changed")
        if pending.get("stage") != "intent_pending":
            raise CombatTransactionError("The pending player turn is already staged")
        _check_pending_attack_snapshot(pending, expected_pending)
        _recheck_bound_attack(encounter_path, encounter, pending, bound_proof, character_paths)
        exchanges = pending.get("playerExchanges")
        if not isinstance(exchanges, list) or not exchanges:
            exchanges = [{"playerInput": ""}]
        if record is None and keep_damage_receipt and not withdraw:
            _keep_code_weapon_damage(exchanges, pending.get("weaponAttack"))
        exchanges = [item for item in exchanges if isinstance(item, dict)]
        if answer is not None and rolled_faces is not None:
            exchanges.append({"playerInput": _player_text(answer), "rolledBy": "game",
                              "rolledFaces": deepcopy(rolled_faces)})
        elif answer is not None:
            exchanges.append({"playerInput": _player_text(answer) or "(the game rolled)"})
        if player_message is not None and exchanges[-1].get("withdrawn") is True:
            # A new ask never lands on a withdrawn exchange (#1118 r4).
            exchanges.append({"playerInput": ""})
        if player_message is not None:
            _clear_ask_fields(exchanges[-1])
            exchanges[-1]["dmRequest"] = _player_text(player_message)
            die = str(requested_die or "").strip().lower()
            if re.fullmatch(r"(?:\d+)?d(?:4|6|8|10|12|20|100)", die):
                exchanges[-1]["requestedDie"] = die
            # #1008: the typed phase beside the die, as #853 stores it for a
            # model request, so the die check never reads this wording.
            if isinstance(requested_phase, str) and requested_phase.strip():
                exchanges[-1]["requestedPhase"] = requested_phase.strip()
            if roll_lead:
                exchanges[-1]["rollLead"] = roll_lead
        pending["playerExchanges"] = exchanges
        if record is None:
            pending.pop("weaponAttack", None)
            if withdraw:
                for exchange in exchanges:
                    exchange["withdrawn"] = True
                    exchange.pop("attackBinding", None)
        else:
            pending["weaponAttack"] = deepcopy(record)
            if record.get("hitSpellTold") or record.get("hitSpell"):
                state["hitSpellTold"] = True  # said on the card, or cast: hit_spell_line is silent for the rest of the fight
        if normalize_npc_voice_intents(pending.get("npcVoiceIntents")) is None:
            supplied_voice_envelope = normalize_npc_voice_intents(npc_voice_intents)
            if supplied_voice_envelope is not None:
                pending["npcVoiceIntents"] = supplied_voice_envelope
        _write_object(encounter_path, encounter, "weapon attack roll phase")
        return deepcopy(pending)


def _scoring_basis(encounter):
    # Staging itself changes only the pending journal and roll cursors.
    fields = {k: v for k, v in encounter.items() if k not in ("combatState", "preroll_cache")}
    fields["combatState"] = {k: v for k, v in (encounter.get("combatState") or {}).items() if k != "pendingTurn"}
    return fields


def _focus_dependencies(encounter, characters, events):
    """Use original values even for reads following an earlier event's write."""
    from core.combat.resolver import _resource_snapshot

    values = {}
    for event in events:
        for action in (event, event.get("bonusAction") or {}):
            outcome = action.get("outcome") or {}
            if outcome.get("targetAC") is not None:
                target_id = _scored_outcome_target_id(outcome)
                ac = _scored_target_ac(_target_records(encounter, characters, target_id))
                if ac is None:
                    raise WorldFocusProofChanged("A scored target lacks a durable AC baseline")
                dependency = _ac_dependency(encounter, target_id, ac)
                values[(dependency["recordRef"], dependency["fieldPath"])] = dependency["value"]
            for spend in action.get("resources") or []:
                name, kind, resource = (spend[k] for k in ("owner", "kind", "name"))
                key = ("character:%s" % name, "resource.%s.%s" % (kind, resource))
                sheet = characters.get(name)
                snapshot = _resource_snapshot(sheet, kind, resource) if isinstance(sheet, dict) else None
                if snapshot is None:
                    raise WorldFocusProofChanged("A resource lacks a durable baseline")
                values[key] = snapshot[0]
    return [{"recordRef": ref, "fieldPath": field, "value": value} for (ref, field), value in values.items()]


def _focus_paths(character_paths, focus):
    if focus is None:
        return character_paths
    paths = {name: release._sheet_ref(path) for name, path in character_paths.items()}
    for owner, sheet in focus["outside"].items():
        if owner in paths:
            raise WorldFocusProofChanged("The old concentration group's holder is ambiguous")
        paths[owner] = release._sheet_ref(sheet["path"])
    if not all(paths.values()) or len(set(paths.values())) != len(paths):
        raise WorldFocusProofChanged("The old concentration group lacks unique canonical paths")
    return paths


def _freeze_focus(focus, paths, before, after):
    source, result = focus["encounterBefore"], focus["encounterAfter"]
    # Exercise the same preview used for scoring. Reapplying lifecycle
    # operations to a partly written sheet would spend or remove twice.
    return {
        "paths": paths,
        "seated": sorted(focus["paths"]),
        "sheets": {name: {"before": _json_fingerprint(before[name]), "after": _json_fingerprint(after[name])}
                   for name in paths},
        "basis": _json_fingerprint(_scoring_basis(source)),
        "encounter": {key: deepcopy(result[key]) for key in ("creatures", "sceneFacts")},
        "turnOrder": {key: deepcopy(result["combatState"][key]) for key in ("initiativeOrder", "actedThisRound")},
        "casts": [{"caster": cast["proof"]["actorId"], "group": cast["proof"]["pointer"]["group"],
                   "eventId": cast["eventId"], "holders": {
                       name: [e["effectId"] for e in holder["effects"]] for name, holder in cast["proof"]["holders"].items()
                   }} for cast in focus["casts"]],
    }


def _yielding_hero(encounter, events):
    for event in events:
        if (event.get("outcome") or {}).get("kind") != "yield":
            continue
        actor = combatant_by_id(encounter, event["actorId"])
        if (actor and actor.get("type") == "player"
                and resolve_creature_controller(actor, encounter["combatState"]) == "human"):
            return actor["combatantId"]
    return None


def _yield_binding(encounter, pending, hero, question_id):
    return {"questionId": question_id, "encounterId": encounter.get("encounterId"),
            "turnId": pending["turnId"], "revision": pending["baseRevision"], "actorId": hero}


def answer_hero_yield(encounter_path, question, confirm, replacement, invocation_claim=None):
    """Only this read may promote the frozen preview to replayable events.
    A replacement keeps the same claim and its start-of-turn draws."""
    with _player_attack_write_lock(encounter_path, None, invocation_claim, None, None):
        encounter = _load_object(encounter_path, "encounter")
        state = ensure_combat_state(encounter)
        pending = state.get("pendingTurn") or {}
        offer = pending.get("yieldOffer") or {}
        prepared = offer.get("preview") or {}
        if (pending.get("stage") == "yield_pending" and question
                and question == offer.get("question")
                and state["revision"] != pending["baseRevision"]):
            # Only this uncommitted preview is obsolete. Return to the
            # current actor's normal read without applying the stale answer.
            state["pendingTurn"] = None
            state["phase"] = "awaiting_actor"
            _write_object(encounter_path, encounter, "retire stale hero yield")
            raise HeroYieldPending()
        hero = _yielding_hero(encounter, prepared.get("events", []))
        if (pending.get("stage") != "yield_pending" or not question or type(confirm) is not bool
                or question != offer.get("question") or not question.get("questionId")
                or not hero or hero not in pending["actorIds"]
                or question != _yield_binding(encounter, pending, hero, question["questionId"])
                or state["revision"] != pending["baseRevision"]
                or prepared.get("stage") != "events_staged"
                or any(prepared.get(k) != pending[k] for k in ("actorIds", "turnId", "baseRevision"))):
            raise HeroYieldPending()
        if confirm is True:
            state["pendingTurn"] = prepared
            if isinstance(offer.get("consumed"), dict):
                encounter.setdefault("preroll_cache", {})["consumed"] = offer["consumed"]
        else:
            if not _player_text(replacement):
                raise HeroYieldPending()
            del pending["yieldOffer"]
            pending["stage"] = "intent_pending"
            pending["playerExchanges"] = [{"playerInput": _player_text(replacement)}]
        _write_object(encounter_path, encounter, "answer hero yield")
        return encounter, state["pendingTurn"]


def stage_events(
    encounter_path,
    turn_id,
    events,
    roll_consumption=None,
    delivery_context=None,
    character_paths=None,
    character_preconditions=None,
    character_postconditions=None,
    npc_voice_intents=None,
    timeout_seconds=5.0,
    invocation_claim=None,
    world_focus=None,
    target_ac_baselines=None,
    expected_pending=None,
    bound_proof=None,
):
    """Persist fully resolved events before applying any of their effects."""
    ordinary_paths = character_paths
    character_paths = _focus_paths(character_paths, world_focus)
    if world_focus is not None:
        from core.combat import world_concentration

        character_preconditions = {**character_preconditions, **{
            name: sheet["before"] for name, sheet in world_focus["outside"].items()}}
        character_postconditions = {**character_postconditions, **{
            name: sheet["after"] for name, sheet in world_focus["outside"].items()}}
    deadline = _store_deadline(timeout_seconds)

    def lease():
        # S8: opened after the fence, with what is left of its deadline.
        return (
            _combat_leases(encounter_path, character_paths, _time_left(deadline))
            if character_paths is not None
            else path_transaction_lock(
                encounter_path,
                suffix=".combat.lock",
                timeout_seconds=_time_left(deadline),
            )
        )

    with _invocation_commit_authority(invocation_claim, deadline), lease() as acquired:
        if character_paths is None and acquired is None:
            raise _store_gave_up()
        durable_encounter = None
        if target_ac_baselines is None:
            encounter = _load_object(encounter_path, "encounter")
        else:
            durable_encounter = _read_combat_record(encounter_path)
            if durable_encounter is None:
                raise CombatPreconditionChanged("Combat mechanics changed while intent was resolving")
            encounter = sanitize_dict(durable_encounter)
        if expected_pending is not None:
            pending = ensure_combat_state(encounter).get("pendingTurn")
            if not isinstance(pending, dict):
                raise CombatPreconditionChanged("The pending player attack changed")
            _check_pending_attack_snapshot(pending, expected_pending)
            _recheck_bound_attack(encounter_path, encounter, pending, bound_proof, ordinary_paths)
        fingerprints = None
        value_preconditions = None
        scored_dependencies = None
        if world_focus is not None:
            if not world_concentration.recheck(encounter, ordinary_paths, world_focus["casts"]):
                raise WorldFocusProofChanged("The old concentration group changed before staging")
        if character_paths is not None:
            if combat_provenance(encounter) == "typed":
                value_preconditions = _character_value_preconditions(
                    character_paths,
                    character_preconditions,
                    character_postconditions,
                )
            else:
                fingerprints = _character_fingerprints(
                    character_paths,
                    character_preconditions,
                    character_postconditions,
                )
            durable_records = None
            if target_ac_baselines is None:
                authoritative = {name: _load_object(path, "character %s" % name)
                                 for name, path in character_paths.items()}
            else:
                durable_characters = {name: _read_combat_record(path) for name, path in character_paths.items()}
                durable_records = (durable_encounter, durable_characters)
                authoritative = {name: sanitize_dict(sheet) for name, sheet in durable_characters.items()
                                 if sheet is not None}
            if value_preconditions is not None:
                dependency_conflicts = _typed_dependency_conflicts(
                    encounter,
                    authoritative,
                    ensure_combat_state(encounter).get("pendingTurn") or {},
                    events if target_ac_baselines is not None or world_focus is None else [],
                    target_ac_baselines=target_ac_baselines,
                    durable_records=durable_records,
                    check_resources=world_focus is None,
                )
                if world_focus is not None:
                    if (_scoring_basis(encounter) != _scoring_basis(world_focus["encounterBefore"])
                            or any(authoritative.get(name) != character_preconditions[name] for name in character_paths)):
                        dependency_conflicts.append({"recordRef": str(encounter_path), "fieldPath": "worldFocusBasis"})
                    scored_dependencies = _focus_dependencies(encounter, character_preconditions, events)
                if dependency_conflicts:
                    receipt_encounter = durable_encounter if durable_encounter is not None else encounter
                    pending = (receipt_encounter.get("combatState") or {}).get("pendingTurn")
                    if isinstance(pending, dict) and pending.get("turnId") == turn_id:
                        pending["stage"] = "intent_pending"
                        pending["retryReason"] = "mechanics_dependency_changed"
                        pending["dependencyConflicts"] = dependency_conflicts
                        _write_object(
                            encounter_path,
                            receipt_encounter,
                            "mechanics dependency reconsideration",
                        )
                    raise CombatPreconditionChanged(
                        "Combat mechanics changed while intent was resolving"
                    )
                if world_focus is None and target_ac_baselines is not None:
                    scored_dependencies = [
                        _ac_dependency(encounter, target_id, baseline["effectiveAC"])
                        for target_id, baseline in target_ac_baselines.items()
                    ]
            for name in character_paths.keys() - authoritative.keys():
                raise CombatTransactionError("Could not load character %s" % name)
            stale_values = False
            if value_preconditions is not None:
                conflicts, applied = _value_precondition_conflicts(
                    value_preconditions,
                    authoritative,
                )
                stale_values = bool(conflicts or applied)
            else:
                stale_values = any(
                    _json_fingerprint(authoritative[name])
                    != fingerprints[name]["before"]
                    for name in fingerprints
                )
            if stale_values:
                state = ensure_combat_state(encounter)
                pending = state.get("pendingTurn")
                if isinstance(pending, dict) and pending.get("turnId") == turn_id:
                    for name, character in authoritative.items():
                        _project_character_effect_stats(
                            encounter,
                            name,
                            character,
                        )
                    pending["retryReason"] = "character_state_changed"
                    _write_object(encounter_path, encounter, "stale combat intent receipt")
                raise CombatPreconditionChanged(
                    "Character state changed while combat intent was resolving"
                )
        state = ensure_combat_state(encounter)
        current = state.get("pendingTurn") or {}
        if current.get("stage") == "yield_pending":
            raise HeroYieldPending()
        hero = _yielding_hero(encounter, events)
        if hero:
            if current.get("stage") != "intent_pending":
                raise CombatPreconditionChanged("The pending player turn changed")
            # Prepare exactly the normal receipt and dependencies on a copy.
            # Recovery must never see events_staged until the player consents.
            state["pendingTurn"] = deepcopy(current)
        pending = stage_turn_events(encounter, turn_id, events)
        if fingerprints is not None:
            pending["characterPreconditions"] = fingerprints
            pending.pop("retryReason", None)
        if value_preconditions is not None:
            pending["valuePreconditions"] = value_preconditions
            pending.pop("characterPreconditions", None)
            pending.pop("retryReason", None)
            pending.pop("dependencyConflicts", None)
            _freeze_typed_resolution(
                encounter,
                pending,
                events,
                value_preconditions,
                scored_dependencies,
            )
        if world_focus is not None:
            pending["worldFocus"] = _freeze_focus(world_focus, character_paths, character_preconditions,
                                                   character_postconditions)
        context = delivery_context if isinstance(delivery_context, dict) else {}
        pending["deliveryContext"] = {
            "historyInput": str(context.get("historyInput") or ""),
            "displayPrefix": str(context.get("displayPrefix") or ""),
        }
        voice_envelope = normalize_npc_voice_intents(npc_voice_intents)
        if voice_envelope is not None:
            pending["npcVoiceIntents"] = voice_envelope
        else:
            pending.pop("npcVoiceIntents", None)
            if npc_voice_intents:
                _LOGGER.warning(
                    "T105 combat advisory was invalid and was omitted before staging"
                )
        if hero:
            current.pop("weaponAttack", None)
            current["stage"] = "yield_pending"
            current["yieldOffer"] = {
                "question": _yield_binding(encounter, pending, hero, uuid.uuid4().hex),
                "preview": pending, "consumed": roll_consumption,
            }
            state["pendingTurn"] = current
            _write_object(encounter_path, encounter, "pending hero yield")
            raise HeroYieldPending()
        if isinstance(roll_consumption, dict):
            encounter.setdefault("preroll_cache", {})["consumed"] = deepcopy(
                roll_consumption
            )
        _write_object(encounter_path, encounter, "staged combat events")
        return deepcopy(encounter), deepcopy(pending)


def record_delivery_narration(
    encounter_path,
    delivery_id,
    narration,
    used_fallback,
    timeout_seconds=5.0,
    invocation_claim=None,
):
    """Persist generated prose for a committed turn before history delivery.

    Mechanics have already committed when this receipt exists. Persisting the
    narration means a reconnect can reuse the same wording without another
    provider call. The receipt remains pending until conversation history has
    durably recorded its delivery marker.
    """
    deadline = _store_deadline(timeout_seconds)
    with _invocation_commit_authority(invocation_claim, deadline), path_transaction_lock(
        encounter_path,
        suffix=".combat.lock",
        timeout_seconds=_time_left(deadline),
    ) as acquired:
        if acquired is None:
            raise _store_gave_up()
        encounter = _load_object(encounter_path, "encounter")
        state = ensure_combat_state(encounter)
        delivery = state.get("pendingDelivery")
        if not isinstance(delivery, dict):
            if str(delivery_id) in state.get("deliveredDeliveryIds", []):
                return deepcopy(encounter)
            raise CombatStateConflict("No committed combat narration is pending")
        if not valid_pending_delivery(delivery):
            raise CombatStateConflict(
                "Committed combat narration receipt is invalid"
            )
        if delivery.get("deliveryId") != str(delivery_id):
            raise CombatStateConflict("Combat narration delivery ID does not match")
        existing = delivery.get("narration")
        if isinstance(existing, str) and existing.strip():
            return deepcopy(encounter)
        rendered = str(narration or "").strip()
        if not rendered:
            raise CombatTransactionError("Committed combat narration was empty")
        delivery["narration"] = rendered
        delivery["narrationFallback"] = bool(used_fallback)
        _write_object(encounter_path, encounter, "combat narration receipt")
        return deepcopy(encounter)


def record_narration_attempt(
    encounter_path,
    delivery_id,
    attempt,
    status,
    candidate="",
    violations=None,
    warnings=None,
    timeout_seconds=5.0,
    invocation_claim=None,
):
    """Persist one rejected/error T097 attempt outside the display field.

    The attempt record is correction context only. ``pendingDelivery.narration``
    remains untouched, so web reconnect can never replay a rejected candidate.
    """
    from core.managers.combat_state import NARRATION_ATTEMPT_STATUSES

    status = str(status or "")
    if status not in NARRATION_ATTEMPT_STATUSES:
        raise CombatTransactionError("Unknown combat narration attempt status")
    violation_codes = [
        str(code)
        for code in (violations or [])
        if isinstance(code, str)
    ]
    warning_codes = [
        str(code)
        for code in (warnings or [])
        if isinstance(code, str)
    ]
    deadline = _store_deadline(timeout_seconds)
    with _invocation_commit_authority(invocation_claim, deadline), path_transaction_lock(
        encounter_path,
        suffix=".combat.lock",
        timeout_seconds=_time_left(deadline),
    ) as acquired:
        if acquired is None:
            raise _store_gave_up()
        encounter = _load_object(encounter_path, "encounter")
        state = ensure_combat_state(encounter)
        delivery = state.get("pendingDelivery")
        if not valid_pending_delivery(delivery):
            raise CombatStateConflict(
                "Committed combat narration receipt is invalid"
            )
        if delivery.get("deliveryId") != str(delivery_id):
            raise CombatStateConflict("Combat narration delivery ID does not match")
        if isinstance(delivery.get("narration"), str):
            return deepcopy(encounter)
        attempts = list(delivery.get("narrationAttempts") or [])
        expected = len(attempts) + 1
        if type(attempt) is not int or attempt != expected:
            raise CombatStateConflict(
                "Combat narration attempt %r is out of sequence; expected %r"
                % (attempt, expected)
            )
        if len(attempts) >= 12:
            raise CombatTransactionError("Combat narration attempt receipt is full")
        attempts.append(
            {
                "attempt": attempt,
                "status": status,
                "candidate": str(candidate or ""),
                "violations": violation_codes,
                "warnings": warning_codes,
            }
        )
        delivery["narrationAttempts"] = attempts
        if not valid_pending_delivery(delivery):
            raise CombatTransactionError("Combat narration attempt was not safe to persist")
        _write_object(encounter_path, encounter, "combat narration attempt")
        return deepcopy(encounter)


def acknowledge_delivery(
    encounter_path,
    delivery_id,
    timeout_seconds=5.0,
    invocation_claim=None,
):
    """Clear a narration receipt only after durable history contains it."""
    deadline = _store_deadline(timeout_seconds)
    with _invocation_commit_authority(invocation_claim, deadline), path_transaction_lock(
        encounter_path,
        suffix=".combat.lock",
        timeout_seconds=_time_left(deadline),
    ) as acquired:
        if acquired is None:
            raise _store_gave_up()
        encounter = _load_object(encounter_path, "encounter")
        state = ensure_combat_state(encounter)
        delivery_id = str(delivery_id)
        delivery = state.get("pendingDelivery")
        if not isinstance(delivery, dict):
            if delivery_id in state.get("deliveredDeliveryIds", []):
                return deepcopy(encounter)
            raise CombatStateConflict("No committed combat narration is pending")
        if not valid_pending_delivery(delivery):
            raise CombatStateConflict(
                "Committed combat narration receipt is invalid"
            )
        if delivery.get("deliveryId") != delivery_id:
            raise CombatStateConflict("Combat narration delivery ID does not match")
        delivered = list(state.get("deliveredDeliveryIds") or [])
        if delivery_id not in delivered:
            delivered.append(delivery_id)
        state["deliveredDeliveryIds"] = delivered[-200:]
        state["pendingDelivery"] = None
        state.pop("pauseReason", None)
        _write_object(encounter_path, encounter, "combat narration acknowledgement")
        return deepcopy(encounter)


def inspect_recovery(encounter_path):
    """Read the durable recovery decision without modifying the encounter."""
    encounter = _load_object(encounter_path, "encounter")
    return recovery_action(encounter)


def enter_effect_clock(
    encounter_path,
    character_paths,
    now_scalar,
    timeout_seconds=5.0,
):
    """Idempotently convert world deadlines to combat rounds before a turn."""
    with _combat_leases(
        encounter_path,
        character_paths,
        timeout_seconds,
    ):
        encounter = _load_object(encounter_path, "encounter")
        state = ensure_combat_state(encounter)
        if state.get("effectsClockEntered"):
            return
        for name, path in (character_paths or {}).items():
            character = _load_object(path, "character %s" % name)
            character["temporaryEffects"] = [
                enter_combat_effect(effect, now_scalar)
                if isinstance(effect, dict)
                else effect
                for effect in character.get("temporaryEffects", []) or []
            ]
            _write_object(path, character, "combat effect clock for %s" % name)
            _project_character_effect_stats(encounter, name, character)
        state["effectsClockEntered"] = True
        state["effectsClockExited"] = False
        state["effectsClockScalar"] = int(now_scalar)
        _write_object(encounter_path, encounter, "combat effect-clock receipt")


def _project_effect_exit_holder(row, sheet):
    """Use the final sheet to refresh its proven encounter row."""
    from core.combat.sleeper import held_effect_holds

    row["conditions"] = deepcopy(sheet.get("condition_affected") or [])
    if "condition" in row:
        row["condition"] = sheet.get("condition", "none")
    row["effectIncapacitated"] = any(held_effect_holds(e, sheet) for e in sheet.get("temporaryEffects") or [])
    if not left_by_resolution(row) and normalize_status(row.get("status")) != "dead":
        row["status"] = sheet.get("status", row.get("status"))


def _seated_sleeper_row(encounter, name, sheet):
    wake_ids = {
        effect["effectId"] for effect in sheet.get("temporaryEffects") or []
        if is_wake_effect(effect) and effect["sourceEncounterId"] == encounter.get("encounterId")
    }
    if not wake_ids:
        return None
    return next((
        row for row in encounter.get("creatures") or []
        if isinstance(row, dict) and row.get("type") in ("player", "npc")
        and row.get("name") == name and wake_effect_id(row.get("combatantId")) in wake_ids
    ), None)


def _stage_effect_exit(encounter_path, encounter, character_paths, now_scalar, hostile_ids):
    party = safe_json_load("party_tracker.json")
    state = encounter["combatState"]
    stage = release.exit_stage(encounter)
    kind = release.recorded_close(encounter, party) if stage is not None else release.close_kind(encounter)
    if not kind or not release.active_for(encounter, party):
        if stage is not None:
            raise CombatTransactionError("The staged effect exit is no longer the active completion")
        return None, {}
    proofs = release.holder_proofs(encounter, party, character_paths)
    sheets = {proof["holder"]: _load_object(proof["path"], "character %s" % proof["holder"])
              for proof in proofs.values()}
    if stage is not None:
        if not release.validate_stage(encounter, party, stage, proofs, sheets, hostile_ids):
            raise CombatTransactionError("The staged effect exit no longer matches its holders or grants")
        return stage, sheets
    grants = release.exit_grants(encounter, party, proofs, sheets, now_scalar, hostile_ids)
    if not grants:
        return None, sheets
    completion = state["completion"]
    stage = {"encounterId": encounter["encounterId"], "recordId": completion["recordId"],
             "kind": kind, "scalar": int(now_scalar), "grants": grants}
    completion["effectExit"] = stage
    _write_object(encounter_path, encounter, "staged world effect-clock exit")
    return stage, sheets


def exit_effect_clock(
    encounter_path,
    character_paths,
    now_scalar,
    timeout_seconds=5.0,
    fence=None,
    *,
    scoped=False,
):
    """Return surviving effects to world time and release proven grants on a scoped close."""
    with _combat_leases(
        encounter_path,
        character_paths,
        timeout_seconds,
        fence=fence,
    ):
        encounter = _load_object(encounter_path, "encounter")
        # The normalizer supplies display factions on old rows. Only stored
        # source identity may authorize the extra release.
        hostile_ids = {r.get("combatantId") for r in encounter.get("creatures") or []
                       if isinstance(r, dict) and isinstance(r.get("combatantId"), str)
                       and r.get("faction") == "hostile"} if scoped else set()
        state = ensure_combat_state(encounter)
        if world_focus_pending(encounter):
            raise CombatStateConflict("The staged combat turn must recover before closing the effect clock")
        # #1908: completion starts in the state a resolving commit leaves: a
        # claimed turn with nothing to resolve is dropped and the phase is
        # complete (the after-fight turn reads it), in this same write. A
        # turn that is kept leaves the phase as it was.
        dropped = abandon_unstaged_turn(state)
        if dropped:
            _LOGGER.debug("Completion abandoned claimed combat turn %s", dropped)
        settled = bool(dropped)
        if state.get("pendingTurn") is None and state.get("phase") in (
            "awaiting_actor",
            "resolving_turn",
        ):
            state["phase"] = "complete"
            settled = True
        if state.get("effectsClockExited"):
            if settled:
                _write_object(encounter_path, encounter, "completed combat state")
            return
        stage, known = _stage_effect_exit(
            encounter_path, encounter, character_paths or {}, now_scalar, hostile_ids
        ) if scoped else (None, {})
        release_by_holder = {}
        if stage:
            now_scalar = stage["scalar"]
            for entry in stage["grants"]:
                release_by_holder.setdefault(entry["holder"], []).append(entry)
        for name, path in (character_paths or {}).items():
            character = known.get(name)
            if character is None:
                character = _load_object(path, "character %s" % name)
            sleeper_row = _seated_sleeper_row(encounter, name, character)
            # An effect that ended in combat (no rounds left, or an encounter
            # effect) leaves through the lifecycle operation so its onRemove
            # change applies and the engine takes its numbers off the sheet.
            # #1900 C2b: a sleeper's wake effect ends with the fight (a fight
            # that ends before it wakes leaves it awake), then C6.
            ended = [
                {"op": "remove", "effectId": effect.get("effectId"), "name": effect.get("name")}
                for effect in character.get("temporaryEffects", []) or []
                if isinstance(effect, dict) and (
                    exit_combat_effect(effect, now_scalar) is None or is_wake_effect(effect))
            ]
            if ended:
                before = character
                character = apply_effect_ops(character, ended)
                # #1550: an onRemove that took the last hit points records
                # the status a hit would (D-242-1 by the encounter row).
                settle_effect_zero_status(encounter, {name: before}, {name: character})
                restore_woken_after({name: before}, {name: character})
            plan = release_by_holder.get(name, [])
            if plan:
                present = release.effect_ids(character.get("temporaryEffects"))
                extra = [{"op": "remove", "effectId": entry["effectId"]} for entry in plan
                         if present[entry["effectId"]]]
                if extra:
                    updated = apply_effect_ops(character, extra)
                    if any(updated.get(k) != character.get(k) for k in ("hitPoints", "maxHitPoints")):
                        raise CombatTransactionError("Extra effect release would alter hit points")
                    character = updated
                row = combatant_by_id(encounter, plan[0]["combatantId"])
                _project_effect_exit_holder(row, character)
            surviving = []
            for effect in character.get("temporaryEffects", []) or []:
                converted = (
                    exit_combat_effect(effect, now_scalar)
                    if isinstance(effect, dict)
                    else effect
                )
                if converted is not None:
                    surviving.append(converted)
            character["temporaryEffects"] = surviving
            hp = character.get("hitPoints")
            if (sleeper_row is not None and type(hp) is int and hp > 0
                    and normalize_status(character.get("status")) == "alive"
                    and not states_unconscious(character)
                    and not effect_states_unconscious(character)):
                _project_effect_exit_holder(sleeper_row, character)
                # Save the row while the wake effect still proves the seat on disk.
                # A retry can repeat this projection until the sheet is written.
                _write_object(encounter_path, encounter, "sleeper condition projection")
            _write_object(path, character, "world effect clock for %s" % name)
            _project_character_effect_stats(encounter, name, character)
        state["effectsClockExited"] = True
        state["effectsClockExitScalar"] = int(now_scalar)
        _write_object(encounter_path, encounter, "world effect-clock receipt")


def _turn_write_paths(encounter_path, character_paths):
    saved = _load_object(encounter_path, "encounter")
    pending = (saved.get("combatState") or {}).get("pendingTurn") or {}
    focus = pending.get("worldFocus")
    if focus is None:
        return character_paths
    return {name: path for name, path in focus["paths"].items() if release._sheet_ref(path) == path}


def read_combat_companion_ids():
    try:
        return roster_companion_ids(safe_json_load("party_tracker.json", quiet=True))
    except (OSError, ValueError):
        return frozenset()


def _discard_protected_joins(encounter, events, companion_ids):
    """Discard only uncommitted joins now blocked by the authoritative roster."""
    blocked = set()
    for event in events:
        records = event.get("normalizations") or []
        kept = []
        for record in records:
            if not isinstance(record, dict):
                kept.append(record)
                continue
            combatant_id = record.get("combatantId")
            if (record.get("kind") == "bystanderJoinedHostile"
                    and participation_of(encounter, combatant_id) == "observer"
                    and roster_protects_join(combatant_by_id(encounter, combatant_id), companion_ids)):
                blocked.add(combatant_id)
            else:
                kept.append(record)
        if len(kept) != len(records):
            if kept:
                event["normalizations"] = kept
            else:
                event.pop("normalizations", None)
    return blocked


def _without_protected_joins(encounter, focus, blocked):
    """Keep frozen HP/effects and restore the observer seats of blocked joins."""
    projection = deepcopy(focus["encounter"])
    order = {field: [cid for cid in ids if cid not in blocked] for field, ids in focus["turnOrder"].items()}
    participants = {row["combatantId"]: row for row in encounter["sceneFacts"]["participants"]}
    updated = projection["sceneFacts"]["participants"]
    for index, row in enumerate(updated):
        if row["combatantId"] in blocked:
            updated[index] = deepcopy(participants[row["combatantId"]])
    for row in projection["creatures"]:
        if row["combatantId"] in blocked:
            row["faction"] = combatant_by_id(encounter, row["combatantId"])["faction"]
    return projection, order


def _commit_world_focus(encounter_path, encounter, pending, character_paths, leased_paths):
    """Recognize each whole before/after sheet, then publish the frozen values."""
    focus = pending["worldFocus"]
    paths = focus["paths"]
    conflicts = []
    if (leased_paths != paths or set(character_paths) != set(focus["seated"])
            or any(paths.get(name) != release._sheet_ref(path) for name, path in character_paths.items())):
        conflicts.append({"recordRef": str(encounter_path), "fieldPath": "worldFocusPaths"})
    if _json_fingerprint(_scoring_basis(encounter)) != focus["basis"]:
        conflicts.append({"recordRef": str(encounter_path), "fieldPath": "worldFocusBasis"})
    try:
        party = safe_json_load("party_tracker.json")
    except (OSError, ValueError):
        party = None
    casters = release.holder_proofs(encounter, party, character_paths) if release.active_for(encounter, party) else {}
    if any(cast["caster"] not in casters for cast in focus["casts"]):
        conflicts.append({"recordRef": "party_tracker.json", "fieldPath": "worldFocusCaster"})
    sheets = {}
    for name, path in paths.items():
        try:
            sheet = _load_object(path, "character") if leased_paths.get(name) == path else None
        except (OSError, ValueError, CombatTransactionError):
            sheet = None
        image = focus["sheets"][name]
        if sheet is None or _json_fingerprint(sheet) not in (image["before"], image["after"]):
            conflicts.append({"recordRef": path, "fieldPath": "worldFocusSheet"})
        else:
            sheets[name] = sheet
    records = pending["valuePreconditions"]
    available = [record for record in records if record["ownerName"] in sheets]
    _, applied = _value_precondition_conflicts(available, sheets)
    if conflicts:
        enter_recovery_conflict(encounter, pending, conflicts, applied)
        _write_object(encounter_path, encounter, "combat recovery conflict")
        raise CombatPreconditionChanged(combat_recovery_notice())

    for record in records:
        sheet = sheets[record["ownerName"]]
        field = record["fieldPath"]
        if record["afterExists"]:
            sheet[field] = deepcopy(record["afterValue"])
        else:
            sheet.pop(field, None)
    blocked = _discard_protected_joins(encounter, pending["events"], roster_companion_ids(party))
    if blocked:
        projection, order = _without_protected_joins(encounter, focus, blocked)
    else:
        projection, order = deepcopy(focus["encounter"]), deepcopy(focus["turnOrder"])
    encounter.update(projection)
    encounter["combatState"].update(order)
    violations = check_invariants(encounter, sheets)
    if violations or any(_json_fingerprint(sheet) != focus["sheets"][name]["after"] for name, sheet in sheets.items()):
        raise CombatTransactionError("Frozen combat resolution could not be applied safely")

    for name, path in paths.items():
        _write_object(path, sheets[name], "character %s" % name)
    commit_turn(encounter, pending["turnId"], [str(event["eventId"]) for event in pending["events"]])
    _write_object(encounter_path, encounter, "combat turn commit")
    return deepcopy(encounter), {name: sheets[name] for name in character_paths}


def apply_staged_turn(
    encounter_path,
    character_paths,
    turn_id=None,
    timeout_seconds=5.0,
    invocation_claim=None,
):
    """Replay staged events, write state, and advance the turn exactly once.

    ``character_paths`` maps exact encounter display names to their canonical
    character JSON files.  Enemies intentionally have no character file;
    duplicate monster display names are distinguished only by combatantId in
    the encounter.
    """
    deadline = _store_deadline(timeout_seconds)
    with _invocation_commit_authority(invocation_claim, deadline), _combat_leases(
        encounter_path,
        leased_paths := _turn_write_paths(encounter_path, character_paths),
        _time_left(deadline),
    ):
        encounter = _load_object(encounter_path, "encounter")
        state = ensure_combat_state(encounter)
        pending = state.get("pendingTurn")
        if not isinstance(pending, dict):
            if turn_id and turn_id in state.get("appliedTurnIds", []):
                return deepcopy(encounter), {}
            raise CombatStateConflict("No staged combat turn is available")
        if turn_id is not None and pending.get("turnId") != turn_id:
            raise CombatStateConflict("The staged turn does not match the requested turn")
        if pending.get("stage") != "events_staged":
            raise CombatStateConflict("The pending turn has no resolved events to apply")
        turn_id = pending["turnId"]
        if pending.get("worldFocus") is not None:
            return _commit_world_focus(encounter_path, encounter, pending, character_paths or {}, leased_paths)

        characters = {}
        for name, path in (character_paths or {}).items():
            characters[name] = _load_object(path, "character %s" % name)

        value_preconditions = pending.get("valuePreconditions")
        if isinstance(value_preconditions, list):
            conflicts, applied_subset = _value_precondition_conflicts(
                value_preconditions,
                characters,
            )
            if conflicts:
                enter_recovery_conflict(
                    encounter,
                    pending,
                    conflicts,
                    applied_subset,
                )
                _write_object(encounter_path, encounter, "combat recovery conflict")
                raise CombatPreconditionChanged(
                    combat_recovery_notice()
                )
        elif not _validate_character_fingerprints(
            pending,
            characters,
            character_paths,
        ):
            _return_stale_turn_to_intent(encounter, characters)
            _write_object(encounter_path, encounter, "stale combat turn receipt")
            raise CombatPreconditionChanged(
                "Character state changed before the staged combat turn committed"
            )

        companion_ids = read_combat_companion_ids()
        _discard_protected_joins(encounter, pending.get("events", []), companion_ids)
        next_encounter = deepcopy(encounter)
        next_characters = deepcopy(characters)
        event_ids = []
        try:
            for event in pending.get("events", []):
                resolution = resolution_from_event(
                    next_encounter, next_characters, event
                )
                next_encounter, next_characters = apply_resolution(
                    next_encounter,
                    next_characters,
                    resolution,
                )
                event_ids.append(str(event["eventId"]))
        except (IndexError, KeyError, TypeError, ValueError) as exc:
            # Keep the staged journal intact. A missing/misresolved character
            # file must become a recoverable pause, not a permanent raw
            # exception loop or a silently partial commit.
            raise CombatTransactionError(
                "The staged combat turn could not be replayed safely. "
                "Restore the missing character data or a known-good save."
            ) from exc

        # #1415: a bystander the player attacked joins as a hostile (the
        # record the resolver wrote on the event; idempotent on a replay).
        for event in pending.get("events", []):
            for record in event.get("normalizations") or []:
                if isinstance(record, dict) and record.get("kind") == "bystanderJoinedHostile":
                    join_as_hostile(
                        next_encounter, record.get("combatantId"), by=record.get("by"), companion_ids=companion_ids,
                    )

        violations = check_invariants(next_encounter, next_characters)
        if violations:
            raise CombatTransactionError(
                "Combat invariants rejected the staged turn: %s"
                % "; ".join(violations)
            )

        # Character files are written first.  If the process exits between
        # writes, the staged journal remains and absolute after-values make a
        # subsequent replay converge instead of applying damage/resources
        # twice.  The encounter receipt/cursor is always the final write.
        for name, path in (character_paths or {}).items():
            _write_object(path, next_characters[name], "character %s" % name)

        commit_turn(next_encounter, turn_id, event_ids)
        _write_object(encounter_path, next_encounter, "combat turn commit")
        return deepcopy(next_encounter), deepcopy(next_characters)


def _award_journaled_xp(character, name, after):
    """Bring one sheet to its journaled post-combat XP through the engine award (X1b).

    The engine adds the difference and writes the next threshold and
    levelUpsPending in the same call, so the level-up flag is right the turn
    the fight ends. A sheet already at ``after`` (a replay after a crash) is
    left alone by value comparison. Fail forward: without the engine the total
    is written directly, as before, and the engine refreshes the derived
    numbers at its next touch of the sheet.
    """
    current = int(character.get("experience_points", 0) or 0)
    if current == after:
        return character
    from core.nql import experience

    outcome = experience.award(character, after - current, location="combat")
    if outcome.ok and isinstance(outcome.sheet, dict):
        _LOGGER.info(
            "XP: %s: %+d XP -> %s/%s%s [combat]",
            name, after - current, outcome.sheet.get("experience_points"),
            outcome.sheet.get("exp_required_for_next_level"),
            ", level-up earned (%s)" % outcome.sheet.get("levelUpsPending")
            if outcome.sheet.get("levelUpsPending") else "",
        )
        return outcome.sheet
    _LOGGER.warning(
        "XP: %s: combat reward written without the engine (%s)", name, outcome.reason
    )
    character["experience_points"] = after
    return character


def recover_ammunition(
    encounter_path,
    character_paths,
    forfeit,
    timeout_seconds=5.0,
    fence=None,
):
    """AM: once per encounter, the engine returns the recoverable share of each stock.

    SRD: a minute's search after the fight recovers half the ammunition spent
    (rounded down); a party that fled or yielded has no minute (``forfeit``,
    engine ``recover ... by 0``). Idempotent through the completion receipt;
    a crash between a sheet write and the receipt leaves that stock's count
    at zero, which the engine refuses on the second pass and is then treated
    as already recovered. Returns the receipt {name: [{name, spent, before,
    after, recovered}]}, ``spent`` being the shots fired since the last
    recovery (the engine's pending count).
    """
    with _combat_leases(
        encounter_path,
        character_paths,
        timeout_seconds,
        fence=fence,
    ):
        encounter = _load_object(encounter_path, "encounter")
        state = ensure_combat_state(encounter)
        completion = state["completion"]
        if completion.get("ammunitionRecovered"):
            return deepcopy(completion.get("ammunitionRecovery") or {})
        from core.nql import ammunition as nql_ammunition

        receipt = {}
        for name, path in (character_paths or {}).items():
            character = _load_object(path, "character %s" % name)
            rows = [
                row for row in character.get("ammunition") or []
                if isinstance(row, dict) and type(row.get("recoverable")) is int and row["recoverable"] > 0
            ]
            if not rows:
                continue
            lines = []
            for row in rows:
                before = int(row.get("quantity", 0) or 0)
                spent = int(row.get("recoverable", 0) or 0)
                try:
                    outcome = nql_ammunition.recover(character, row["name"], forfeit=forfeit)
                except Exception as exc:
                    outcome = nql_ammunition.AmmunitionOutcome(False, reason=str(exc))
                if outcome.ok:
                    nql_ammunition.write_back(row, outcome)
                    lines.append({"name": row["name"], "spent": spent, "before": before,
                                  "after": row["quantity"], "recovered": row["quantity"] - before})
                elif (outcome.fault or {}).get("code") == "E_QUANTITY":
                    # The count was already closed (a crash after the sheet write).
                    row.pop("recoverable", None)
                else:
                    # Fail forward: the count stays on the row for the next fight's
                    # recovery; the fight still closes.
                    _LOGGER.warning(
                        "AM: %s: %s not recovered (%s)", name, row["name"], outcome.reason
                    )
            if lines:
                receipt[name] = lines
            _write_object(path, character, "ammunition recovery for %s" % name)
        completion["ammunitionRecovered"] = True
        completion["ammunitionRecovery"] = receipt
        _write_object(encounter_path, encounter, "ammunition recovery receipt")
        return deepcopy(receipt)


def apply_combat_rewards(
    encounter_path,
    character_paths,
    xp_per_character,
    timeout_seconds=5.0,
    fence=None,
):
    """Apply end-of-combat XP once, including recovery between file writes."""
    with _combat_leases(
        encounter_path,
        character_paths,
        timeout_seconds,
        fence=fence,
    ):
        encounter = _load_object(encounter_path, "encounter")
        state = ensure_combat_state(encounter)
        completion = state["completion"]
        if completion.get("rewardsApplied"):
            return deepcopy(encounter)

        pending = completion.get("pendingRewards")
        if not isinstance(pending, dict):
            pending = {}
            for name, path in (character_paths or {}).items():
                character = _load_object(path, "character %s" % name)
                before = int(character.get("experience_points", 0) or 0)
                pending[name] = {
                    "before": before,
                    "after": before + max(0, int(xp_per_character)),
                }
            completion["pendingRewards"] = pending
            _write_object(encounter_path, encounter, "pending combat rewards")

        for name, path in (character_paths or {}).items():
            if name not in pending:
                raise CombatTransactionError(
                    "Reward journal does not cover character %s" % name
                )
            character = _load_object(path, "character %s" % name)
            character = _award_journaled_xp(character, name, int(pending[name]["after"]))
            _write_object(path, character, "combat reward for %s" % name)

        completion["rewardsApplied"] = True
        # The typed receipt of what each member was awarded (#726), kept in the
        # same write that clears the journal, so the post-combat pass can tell
        # an exact repeat of this award by data.
        completion["appliedRewards"] = {
            name: int(pending[name]["after"]) - int(pending[name]["before"])
            for name in (character_paths or {})
        }
        completion["pendingRewards"] = None
        _write_object(encounter_path, encounter, "combat reward receipt")

    from utils import xp_notice
    xp_notice.fight(encounter, completion["appliedRewards"])
    return deepcopy(encounter)
