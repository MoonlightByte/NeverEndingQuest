"""Private, once-only settlement of damage on an accepted outside-combat check."""

import json
import os
import random
from secrets import randbits
from contextlib import contextmanager, nullcontext
from uuid import uuid4

from core.managers import check_hazards, checks_state
from core.nql import checks, genesis
from utils.enhanced_logger import warning
from utils.state_transaction import (
    JournalPhase, ParticipantKind, TransactionBusyError, TransactionError, _durable_sync_directory,
)
from utils.transient_filesystem import ReadOnlySaveStop, is_transient_filesystem_error

LEASE_TIMEOUT = 0.15
SHAPE_CORRECTION = "Use a matching local hazardId, or omit it for an unrelated check."


def _hazard(parameters, place):
    if (parameters.get("mode") not in (None, "normal", *checks.MODES)
            or parameters.get("roller") not in (None, "player", "engine")):
        return None
    return check_hazards.resolve(parameters, place)


def target(name, party=None, *, settling=False):
    """Bind only a named member of the authoritative party to its exact sheet."""
    from updates.update_character_info import fuzzy_match_character_name, get_character_path
    from utils.encoding_utils import safe_json_load

    if not isinstance(name, str) or not name.strip():
        return None
    if party is None:
        party = safe_json_load("party_tracker.json")
    if not isinstance(party, dict):
        return None
    member = fuzzy_match_character_name(name, party)
    if not member:
        return None
    path = get_character_path(member, None)
    try:
        sheet = checks_state.damage_coordinator().read_snapshot(path).value
    except OSError as exc:
        if settling and is_transient_filesystem_error(exc):
            raise RecoveryBusy("Check damage participant is busy") from exc
        return None
    except ValueError:
        return None
    if not isinstance(sheet, dict) or type(sheet.get("hitPoints")) is not int:
        return None
    char_id = genesis.character_id(sheet)
    if char_id != genesis.character_id({"name": member}):
        return None
    companions = party.get("partyNPCs") or []
    occupant_id = next((npc.get("occupantId") for npc in companions
                        if isinstance(npc, dict) and npc.get("name") == member), None)
    binding = {"name": member, "characterId": char_id,
               "path": os.path.relpath(os.path.realpath(path)), "occupantId": occupant_id}
    return binding, "player" if member in (party.get("partyMembers") or []) else "npc", sheet


def admitted(candidate, party):
    for action in candidate["actions"]:
        if not isinstance(action, dict) or action.get("action") != "rollCheck":
            continue
        params = action.get("parameters")
        if not isinstance(params, dict):
            continue
        if "hazardId" in params and (not _hazard(params, check_hazards.place_of(party))
                                     or not target(params.get("characterName"), party)):
            return False
    return True


class RecoveryBlocked(RuntimeError):
    """An uncertain check-damage transaction fences further gameplay writes."""


class RecoveryBusy(RecoveryBlocked):
    """A recovery lease was unavailable for this attempt."""


def _replacement_pending(coordinator):
    return os.path.join(coordinator.journal_root, "replacement_pending")


def _recover_journals(timeout_seconds=None):
    coordinator = checks_state.damage_coordinator()
    if os.path.lexists(_replacement_pending(coordinator)):
        raise RecoveryBlocked("Check damage is fenced pending world replacement")
    if not os.path.isdir(coordinator.active_root):
        return
    try:
        drained = coordinator.recover_all(timeout_seconds=timeout_seconds)
    except TransactionBusyError as exc:
        raise RecoveryBusy("Check damage recovery lease is busy") from exc
    except ReadOnlySaveStop:
        raise
    except OSError as exc:
        if is_transient_filesystem_error(exc):
            raise RecoveryBusy("Check damage recovery files are busy") from exc
        raise RecoveryBlocked("Check damage journal could not be recovered") from exc
    pending = [result for result in drained if result.phase is JournalPhase.RECOVERY_REQUIRED]
    if any(result.failure_code == "transaction_recovery_busy" for result in pending):
        raise RecoveryBusy("Check damage participant lease is busy")
    if pending:
        raise RecoveryBlocked("Check damage has an unresolved state transaction")


def prepare_world_replacement():
    """Preserve an irrecoverable outgoing journal behind a persistent fence.

    The caller already holds the party lifecycle lock and has chosen a Load
    or Reset. The parked directory stays fenced if replacement is interrupted.
    """
    coordinator = checks_state.damage_coordinator()
    pending = _replacement_pending(coordinator)
    if os.path.lexists(pending):
        if os.path.lexists(coordinator.active_root):
            raise RecoveryBlocked("A new check damage journal overlaps a pending replacement")
        return True
    try:
        reconcile(settle_scored=False, lifecycle_locked=True)
    except RecoveryBusy:
        raise
    except RecoveryBlocked:
        os.replace(coordinator.active_root, pending)
        _durable_sync_directory(coordinator.journal_root)
        return True
    return False


def finish_world_replacement():
    """Retire the parked outgoing journal only once the selection is applied."""
    coordinator = checks_state.damage_coordinator()
    pending = _replacement_pending(coordinator)
    if os.path.lexists(pending):
        retired = os.path.join(coordinator.journal_root, "retired-" + uuid4().hex)
        os.replace(pending, retired)
        _durable_sync_directory(coordinator.journal_root)


@contextmanager
def boundary(claim=None, *, recovery_timeout=None):
    """Share the Save/Load/Reset fence. No provider work runs inside it."""
    from core.combat.invocation import require_current_invocation
    from core.managers.campaign_manager import _party_module_transition_lock
    from utils.capture.live_provider_call import _check_live_authority, get_live_turn_scope

    scope = get_live_turn_scope()
    with _party_module_transition_lock():
        _check_live_authority(scope)
        if claim is not None:
            require_current_invocation(claim)
        _recover_journals(recovery_timeout)
        yield


def stage(parameters, check_id, claim, expected_place=None):
    from core.managers import checks_runtime as runtime

    if not check_id:
        return {"error": SHAPE_CORRECTION}
    with boundary(claim, recovery_timeout=LEASE_TIMEOUT):
        existing = checks_state.load_checks_state().get("damageChecks", {}).get(check_id)
        if existing:
            if existing["stage"] == "scoring" or (existing["stage"] == "armed" and not existing["waits"]):
                return _score(check_id)
            if existing["stage"] == "scored":
                _apply(check_id)
            return {}
        actor = target(parameters.get("characterName"))
        place = runtime.current_place()
        if not actor or not place or (expected_place is not None and place != expected_place):
            return {"error": SHAPE_CORRECTION}
        hazard = _hazard(parameters, place)
        if hazard is None:
            return {"error": SHAPE_CORRECTION}
        binding, role, sheet = actor
        dc, stat = parameters["dc"], parameters["stat"]
        mode = parameters.get("mode")
        mode = mode if mode in checks.MODES else None
        net = checks.net_mode(sheet, stat, mode)
        waits = parameters.get("roller") != "engine" and role == "player" and net.mode != "fail"
        entry = {"characterName": binding["name"], "stat": stat, "dc": dc, "mode": mode,
                 "netMode": net.mode, "sources": net.sources, "faces": checks.faces_needed(net.mode),
                 "reason": str(parameters.get("reason") or "").strip(), "damageCheckId": check_id}
        if net.dice:
            entry["dice"] = [{key: die[key] for key in ("name", "count", "sides")} for die in net.dice]
        record = {"stage": "armed", "waits": waits, "actor": binding, "place": list(place),
                  "entry": entry, "stakes": hazard["failureDamage"], "hazardId": hazard["id"]}
        if not checks_state.arm_damage(check_id, record):
            line = (f"{binding['name']} {checks.label(stat)}: not resolved "
                    "(already waiting for the player's roll; not staged again)")
            checks_state.add_result(line)
            return {"resolved": line}
        return {"pending": runtime.public_check(entry)} if waits else _score(check_id)


def _still_here(record):
    from core.managers.combat_state import live_encounter_id
    from utils.encoding_utils import safe_json_load

    try:
        party = safe_json_load("party_tracker.json")
        if tuple(record["place"]) != check_hazards.place_of(party) or live_encounter_id(party, strict=True):
            return None
        actor = target(record["actor"]["name"], party, settling=True)
    except OSError as exc:
        if is_transient_filesystem_error(exc):
            raise RecoveryBusy("Check damage participant is busy") from exc
        raise
    return actor if actor and actor[0] == record["actor"] else None


def settle(entry, faces=None, *, declined=False):
    """Recheck the queued occurrence after the roll-answer reader returned."""
    from core.managers import checks_runtime as runtime

    check_id = entry["damageCheckId"]
    with boundary(recovery_timeout=LEASE_TIMEOUT):
        state = checks_state.load_checks_state()
        if not state["pending"] or state["pending"][0] != entry:
            return False
        record = state.get("damageChecks", {}).get(check_id)
        if not record or record["stage"] != "armed":
            return False
        if declined:
            line = f"{entry['characterName']} {checks.label(entry['stat'])}: not resolved (the player chose not to roll)"
            checks_state.complete_damage_score(check_id, line, None)
            return True
        outcome = _score(check_id, faces)
        if outcome.get("card"):
            runtime._show_check_receipt(outcome["card"])
        return True


def _score(check_id, faces=None):
    from core.managers.checks_runtime import _stealth_record

    record = checks_state.load_checks_state()["damageChecks"][check_id]
    entry = record["entry"]
    actor = _still_here(record)
    if not actor:
        checks_state.complete_damage_score(check_id, None, None)
        return {}
    binding, role, sheet = actor
    if record["stage"] == "armed":
        record = checks_state.begin_damage_score(check_id, {
            "faces": faces, "checkSeed": list(checks.fresh_seed()), "damageSeed": randbits(128),
            "concentrationSeed": list(checks.fresh_seed()),
            "sheetDigest": checks_state.damage_coordinator().snapshot(sheet).digest,
        })
    inputs = record["scoring"]
    if checks_state.damage_coordinator().snapshot(sheet).digest != inputs["sheetDigest"]:
        checks_state.complete_damage_score(check_id, None, None)
        return {}
    stat = entry["stat"]
    scored = checks.resolve(sheet, stat, dc=entry["dc"], mode=entry["mode"],
                            faces=inputs["faces"] or None, dice_seed=tuple(inputs["checkSeed"]))
    card = checks.describe(scored)
    line = card + (f" [{entry['reason']}]" if entry["reason"] else "")
    stealth = _stealth_record(binding["name"], stat, scored) if role == "player" else None
    damage = None
    if scored.ok and scored.success is False:
        stakes = record["stakes"]
        rng = random.Random(inputs["damageSeed"])
        drawn = [rng.randint(1, stakes["sides"]) for _ in range(stakes["count"])]
        damage = {"faces": drawn, "concentrationSeed": inputs["concentrationSeed"],
                  "sheetDigest": inputs["sheetDigest"]}
    checks_state.complete_damage_score(check_id, line, damage, stealth=stealth)
    if damage:
        try:
            _apply(check_id)
        except RecoveryBusy:
            pass
    return {"resolved": line, "card": card if scored.ok else None}


def _apply(check_id):
    from core.effects.effective import effective_sheet
    from core.managers.concentration_runtime import clear_record
    from core.nql import resources, stats

    coordinator = checks_state.damage_coordinator()
    before = coordinator.read_snapshot(checks_state.CHECKS_STATE_PATH)
    state = before.value
    record = state["damageChecks"][check_id]
    actor = _still_here(record)
    path = record["actor"]["path"]
    if not actor:
        checks_state.cancel_damage(check_id, "actor_or_place_changed")
        return
    try:
        sheet_before = coordinator.read_snapshot(path)
    except OSError as exc:
        if is_transient_filesystem_error(exc):
            raise RecoveryBusy("Check damage participant is busy") from exc
        raise
    if sheet_before.digest != record["draw"]["sheetDigest"]:
        checks_state.cancel_damage(check_id, "sheet_preimage_changed")
        return
    sheet = sheet_before.value
    maximum = effective_sheet(sheet).get("maxHitPoints")
    outcome = resources.run(
        sheet, {"hp": -sum(record["draw"]["faces"])},
        kind=record["stakes"].get("damageType"), max_hp=maximum if type(maximum) is int else None,
        request_id=check_id, concentration_seed=tuple(record["draw"]["concentrationSeed"]),
    )
    if not outcome.ok:
        warning("CHECK: damage settlement postponed", category="character_updates")
        return
    updated = outcome.sheet
    focus = stats.concentration_of(updated)
    if focus and outcome.concentration_ended:
        clear_record(updated, focus["group"])
        record["cleanup"] = {"group": focus["group"], "reason": outcome.concentration_ended}
    if updated["hitPoints"] <= 0 < sheet["hitPoints"]:
        effect = "unconscious"
    elif (updated["hitPoints"] < sheet["hitPoints"]
          or (updated.get("temporaryHitPoints") or 0) < (sheet.get("temporaryHitPoints") or 0)):
        effect = "hurt"
    else:
        effect = "unhurt"
    record.update(stage="applied", effect=effect, treated=outcome.treated,
                  hpLoss=sheet["hitPoints"] - updated["hitPoints"],
                  tempHpLoss=(sheet.get("temporaryHitPoints") or 0) - (updated.get("temporaryHitPoints") or 0),
                  unconscious=updated.get("status") == "unconscious")
    # The legacy concentration line exposes the hidden damage and save dice.
    # The sheet and the usual effects cleanup carry the outcome for this path.
    participants = [coordinator.participant(
        checks_state.CHECKS_STATE_PATH, ParticipantKind.CHECK_STATE, before, coordinator.snapshot(state))]
    if updated != sheet:
        participants.append(coordinator.participant(
            path, ParticipantKind.CHARACTER, sheet_before, coordinator.snapshot(updated)))
    # A prepared rollback restores the frozen scored draw. A new journal key
    # may try it again without replaying an already-aborted transaction.
    for _attempt in range(2):
        plan = coordinator.build_plan(transaction_key="check-" + uuid4().hex, operation="check_damage",
                                      participants=participants)
        try:
            coordinator.execute(plan, timeout_seconds=LEASE_TIMEOUT)
        except ReadOnlySaveStop:
            raise
        except TransactionBusyError:
            # No write starts without both participant leases. The scored
            # draw is durable and the check itself can still be reported.
            break
        except (OSError, TransactionError):
            try:
                _recover_journals(LEASE_TIMEOUT)
            except RecoveryBusy:
                break
            if checks_state.load_checks_state()["damageChecks"][check_id]["stage"] == "scored":
                continue
        _cleanup(check_id)
        return
    warning("CHECK: damage settlement postponed", category="character_updates")


def _cleanup(check_id):
    from core.managers.concentration_runtime import end_group

    record = checks_state.load_checks_state()["damageChecks"][check_id]
    if record.get("cleanup"):
        intent = record["cleanup"]
        end_group(intent["group"], {"minimum": "knocked unconscious"}.get(intent["reason"], intent["reason"]),
                  skip_caster=record["actor"]["name"], apply_now=True)
        checks_state.finish_damage_cleanup(check_id)


def reconcile(*, settle_scored=True, lifecycle_locked=False, recovery_timeout=None):
    """Recover first, then finish any durable scoring and effects work."""
    coordinator = checks_state.damage_coordinator()
    if not (os.path.lexists(_replacement_pending(coordinator)) or os.path.isdir(coordinator.active_root)
            or checks_state.load_checks_state().get("damageChecks")):
        return
    if lifecycle_locked:
        _recover_journals(recovery_timeout)
    with (nullcontext() if lifecycle_locked else boundary(recovery_timeout=recovery_timeout)):
        for key, record in checks_state.load_checks_state().get("damageChecks", {}).items():
            if record["stage"] == "applied" and record.get("cleanup"):
                _cleanup(key)
            elif settle_scored and record["stage"] == "scored":
                _apply(key)
            elif settle_scored and (record["stage"] == "scoring" or
                                    record["stage"] == "armed" and not record["waits"]):
                _score(key)
        _recover_journals(recovery_timeout)


def settlement_pending():
    return any(record["stage"] in ("scoring", "scored")
               or record["stage"] == "armed" and not record["waits"]
               for record in checks_state.load_checks_state().get("damageChecks", {}).values())


def reconcile_before_input(*, lifecycle_locked=False):
    """Retry briefly in session. An exhausted busy lease stays recoverable."""
    from utils.capture.live_provider_call import _interruptible_wait, get_live_turn_scope

    for attempt in range(3):
        try:
            reconcile(lifecycle_locked=lifecycle_locked, recovery_timeout=LEASE_TIMEOUT)
            if not settlement_pending():
                return True
        except RecoveryBusy:
            pass
        if attempt < 2:
            _interruptible_wait(0.1, get_live_turn_scope(), "Checking the campaign record...")
    return False


def live_packet():
    from utils.capture.live_provider_call import get_live_turn_scope
    return getattr(get_live_turn_scope(), "check_damage_packet", None)


def with_live_receipt(messages, task, carrier=None):
    from utils.capture.live_provider_call import get_live_turn_scope

    scope = get_live_turn_scope()
    packet = getattr(scope, "check_damage_packet", None)
    if not packet:
        return messages
    if task == "T067":
        carrier = packet.get("turnContent")
    revised = with_receipt(messages, packet, carrier=carrier) if carrier else messages
    packet[task] = revised is not messages
    return revised


def publication_receipt_ids():
    packet = live_packet()
    if packet and packet.get("T067") and packet.get("T065"):
        return tuple(row["checkId"] for row in packet["rows"])
    return ()


def acknowledge_publication():
    check_ids = publication_receipt_ids()
    if check_ids:
        checks_state.acknowledge_damage_ids(check_ids)


def with_receipt(messages, packet, *, carrier=None):
    """Keep this private addition paired to the canonical CHECK RESULTS text."""
    if not packet or not packet["rows"]:
        return messages
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        content = message.get("content")
        if not isinstance(content, str) or packet["checkNote"] not in content:
            continue
        if carrier is not None and content.strip() != carrier.strip():
            continue
        receipt = [{"result": row["result"], "effect": row["effect"]} for row in packet["rows"]]
        block = "CHECK DAMAGE (CHECK RESULTS index, starting at 1):\n" + json.dumps(
            receipt, ensure_ascii=True, separators=(",", ":"))
        revised = list(messages)
        revised[index] = dict(message, content=content.replace(
            packet["checkNote"], packet["checkNote"] + block + "\n", 1))
        return revised
    warning("CHECK: paired results unavailable in request", category="character_updates")
    return messages
