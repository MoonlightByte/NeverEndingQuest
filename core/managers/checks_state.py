"""Pending checks and their results between DM turns (C2a).

A rollCheck for the player character waits here until the player's answer
gives its dice (or lets the game roll), across turns if need be (#1118 item 4);
engine-rolled checks land as results at once. Every result is handed to the DM Note of the next DM turn
and then cleared. Lives beside effects_state.json; a new game starts empty.
"""
from __future__ import annotations  # Python 3.9 cannot evaluate "int | None"

from copy import deepcopy
import os
from functools import wraps
from contextlib import contextmanager
from typing import Any, Dict, List

from utils.encoding_utils import safe_json_load
from utils.file_operations import safe_write_json
from utils.enhanced_logger import warning
from utils.state_transaction import (
    ParticipantKind, StateTransactionCoordinator, TransactionError, _durable_write_json, _load_json_strict,
)

CHECKS_STATE_PATH = os.path.join("modules", "checks_state.json")


def damage_coordinator():
    root = os.path.dirname(os.path.dirname(os.path.abspath(CHECKS_STATE_PATH)))
    return StateTransactionCoordinator(root, journal_root="modules/.check_damage_transactions")


@contextmanager
def _ledger_lease(timeout=None):
    coordinator = damage_coordinator()
    participant = coordinator.lease_participant(CHECKS_STATE_PATH, ParticipantKind.CHECK_STATE)
    with coordinator.ordered_leases([participant], timeout_seconds=timeout):
        yield


def _locked(fn):
    @wraps(fn)
    def run(*args, **kwargs):
        with _ledger_lease():
            return fn(*args, **kwargs)
    return run


def _empty() -> Dict[str, Any]:
    return {"schemaVersion": 1, "pending": [], "results": [], "delivered": None}


def load_checks_state() -> Dict[str, Any]:
    value = safe_json_load(CHECKS_STATE_PATH)
    if not isinstance(value, dict):
        return _empty()
    state = deepcopy(value)
    state.setdefault("schemaVersion", 1)
    if not isinstance(state.get("pending"), list):
        state["pending"] = []
    if not isinstance(state.get("results"), list):
        state["results"] = []
    return state


def write_checks_state(state: Dict[str, Any]) -> bool:
    os.makedirs(os.path.dirname(CHECKS_STATE_PATH), exist_ok=True)
    if not safe_write_json(CHECKS_STATE_PATH, state):
        raise OSError('Could not persist pending checks')
    return True


def search_state():
    """Read optional evidence before the ordinary reader supplies legacy defaults."""
    try:
        state = _load_json_strict(CHECKS_STATE_PATH)
    except FileNotFoundError:
        return _empty()
    if (not isinstance(state, dict) or type(state.get("schemaVersion")) is not int
            or state["schemaVersion"] != 1 or not isinstance(state.get("pending"), list)
            or not isinstance(state.get("results"), list)
            or not all(isinstance(line, str) for line in state["results"])
            or "searchDelivery" in state or "searchRetells" in state):
        return None
    reveals = state.get("searchReveals", [])
    if not isinstance(reveals, list):
        return None
    if state.get("delivered") is not None and not isinstance(state["delivered"], dict):
        return None
    seen = set()
    for row in reveals:
        if (not isinstance(row, dict) or set(row) != {"module", "locationId", "catalogId"}
                or not all(isinstance(v, str) and v.strip() for v in row.values())):
            return None
        key = (row["module"], row["locationId"], row["catalogId"])
        if key in seen:
            return None
        seen.add(key)
    return state


@_locked
def record_reveal(identity):
    state = search_state()
    if state is None:
        return False
    seen = state.setdefault("searchReveals", [])
    if identity in seen:
        return True
    seen.append(identity)
    return write_checks_state(state)


@_locked
def discard_search_work():
    """On Load discard old trial work in the restored copy only. Keep published reveals."""
    try:
        state = _load_json_strict(CHECKS_STATE_PATH)
    except FileNotFoundError:
        return
    if isinstance(state, dict) and ("searchDelivery" in state or "searchRetells" in state):
        state.pop("searchDelivery", None)
        state.pop("searchRetells", None)
        write_checks_state(state)


@_locked
def add_pending(entry: Dict[str, Any], place: Any = None) -> bool:
    """Queue ``entry``; False when the same check waits (character, stat and dc, and no other mode named).

    #2577: with another mode (a friend now helps) it takes the place of the waiting one, so one attempt is
    rolled once. What a failure of the waiting one costs stays with it, but not when the party stands at
    another ``place`` by now: nothing would score that roll there, so it is a plain one from here on."""
    state = load_checks_state()
    left = _left_behind(state, entry, place)
    for waiting in left:
        del waiting["damageCheckId"]
    at = _waiting(state, entry)
    if at is None:
        if left:
            write_checks_state(state)
        return False
    for replaced in state["pending"][at:at + 1]:
        kept = state.get("damageChecks", {}).get(replaced.get("damageCheckId"))
        entry = _asked_since(replaced, entry)
        if kept:
            entry = kept["entry"] = {**entry, "damageCheckId": replaced["damageCheckId"]}
    state["pending"][at:at + 1] = [entry]
    write_checks_state(state)
    return True


# When a check was asked for (optional keys): "askedFrom" is the {tick, place} of the turn that asks, "waitsAt" the
# clock when that turn was over. checks_runtime.lasting_for_rolls reads them.
_ASKED = ("askedFrom", "waitsAt")


def _asked_since(replaced: Dict[str, Any], entry: Dict[str, Any]) -> Dict[str, Any]:
    """``entry`` asked for since ``replaced`` was: it is the same attempt."""
    return {**{key: value for key, value in entry.items() if key not in _ASKED},
            **{key: replaced[key] for key in _ASKED if key in replaced}}


@_locked
def renew_pending(changed: List[Any]) -> bool:
    """[(a waiting check, the same with other fields)]: written where it still waits, its hazard's record too."""
    state, found = load_checks_state(), False
    for before, after in changed:
        if before not in state["pending"]:
            continue
        state["pending"][state["pending"].index(before)], found = after, True
        kept = state.get("damageChecks", {}).get(before.get("damageCheckId"))
        if kept and kept["entry"] == before:
            kept["entry"] = after
    if found:
        write_checks_state(state)
    return found


def _left_behind(state: Dict[str, Any], entry: Dict[str, Any], place: Any) -> List[Dict[str, Any]]:
    """The waiting rolls of the same check whose hazard is at another place than ``place``. Their damage is closed here."""
    left = []
    for waiting in state["pending"]:
        kept = state.get("damageChecks", {}).get(waiting.get("damageCheckId")) if _same_check(waiting, entry) else None
        if kept and place and kept["place"] != list(place):
            _close_damage(kept, "left")
            left.append(waiting)
    return left


def _same_check(waiting: Any, entry: Dict[str, Any]) -> bool:
    return isinstance(waiting, dict) and all(waiting.get(k) == entry.get(k) for k in ("characterName", "stat", "dc", "door"))


def _waiting(state: Dict[str, Any], entry: Dict[str, Any], hazard: Any = None) -> int | None:
    """Where ``entry`` belongs among the waiting checks: the place of the same check (character, stat and dc)
    with another mode, else the end; None when it waits already: a repeat that names no mode is no
    decision and leaves the waiting one's. Checks against two different hazards are two checks."""
    def is_same(waiting):
        if not _same_check(waiting, entry):
            return False
        kept = state.get("damageChecks", {}).get(waiting.get("damageCheckId"))
        return waiting.get("mode") == entry.get("mode") or not (hazard and kept and kept["hazardId"] != hazard)

    same = [at for at, waiting in enumerate(state["pending"]) if is_same(waiting)]
    if same and entry.get("mode") in (None, *(state["pending"][at].get("mode") for at in same)):
        return None
    return same[0] if same else len(state["pending"])


def _add_stealth(state: Dict[str, Any], stealth: Any) -> None:
    """#2127 B8: a typed Stealth result kept beside its line (optional key).

    #2151: the same result, when it carries the place it was scored at,
    replaces the standing record for that place (placeStealth; the latest
    wins); a result with no place clears it."""
    if isinstance(stealth, dict):
        record = {k: v for k, v in stealth.items() if k != "place"}
        kept = state.get("stealthResults") if isinstance(state.get("stealthResults"), list) else []
        state["stealthResults"] = kept + [record]
        place = stealth.get("place")
        if isinstance(place, dict) and type(record.get("success")) is bool:
            # #2577: "after" is the last check kept for a place before it (see unseen_at).
            state["placeStealth"] = {"module": place.get("module"), "locationId": place.get("locationId"),
                                     "characterName": record.get("characterName"), "success": record["success"],
                                     "after": state.get("placeCount", 0)}
        else:
            state.pop("placeStealth", None)


# #2577: what these find or hold counts for the moment, like every saving throw, so no win of theirs is kept.
_MOMENT_STATS = ("skill:stealth", "skill:perception", "skill:insight", "initiative")
_WON_PER_PLACE = 8


def _add_won(state: Dict[str, Any], won: Any) -> None:
    """#2577: the typed record of a won check, kept beside its line (optional key),
    and for good for its place (placeWon, optional too: an older save has none).
    Won again for the same words, the newer one stays; a place keeps its newest."""
    if not isinstance(won, dict):
        return
    if won.get("missed"):
        # Only utils/quest_parts.py reads these: a part may be done by a missed check too.
        _keep_for_place(state, "placeMissed", won)
        return
    state["wonResults"] = [*(state.get("wonResults") or []), won]
    _keep_for_place(state, "placeWon", won)


def lasts(stat: str) -> bool:
    """Whether a check with this stat changes something that stays: such a one is kept for its place."""
    return stat not in _MOMENT_STATS and not stat.startswith("save:")


def _keep_for_place(state: Dict[str, Any], key: str, scored: Dict[str, Any]) -> None:
    if not lasts(scored["stat"]):
        return
    kept = [(r, n) for r, n in kept_checks(state, key) if (r["place"], r["reason"]) != (scored["place"], scored["reason"])]
    here = [row for row in kept if row[0]["place"] == scored["place"]]
    if len(here) >= _WON_PER_PLACE:
        kept.remove(here[0])
    state["placeCount"] = state.get("placeCount", 0) + 1
    kept.append((scored, state["placeCount"]))
    state[key] = [r for r, _ in kept]
    state.setdefault("placeNumbers", {})[key] = [n for _, n in kept]


def kept_checks(state: Dict[str, Any], key: str) -> List[Any]:
    """#2577: [(record, its number)] of the checks kept for their places, counted as they were
    made ("placeNumbers", beside the records); 0 for one that an older save kept uncounted."""
    rows, numbers = state.get(key) or [], (state.get("placeNumbers") or {}).get(key) or []
    return list(zip(rows, [0] * (len(rows) - len(numbers)) + numbers))


@_locked
def keep_parts_after(numbers: Dict[str, int]) -> None:
    """#2577: {a quest's part: the last check made before what it comes `after` was done}
    (optional key; utils/quest_parts.py). Only a later one can be its deed."""
    state = load_checks_state()
    if numbers != (state.get("partsAfter") or {}):
        state["partsAfter"] = numbers
        write_checks_state(state)


@_locked
def drop_quest_held() -> None:
    """#2577: `questHeld` of an older game is in the engine's book of things now (core/nql/things.py)."""
    state = load_checks_state()
    if state.pop("questHeld", None) is not None:
        write_checks_state(state)


_TOLD_PER_QUEST = 4


@_locked
def keep_told(quest: str, text: str, after: int) -> bool:
    """#2577: what the storyteller told of a quest that the game had closed already, kept beside
    the engine's log of it (optional key; read by utils/quest_record.py). ``after``: how many
    entries that log had. False, with nothing written, when the same words are kept."""
    state = load_checks_state()
    kept = [row for row in state.get("questTold") or [] if row["quest"] == quest]
    if any(row["text"] == text for row in kept):
        return False
    rest = [row for row in state.get("questTold") or [] if row["quest"] != quest]
    state["questTold"] = [*rest, *kept, {"quest": quest, "text": text, "after": after}][-200:]
    if len(kept) >= _TOLD_PER_QUEST:
        state["questTold"].remove(kept[0])
    write_checks_state(state)
    return True


def _write_result(state, door):
    if not door:
        return write_checks_state(state)
    from utils.transient_filesystem import ReadOnlySaveStop

    # Still inside the campaign fence and ledger lease. Retry the identical
    # snapshot once, never the draw or the append, even if the replace landed.
    key, receipt = door
    state.setdefault("doorChecks", {})[key] = receipt
    try:
        saved = write_checks_state(state)
    except ReadOnlySaveStop:
        raise
    except OSError:
        saved = load_checks_state() == state or write_checks_state(state)
    if saved and receipt["success"]:
        from core.managers import check_doors
        check_doors.remember_openings(receipt["pair"]["module"])
    return saved


@_locked
def add_result(line: str, stealth: Any = None, *, failed: bool = False, won: Any = None, door=None) -> None:
    """``failed``: the check behind this line was scored and missed its DC. One mark
    for the batch, kept beside the lines and handed to a turn with them (#2577)."""
    state = load_checks_state()
    state["results"].append(line)
    _add_stealth(state, stealth)
    _add_won(state, won)
    if failed:
        state["resultsFailed"] = True
    _write_result(state, door)


def pending_checks() -> List[Dict[str, Any]]:
    return list(load_checks_state()["pending"])


@_locked
def pop_pending() -> Dict[str, Any] | None:
    state = load_checks_state()
    if not state["pending"]:
        return None
    entry = state["pending"].pop(0)
    write_checks_state(state)
    return entry


@_locked
def complete_pending(entry: Dict[str, Any], line: str, stealth: Any = None, *, settlement=None,
                     failed: bool = False, won: Any = None, door=None) -> bool:
    """Remove a check only when its result can be saved in the same write.

    An EOF, process restart or failed write leaves the pending check available.
    False, with nothing written, when the check at the head of the queue is no
    longer ``entry`` (a Load or Reset changed it): nothing is applied.
    """
    state = load_checks_state()
    if not state['pending'] or state['pending'][0] != entry:
        return False
    state['pending'].pop(0)
    state['results'].append(line)
    _add_stealth(state, stealth)
    _add_won(state, won)
    if failed:
        state["resultsFailed"] = True  # as in add_result
    _write_result(state, door)
    if settlement is not None:
        settlement.position = len(state["results"])
    return True


@_locked
def arm_damage(check_id, record):
    state = load_checks_state()
    if record["waits"]:
        # #2577: a hazard's roll that the party left behind goes; the one of the hazard here is asked for.
        left = _left_behind(state, record["entry"], record.get("place"))
        state["pending"] = [waiting for waiting in state["pending"] if waiting not in left]
        at = _waiting(state, record["entry"], record.get("hazardId"))
        if at is None:
            if left:
                write_checks_state(state)
            return False
        for replaced in state["pending"][at:at + 1]:  # as in add_pending; its own draw is not made any more
            record["entry"] = _asked_since(replaced, record["entry"])
            kept = state.get("damageChecks", {}).get(replaced.get("damageCheckId"))
            if kept:
                _close_damage(kept, "replaced")
        state["pending"][at:at + 1] = [record["entry"]]
    state.setdefault("damageChecks", {})[check_id] = record
    write_checks_state(state)
    return True


@_locked
def complete_damage_score(check_id, line, draw, stealth=None, won=None):
    """Persist the score and remove its queued roll in the same write."""
    state = load_checks_state()
    record = state.get("damageChecks", {}).get(check_id)
    if not record or record["stage"] != "armed":
        return False
    if record["waits"]:
        if not state["pending"] or state["pending"][0] != record["entry"]:
            return False
        state["pending"].pop(0)
    _add_stealth(state, stealth)
    if draw:
        record.update(stage="scored", line=line, draw=draw)
    else:
        record["stage"] = "closed"
        if line:
            state["results"].append(line)
            _add_won(state, won)
    write_checks_state(state)
    return True


def _close_damage(record, reason):
    record.update(stage="closed", dropReason=reason)
    record.pop("draw", None)


def cancel_damage(check_id, reason):
    """Try a bounded drop. A failed write leaves the score for ordinary consumption."""
    try:
        with _ledger_lease(0.075):
            state = load_checks_state()
            record = state["damageChecks"][check_id]
            if record["stage"] in ("applied", "closed"):
                return
            if record.get("line"):
                state["results"].append(record["line"])
                state["resultsFailed"] = True  # only a failed check draws damage and keeps its line here
            _close_damage(record, reason)
            state["pending"] = [entry for entry in state["pending"] if entry != record["entry"]]
            # One replacement, without the ordinary writer's sharing retry loop.
            _durable_write_json(CHECKS_STATE_PATH, state)
    except (OSError, TransactionError, ValueError, KeyError):
        warning("CHECK: terminal damage record could not be written", category="character_updates")


@_locked
def retain_applied_damage(check_id, receipt):
    state = load_checks_state()
    record = state.get("damageChecks", {}).get(check_id)
    if record and record["stage"] == "scored":
        state["damageChecks"][check_id] = receipt
        write_checks_state(state)


@_locked
def finish_damage_cleanup(check_id):
    state = load_checks_state()
    state["damageChecks"][check_id].pop("cleanup", None)
    write_checks_state(state)


def acknowledge_damage(packet):
    if packet and packet["rows"]:
        acknowledge_damage_ids(row["checkId"] for row in packet["rows"])


@_locked
def acknowledge_damage_ids(check_ids):
    state = load_checks_state()
    changed = False
    for check_id in check_ids:
        record = state.get("damageChecks", {}).get(check_id)
        if record and record["stage"] == "applied" and not record.get("delivered"):
            record["delivered"] = True
            changed = True
    if changed:
        write_checks_state(state)


def damage_for_turn(turn_marker):
    delivered = load_checks_state().get("delivered")
    if not isinstance(delivered, dict) or delivered.get("turn") != turn_marker:
        return []
    return delivered.get("damageRows") or []


def _won_before(state: Dict[str, Any], turn_marker: Any) -> Dict[str, Any] | None:
    """#2577: the checks won in the results the turn before ``turn_marker`` was told.
    They stand for that one turn, again when its note is built again."""
    before, delivered = state.get("wonBefore"), state.get("delivered")
    if turn_marker is None:
        return None
    if isinstance(before, dict) and before.get("turn") == turn_marker:
        return before
    if not isinstance(delivered, dict) or delivered.get("turn") == turn_marker or not delivered.get("won"):
        return None
    return {"turn": turn_marker, "won": delivered["won"]}


@_locked
def consume_results(turn_marker: Any = None, *, settlement=None) -> List[str]:
    """The result lines for the DM turn starting now; cleared once that turn is known to have landed.

    ``turn_marker`` identifies the turn the note is built for (the count of DM
    replies so far). The lines handed to a turn stay on disk as ``delivered``;
    when the next note is built for the same marker (that turn never produced
    a reply: a stall, a crash, a kill), they are handed over again, so a scored
    check is never lost with the turn that was told about it.
    """
    state = load_checks_state()
    delivered = state.get("delivered")
    again: List[str] = []
    again_stealth: List[Dict[str, Any]] = []
    again_failed = False
    again_won: List[Dict[str, Any]] = []
    if isinstance(delivered, dict) and delivered.get("turn") == turn_marker and turn_marker is not None:
        owned = set(delivered.get("damagePositions") or [])
        again = [line for index, line in enumerate(delivered.get("lines") or [], 1)
                 if isinstance(line, str) and index not in owned]
        again_stealth = [s for s in delivered.get("stealth") or [] if isinstance(s, dict)]
        again_failed = delivered.get("failed") is True
        again_won = delivered.get("won") or []
    batch_size = len(state["results"])
    lines = again + list(state["results"])
    positions, damage_rows = [], []
    # #2577: one typed mark for the turn: a check behind these lines failed. Damage is drawn only on a failed one.
    failed = again_failed or state.get("resultsFailed") is True
    for key, record in state.get("damageChecks", {}).items():
        if record["stage"] == "scored" and isinstance(record.get("line"), str):
            # The originating turn already attempted settlement. Deliver the
            # ordinary score once, closing the draw without any HP write.
            lines.append(record["line"])
            failed = True
            _close_damage(record, "unsettled")
            continue
        if record["stage"] != "applied" or record.get("delivered"):
            continue
        lines.append(record["line"])
        failed = True
        positions.append(len(lines))
        damage_rows.append({"checkId": key, "result": len(lines), "effect": record["effect"]})
    # #2127 B8: the typed Stealth results ride with their lines for this one turn.
    stealth = again_stealth + [s for s in state.get("stealthResults") or [] if isinstance(s, dict)]
    won, won_before = again_won + (state.get("wonResults") or []), _won_before(state, turn_marker)
    if lines or delivered is not None or "stealthResults" in state or "wonBefore" in state:
        state["results"] = []
        state.pop("stealthResults", None)
        state.pop("resultsFailed", None)
        state.pop("wonResults", None)
        state.pop("wonBefore", None)
        if won_before:
            state["wonBefore"] = won_before
        state["delivered"] = {"turn": turn_marker, "lines": lines} if lines else None
        if lines and failed:
            state["delivered"]["failed"] = True
        if positions:
            state["delivered"]["damagePositions"] = positions
            state["delivered"]["damageRows"] = damage_rows
        if lines and stealth:
            state["delivered"]["stealth"] = stealth
        if lines and won:
            state["delivered"]["won"] = won
        write_checks_state(state)
        # Replayed ordinary lines precede this batch. Damage lines follow it.
        if settlement is not None and 0 < settlement.position <= batch_size:
            settlement.result_number = len(again) + settlement.position
    return lines


def delivered_for_turn(turn_marker: Any) -> List[str]:
    """The result lines handed to the DM turn ``turn_marker`` (#594): the
    checks this turn's DM note reported as scored. [] for any other turn, so
    a ``delivered`` left from an earlier turn never counts."""
    delivered = load_checks_state().get("delivered")
    if turn_marker is None or not isinstance(delivered, dict) or delivered.get("turn") != turn_marker:
        return []
    return [line for line in delivered.get("lines") or [] if isinstance(line, str)]


def failed_for_turn(turn_marker: Any) -> bool:
    """#2577: whether a check handed to the DM turn ``turn_marker`` was scored and
    failed, by delivered_for_turn's rule. A roll without a DC, a declined one and one
    that could not be scored did not fail."""
    delivered = load_checks_state().get("delivered")
    return (turn_marker is not None and isinstance(delivered, dict) and delivered.get("turn") == turn_marker
            and delivered.get("failed") is True)


def stealth_for_turn(turn_marker: Any) -> List[Dict[str, Any]]:
    """#2127 B8: the typed Stealth results handed to the DM turn ``turn_marker``,
    by delivered_for_turn's rule; [] for any other turn or an old save."""
    delivered = load_checks_state().get("delivered")
    if turn_marker is None or not isinstance(delivered, dict) or delivered.get("turn") != turn_marker:
        return []
    return [dict(s) for s in delivered.get("stealth") or [] if isinstance(s, dict)]


def won_before_turn(turn_marker: Any) -> List[Dict[str, Any]]:
    """#2577: the checks won in the results of the turn before ``turn_marker``; []
    for any other turn, once a fight has opened, or in an old save."""
    before = load_checks_state().get("wonBefore")
    if turn_marker is None or not isinstance(before, dict) or before.get("turn") != turn_marker:
        return []
    return list(before.get("won") or [])


def won_at_place(place: Any, turn_marker: Any) -> List[Dict[str, Any]]:
    """#2577: the checks won at ``place`` ([module, location id]) in earlier turns,
    oldest first. Not among them: a result that no turn was told yet, and those that
    the turn ``turn_marker`` is told as its results or by won_before_turn."""
    state = load_checks_state()
    told = list(state.get("wonResults") or [])
    for turn in (state.get("delivered"), state.get("wonBefore")):
        if isinstance(turn, dict) and turn.get("turn") == turn_marker:
            told += turn.get("won") or []
    return [r for r in state.get("placeWon") or [] if r["place"] == place and r not in told]


def _place_matches(record: Any, module: Any, location_id: Any) -> bool:
    return (isinstance(record, dict) and isinstance(module, str) and isinstance(location_id, str)
            and bool(location_id) and record.get("module") == module and record.get("locationId") == location_id)


def standing_place_stealth(module: Any, location_id: Any) -> Dict[str, Any] | None:
    """#2151: the player's standing Stealth result for the party's current
    place (module and location id), or None when there is none or it was
    scored elsewhere."""
    record = load_checks_state().get("placeStealth")
    return dict(record) if _place_matches(record, module, location_id) else None


def unseen_at(module: Any, location_id: Any) -> bool:
    """#2577: whether the player hid at this place and all that is on record since
    says they stayed hidden: their Stealth pass stands, and nobody made a check
    after it that changes something (kept_checks). An older save did not count
    what came before the pass, so there any such check at the place ends it."""
    state = load_checks_state()
    record = state.get("placeStealth")
    if not _place_matches(record, module, location_id) or record.get("success") is not True:
        return False
    after = record.get("after", -1)
    return not any(number > after and row["place"] == [module, location_id]
                   for key in ("placeWon", "placeMissed") for row, number in kept_checks(state, key))


@_locked
def sweep_place_stealth(module: Any, location_id: Any) -> None:
    """#2151: drop the standing Stealth record unless the party is still at the
    place it was scored at (an unknown place drops it). Writes only on a drop."""
    state = load_checks_state()
    if "placeStealth" not in state or _place_matches(state["placeStealth"], module, location_id):
        return
    state.pop("placeStealth", None)
    write_checks_state(state)


@_locked
def spend_standing_checks() -> None:
    """#2151 (D-AUTH-1): a fight that opens spends the standing Stealth record:
    one pass, one surprise. #2577: no check won before it stands after it either,
    except as a deed done at its place (placeWon).
    Writes only when there is one."""
    state = load_checks_state()
    delivered = state["delivered"] if isinstance(state.get("delivered"), dict) else {}
    spent = [record.pop(key) for record, key in (
        (state, "placeStealth"), (state, "wonResults"), (state, "wonBefore"), (delivered, "won")) if key in record]
    if spent:
        write_checks_state(state)


# #1122: an updatePlot the engine refused during a travel, told to the DM once.
# Queued under its request id; handed out like the check results above.

@_locked
def add_quest_note(request_id: str, text: str, kind: str | None = None) -> None:
    """kind "typed_close" marks a quest the engine closed (#2127); none is a travel refusal."""
    state = load_checks_state()
    notes = state.get("questNotes") if isinstance(state.get("questNotes"), list) else []
    delivered = state.get("questDelivered") if isinstance(state.get("questDelivered"), dict) else {}
    known = {n.get("requestId") for n in notes + list(delivered.get("notes") or []) if isinstance(n, dict)}
    if request_id in known:
        return
    note = {"requestId": request_id, "text": text}
    if kind:
        note["kind"] = kind
    state["questNotes"] = notes + [note]
    write_checks_state(state)


@_locked
def consume_quest_notes(turn_marker: Any = None, with_kind: bool = False) -> List[Any]:
    """The quest notes for the DM turn starting now, with consume_results' rule:
    handed again while the next note is built for the same marker, cleared once
    a later turn's note is built. with_kind: (text, kind) pairs (#2127)."""
    state = load_checks_state()
    notes = [n for n in state.get("questNotes") or [] if isinstance(n, dict)]
    delivered = state.get("questDelivered")
    again: List[Dict[str, Any]] = []
    if isinstance(delivered, dict) and delivered.get("turn") == turn_marker and turn_marker is not None:
        again = [n for n in delivered.get("notes") or [] if isinstance(n, dict)]
    handed = again + notes
    if handed or delivered is not None or "questNotes" in state:
        state.pop("questNotes", None)
        if handed:
            state["questDelivered"] = {"turn": turn_marker, "notes": handed}
        else:
            state.pop("questDelivered", None)
        write_checks_state(state)
    if with_kind:
        return [(str(n.get("text") or ""), n.get("kind")) for n in handed]
    return [str(n.get("text") or "") for n in handed]


@_locked
def next_to_ask(idents: List[str]) -> str | None:
    """#2577: the quests in ``idents`` take turns, one for each player turn. This turn's is the one that has waited
    longest; the save keeps the line of all that were ever in it, so a reload goes on from there. A new one joins
    at the end, and one that is not in ``idents`` now keeps its place."""
    state = load_checks_state()
    kept = state.get("questsAsked")
    line = [ident for ident in kept if isinstance(ident, str)] if isinstance(kept, list) else []
    line += [ident for ident in idents if ident not in line]
    chosen = next((ident for ident in line if ident in idents), None)
    if chosen is None:
        return None
    line.append(line.pop(line.index(chosen)))
    if line != kept:
        state["questsAsked"] = line
        write_checks_state(state)
    return chosen


def _puzzle_reward_stamps(state):
    delivered = state.get("puzzleRewardNotices", {})
    return delivered if isinstance(delivered, dict) else None


def _read_puzzle_reward_ledger():
    """A missing ledger can start empty. An invalid existing ledger is left alone."""
    try:
        state = _load_json_strict(CHECKS_STATE_PATH)
    except FileNotFoundError:
        return _empty()
    return state if isinstance(state, dict) else None


def puzzle_reward_notes_for_turn(keys: List[str], invocation_id: str):
    """Return the notes for this turn and the ones awaiting acknowledgment."""
    state = _read_puzzle_reward_ledger()
    if state is None:
        return [], []
    delivered = _puzzle_reward_stamps(state)
    if delivered is None:
        return [], []
    return [key for key in keys if delivered.get(key, invocation_id) == invocation_id], [
        key for key in keys if key not in delivered
    ]


@_locked
def stamp_puzzle_reward_notes(keys: List[str], invocation_id: str) -> bool:
    """Acknowledge delivery after the storyteller request returns a reply."""
    state = _read_puzzle_reward_ledger()
    if state is None:
        return False
    delivered = _puzzle_reward_stamps(state)
    if delivered is None:
        return False
    unseen = [key for key in keys if key not in delivered]
    if unseen:
        delivered.update(dict.fromkeys(unseen, invocation_id))
        state["puzzleRewardNotices"] = delivered
        write_checks_state(state)
    return True


# #1472: the Hit Die offer after a short rest. One open offer per character
# under its own key; it lives until it is spent, a newer rest replaces or
# ends it, or the clock moves past the end of its rest turn. Delivery (the
# REST line in each DM Note) never closes it.

def rest_offers() -> List[Dict[str, Any]]:
    offers = load_checks_state().get("restOffers")
    return [dict(o) for o in offers if isinstance(o, dict)] if isinstance(offers, list) else []


def _write_offers(state: Dict[str, Any], offers: List[Dict[str, Any]]) -> None:
    state["restOffers"] = offers
    write_checks_state(state)


@_locked
def open_rest_offer(offer: Dict[str, Any]) -> Dict[str, Any]:
    """Open ``offer`` for its character, replacing an older one; give it the next restId."""
    state = load_checks_state()
    serial = state.get("restSerial") if type(state.get("restSerial")) is int else 0
    state["restSerial"] = serial + 1
    offer = dict(offer, restId=f"rest:{serial + 1}:{offer['characterId']}")
    others = [o for o in rest_offers() if o.get("characterId") != offer["characterId"]]
    _write_offers(state, others + [offer])
    return offer


@_locked
def close_rest_offers(character_id: Any = None, rest_id: Any = None) -> None:
    """Close the offers of ``character_id`` (or the one ``rest_id``); with neither, every offer."""
    state = load_checks_state()
    offers = rest_offers()
    kept = [o for o in offers
            if (character_id is not None and o.get("characterId") != character_id)
            or (rest_id is not None and o.get("restId") != rest_id)]
    if len(kept) != len(offers):
        _write_offers(state, kept)


@_locked
def settle_rest_offers(tick: Any, stamp: bool = True) -> List[Dict[str, Any]]:
    """The open offers at ``tick`` (the clock now), after stamping and closing.

    An unstamped offer is stamped with ``tick`` when the clock is still within
    its rest turn (``restTick`` plus the time the rest turn's later actions
    declared); an offer whose clock has moved past that, stamped or not, closes.
    An unreadable clock closes every offer: the rest's end cannot be shown.
    ``stamp`` False (inside a turn, whose later actions may still move the
    clock) closes but never stamps.
    """
    state = load_checks_state()
    offers = rest_offers()
    kept = []
    for offer in offers:
        limit = offer.get("tick") if type(offer.get("tick")) is int else _rest_turn_end(offer)
        if type(tick) is not int or limit is None or tick > limit:
            continue
        kept.append(dict(offer, tick=tick) if offer.get("tick") is None and stamp else offer)
    if kept != offers:
        _write_offers(state, kept)
    return kept


def _rest_turn_end(offer: Dict[str, Any]) -> Any:
    rest_tick, grace = offer.get("restTick"), offer.get("graceSeconds")
    if type(rest_tick) is not int or type(grace) is not int or grace < 0:
        return None
    return rest_tick + grace


# #1118 item 3: a short rest held for the player's hit-die answer. At most one,
# under its own top-level key: older builds keep an unknown key untouched and
# never read it as a pending check.

def pending_rest() -> Dict[str, Any] | None:
    entry = load_checks_state().get("pendingRest")
    return dict(entry) if isinstance(entry, dict) else None


@_locked
def hold_rest(entry: Dict[str, Any]) -> None:
    state = load_checks_state()
    state["pendingRest"] = entry
    write_checks_state(state)


@_locked
def take_pending_rest(entry: Dict[str, Any]) -> bool:
    """Remove ``entry`` before its rest is applied; False when the held rest changed (nothing is applied)."""
    state = load_checks_state()
    if state.get("pendingRest") != entry:
        return False
    del state["pendingRest"]
    write_checks_state(state)
    return True


@_locked
def close_pending_rest() -> Dict[str, Any] | None:
    """Close the held rest, if any, with no die spent; returns it."""
    state = load_checks_state()
    entry = state.pop("pendingRest", None)
    if entry is None:
        return None
    write_checks_state(state)
    return entry if isinstance(entry, dict) else None


@_locked
def close_pending_checks() -> List[Dict[str, Any]]:
    """Close every pending check with no result line (combat began; #1118 item 4); returns them."""
    state = load_checks_state()
    closed = state["pending"]
    if not closed:
        return []
    state["pending"] = []
    records = state.get("damageChecks", {})
    for entry in closed:
        record = records.get(entry.get("damageCheckId")) if isinstance(entry, dict) else None
        if record and record["stage"] == "armed":
            record["stage"] = "closed"
    write_checks_state(state)
    return [entry for entry in closed if isinstance(entry, dict)]


# #2127 L1r: the engine's advancement offer for the player character. One open
# offer under its own key: {characterId, targetLevel, issues, lastTurn,
# longRest}. A new target level replaces it; no level owed clears it.

def levelup_offer() -> Dict[str, Any] | None:
    offer = load_checks_state().get("levelUpOffer")
    return dict(offer) if isinstance(offer, dict) else None


@_locked
def set_levelup_offer(offer: Dict[str, Any] | None) -> None:
    state = load_checks_state()
    if offer is None:
        if "levelUpOffer" not in state:
            return
        state.pop("levelUpOffer", None)
    else:
        state["levelUpOffer"] = dict(offer)
    write_checks_state(state)


@_locked
def note_long_rest() -> None:
    """A long rest committed: an open advancement offer may be raised again at once."""
    state = load_checks_state()
    offer = state.get("levelUpOffer")
    if isinstance(offer, dict) and not offer.get("longRest"):
        offer["longRest"] = True
        write_checks_state(state)
