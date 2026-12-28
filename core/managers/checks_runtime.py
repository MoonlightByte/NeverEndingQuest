"""rollCheck staging, the player's answer to an open roll, and the DM Note line (C2a).

A submitted roll is player input: a check the DM asks for waits until the
player's next line answers it, and its result line is in the DM Note of the
turn that line starts. Bare numbers and a blank line call no model; any other
line is read by T126, and code acts on its typed answer (#1118 item 4).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional
from uuid import uuid4
from weakref import WeakKeyDictionary

from core.managers import checks_state, roll_prompt
from core.managers.effects_runtime import _resolve_character
from core.nql import checks
from utils.enhanced_logger import info, warning


def _is_player(role: Optional[str]) -> bool:
    return str(role or "").lower() == "player"


def _stealth_record(name: Any, stat: Any, result: Any) -> Optional[Dict[str, Any]]:
    """#2127 B8: the typed record of a scored Stealth check against a DC, kept
    beside its result line for the next DM turn; None for any other check.
    Callers pass it for the player's own checks only (a companion's or NPC's
    Stealth neither surprises the monsters nor blocks the player's success)."""
    if stat != "skill:stealth" or type(getattr(result, "success", None)) is not bool:
        return None
    record = {"characterName": str(name), "skill": "stealth", "success": result.success}
    place = current_place()
    if place:
        # #2151: the place it was scored at, for the standing record (checks_state.placeStealth).
        record["place"] = {"module": place[0], "locationId": place[1]}
    return record


def _won_record(name: Any, role: Any, result: Any, reason: Any) -> Optional[Dict[str, Any]]:
    """#2577: the typed record of a check won against a DC, for won_before_line,
    won_here_line and the journal; None for any other check, and for anyone who is
    not in the party. A missed one is marked "missed" and is kept for the quests' parts only."""
    if (type(getattr(result, "success", None)) is not bool or not reason
            or type(result.total) is not int or type(result.dc) is not int):
        return None
    if not _is_player(role):
        from core.managers.check_damage import target

        if target(name) is None:
            return None
    place = current_place()
    if not place:
        return place
    from utils.quest_record import logged

    # The place's name and how long each quest's log is now: for the journal's note (won_notes).
    return {"stat": result.stat, "total": result.total, "dc": result.dc, "reason": reason, "place": list(place),
            "placeName": _place_now()[2], "logged": logged(place[0]), **({} if result.success else {"missed": True})}


def current_place() -> Optional[tuple]:
    """#2151: the party's (module, current location id) from party_tracker.json,
    or None when it cannot be read or names no location."""
    now = _place_now()
    return now and now[:2]


def _place_now() -> Optional[tuple]:
    """current_place with the location's name as the tracker has it ("" when it has none)."""
    from utils.encoding_utils import safe_json_load

    try:
        tracker = safe_json_load("party_tracker.json")
    except (OSError, ValueError):
        return None
    if not isinstance(tracker, dict):
        return None
    location_id = (tracker.get("worldConditions") or {}).get("currentLocationId") if isinstance(
        tracker.get("worldConditions"), dict) else None
    module = tracker.get("module")
    if not isinstance(module, str) or not isinstance(location_id, str) or not location_id:
        return None
    name = tracker["worldConditions"].get("currentLocation")
    return module, location_id, name if isinstance(name, str) else ""


def stat_block_here(name: Any, party: Any) -> Optional[Dict[str, Any]]:
    """#2577: the stat block, under its roster name, of the one creature the engine lists under exactly this
    name (case and "_" aside) at the party's place: a single one, standing or recorded as surrendered. None
    for a group, for a name two of them share, for anyone with a character sheet or without a stat block, and
    when nothing can be read."""
    from core.managers.campaign_manager import default_visible_waits
    from core.nql import occupants, stats
    from utils.encoding_utils import safe_json_load
    from utils.module_path_manager import ModulePathManager
    from utils.npc_name_normalizer import exact_character_reference

    party = party if isinstance(party, dict) else {}
    location_id = (party.get("worldConditions") or {}).get("currentLocationId")
    module = party.get("module")
    if (not (isinstance(name, str) and name.strip() and location_id and module)
            or exact_character_reference(name, party) is not None):
        return None
    place = occupants.place_id(module, location_id)

    def plain(text):
        return " ".join(str(text or "").lower().replace("_", " ").split())

    def single(row):
        tally = row.get("tally") or []
        return row.get("count") == 1 or (row.get("count") == 0 and len(tally) == 1
                                         and tally[0].get("outcome") == "surrendered" and tally[0].get("count") == 1)

    # S8 class 4: this engine read waits visibly and can be interrupted.
    with default_visible_waits("who_is_here"):
        response = occupants.request(view=(place,), create=False)
    if not response or not response.get("ok"):
        return None
    found = [row for row in (response.get("live_state") or {}).get("occupants") or []
             if row.get("location") == place and row.get("kind") == "creatures" and plain(row.get("name")) == plain(name)]
    if len(found) != 1 or not single(found[0]) or not found[0].get("type"):
        return None
    try:
        block = safe_json_load(ModulePathManager(module).get_monster_path(found[0]["type"]))
    except (OSError, ValueError):
        return None
    if not isinstance(block, dict) or not isinstance(block.get("abilities"), dict):
        return None
    block = dict(block, name=found[0]["name"])
    bonus = stats.proficiency_bonus_for_cr(block.get("challengeRating"))
    if block.get("level") is None and bonus:
        # The engine reads the Proficiency Bonus from a level; this is the first level that has the one of its CR.
        block["level"] = 4 * bonus - 7
    return block


# A fallback to ordinary scoring leaves no durable door receipt. Remember
# dispatches only while the invocation lives, under the campaign fence.
_dispatched_checks = WeakKeyDictionary()


def stage_roll_check(parameters: Dict[str, Any], *, check_id=None, claim=None, expected_place=None) -> Dict[str, Any]:
    """Validate a rollCheck action and either resolve it now or hold it for the player's answer."""
    from core.managers import check_damage, check_doors
    from core.managers.check_hazards import place_of
    from utils.encoding_utils import safe_json_load
    from utils.transient_filesystem import ReadOnlySaveStop

    if "doorId" not in parameters and "methodId" not in parameters:
        return _stage(parameters, check_id, claim, expected_place, None)

    with check_damage.boundary(claim):
        try:
            # A replay is decided by the accepted action alone. Do not
            # reinterpret it against a different or unreadable declaration.
            if claim and check_id in _dispatched_checks.get(claim, ()):
                return {}
            state = checks_state.load_checks_state()
            rows = state.get("doorChecks", {})
            if not isinstance(rows, dict):
                return {"error": "The check could not be staged safely."}
            if check_id and (check_id in rows or any(
                    e.get("doorCheckId") == check_id for e in state["pending"])):
                return {}
            party = safe_json_load("party_tracker.json")
            place = place_of(party)
            declared = check_doors.pairs(place[0]) if place else None
        except ReadOnlySaveStop:
            raise
        except (OSError, ValueError):
            return {"error": "The check could not be staged safely."}
        key = parameters.get("doorId")
        if declared and (not isinstance(key, str) or not key or key in declared):
            door = check_doors.bind(parameters, place, party, (declared, rows))
            if not door or "hazardId" in parameters or (expected_place and expected_place != place):
                return {"error": "The check could not be staged safely."}
            outcome = _stage(parameters, check_id or uuid4().hex, claim, expected_place, door)
        else:
            outcome = _stage(parameters, check_id, claim, expected_place, None, party)
        if claim and check_id and not outcome.get("error"):
            _dispatched_checks.setdefault(claim, set()).add(check_id)
        return outcome


def _stage(parameters, check_id, claim, expected_place, door, party=...):
    from core.managers import check_doors
    from core.nql import event_xp

    if "hazardId" in parameters:
        from core.managers import check_damage
        return check_damage.stage(parameters, check_id, claim, expected_place)
    name = parameters.get("characterName")
    if not isinstance(name, str) or not name.strip():
        return {"error": "rollCheck requires characterName."}
    stat = checks.stat_id(parameters.get("stat"))
    if stat is None:
        # Fail forward: the turn goes on and the DM reads why next turn.
        line = (f"{name} check {parameters.get('stat')!r}: not resolved (stat must be exactly one of "
                f"{', '.join(checks.STATS)}; issue rollCheck again)")
        checks_state.add_result(line)
        warning(f"CHECK: {line}", category="character_updates")
        return {"resolved": line}
    dc = parameters.get("dc")
    if dc is not None and (type(dc) is not int or dc < 1):
        return {"error": "rollCheck: dc must be a positive whole number or omitted."}
    mode = parameters.get("mode")
    if mode is not None and mode not in ("normal",) + checks.MODES:
        return {"error": "rollCheck: mode must be advantage, disadvantage or omitted."}
    if mode == "normal":
        mode = None
    roller = parameters.get("roller") or "player"
    if roller not in ("player", "engine"):
        return {"error": "rollCheck: roller must be player or engine."}
    from utils.encoding_utils import safe_json_load

    if not door and party is ...:
        party = safe_json_load("party_tracker.json")
    block = None if door else stat_block_here(name, party)
    if door:
        binding, role, sheet = door
        resolved = binding["actor"]["name"]
    elif block is not None:
        resolved, role, sheet = block["name"], "monster", block
    else:
        resolved, role, _path, sheet = _resolve_character(name)
    reason = str(parameters.get("reason") or "").strip()
    entry = {"characterName": resolved, "stat": stat, "dc": dc}
    if door:
        entry.update(door=binding, doorCheckId=check_id)
    if roller == "engine" or not _is_player(role):
        result = checks.resolve(sheet, stat, dc=dc, mode=mode)
        line = checks.describe(result) + (f" [{reason}]" if reason else "")
        won = None if door else _won_record(resolved, role, result, reason)
        checks_state.add_result(line, stealth=_stealth_record(resolved, stat, result) if not door and _is_player(role) else None,
                                # A creature's failed roll is not the party's failure: the turn keeps its leads.
                                failed=result.success is False and block is None, won=won,
                                door=check_doors.receipt(entry, result) if door else None)
        event_xp.dealt_with(won)
        info(f"CHECK: {line}", category="character_updates")
        return {"resolved": line}
    net = checks.net_mode(sheet, stat, mode)
    if net.reason:
        warning(f"CHECK: {resolved}: roll mode not read ({net.reason}); asking for one die", category="character_updates")
    if net.mode == "fail":
        result = checks.resolve(sheet, stat, dc=dc, mode=mode)
        line = checks.describe(result) + (f" [{reason}]" if reason else "")
        checks_state.add_result(line, stealth=_stealth_record(resolved, stat, result) if not door and _is_player(role) else None,
                                failed=result.success is False,
                                door=check_doors.receipt(entry, result) if door else None)
        info(f"CHECK: {line}", category="character_updates")
        return {"resolved": line}
    entry.update(mode=mode, netMode=net.mode, sources=net.sources, faces=checks.faces_needed(net.mode),
                 reason=reason, **asked_from())
    entry.update(_added(net))
    if not checks_state.add_pending(entry, current_place()):
        # #1118 item 4: a check persists across turns; asking for it again stages nothing new.
        line = f"{resolved} {checks.label(stat)}: not resolved (already waiting for the player's roll; not staged again)"
        checks_state.add_result(line)
        info(f"CHECK: {line}", category="character_updates")
        return {"resolved": line}
    info(f"CHECK: pending for {resolved}: {checks.label(stat)} ({net.mode}, {entry['faces']} dice)", category="character_updates")
    return {"pending": public_check(entry) if door else entry}


# {"tick", "place"} at the last end of effects, which stands before every turn: what was over by then is over.
_TURN_FROM: Optional[Dict[str, Any]] = None


def asked_from() -> Dict[str, Any]:
    """The waiting check's own note of the turn that asks for it ({} when the party has rested in it)."""
    return {"askedFrom": dict(_TURN_FROM)} if _TURN_FROM is not None else {}


def lasting_for_rolls(sheets: Dict[str, Any], now: int, *, rest: bool = False) -> Dict[str, Any]:
    """``sheets`` as the engine should end their effects at ``now``. The time that passes in the reply that asks for a
    roll ends no effect that helps it before the player has rolled: that one gets a deadline just after ``now``.
    It holds while the roll waits, the party stays and the clock does not move on; a rest ends it at once."""
    global _TURN_FROM
    waiting, place = checks_state.pending_checks(), current_place()
    _TURN_FROM = {"tick": now, "place": list(place)} if place and not rest else None
    if rest:
        checks_state.renew_pending([(entry, {key: value for key, value in entry.items() if key != "askedFrom"})
                                    for entry in waiting if "askedFrom" in entry])
        return sheets
    stamped = [(entry, dict(entry, waitsAt=now)) for entry in waiting if "askedFrom" in entry and "waitsAt" not in entry]
    if stamped:
        checks_state.renew_pending(stamped)
        waiting = checks_state.pending_checks()
    held: Dict[str, Any] = {}
    for entry in waiting:
        asked, name = entry.get("askedFrom"), entry.get("characterName")
        if (isinstance(asked, dict) and place and asked.get("place") == list(place) and entry.get("waitsAt") == now
                and name in sheets):
            for effect in _counting_on(sheets[name], entry, asked["tick"], now):
                held.setdefault(name, []).append(effect)
    out = dict(sheets)
    for name, effects in held.items():
        out[name] = dict(sheets[name], temporaryEffects=[
            dict(effect, expiresTick=now + 1) if effect in effects else effect
            for effect in sheets[name]["temporaryEffects"]])
    return out


def _counting_on(sheet: Dict[str, Any], entry: Dict[str, Any], since: int, now: int) -> List[Dict[str, Any]]:
    """The effects that are over between ``since`` and ``now`` and that help the waiting check: the engine scores it
    worse without them. One that hinders it, or helps and hinders it alike, ends with its time."""
    from core.nql import effects as nql_effects

    due = [effect for effect in nql_effects.timed_effects(sheet) if since < effect["expiresTick"] <= now]

    def scored(*held):
        net = checks.net_mode(dict(sheet, temporaryEffects=[
            effect for effect in sheet["temporaryEffects"] if effect in held or effect not in due]),
            entry["stat"], entry.get("mode"))
        return checks.mean_total(net)

    plain = scored() if due else 0.0
    # Each one for itself, beside what does not end: two of a kind both help, and a hindrance hides no help.
    return [effect for effect in due if scored(effect) > plain]


def renewed_card(entry: Dict[str, Any]) -> Dict[str, Any]:
    """The waiting check with its dice as the sheet has them now, kept so: what the card shows is what is scored. A
    condition or a spell may have begun or ended since the check was asked for."""
    from core.combat.invocation import InvocationSupersededError
    from utils.capture.live_provider_call import LiveProviderSuperseded
    from utils.transient_filesystem import ReadOnlySaveStop

    try:
        _resolved, _role, _path, sheet = _resolve_character(entry["characterName"])
        net = checks.net_mode(sheet, entry["stat"], entry.get("mode"))
        if net.reason or net.mode == "fail":
            return entry
        now = {**{key: value for key, value in entry.items() if key != "dice"}, "netMode": net.mode,
               "sources": net.sources, "faces": checks.faces_needed(net.mode), **_added(net)}
        return now if now != entry and checks_state.renew_pending([(entry, now)]) else entry
    except (LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop):
        raise
    except Exception as exc:  # the card as it was asked for
        warning(f"CHECK: card not renewed ({type(exc).__name__}: {exc})", category="character_updates")
        return entry


def _added(net: checks.RollMode) -> Dict[str, Any]:
    """#889: an added die (Guidance, Bless) is the game's to roll."""
    return {"dice": [{key: die[key] for key in ("name", "count", "sides")} for die in net.dice]} if net.dice else {}


def fitting_faces(text: Any, count: int, sides: int) -> Any:
    """The fast path for an open roll (#1118; D-KW-1; bare numbers are values per #1118 owner direction):
    [] for a blank line or the exact D-KW-1 line (the game rolls), the faces for bare whole numbers that fit
    ``count`` dice of ``sides``, ("unfitting", values) for bare whole numbers that do not, and None for any
    other line (read by T126)."""
    from core.managers.combat_orchestrator import _FACE_LIST, _lets_the_game_roll

    if text is None or not str(text).strip() or _lets_the_game_roll(text):
        return []
    if not _FACE_LIST.match(str(text)):
        return None
    values = [int(value) for value in re.findall(r"\d+", str(text))]
    if len(values) != count or any(v < 1 or v > sides for v in values):
        return ("unfitting", values)
    return values


def parse_faces(text: str, count: int) -> Optional[List[int]]:
    """Whole numbers 1-20 in the required count, or [] for a blank line; None when it is neither."""
    if text is None or not text.strip():
        return []
    faces = fitting_faces(text, count, 20)
    return faces if isinstance(faces, list) and faces else None


def new_message_id() -> str:
    """A fresh player-output message id (the web cache keys a record by it)."""
    return f"msg-{uuid4().hex}"


def _show_check_receipt(content: str, message_id: Optional[str] = None, *, stat=None) -> None:
    """Show the player the scored check at once (#530). The DM narrates it next turn without the numbers.
    A record shown again under its own ``message_id`` (a dice card, #1118) is not shown twice on the web."""
    from web.shared_state import emit_player_output, has_player_output_sink
    has_sink = has_player_output_sink()
    # Only a scored check has this typed stat. Leave the DM's result untouched.
    heading = {}
    if stat and stat.partition(":")[0] in ("skill", "check"):
        heading["completed_check"] = checks.label(stat)
    if emit_player_output({"type": "system", "content": content, **heading,
                           "message_id": message_id or new_message_id()}) is True:
        return
    if not has_sink:
        print(content)


def _card_ask(entry: Dict[str, Any]) -> str:
    """The waiting check as its card shows it: label, name and reason (#1734 panel; #1975: the ask T126 is shown)."""
    reason = str(entry.get("reason") or "").rstrip(". ")
    return f"{checks.label(entry['stat'])} for {entry.get('characterName')}" + (f": {reason}" if reason else "")


def _roll_prompt_line(entry: Dict[str, Any]) -> str:
    """The console's roll panel (#1734): the waiting check for the read prompt, from typed fields only."""
    what = _card_ask(entry)
    two = entry.get("faces") == 2
    dice = f"Two d20s, {entry.get('netMode')}: type them" if two else "One d20: type it"
    return f'[{what}. {dice}, or "roll"] '


def _hit_die_roll(entry: Dict[str, Any]) -> Dict[str, Any]:
    """The typed roll of a held rest (#1811): the hit dice the read's settle takes."""
    return {"kind": "hitDie", "label": f"Hit die for {entry.get('characterName')}",
            "dice": [{"count": entry.get("count"), "sides": entry.get("die")}], "eachDie": entry.get("count") != 1}


def public_check(entry):
    fields = ("characterName", "stat", "dc", "mode", "netMode", "sources", "faces", "reason", "dice")
    return {key: entry[key] for key in fields if key in entry}


def read_player_line(read: Callable[[str], str], prompt: str) -> str:
    """The free-command read (#1118 item 4). While a check heads the queue its panel is published for this
    read and cleared once the read returns or raises; the line read is the answer (the settle takes it).
    #1630: the input opens (status ready) only after the panel is published, so a client never sees an open
    input without the waiting check's panel; a failed publish still opens it. #1734: the panel is the request,
    whether or not the narration asked; with no frontend to show it, the read prompt carries it. #1811: a held
    rest, which the same settle takes after any check, opens its typed roll for this read too."""
    from core.managers.status_manager import status_ready
    from web.shared_state import has_player_output_sink

    from utils.player_notice import read_action_line

    pending = [renewed_card(entry) for entry in checks_state.pending_checks()[:1]]
    rest = None if pending else checks_state.pending_rest()
    roll_prompt.mark_free_read(True)
    try:
        try:
            if pending:
                roll_prompt.publish({**public_check(pending[0]), "label": checks.label(pending[0]["stat"])})
            elif rest:
                roll_prompt.open_line(_hit_die_roll(rest))
        finally:
            status_ready()
        return read_action_line(read, _roll_prompt_line(pending[0]) + prompt if pending and not has_player_output_sink() else prompt)
    finally:
        roll_prompt.mark_free_read(False)
        if pending:
            roll_prompt.publish(None)
        elif rest:
            roll_prompt.open_line(None)


@dataclass
class CheckSettlement:
    """Private to one input. Positions are one-based, first in the write
    batch and then in CHECK RESULTS. Never reconstruct this from history."""
    entry: Dict[str, Any]
    score: checks.CheckResult
    position: int = 0
    result_number: int = 0


def settle_pending_rolls(line: str, conversation_history: Any) -> Dict[str, Any]:
    """Settle the open roll with the line the player typed (#1118 items 3 and 4).

    The check at the head of the queue comes first; the short rest held for the
    player's hit dice is offered only when no check waits. The placement, fast
    path and result are ``settle_pending_rest``'s, plus "kind" ("check" or
    "hitDie"): the request this line answered.
    """
    pending = checks_state.pending_checks()
    if pending:
        return _settle_pending_check(pending[0], line, conversation_history)
    result = settle_pending_rest(line, conversation_history)
    result["kind"] = "hitDie"
    return result


def _settle_pending_check(entry: Dict[str, Any], line: str, conversation_history: Any) -> Dict[str, Any]:
    """A fitting answer or a request to roll scores the check, a decline closes it, and any other line
    leaves it waiting: the DM answers the line and asks again (#1118 item 4)."""
    from core.combat.invocation import InvocationSupersededError
    from core.managers import check_damage
    from core.nql import event_xp
    from utils.capture.live_provider_call import (
        LiveProviderCompletedError, LiveProviderSuperseded, get_live_turn_scope)
    from utils.transient_filesystem import ReadOnlySaveStop

    result = {"kind": "check", "pending": True, "settled": False, "unfitting": None, "readerUnavailable": False,
              "providerError": None}
    name, count = entry.get("characterName"), entry.get("faces")
    label = checks.label(entry.get("stat"))
    try:
        answer = fitting_faces(line, count, 20)
        if isinstance(answer, tuple):
            result["unfitting"] = answer[1]
            return result
        if answer is None:
            from core.ai.roll_answer import read_roll_answer, request_payload

            try:
                read = read_roll_answer(request_payload(
                    f"{label} for {name}", "check", [{"count": count, "sides": 20}], True,
                    _card_ask(entry), line))
            except LiveProviderCompletedError as exc:
                result["providerError"] = exc
                return result
            scope = get_live_turn_scope()
            if scope is not None and scope.is_superseded():
                return result
            kind = read.get("kind")
            if read.get("readerUnavailable"):
                result["readerUnavailable"] = True
                return result
            if kind == "decline":
                if "damageCheckId" in entry:
                    result["settled"] = check_damage.settle(entry, declined=True)
                    return result
                result["settled"] = checks_state.complete_pending(
                    entry, f"{name} {label}: not resolved (the player chose not to roll)")
                return result
            if kind == "let_game_roll":
                answer = []
            elif kind == "faces":
                values = read.get("values") or []
                faces = values[0] if len(values) == 1 else [v for group in values for v in group]
                if (len(values) != 1 or len(faces) != count
                        or any(type(f) is not int or f < 1 or f > 20 for f in faces)):
                    result["unfitting"] = faces
                    return result
                answer = faces
            else:
                return result
        scope = get_live_turn_scope()
        if scope is not None and scope.is_superseded():
            return result
        if "damageCheckId" in entry:
            result["settled"] = check_damage.settle(entry, faces=answer)
            return result
        if "door" in entry:
            from core.managers import check_doors
            outcome = check_doors.settle(entry, answer, result)
            if outcome is not None:
                return outcome
            # Readable declaration without this pair: ordinary scoring below.
            # Keep the exact queued entry for the atomic head comparison.
        try:
            _resolved, _role, _path, sheet = _resolve_character(name)
            scored = checks.resolve(sheet, entry["stat"], dc=entry.get("dc"), mode=entry.get("mode"),
                                    faces=answer or None)
        except (LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop):
            raise
        except Exception as exc:  # the sheet vanished or the engine is down: the DM hears why
            warning(f"CHECK: {name}: not resolved ({exc})", category="character_updates")
            result["settled"] = checks_state.complete_pending(
                entry, f"{name} {label}: not resolved (rules engine unavailable)")
            return result
        result_line = checks.describe(scored) + (f" [{entry['reason']}]" if entry.get("reason") else "")
        settlement = CheckSettlement(entry, scored) if scored.ok and _is_player(_role) else None
        won = _won_record(name, _role, scored, entry.get("reason"))
        if not checks_state.complete_pending(entry, result_line, settlement=settlement,
                                             stealth=_stealth_record(name, entry.get("stat"), scored),
                                             failed=scored.success is False, won=won):
            return result
        result["settled"] = True
        if settlement is not None:
            result["settlement"] = settlement
        if scored.ok:
            _show_check_receipt(checks.describe(scored), stat=scored.stat)
        info(f"CHECK: {result_line}", category="character_updates")
        event_xp.dealt_with(won)  # after the dice are shown: a foe without a stat block gets one first
        return result
    except (LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop):
        raise
    except Exception as exc:
        warning(f"CHECK: settle_failed for {name}: {type(exc).__name__}: {exc}", category="character_updates")
        result["readerUnavailable"] = True
        return result


def settle_pending_rest(line: str, conversation_history: Any) -> Dict[str, Any]:
    """Settle the short rest held for the player's hit dice with the line they typed (#1118 item 3).

    Runs inside the turn's live scope, before the DM note is built. The fast path
    (a blank line, the D-KW-1 line, bare numbers) calls no model; any other line
    is read by T126. Returns {"pending", "settled", "unfitting", "readerUnavailable",
    "providerError"}: a completed provider error from T126 is handed back (the
    turn's own policy decides), and the held rest stays.
    """
    from core.combat.invocation import InvocationSupersededError
    from utils.capture.live_provider_call import (
        LiveProviderCompletedError, LiveProviderSuperseded, get_live_turn_scope)
    from utils.transient_filesystem import ReadOnlySaveStop

    result = {"pending": False, "settled": False, "unfitting": None, "readerUnavailable": False,
              "providerError": None}
    entry = checks_state.pending_rest()
    if entry is None:
        return result
    result["pending"] = True
    name, die, count = entry.get("characterName"), entry.get("die"), entry.get("count")
    taken = False
    try:
        answer = fitting_faces(line, count, die)
        if isinstance(answer, tuple):
            result["unfitting"] = answer[1]
            return result
        if answer is None:
            from core.ai.roll_answer import read_roll_answer, request_payload

            try:
                read = read_roll_answer(request_payload(
                    f"Hit die for {name}", "hitDie", [{"count": count, "sides": die}], True,
                    f"Hit die for {name}", line))
            except LiveProviderCompletedError as exc:
                result["providerError"] = exc
                return result
            scope = get_live_turn_scope()
            if scope is not None and scope.is_superseded():
                return result
            kind = read.get("kind")
            if read.get("readerUnavailable"):
                result["readerUnavailable"] = True
                return result
            if kind == "decline":
                if not checks_state.take_pending_rest(entry):
                    return result
                taken = True
                checks_state.add_result(
                    f"{name}'s hit dice: not spent; the player chose not to roll; the short rest was not applied. "
                    + ("The Hit Die is kept; do not state a rest for it."
                       if entry.get("afterRest") is not None else
                       "The hour has already passed in the story: state the rest again now, without their hitDice "
                       "and with no new updateTime, unless the story has already cut the rest short."))
                result["settled"] = True
                return result
            if kind == "let_game_roll":
                answer = []
            elif kind == "faces":
                values = read.get("values") or []
                faces = values[0] if len(values) == 1 else [v for group in values for v in group]
                if (len(values) != 1 or len(faces) != count
                        or any(type(f) is not int or f < 1 or f > die for f in faces)):
                    result["unfitting"] = faces
                    return result
                answer = faces
            else:
                return result
        scope = get_live_turn_scope()
        if scope is not None and scope.is_superseded():
            return result
        if not checks_state.take_pending_rest(entry):
            return result
        taken = True
        _apply_held_rest(entry, answer or ["engine"] * count, conversation_history)
        result["settled"] = True
        return result
    except (LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop):
        raise
    except Exception as exc:
        warning(f"REST: settle_failed for {name}: {type(exc).__name__}: {exc}", category="character_updates")
        if taken:
            try:
                checks_state.add_result(_REST_SYSTEM_ERROR)
                result["settled"] = True
            except Exception as write_exc:
                warning(f"REST: could not report the settle failure: {type(write_exc).__name__}",
                        category="character_updates")
        else:
            result["readerUnavailable"] = True
        return result


_REST_SYSTEM_ERROR = (
    "Rest System Error: an unexpected error occurred while applying the rest; the pending short rest is closed, "
    "and part or all of it may already be applied. The party stats in this note show the sheets as they are now: "
    "narrate from them, and do not state the rest again.")


def _apply_held_rest(entry: Dict[str, Any], faces: List[Any], conversation_history: Any) -> None:
    """Apply the held rest with the player's faces (or "engine" per die) and report it under CHECK RESULTS."""
    from core.combat.invocation import InvocationSupersededError
    from core.managers.rest_manager import execute_rest, rest_outcome_lines
    from utils.capture.live_provider_call import LiveProviderSuperseded
    from utils.encoding_utils import safe_json_load
    from utils.transient_filesystem import ReadOnlySaveStop

    try:
        result = execute_rest(entry.get("restType"), safe_json_load("party_tracker.json") or {},
                              conversation_history, hit_dice=entry.get("hitDice"),
                              faces={entry.get("characterName"): faces}, after_rest=entry.get("afterRest"),
                              operation=entry.get("operation"))
    except (LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop):
        # #202 C2: a Load, Reset or Quit during a busy-sheet wait ends the turn, as a save stop does.
        raise
    except Exception as exc:
        warning(f"REST: held rest raised {type(exc).__name__}: {exc}", category="character_updates")
        checks_state.add_result(_REST_SYSTEM_ERROR)
        return
    outcome = rest_outcome_lines(result)
    if not result.get("success"):
        if entry.get("afterRest") is not None:
            tail = (". No sheet changed; the hit die offer has closed and the Hit Die is kept. Tell the player in "
                    "the story; do not state a rest for it.")
        else:
            tail = (". No sheet changed; the pending short rest is closed. The hour has already passed in the "
                    "story: state the rest again now, without that character's hitDice and with no new updateTime, "
                    "unless the story has already cut the rest short.")
        checks_state.add_result(outcome["line"] + tail)
        return
    line = outcome["line"]
    if outcome["refused"]:
        # #1239 (D-1239-2 B): the rest is applied without the refused dice. The asking response's other
        # actions were applied on its own turn; nothing from it is waiting.
        line += (" Some hit dice were not spent (this Rest line says whose and why); the rest itself is applied. "
                 "Tell the player in the story which die is kept and why, without the record's field names. Do not "
                 "state the rest again and do not move the clock.")
    checks_state.add_result(line)
    if result.get("effects_note") and isinstance(conversation_history, list):
        conversation_history.append(result["effects_note"])
    if outcome["summary"]:
        _show_check_receipt(outcome["summary"])
    if outcome["receipt"]:
        _show_check_receipt(outcome["receipt"])


def _waiting_check_line(check):
    name = check.get("characterName")
    return (f"\nPENDING ROLL: {name}'s {checks.label(check.get('stat'))} waits for the player's d20 answer. You "
            "cannot roll it or state a result. If the player's words are not that answer, answer every part of them and "
            "ask for this roll again in your narration, in your own words (the rollCheck is already open; do "
            "not issue it again); if their line gave a number for this roll beside another answer, say it was "
            "not taken and ask for it on its own.")


def remaining_check_line():
    """Freeze only the next player d20 after an answered check. Rest has its own rules."""
    pending = checks_state.pending_checks()
    return _waiting_check_line(pending[0]) if pending else ""


def pending_roll_note(settle_result: Optional[Dict[str, Any]] = None) -> str:
    """The PENDING ROLL line for every DM turn while a roll waits (#1118 items 3 and 4): the check at the head
    of the queue, or else the held rest, never both; DM-only, never sliced."""
    settle_result = settle_result or {}
    pending = checks_state.pending_checks()
    if pending:
        check = pending[0]
        faces = check.get("faces")
        note = _waiting_check_line(check)
        if settle_result.get("kind") == "check":
            note += _last_answer_tail(settle_result, f"{faces}d20")
        return note + "\n"
    entry = checks_state.pending_rest()
    if entry is None:
        return ""
    name, die, count = entry.get("characterName"), entry.get("die"), entry.get("count")
    note = (f"\nPENDING ROLL: {name}'s {count}d{die} hit dice for the short rest wait for the player's answer. You "
            "cannot roll them or state a result. If the player's words are not that answer, answer them and ask for "
            "the roll again in your own words. If the roll is no longer needed (the character is now at full hit "
            "points) or the player has moved on, do not ask: say so, and state the rest again without their hitDice "
            "and with no new updateTime; that closes this pending roll. If you call for a check this turn, ask for "
            "that check only.")
    if settle_result.get("kind", "hitDie") == "hitDie":
        note += _last_answer_tail(settle_result, f"{count}d{die}")
    return note + "\n"


def _last_answer_tail(settle_result: Dict[str, Any], dice: str) -> str:
    """What the DM hears about the player's last line when it did not settle the roll."""
    if settle_result.get("unfitting") is not None:
        values = ", ".join(str(v) for v in settle_result["unfitting"])
        return f" Their last answer, {values}, does not fit {dice}."
    if settle_result.get("readerUnavailable") or settle_result.get("providerError") is not None:
        return " The game could not read their last line as an answer to this roll."
    return ""


LAST_NOTE = ""  # the CHECK RESULTS delivered with the current turn's DM note (the validator reviews against it)

# A read of a person or a scene: the character's own silent observation.
_READ = re.compile(r"^(?P<who>.+?) (?P<skill>Insight|Perception) check\b(?!: not resolved)")


def read_note(line: str) -> str:
    """The narration rule for a scored read, beside its result. Replays of a
    successful Insight read on an NPC whose record says she admits a secret
    had her confess it in every draft while this rule lived only in the system
    prompt; next to the result, no draft did, and pressing her still did."""
    match = _READ.match(line)
    if not match:
        return ""
    who, skill = match.group("who"), match.group("skill")
    return (f"READ ({who}'s {skill}): a silent observation; no one in the scene knows a check was made. Narrate only what "
            f"{who} notices (tells, tension, a mismatch between words and body, a detail out of place) and what it suggests; "
            "on a failure the surface stays consistent or the signs are ambiguous. In this response no NPC confesses, explains "
            "or names what they are hiding, even if their record says they admit it: that disclosure waits until the player "
            "presses, asks or persuades them. Then stop and leave the next move to the player.\n")


def sweep_standing_stealth() -> None:
    """#2151: drop the standing Stealth record when the party is no longer at
    the place it was scored at (or the place cannot be read). Run at every
    DM turn's note and at the start of every processed DM response; writes
    only on a drop; never raises."""
    try:
        place = current_place()
        checks_state.sweep_place_stealth(*(place or (None, None)))
    except (OSError, ValueError) as exc:
        warning(f"CHECK: standing Stealth record not swept ({exc})", category="character_updates")


# #2151: the name on the standing Stealth pass the DM was shown this turn, for
# the validator's line ("" when none was shown).
STANDING_STEALTH = ""


def standing_stealth_note(turn_marker=None) -> str:
    """#2151: the DM's line while the player's Stealth pass stands where the
    party is now (checks_state.placeStealth, success True) and no Stealth
    result was handed to this turn; "" otherwise. Run after
    check_results_note for the same turn marker. Never raises."""
    global STANDING_STEALTH
    STANDING_STEALTH = ""
    try:
        place = current_place()
        record = checks_state.standing_place_stealth(*place) if place else None
        if (not record or record.get("success") is not True or checks_state.stealth_for_turn(turn_marker)
                or not str(record.get("characterName") or "").strip()):
            return ""
    except (OSError, ValueError) as exc:
        warning(f"CHECK: standing Stealth record not read ({exc})", category="character_updates")
        return ""
    name = str(record["characterName"]).strip()
    STANDING_STEALTH = name
    return (f"\nSTANDING STEALTH (the rules engine): {name}'s Stealth check passed where the party is now, in an "
            f"earlier turn. It stands until the party leaves, {name} fails a Stealth check here, or a fight opens "
            "here, whichever comes first. It is settled: ask for another Stealth check only for a new attempt. If "
            "the next fight here opens while it stands, the engine marks the monsters surprised unless your "
            "createEncounter gives a monster surprised itself.")


_WON_REASON_LIMIT = 120


def _won_reason(record: Dict[str, Any]) -> str:
    """#2577: the storyteller's own reason for a won roll, to be quoted and never
    read: one line, no double quote inside the quotation, a long one cut at a word's
    end; "" when there is no reason."""
    # Reading the state file has already dropped control characters and straightened curly quotes.
    reason = " ".join(record["reason"].replace('"', "'").split())
    if len(reason) > _WON_REASON_LIMIT:
        reason = reason[:_WON_REASON_LIMIT + 1].rpartition(" ")[0] or reason[:_WON_REASON_LIMIT]
    return reason


def _won_score(record: Dict[str, Any]) -> str:
    return f'{checks.label(record["stat"]).removesuffix(" check")} {record["total"]} against DC {record["dc"]}'


def _won_sentence(record: Dict[str, Any]) -> str:
    """#2577: the engine's sentence for one check won in the turn before; "" without a reason."""
    reason = _won_reason(record)
    return reason and f'Last turn the check "{reason}" succeeded ({_won_score(record)}); that result stands.'


def won_before_line(turn_marker) -> str:
    """#2577: what the reviewer is told of the checks the party won in the results
    of the turn before ``turn_marker``, while the party is where they were
    scored; "" when there is none. Never raises."""
    try:
        place = current_place()
        records = checks_state.won_before_turn(turn_marker) if place else []
        return " ".join(dict.fromkeys(filter(None, (
            _won_sentence(record) for record in records if record["place"] == list(place)))))
    except (OSError, ValueError) as exc:
        warning(f"CHECK: won checks not read ({exc})", category="character_updates")
        return ""


def won_here_line(turn_marker) -> str:
    """#2577: what the reviewer is told of the checks the party won in earlier turns
    where it is now: a deed that was done there needs no roll again. The line of the
    turn before (won_before_line) comes first; a check is never in both. "" when
    there is none. Never raises."""
    try:
        place = current_place()
        won = checks_state.won_at_place(list(place), turn_marker) if place else []
        said = [f'"{_won_reason(record)}" ({_won_score(record)})' for record in won if _won_reason(record)]
    except (OSError, ValueError) as exc:
        warning(f"CHECK: checks won here not read ({exc})", category="character_updates")
        return ""
    if not said:
        return ""
    return (f"Won earlier at this place, by the game's own record: {'; '.join(said)}. What "
            f"{'this check' if len(said) == 1 else 'these checks'} achieved is done and needs no check again. If the "
            "story has undone it since, or the player now tries something else, the usual check rules apply, even when "
            "the skill and the DC are the same.")


def won_notes(module: str, quest: str, places: List[Any]) -> List[tuple]:
    """#2577: (how many entries the quest's log had then, the engine's sentence) for
    each check the party won at one of the quest's own places, oldest first."""
    out, module = [], module.replace(" ", "_")
    for record in checks_state.load_checks_state().get("placeWon") or []:
        reason, (played, location_id) = _won_reason(record), record["place"]
        if played.replace(" ", "_") == module and location_id in places and reason and record["placeName"]:
            out.append((record["logged"].get(quest, 0),
                        f'Done at {record["placeName"]}, by a check the party won: {reason}.'))
    return out


def check_results_note(turn_marker=None, *, settlement=None) -> str:
    """turn_marker: the count of DM replies in the history (the turn this note is for); see checks_state.consume_results."""
    global LAST_NOTE
    # #2151: once per turn, a standing Stealth pass scored at a place the party has left is dropped.
    sweep_standing_stealth()
    lines = checks_state.consume_results(turn_marker, settlement=settlement)
    if not lines:
        LAST_NOTE = ""
        return ""
    LAST_NOTE = _results_text(lines)
    return LAST_NOTE


def _results_text(lines: List[str]) -> str:
    return ("\nCHECK RESULTS (the rules engine settled the rolls and actions you left open last turn; open this response by "
            "narrating each outcome in story terms, then answer every part of the new input; never re-roll or re-add; the player already "
            "sees these numbers on the dice receipt, so do not restate dice, bonus, total, DC or margin; a not-resolved, "
            "declined or Rest line has no success or failure: show in the scene what became of it (the character lets it go, moves on, "
            "is cut off, rests), in story words, never the line's words): "
            + " | ".join(lines) + "\n" + "".join(read_note(line) for line in lines))


def settled_results_note(turn_marker) -> str:
    """#2597: the CHECK RESULTS text the DM turn ``turn_marker`` was given, rebuilt
    from its saved lines; "" when it had none or a check's damage is still to be told."""
    lines = checks_state.delivered_for_turn(turn_marker)
    return _results_text(lines) if lines and not checks_state.damage_for_turn(turn_marker) else ""


LAST_REST_OFFERS: List[Dict[str, Any]] = []  # the open Hit Die offers in the current turn's DM note (#1472)


def rest_offers_note() -> str:
    """The open Hit Die offers after a short rest (#1472), rebuilt for every DM turn while they are open.

    Building the note ends the previous turn: an offer still unstamped takes the
    clock now (after all of its rest turn's actions), and one whose clock moved
    on closes. DM-only text; the DM decides whether and when to raise it."""
    global LAST_REST_OFFERS
    from core.nql import game_clock

    LAST_REST_OFFERS = checks_state.settle_rest_offers(game_clock.clock_tick())
    return "".join(
        f"\nREST (open offer): {o['name']} (id {o['characterId']}) ended a short rest at HP {o['hp']}/{o['maxHp']} "
        f"with {o['left']} Hit Dice (d{o['die']}) unspent; at most {o['offer']} can heal. The player decides whether "
        "to spend them; you decide whether and when to raise it, in story terms, without these field names. If the "
        f'player chooses to spend, record rest {{"restType": "short", "afterRest": "{o["restId"]}", "hitDice": '
        f'{{"{o["characterId"]}": n}}}} with no updateTime. The offer ends when time moves on.'
        for o in LAST_REST_OFFERS)


LAST_QUEST_NOTES: List[str] = []  # the travel quest refusals in the current turn's DM note (#1122)
LAST_QUEST_CLOSES: List[str] = []  # the typed quest closes in the current turn's DM note (#2127)


def quest_notes_note(turn_marker=None) -> str:
    """#1122: each updatePlot the engine refused during the last travel, once (handed again
    if that turn never landed). DM-only text; the DM decides whether to record it later."""
    global LAST_QUEST_NOTES, LAST_QUEST_CLOSES
    notes = checks_state.consume_quest_notes(turn_marker, with_kind=True)
    LAST_QUEST_NOTES = [text for text, kind in notes if kind != "typed_close"]
    LAST_QUEST_CLOSES = [text for text, kind in notes if kind == "typed_close"]
    return "".join("\n" + text for text, _kind in notes)


def _quest_notes_validation() -> str:
    text = ""
    if LAST_QUEST_NOTES:
        text += ("\nThe DM Note carried engine notices of quest updates refused during the last travel: "
                 + " | ".join(LAST_QUEST_NOTES)
                 + " The DM may record them now if the story supports it, or not; neither is invalid on that account.")
    if LAST_QUEST_CLOSES:
        # #2127: a typed close is not a travel refusal.
        text += ("\nThe DM Note carried engine notices of quests the rules engine closed: "
                 + " | ".join(LAST_QUEST_CLOSES)
                 + " The DM was told not to send an updatePlot for them; a candidate without one is valid on that account.")
    return text


def _rest_offers_validation() -> str:
    if not LAST_REST_OFFERS:
        return ""
    return ("\nOpen REST offers this turn (engine-issued; the DM may raise them or not, and is never required to): "
            + "; ".join(f"{o['restId']} for {o['name']} ({o['characterId']}), at most {o['offer']} hit dice"
                        for o in LAST_REST_OFFERS)
            + ". A rest with afterRest naming one of these, restType short and hitDice for that character only, "
              "with no updateTime, is the spend at the end of that rest: valid, not a new rest, and needs no "
              "updateTime. An afterRest naming any other id is invalid.")


def _pending_validation() -> str:
    """#1118 items 3 and 4: the validator's part while a roll waits for the player's answer. The restated-rest
    close applies only when the held rest is the roll being asked for (no check waits)."""
    check = bool(checks_state.pending_checks())
    if not check and checks_state.pending_rest() is None:
        return ""
    return ("\nA roll is pending. A candidate that answers the player and asks for that roll again, with no result "
            "narrated and no rest action, is valid."
            + ("" if check else " For a pending short rest, a candidate that closes it by restating the rest without "
               "the player's hitDice, with no new updateTime, is valid.")
            + " A candidate that narrates a result for it is invalid.")


LAST_LEVELUP_OFFER: Dict[str, Any] | None = None  # the advancement offer in the current turn's DM note (#2127)
LEVELUP_REASK_TURNS = 6  # DM turns between issues of one open offer, unless a long rest came between
LEVELUP_MAX_ISSUES = 3  # issues per target level; after that only the stats marker remains


def _levelup_player(party: Any) -> Dict[str, Any] | None:
    """The player character's sheet: the party tracker's first member, by engine id."""
    try:
        from core.managers.effects_runtime import _party_sheets
        from core.managers.rest_manager import _party_root

        sheets, _paths = _party_sheets(party if isinstance(party, dict) else {})
        return _party_root(list(sheets.values()), party)
    except Exception:
        return None


def levelup_offer_note(party: Any, turn_marker: Any, *, quiet: bool) -> str:
    """#2127 L1r: the ADVANCEMENT line for this DM turn, or "".

    Due when the player character's levelUpsPending is above 0 on a quiet turn
    (the caller's typed facts: no roll or check open or settling, no combat, not
    campaign end), at most LEVELUP_MAX_ISSUES times per target level, spaced by
    LEVELUP_REASK_TURNS DM turns (distinct turn markers seen since the last
    issue) unless a long rest came between. A turn built again for the same
    marker hands the same line again without counting it.
    Closed by the engine only: no level owed, or a new target level."""
    global LAST_LEVELUP_OFFER
    from core.nql import genesis

    LAST_LEVELUP_OFFER = None
    player = _levelup_player(party)
    pending = player.get("levelUpsPending") if isinstance(player, dict) else None
    level = player.get("level") if isinstance(player, dict) else None
    offer = checks_state.levelup_offer()
    if type(pending) is not int or pending < 1 or type(level) is not int:
        if offer is not None and type(pending) is int and pending < 1:
            # Only a read sheet owing no level closes it; an unreadable one keeps the count (and the cap).
            checks_state.set_levelup_offer(None)
        return ""
    cid = genesis.character_id(player)
    target = level + 1
    if offer is not None and (offer.get("characterId") != cid or offer.get("targetLevel") != target):
        offer = None
    if offer is not None and turn_marker != offer.get("lastTurn") and turn_marker != offer.get("seenTurn"):
        # A DM turn not seen before while the offer is open: counted, so the
        # spacing survives a history compaction that lowers the marker.
        offer = dict(offer, seen=int(offer.get("seen") or 0) + 1, seenTurn=turn_marker)
        checks_state.set_levelup_offer(offer)
    hp = player.get("hitPoints")
    if not quiet or (isinstance(hp, (int, float)) and hp <= 0):
        return ""
    again = (offer is not None and turn_marker is not None and offer.get("lastTurn") == turn_marker
             and not offer.get("seen"))
    if not again:
        if offer is None:
            offer = {"characterId": cid, "targetLevel": target, "issues": 0}
        else:
            spaced = int(offer.get("seen") or 0) >= LEVELUP_REASK_TURNS
            if int(offer.get("issues") or 0) >= LEVELUP_MAX_ISSUES or not (spaced or offer.get("longRest")):
                return ""
        offer = dict(offer, issues=int(offer.get("issues") or 0) + 1, lastTurn=turn_marker, seen=0,
                     seenTurn=turn_marker, longRest=False)
        checks_state.set_levelup_offer(offer)
    name = str(player.get("name"))
    LAST_LEVELUP_OFFER = {"name": name, "characterId": cid, "targetLevel": target, "turn": turn_marker}
    return (f"\nADVANCEMENT (the rules engine, this turn): {name} (id {cid}) has grown enough to advance to level "
            f"{target}. In this reply, after you answer the player's input, bring it into the story. Narrate, in this "
            f"scene's own terms, that {name} has grown through what they have lived through: let it show in something "
            "that fits who they are and what they have just done. Let others see it: a companion who knows them well "
            f"may remark on it in their own voice, and may be the one to say that {name} is ready to advance. Then "
            f"offer the advancement: ask the player whether {name} wants to advance now. Call it advancement or "
            "advancing, never leveling up; leave out level numbers and experience unless the player asks directly, "
            "and then answer plainly in the story's voice. That question is the offer to advance, and the player "
            "saying yes to it in any words is accepting it. Do not send levelUp in this reply; send it when the "
            "player accepts in a later turn. If the player declines, do not press.")


def levelup_offer_seen() -> None:
    """The reply's own words were shown before a move: its offer stays counted."""
    if LAST_LEVELUP_OFFER:
        LAST_LEVELUP_OFFER["shown"] = True


def return_levelup_offer() -> None:
    """#2577: this turn's offer never reached the player, so it is not counted
    and is due again on the next quiet turn. Called where the engine itself
    knows it: the reply's words gave way to the travel text or to a fight's
    opening, or they end in a request for the player's dice."""
    from utils.state_transaction import TransactionError

    issued = LAST_LEVELUP_OFFER
    if not issued or issued.get("shown"):
        return
    try:
        offer = checks_state.levelup_offer()
        if (offer is None or offer.get("seen") or offer.get("lastTurn") != issued["turn"]
                or any(offer.get(key) != issued[key] for key in ("characterId", "targetLevel"))):
            return  # another turn's or another save's offer, or taken back already
        checks_state.set_levelup_offer(dict(offer, issues=max(0, int(offer.get("issues") or 0) - 1),
                                            seen=LEVELUP_REASK_TURNS))
    except (OSError, ValueError, TransactionError) as exc:
        warning(f"LEVEL-UP: the unseen offer stays counted ({exc})", category="level_up")


def _levelup_offer_validation() -> str:
    if not LAST_LEVELUP_OFFER:
        return ""
    name = LAST_LEVELUP_OFFER["name"]
    return (f"\nADVANCEMENT this turn (engine-issued): the DM was asked to bring {name}'s growth into the story and "
            f"to ask, in the scene, whether {name} wants to advance now. A candidate that does so in story terms is "
            "valid on that account; it needs no game words beyond advancement. A candidate that sends levelUp in "
            "this same reply is invalid, because the player has not yet answered.")


def validation_context(*, remaining_check="") -> str:
    """What the validator must know: the engine already scored these checks and the DM was told to narrate them."""
    if not LAST_NOTE:
        return (_rest_offers_validation() + (remaining_check or _pending_validation()) + _quest_notes_validation()
                + _levelup_offer_validation() + _standing_stealth_validation()).lstrip("\n")
    return ("The Dungeon Master Note for this turn carried the rules engine's scored check results below. The candidate "
            "is REQUIRED to narrate each outcome (success or failure and what it means in the scene) as a settled fact; "
            "a candidate that calls such a check pending or unresolved, contradicts its success or failure, or asks for "
            "the dice of a scored check line again, is invalid. The dice, bonus, total, DC and margin are the engine's and the player already "
            "sees them on the dice receipt: do NOT require the narration to state any of these numbers, and do not reject "
            "a candidate for leaving them out. The DM never scores a number the player typed; only these lines are results. A READ "
            "line governs how its read is narrated: a candidate in which an NPC confesses, explains or names what they are "
            "hiding in answer to that read is invalid." + LAST_NOTE + _rest_offers_validation() + (remaining_check or _pending_validation())
            + _quest_notes_validation() + _levelup_offer_validation() + _standing_stealth_validation())


def _standing_stealth_validation() -> str:
    """#2151: the validator's line while the DM was shown a standing Stealth pass this turn."""
    name = STANDING_STEALTH
    if not name:
        return ""
    return (f"\nSTANDING STEALTH (engine record): {name}'s Stealth check passed where the party is now, in an earlier "
            "turn, and still stands; it is scored, not pending. Never demand it again for the same approach. It ends "
            "when a fight opens here. A createEncounter here may set surprised:true on monsters that had not noticed "
            "the party, or leave it to the engine.")
