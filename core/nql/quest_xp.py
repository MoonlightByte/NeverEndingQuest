"""D-XP-9: finishing a side quest pays XP once, from the engine's quest record.

No model asks for it and none is told. `settle` compares the quest record with
the XP record and pays what is completed and unpaid, so a stop between the two
only delays it. The XP record's own journal closes an interrupted payment.
Main plot points and whole modules never pay.

The XP record keeps two facts under "quests": `closed`, the quests of each module
that were completed when this rule first met it (they are never paid), and
`share`, the party as it stood before the last reply's actions ran (`hold`). A
person who joins in the reply that finishes a quest has no part in it.

A quest that is about one opponent of the module may name them, as a puzzle does
(`rewardOccupant`). Ending it is then the same deed as a peace or a fight with
them, and whichever comes first is paid.
"""
import os
import uuid

from core.nql import event_xp, occupants
from utils import quest_record, xp_notice
from utils.enhanced_logger import info, warning
from utils.state_transaction import ParticipantKind, _durable_write_json
from utils.transient_filesystem import ReadOnlySaveStop, raise_if_save_stopped
from utils.xp import get_xp_for_cr

FIELD = "xpTier"
LINK = "rewardOccupant"
TIERS = ("none",) + tuple(event_xp.PUZZLE_CR)


def settle(root="."):
    """Pay every completed and unpaid side quest. True when a sheet changed. A
    busy record or a fight in progress leaves it to the next call."""
    return _run(root, None)


def hold(actions, root="."):
    """Before a reply's actions run: pay what is owed, then fix who shares."""
    if actions:
        _run(root, True)


@xp_notice.batch()
def _run(root, holding):
    from core.combat.invocation import InvocationSupersededError
    from core.managers.campaign_manager import _bounded_transition_lock
    from utils.capture.live_provider_call import LiveProviderSuperseded

    try:
        with _bounded_transition_lock(os.path.join(root, "party_tracker.json")) as held:
            if held is None:
                return False
            event_xp.recover_locked(root)
            return _settle_locked(root, holding)
    except (InvocationSupersededError, LiveProviderSuperseded, ReadOnlySaveStop):
        raise  # these end the turn by design (#1108)
    except Exception as exc:  # any other fault costs only the payment, for now
        warning("QUEST XP: left for the next turn (%s: %s)" % (type(exc).__name__, exc), category="xp_tracking")
        return False


def _settle_locked(root, holding):
    from core.combat.invocation import InvocationSupersededError
    from utils.capture.live_provider_call import LiveProviderSuperseded

    coordinator = event_xp._coordinator(root)
    live = coordinator.read_snapshot(occupants.document_path(root)).value
    if not isinstance(live, dict) or live.get("format") != "nql-live-state":
        return False
    tracker = coordinator.read_snapshot(os.path.join(root, "party_tracker.json")).value
    completed = _completed(live)
    _, ledger = event_xp._ledger(coordinator, root)
    book = _book(ledger)
    fresh = [module for module in completed if module not in book["closed"]]
    if fresh:
        # First met: what is already finished is noted, never paid.
        book["closed"].update({module: completed[module] for module in fresh})
        _write_book(coordinator, ledger, book)
    if (tracker.get("worldConditions") or {}).get("activeCombatEncounter"):
        return False
    current, place = event_xp._module_and_place(tracker)
    party = event_xp._puzzle_members(tracker, event_xp._members(tracker, live, place, root))
    share = [(os.path.realpath(os.path.join(root, path)), cid) for path, cid in book["share"]] or list(party)
    paid = False
    for module, idents in completed.items():
        due = [ident for ident in idents
               if ident not in book["closed"][module] and _key(module, ident) not in ledger["subjects"]]
        if not share or not due:
            continue
        titles = None if module == current else {}
        for ident, price in _prices(root, module, due):
            try:
                each = _pay(coordinator, root, module, ident, price, share, live)
                if each:
                    paid = True
                    if titles is None:
                        # Consult the played journal only after the first committed share.
                        try:
                            titles = _journal_titles(root, module, live)
                        except (InvocationSupersededError, LiveProviderSuperseded, ReadOnlySaveStop):
                            raise
                        except Exception:
                            titles = {}  # Only the label is optional, never the authored price.
                    reason = titles.get(ident, "a side quest completed")
                    xp_notice.shared(tracker, share, each, reason, quest=(module, ident))
            except (InvocationSupersededError, LiveProviderSuperseded, ReadOnlySaveStop):
                raise
            except Exception as exc:  # who shares is still refreshed below
                warning("QUEST XP: %s/%s left for the next turn (%s: %s)"
                        % (module, ident, type(exc).__name__, exc), category="xp_tracking")
    rows = [[os.path.relpath(path, os.path.realpath(root)).replace(os.sep, "/"), cid] for path, cid in party]
    if holding and rows and rows != book["share"]:
        _, ledger = event_xp._ledger(coordinator, root)
        _write_book(coordinator, ledger, dict(book, share=rows))
    return paid


def _key(module, ident):
    return "quest:%s/%s" % (module, ident)


def _completed(live):
    """{module: ids of its completed quests} for every module in the record."""
    result = {}
    for row in live["quests"]:
        module, _, ident = row["id"].partition(":")[2].partition("/")
        found = result.setdefault(module, [])
        if row.get("status") == "completed":
            found.append(ident)
    return result


def _book(ledger):
    book = ledger.get("quests")
    if book is None:
        return {"closed": {}, "share": []}
    if (not isinstance(book, dict) or not isinstance(book.get("closed"), dict)
            or not all(isinstance(ids, list) for ids in book["closed"].values())
            or not isinstance(book.get("share"), list)
            or not all(isinstance(row, list) and len(row) == 2 and all(isinstance(part, str) for part in row)
                       for row in book["share"])):
        raise ValueError("Invalid quest XP record")
    return book


def _write_book(coordinator, ledger, book):
    ledger["quests"] = book
    raise_if_save_stopped()
    _durable_write_json(coordinator.ledger_path, ledger)


def _pay(coordinator, root, module, ident, price, share, live):
    before, ledger = event_xp._ledger(coordinator, root)
    oid, fought = _reward_occupant(root, module, ident, live)
    if fought or oid in ledger["subjects"]:
        price = 0
    elif oid and price:
        # As after a peace: they are still here, and what becomes of them later pays nothing.
        ledger["subjects"][oid] = {"source": "settlement", "xp": price,
                                   "method": event_xp.STAND_DOWN, "methodSource": "quest"}
    each = price // len(share)
    ledger["subjects"][_key(module, ident)] = {
        "source": "quest", "xp": price, "recipients": [{"characterId": cid, "xp": each} for _, cid in share]}
    parts = [event_xp._participant(coordinator, os.path.join(root, event_xp.LEDGER_PATH),
                                   ParticipantKind.STORAGE, before, ledger)]
    parts += event_xp._sheet_parts(coordinator, share, each, "quest-xp:" + uuid.uuid4().hex)
    event_xp._execute(coordinator, "quest-xp", parts, raise_if_save_stopped, root)
    info("QUEST XP: %s/%s paid %d, %d each" % (module, ident, price, each), category="xp_tracking")
    return each


def _reward_occupant(root, module, ident, live):
    """The occupant whose pay this quest's pay is, and whether a fight already
    ended with them. (None, False) for a quest that names nobody to be paid for."""
    row = next((record.get(LINK) for found, parent, record in quest_record.entries(
        quest_record.authored_plot(root, module)) if found == ident and parent is not None), None)
    if not isinstance(row, dict):
        return None, False
    oid = "occ:%s/%s/%s" % (module, row.get("locationId"), row.get("occupant"))
    known = event_xp._subjects(root, module)
    if oid not in known:
        warning("QUEST XP: %s/%s names %s, who is nobody to be paid for" % (module, ident, oid), category="xp_tracking")
        return None, False
    place = occupants.place_id(module, row["locationId"])
    return oid, oid in event_xp._previous_combat(root, known, event_xp._exact_rows(live), place)


def _journal_titles(root, module, live):
    """Project the played plot with the statuses in this payment's snapshot.
    Never refresh the journal or acquire another lock just to name a reward.
    """
    from utils.quest_player_formatter import _begun, _player_entries

    plot = quest_record.played_plot(root, module)
    statuses = {row["id"]: row.get("status") for row in live["quests"]}
    for ident, _, row in quest_record.entries(plot):
        status = statuses.get(quest_record.quest_id(module, ident))
        row["status"] = quest_record.ENGINE_STATUS.get(status, quest_record.NOT_STARTED)
    journal = _player_entries(plot, dict.fromkeys(_begun(plot), ""))
    return {ident: side["title"] for point in journal.values() for ident, side in point["sideQuests"].items()
            if isinstance(side["title"], str) and len(side["title"]) <= quest_record.MAX_TEXT
            and len(side["title"].encode("utf-8")) <= quest_record.MAX_TEXT and side["title"].strip()}


def _prices(root, module, idents):
    """[(id, total XP)] of the side quests among these ids, in authored order."""
    rows = quest_record.entries(quest_record.authored_plot(root, module))
    points = {ident: record for ident, parent, record in rows if parent is None}
    result = []
    seen = set()
    for ident, parent, record in rows:
        if parent is not None and ident in idents and ident not in seen:
            seen.add(ident)
            tier = record.get(FIELD)
            if tier not in TIERS:
                tier = _default_tier(root, module, record, points.get(parent) or {})
            price = 0 if tier == "none" else get_xp_for_cr(event_xp.PUZZLE_CR[tier])
            result.append((ident, price))
    return result


def _default_tier(root, module, record, point):
    """For a module that names no size: small when the quest ends with a creature
    that pays its own XP, else by the level of the plot point's area."""
    try:
        if _ends_with_paid_creature(root, module, record):
            return "minor"
        level = event_xp._area_level(root, module, point.get("location"))
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        warning("QUEST XP: size of %s/%s not worked out (%s)" % (module, record.get("id"), type(exc).__name__),
                category="xp_tracking")
        level = None
    if level is None or level <= 2:
        return "minor"
    return "standard" if level <= 4 else "major"


def _ends_with_paid_creature(root, module, record):
    block = record.get("completion")
    rows = block.get("resolved") if isinstance(block, dict) else None
    if not rows:
        return False
    payable = event_xp._subjects(root, module, groups=True)
    seeds = [payable.get("occ:%s/%s/%s" % (module, row["locationId"], row["occupant"])) for row in rows]
    return any(seed is not None and seed.entry.get("disposition") not in ("friendly", "indifferent")
               and event_xp._price(seed, root) > 0 for seed in seeds)
