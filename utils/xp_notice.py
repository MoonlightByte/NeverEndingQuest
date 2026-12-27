# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""One player notice from committed XP shares. Never save or replay the display."""
from contextlib import contextmanager
from contextvars import ContextVar

_pending = ContextVar("xp_notice", default=None)


@contextmanager
def batch(*, scope=None):
    """Nested payment routines belong to the same story, including a fight
    and the reply that tells its outcome. A separate reply starts a new line.
    """
    if _pending.get() is not None:
        yield
        return
    payments = []
    token = _pending.set(payments)
    try:
        yield
    finally:
        _pending.reset(token)
        if scope is None or not scope.is_superseded():
            _publish(payments)


def finish_reply():
    _publish(_pending.get())


def shared(tracker, members, each, reason, *, quest=None):
    """members is the roster actually paid, which can predate a party change."""
    from utils.travel_map import party_members

    if each <= 0:
        return
    party = party_members(tracker)
    recipients = frozenset(cid for _, cid in members)
    if party and party[0][0] in recipients:
        _record(each, recipients, reason, quest)


def fight(encounter, applied):
    """Only the first write of the combat receipt reaches here."""
    from utils.travel_map import member_id

    hero = next((row.get("name") for row in encounter.get("creatures") or ()
                 if isinstance(row, dict) and row.get("type") == "player" and isinstance(row.get("name"), str)), None)
    each = applied.get(hero, 0)
    if each > 0:
        recipients = frozenset(member_id(name) for name, amount in applied.items() if amount == each)
        _record(each, recipients, "the fight", None)


def _record(each, recipients, reason, quest):
    payments = _pending.get()
    row = (each, recipients, reason, quest)
    if payments is None:
        _publish([row])
    else:
        payments.append(row)


def _publish(payments):
    if not payments:
        return
    from utils.player_notice import show_player_notice

    recipients = payments[0][1]
    together = len(recipients) > 1 and all(row[1] == recipients for row in payments)
    parts = {}
    for each, _, reason, quest in payments:
        key = (quest, reason)
        parts[key] = parts.get(key, 0) + each
    payments.clear()
    reasons = ", ".join(reason if len(parts) == 1 else f"{reason} ({amount})"
                        for (_, reason), amount in parts.items())
    who = "Each of you gains" if together else "You gain"
    try:
        show_player_notice(f"{who} {sum(parts.values())} experience: {reasons}.")
    except (OSError, ValueError):
        pass  # A closed console cannot undo the award or interrupt the turn.
