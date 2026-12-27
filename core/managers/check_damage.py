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
    ParticipantKind, TransactionAbortedError, TransactionBusyError, TransactionError,
    TransactionStalePlanError, _durable_sync_directory,
)
from utils.transient_filesystem import ReadOnlySaveStop

LEASE_TIMEOUT = 0.075
SHAPE_CORRECTION = "Use a matching local hazardId, or omit it for an unrelated check."


def _hazard(parameters, place):
    if (parameters.get("mode") not in (None, "normal", *checks.MODES)
            or parameters.get("roller") not in (None, "player", "engine")):
        return None
    return check_hazards.resolve(parameters, place)


def target(name, party=None):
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
    except (OSError, ValueError):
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


def _retire_interrupted():
    """Retire orphan journals without taking sheet leases or writing HP.

    If the sheet's atomic write already landed, retain its matching receipt.
    Otherwise the surviving check result is ordinary. Never replay an HP
    snapshot over a newer sheet or keep an interrupted draw eligible.
    """
    coordinator = checks_state.damage_coordinator()
    for folder in (coordinator.active_root, os.path.join(coordinator.journal_root, "replacement_pending")):
        try:
            names = sorted(name for name in os.listdir(folder) if name.endswith(".json"))
        except FileNotFoundError:
            continue
        except OSError:
            warning("CHECK: interrupted damage journal could not be read", category="character_updates")
            continue
        if not names:
            continue
        for name in names:
            try:
                journal, participants = coordinator._load_journal(os.path.join(folder, name))
                if journal["operation"] != "check_damage":
                    continue
                ledger = next(p for p in participants if p.kind is ParticipantKind.CHECK_STATE)
                sheet = next((p for p in participants if p.kind is ParticipantKind.CHARACTER), None)
                before = ledger.before.value["damageChecks"]
                after = ledger.after.value["damageChecks"]
                key, = (k for k, record in after.items()
                        if record["stage"] == "applied" and before[k]["stage"] == "scored")
                if sheet is not None and coordinator.read_snapshot(sheet.canonical_path).digest == sheet.post_hash:
                    checks_state.retain_applied_damage(key, after[key])
            except ReadOnlySaveStop:
                raise
            except (OSError, TransactionError, KeyError, ValueError, StopIteration):
                warning("CHECK: interrupted damage receipt unavailable", category="character_updates")
        try:
            retired = os.path.join(coordinator.journal_root, "retired-" + uuid4().hex)
            os.replace(folder, retired)
            _durable_sync_directory(coordinator.journal_root)
        except OSError:
            warning("CHECK: interrupted damage journal could not be retired", category="character_updates")


@contextmanager
def boundary(claim=None):
    """Share the Save/Load/Reset fence. No provider work runs inside it."""
    from core.combat.invocation import require_current_invocation
    from core.managers.campaign_manager import _visible_transition_lock
    from utils.capture.live_provider_call import _check_live_authority, get_live_turn_scope

    scope = get_live_turn_scope()
    with _visible_transition_lock("roll_damage", scope=scope):
        _check_live_authority(scope)
        if claim is not None:
            require_current_invocation(claim)
        yield


def stage(parameters, check_id, claim, expected_place=None):
    from core.managers import checks_runtime as runtime

    if not check_id:
        return {"error": SHAPE_CORRECTION}
    with boundary(claim):
        existing = checks_state.load_checks_state().get("damageChecks", {}).get(check_id)
        if existing:
            if existing["stage"] in ("scoring", "scored") or (existing["stage"] == "armed" and not existing["waits"]):
                checks_state.cancel_damage(check_id, "interrupted")
            return {}
        actor = target(parameters.get("characterName"))
        place = runtime.current_place()
        if not actor or not place or (expected_place is not None and place != expected_place):
            return {"error": SHAPE_CORRECTION}
        hazard = _hazard(parameters, place)
        if hazard is None:
            return {"error": SHAPE_CORRECTION}
        binding, role, sheet = actor
        dc, stat = parameters["dc"], checks.stat_id(parameters["stat"])
        mode = parameters.get("mode")
        mode = mode if mode in checks.MODES else None
        net = checks.net_mode(sheet, stat, mode)
        waits = parameters.get("roller") != "engine" and role == "player" and net.mode != "fail"
        entry = {"characterName": binding["name"], "stat": stat, "dc": dc, "mode": mode,
                 "netMode": net.mode, "sources": net.sources, "faces": checks.faces_needed(net.mode),
                 "reason": str(parameters.get("reason") or "").strip(), "damageCheckId": check_id,
                 **runtime.asked_from()}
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
    from core.managers.checks_runtime import current_place
    from core.managers.combat_state import live_encounter_id
    from utils.encoding_utils import safe_json_load

    party = safe_json_load("party_tracker.json")
    if tuple(record["place"]) != current_place() or live_encounter_id(party, strict=True):
        return None
    actor = target(record["actor"]["name"], party)
    return actor if actor and actor[0] == record["actor"] else None


def settle(entry, faces=None, *, declined=False):
    """Recheck the queued occurrence after the roll-answer reader returned."""
    from core.managers import checks_runtime as runtime

    check_id = entry["damageCheckId"]
    with boundary():
        state = checks_state.load_checks_state()
        if not state["pending"] or state["pending"][0] != entry:
            return False
        record = state.get("damageChecks", {}).get(check_id)
        if not record or record["stage"] != "armed":
            return False
        if declined:
            line = f"{entry['characterName']} {checks.label(entry['stat'])}: not resolved (the player chose not to roll)"
            return checks_state.complete_damage_score(check_id, line, None)
        outcome = _score(check_id, faces)
        if outcome.get("card"):
            runtime._show_check_receipt(outcome["card"], stat=entry["stat"])
        return bool(outcome.get("settled"))


def _score(check_id, faces=None):
    from core.managers.checks_runtime import _stealth_record, _won_record

    record = checks_state.load_checks_state()["damageChecks"][check_id]
    entry = record["entry"]
    actor = _still_here(record)
    if not actor:
        return {"settled": checks_state.complete_damage_score(check_id, None, None)}
    binding, role, sheet = actor
    stat = entry["stat"]
    scored = checks.resolve(sheet, stat, dc=entry["dc"], mode=entry["mode"],
                            faces=faces or None, dice_seed=checks.fresh_seed())
    card = checks.describe(scored)
    line = card + (f" [{entry['reason']}]" if entry["reason"] else "")
    stealth = _stealth_record(binding["name"], stat, scored) if role == "player" else None
    damage = None
    if scored.ok and scored.success is False:
        stakes = record["stakes"]
        rng = random.Random(randbits(128))
        drawn = [rng.randint(1, stakes["sides"]) for _ in range(stakes["count"])]
        damage = {"faces": drawn, "concentrationSeed": list(checks.fresh_seed()),
                  "sheetDigest": checks_state.damage_coordinator().snapshot(sheet).digest}
    won = _won_record(binding["name"], role, scored, entry["reason"])
    if not checks_state.complete_damage_score(check_id, line, damage, stealth=stealth, won=won):
        return {}
    if damage:
        _apply(check_id)
    return {"settled": True, "resolved": line, "card": card if scored.ok else None}


def _apply(check_id):
    from core.effects.effective import effective_sheet
    from core.managers.concentration_runtime import clear_record
    from core.nql import resources, stats

    coordinator = checks_state.damage_coordinator()
    try:
        before = coordinator.read_snapshot(checks_state.CHECKS_STATE_PATH)
    except OSError:
        # No transaction started. The persisted score can still be consumed.
        return
    state = before.value
    record = state.get("damageChecks", {}).get(check_id)
    if not record or record["stage"] != "scored":
        return
    path = record["actor"]["path"]
    try:
        actor = _still_here(record)
        sheet_before = coordinator.read_snapshot(path)
    except OSError:
        checks_state.cancel_damage(check_id, "sheet_unavailable")
        return
    if not actor or sheet_before.digest != record["draw"]["sheetDigest"]:
        checks_state.cancel_damage(check_id, "sheet_or_binding_changed")
        return
    sheet = sheet_before.value
    maximum = effective_sheet(sheet).get("maxHitPoints")
    outcome = resources.run(
        sheet, {"hp": -sum(record["draw"]["faces"])},
        kind=record["stakes"].get("damageType"), max_hp=maximum if type(maximum) is int else None,
        request_id=check_id, concentration_seed=tuple(record["draw"]["concentrationSeed"]),
    )
    if not outcome.ok:
        checks_state.cancel_damage(check_id, "engine_refused")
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
    # Both leases must be acquired before the coordinator writes a PREPARED
    # journal. Retry once while this check still owns the turn, then close it.
    for _attempt in range(2):
        plan = coordinator.build_plan(transaction_key="check-" + uuid4().hex, operation="check_damage",
                                      participants=participants)
        try:
            coordinator.execute(plan, timeout_seconds=LEASE_TIMEOUT)
        except ReadOnlySaveStop:
            raise
        except TransactionBusyError:
            reason = "lease_busy"
        except TransactionAbortedError:
            reason = "rolled_back"
        except TransactionStalePlanError:
            reason = "sheet_or_binding_changed"
            break
        except (OSError, TransactionError):
            _retire_interrupted()
            if checks_state.load_checks_state()["damageChecks"][check_id]["stage"] == "applied":
                _cleanup(check_id)
                return
            reason = "write_interrupted"
            break
        else:
            _cleanup(check_id)
            return
    checks_state.cancel_damage(check_id, reason)


def _cleanup(check_id):
    from core.managers.concentration_runtime import end_group

    record = checks_state.load_checks_state()["damageChecks"][check_id]
    if record.get("cleanup"):
        intent = record["cleanup"]
        end_group(intent["group"], {"minimum": "knocked unconscious"}.get(intent["reason"], intent["reason"]),
                  queue_only=True)
        checks_state.finish_damage_cleanup(check_id)


def finish_interrupted_checks(*, lifecycle_locked=False):
    """Close discarded attempts at startup or when taking a snapshot."""
    with (nullcontext() if lifecycle_locked else boundary()):
        _retire_interrupted()
        for key, record in checks_state.load_checks_state().get("damageChecks", {}).items():
            if record["stage"] in ("scoring", "scored") or record["stage"] == "armed" and not record["waits"]:
                checks_state.cancel_damage(key, "interrupted")
            elif record["stage"] == "applied" and record.get("cleanup"):
                _cleanup(key)


def live_packet():
    from utils.capture.live_provider_call import get_live_turn_scope
    return getattr(get_live_turn_scope(), "check_damage_packet", None)


def live_receipt_and_reminder(messages, task, carrier=None):
    """Pair the receipt here, but leave the reminder for the very end of this request."""
    packet = live_packet()
    if not packet:
        return messages, None
    if task == "T067":
        carrier = packet.get("turnContent")
    revised = with_receipt(messages, packet, carrier=carrier) if carrier else messages
    packet[task] = revised is not messages
    if not packet[task] or packet.get("told"):
        return revised, None
    reminder = " ".join(
        f"Engine note: the damage for check result {row['result']} has already been taken "
        "from the sheet. Do not take it again."
        for row in packet["rows"] if row["effect"] in ("hurt", "unconscious")
    )
    return revised, reminder


def publication_receipt_ids():
    packet = live_packet()
    if packet and packet.get("T067") and packet.get("T065") and not packet.get("told"):
        return tuple(row["checkId"] for row in packet["rows"])
    return ()


def untold():
    """Whether the storyteller was handed damage that this turn's words are to tell.
    publication_receipt_ids() is empty until the reviewer has read it too."""
    packet = live_packet()
    return bool(packet and packet.get("T067") and not packet.get("told"))


def acknowledge_publication():
    check_ids = publication_receipt_ids()
    if check_ids:
        checks_state.acknowledge_damage_ids(check_ids)
        # A later draft of the same turn does not tell it again.
        live_packet()["told"] = True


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
