"""Process-local input boundary for a durable pending rules check.

    A prompt token changes on each input attempt. Web clients may submit it
    once; the engine owns the dice and never accepts client-authored totals.

    #1811: line_roll() is the typed roll the line being read answers, for a
    client with no panel. A check's is built from the panel's own record; a
    hit die or a combat roll opens with open_line. Only a web read offers
    a button for attacks, damage and checks, leaving the line roll intact.
"""
from contextlib import contextmanager
from copy import deepcopy
import threading
import uuid

_lock = threading.RLock()
_active = None
_revision = 0
_open_roll = None
_free_read = False
_listener = None


def set_listener(listener):
    global _listener
    _listener = listener


def current():
    with _lock:
        return deepcopy(_active)


def current_with_revision():
    """Read the card and its generation together, including a clear."""
    with _lock:
        return deepcopy(_active), _revision


def publish(entry):
    global _active, _revision
    with _lock:
        _active = ({**deepcopy(entry), 'id': uuid.uuid4().hex, 'submitted': False}
                   if entry is not None else None)
        _revision += 1
        snapshot = deepcopy(_active)
    if _listener is not None:
        _listener(snapshot)


def _check_roll(entry):
    """The typed roll of a published check: what its panel shows, from the same record."""
    roll = {"kind": "check", "label": "%s for %s" % (entry.get("label"), entry.get("characterName")),
            "mode": entry.get("netMode"), "dice": [{"count": entry.get("faces"), "sides": 20}],
            "eachDie": entry.get("faces") != 1}
    if entry.get("reason"):
        roll["reason"] = entry["reason"]
    if entry.get("dc") is not None:
        roll["dc"] = entry["dc"]
    if entry.get("dice"):
        roll["addedDice"] = deepcopy(entry["dice"])
    return roll


def mark_free_read(reading):
    """#1811: main.py's free-command read is open, or has closed."""
    global _free_read
    with _lock:
        _free_read = bool(reading)


def free_read():
    """True while the free-command read waits, the only read a stopped fight can reach."""
    with _lock:
        return _free_read


def open_line(request):
    """Hold the typed roll of a read with no panel; None clears it."""
    global _open_roll
    with _lock:
        _open_roll = deepcopy(request)


@contextmanager
def reading_line(request):
    """The typed roll stays open only while its line is read."""
    open_line(request)
    try:
        yield
    finally:
        open_line(None)


def line_roll():
    """The typed roll the line being read answers, or None."""
    with _lock:
        if _active and _active.get("kind") != "combat":
            return _check_roll(_active)
        return deepcopy(_open_roll)


@contextmanager
def web_combat_card():
    """Offer a single use of the existing roll command during this web read."""
    roll = line_roll() or {}
    if roll.get("kind") not in ("phase", "ask"):
        yield
        return
    from core.managers.combat_orchestrator import combat_card_purpose
    # A check name is optional. Only an open ask supplies the dice to roll.
    roll.pop("namedCheck", None)
    dice = roll.get("dice")
    allow_check = (
        roll["kind"] == "ask" and roll.get("phase") == "check"
        and isinstance(dice, list) and bool(dice)
        and all(isinstance(term, dict) and type(term.get("count")) is int and term["count"] > 0
                and type(term.get("sides")) is int and term["sides"] > 1 for term in dice)
    )
    purpose = combat_card_purpose(roll.get("phase"), allow_check=allow_check)
    if purpose is None:
        yield
        return
    phase, title = purpose
    # Never display a raw phase id as a weapon or spell name.
    if roll.get("label") == roll.get("phase"):
        roll.pop("label", None)
    try:
        publish({**roll, "kind": "combat", "phase": phase, "purposeLabel": title})
        yield
    finally:
        publish(None)


def submit(token, faces, enqueue):
    """Validate and enqueue under one lock, rejecting stale/duplicate tabs."""
    global _revision
    with _lock:
        if not _active or _active['id'] != token or _active['submitted']:
            raise ValueError('This roll is no longer waiting. Refresh the current check.')
        combat = _active.get('kind') == 'combat'
        if combat and faces is not None:
            raise ValueError('Choose Roll for me or enter individual dice results.')
        line = 'roll' if combat else ''
        if faces is not None:
            count = _active['faces']
            if (not isinstance(faces, list) or len(faces) != count
                    or any(type(n) is not int or not 1 <= n <= 20 for n in faces)):
                raise ValueError(f'Enter {count} individual d20 result(s), from 1 to 20.')
            line = ' '.join(map(str, faces))
        _active['submitted'] = True
        try:
            enqueue(line)
        except BaseException:
            _active['submitted'] = False
            raise
        _revision += 1
        if _listener is not None:
            _listener(deepcopy(_active))
