"""One XP credit per listed threat, shared by combat and verified settlements."""
import collections
import glob
import json
import os
import uuid
from dataclasses import dataclass

from core.nql import experience, genesis, occupants
from utils.enhanced_logger import warning
from utils.module_path_manager import ModulePathManager, character_sheet_path
from utils.roster_conversion import Game, seeds
from utils.state_transaction import (
    JournalPhase, ParticipantKind, StateTransactionCoordinator, TransactionError,
    TransactionRecoveryRequiredError, _durable_sync_directory, _durable_write_json,
)
from utils.xp import combat_award, get_xp_for_cr

LEDGER_PATH = "modules/event_xp.json"
INVALID = "Use an eligible occupant ID and matching resolutionMethod."
STALE = "The event changed. Use its current state."
REFUSE_AWARD = "Remove awardExperience. The engine awards XP."
OUTCOMES = {
    "parley": ("departed", "surrendered"),
    "submission": ("surrendered",),
    "takedown": ("defeated", "died"),
}
DERIVED_METHODS = {"surrendered": "submission", "defeated": "takedown", "died": "takedown"}
INCOMPATIBLE = frozenset((
    "transitionLocation", "moveToLocation", "createEncounter", "createNewModule",
    "updatePartyNPCs", "moveOccupant", "returnOccupant", "setOccupantAttitude",
    "updateCharacterInfo", "rollCheck", "campaignEnd", "levelUp", "updatePartyTracker",
    "saveGame", "restoreGame", "rest", "moveBackgroundNPC", "exit",
))


class SettlementChanged(RuntimeError):
    """The reviewed draft has no current settlement authority."""


class _LedgerWriteFailed(OSError):
    """The current award could not record its shared XP claim."""


class _EventTransactions(StateTransactionCoordinator):
    def __init__(self, root):
        super().__init__(root, journal_root="modules/event-xp-transactions")
        self.ledger_path = os.path.realpath(os.path.join(root, LEDGER_PATH))

    def _write_order(self, plan):
        # Claim before changing outcome or sheets. Lease and journal order stay canonical.
        return sorted(super()._write_order(plan), key=lambda item: item[1].canonical_path != self.ledger_path)

    def _apply_snapshot(self, path, snapshot):
        try:
            super()._apply_snapshot(path, snapshot)
        except OSError as exc:
            if path == self.ledger_path:
                raise _LedgerWriteFailed() from exc
            raise


@dataclass(frozen=True)
class Origin:
    module: str
    place: str
    members: tuple
    eligible: tuple

    def context(self):
        if self.eligible:
            return "EVENT XP\n" + json.dumps(
                {"eligibleOccupantIds": [oid for oid, _ in self.eligible]},
                separators=(",", ":"),
            )
        return None


@dataclass(frozen=True)
class Approval:
    candidate: str
    origin: Origin


def _coordinator(root):
    return _EventTransactions(root)


def _all_postimages(coordinator, participants):
    return all(coordinator.read_snapshot(part.canonical_path).digest == part.post_hash
               for part in participants)


def _retire(source, destination):
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    os.replace(source, destination)
    _durable_sync_directory(os.path.dirname(destination))
    _durable_sync_directory(os.path.dirname(source))


def _closed_claims(ledger_path, participants):
    claims = {}
    for part in participants:
        if part.canonical_path == ledger_path:
            before = (part.before.value or {}).get("subjects", {})
            after = part.after.value["subjects"]
            claims.update({oid: after[oid] for oid in after.keys() - before.keys()})
        elif part.kind is ParticipantKind.ENCOUNTER:
            encounter_id = part.after.value.get("encounterId")
            if isinstance(encounter_id, str) and encounter_id:
                claims["combat:" + encounter_id] = None
    return claims


def _mark_abandoned(coordinator, root, participants):
    claims = _closed_claims(coordinator.ledger_path, participants)
    if not claims:
        return
    _, ledger = _ledger(coordinator, root)
    subjects = ledger["subjects"]
    abandoned = {claim: {"source": "abandoned", "xp": 0} for claim, attempted in claims.items()
                 if claim not in subjects or subjects[claim] == attempted}
    if abandoned:
        subjects.update(abandoned)
        _durable_write_json(coordinator.ledger_path, ledger)


def recover_locked(root="."):
    """Close interrupted XP receipts without replaying any gameplay write."""
    try:
        coordinator = _coordinator(root)
        closed = os.path.join(coordinator.journal_root, "closed")
        for path in coordinator._active_journal_paths():
            participants = ()
            reason = "unreadable"
            exact = False
            try:
                journal, participants = coordinator._load_journal(path)
                reason = "incomplete"
                with coordinator.ordered_leases(participants, timeout_seconds=0):
                    exact = _all_postimages(coordinator, participants)
                    if exact:
                        reason = "exact-postimage"
                        journal.update(phase=JournalPhase.COMMITTED.value, recovery_action="COMMIT",
                                       completion_acknowledged=True, pending_receipt=None)
                        coordinator._write_journal(path, journal)
                        coordinator._move_resolved(journal, path)
                        continue
            except Exception as exc:
                warning("EVENT XP: closing interrupted receipt (%s)" % type(exc).__name__,
                        category="xp_tracking")

            if not exact:
                try:
                    _mark_abandoned(coordinator, root, participants)
                except Exception as exc:
                    warning("EVENT XP: abandoned credit could not be recorded (%s)" % type(exc).__name__,
                            category="xp_tracking")
                    reason = "unrecorded-" + reason
            filename = reason + "-" + os.path.basename(path)
            try:
                _retire(path, os.path.join(closed, filename))
            except OSError:
                # A blocked archive directory should not leave a bad journal active.
                try:
                    _retire(path, os.path.join(os.path.dirname(path), filename + ".closed"))
                except OSError as exc:
                    warning("EVENT XP: interrupted receipt could not be retired (%s)" % type(exc).__name__,
                            category="xp_tracking")
    except Exception as exc:
        warning("EVENT XP: receipt check skipped (%s)" % type(exc).__name__, category="xp_tracking")


def recover_at_start(root="."):
    """Best-effort closure before startup starts reading or changing sheets."""
    from utils.path_transaction_lock import path_transaction_lock

    try:
        with path_transaction_lock(os.path.join(root, "party_tracker.json"),
                                   suffix=".module-transition.lock", timeout_seconds=0) as acquired:
            if acquired is not None:
                recover_locked(root)
    except Exception as exc:
        warning("EVENT XP: startup receipt check skipped (%s)" % type(exc).__name__,
                category="xp_tracking")


def discard_locked(root="."):
    """Retire the outgoing world's private receipts at Load or Reset."""
    try:
        # A failed replacement can still leave the outgoing world in play.
        recover_locked(root)
        journal_root = _coordinator(root).journal_root
        if os.path.isdir(journal_root):
            destination = os.path.join(journal_root + ".retired", "world-replaced-" + uuid.uuid4().hex)
            _retire(journal_root, destination)
    except Exception as exc:
        warning("EVENT XP: outgoing receipts could not be retired (%s)" % type(exc).__name__,
                category="xp_tracking")


def _ledger(coordinator, root):
    snapshot = coordinator.read_snapshot(os.path.join(root, LEDGER_PATH))
    data = snapshot.value if snapshot.exists else {"version": 1, "subjects": {}}
    if (not isinstance(data, dict) or type(data.get("version")) is not int
            or data["version"] != 1 or not isinstance(data.get("subjects"), dict)):
        raise ValueError("Invalid event XP ledger")
    for oid, row in data["subjects"].items():
        if not isinstance(row, dict) or type(row.get("xp")) is not int:
            raise ValueError("Invalid event XP subject")
        # Old private wildcard rows load without matching any payable subject.
        if row.get("source") == "abandoned" and row["xp"] == 0 and (
                oid == "*" or oid.startswith(("occ:", "combat:"))):
            continue
        if not oid.startswith("occ:") or row.get("source") not in ("combat", "settlement") or row["xp"] <= 0:
            raise ValueError("Invalid event XP subject")
    return snapshot, data


def _module_and_place(tracker):
    module = str(tracker.get("module") or "").replace(" ", "_")
    place = occupants.place_id(module, (tracker.get("worldConditions") or {}).get("currentLocationId") or "")
    return module, place


def _members(tracker, live, place, root):
    roster = occupants._party_in_document(live)
    if roster is None:
        return ()
    from utils.travel_map import party_members

    expected = {cid for cid in roster["party"] if roster["characters"].get(cid) == place}
    present = [(cid, name) for cid, name in party_members(tracker) if cid in expected]
    if not expected or {cid for cid, _ in present} != expected:
        return ()
    # Companions follow the tracker roster. Joined people live in its occupant
    # tallies; they are not separate characters in the engine's travel party.
    for row in tracker.get("partyNPCs") or []:
        name = row.get("name") if isinstance(row, dict) else None
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Invalid XP roster member")
        present.append((genesis.character_id({"name": name}), name))
    paths = {}
    for cid, name in present:
        path = os.path.realpath(character_sheet_path(name, root=root))
        if path in paths and paths[path] != cid:
            raise ValueError("Party members share the same XP sheet")
        paths[path] = cid
    if len(paths) != len(set(paths.values())):
        raise ValueError("Party member has multiple XP sheets")
    return tuple(sorted(paths.items()))


def _subjects(root, module):
    game = Game(root, [module])
    return {
        seed.id: seed
        for seed in seeds(game, [])
        if (seed.kind == "creatures" and seed.range == (1, 1))
        or (seed.kind == "person" and seed.attitude == "hostile")
    }


def _price(seed, root):
    if seed.kind == "creatures":
        path = ModulePathManager(seed.module).get_monster_path(seed.monster_key())
        path = os.path.join(root, path)
    else:
        path = character_sheet_path(seed.name, root=root)
    try:
        with open(path, encoding="utf-8") as stream:
            cr = json.load(stream).get("challengeRating")
        return get_xp_for_cr(cr) if type(cr) in (int, float, str) else 0
    except (OSError, ValueError, TypeError, ZeroDivisionError, AttributeError):
        return 0


def _exact_rows(live):
    rows = {}
    duplicate = set()
    for row in live.get("occupants") or []:
        if not isinstance(row, dict):
            continue
        oid = row.get("id")
        if oid in rows:
            duplicate.add(oid)
        rows[oid] = row
    return {oid: row for oid, row in rows.items() if oid not in duplicate}


def _combat_row_matches(creature, seed, rows, place):
    row = rows.get(seed.id) or {}
    if row.get("kind") != seed.kind or row.get("location") != place:
        return False
    if seed.kind == "creatures":
        return creature.get("type") == "enemy" and creature.get("monsterType") == seed.monster_key()
    return (creature.get("type") == "npc" and creature.get("faction") == "hostile"
            and creature.get("occupantId") == seed.id)


def _combat_ids(encounter, subjects, rows, place):
    """Bind exact authored IDs; infer only a unique typed local group."""
    result = {}
    for index, creature in enumerate(encounter.get("creatures") or []):
        if not isinstance(creature, dict):
            continue
        oid = creature.get("occupantId")
        if oid:
            if oid in subjects and _combat_row_matches(creature, subjects[oid], rows, place):
                result[index] = oid
            continue
        if creature.get("type") != "enemy":
            continue
        # Include nonpayable and pooled groups in the ambiguity check.
        same_type = [row["id"] for row in rows.values()
                     if row.get("location") == place and row.get("kind") == "creatures"
                     and row.get("type") == creature.get("monsterType")]
        if len(same_type) == 1 and same_type[0] in subjects:
            result[index] = same_type[0]
    return result


def _previous_combat(root, subjects, rows, place):
    """Recognize old typed history without fabricating a paid receipt."""
    from core.managers.combat_state import left_by_resolution
    from utils.xp import is_defeated

    found = set()
    location = place.rsplit("/", 1)[-1]
    for path in glob.iglob(os.path.join(root, "modules", "encounters", "encounter_*.json")):
        try:
            with open(path, encoding="utf-8") as stream:
                encounter = json.load(stream)
        except (OSError, ValueError):
            continue
        same_place = str(encounter.get("encounterId") or "").rsplit("-E", 1)[0] == location
        bound = _combat_ids(encounter, subjects, rows, place) if same_place else {}
        for index, row in enumerate(encounter.get("creatures") or []):
            if not isinstance(row, dict):
                continue
            if is_defeated(str(row.get("status") or "")) or left_by_resolution(row):
                oid = row.get("occupantId")
                if isinstance(oid, str) and oid in subjects:
                    found.add(oid)
                elif index in bound:
                    found.add(bound[index])
                elif same_place and row.get("type") == "enemy" and not oid:
                    found.update(oid for oid, seed in subjects.items()
                                 if _combat_row_matches(row, seed, rows, place))
    return found


def _origin(root, tracker, live, paid):
    module, place = _module_and_place(tracker)
    if (not module or not live or live.get("format") != "nql-live-state"
            or (tracker.get("worldConditions") or {}).get("activeCombatEncounter")):
        return Origin(module, place, (), ())
    rows = _exact_rows(live)
    locals_ = {oid: row for oid, row in rows.items()
               if row.get("location") == place and type(row.get("count")) is int
               and row["count"] == 1 and not row.get("tally") and oid not in paid}
    if not locals_:
        return Origin(module, place, (), ())
    subjects = _subjects(root, module)
    local_types = collections.Counter(
        row.get("type") for row in rows.values()
        if row.get("location") == place and row.get("kind") == "creatures"
    )
    eligible = {}
    for oid in locals_.keys() & subjects.keys():
        seed, row = subjects[oid], locals_[oid]
        if (row.get("kind") != seed.kind or row.get("attitude") == "friendly"
                or seed.entry.get("disposition") in ("friendly", "indifferent")):
            continue
        if seed.kind == "creatures" and (
                row.get("type") != seed.monster_key() or local_types[seed.monster_key()] != 1):
            continue
        xp = _price(seed, root)
        if xp > 0:
            eligible[oid] = xp
    if eligible:
        for oid in _previous_combat(root, subjects, rows, place):
            eligible.pop(oid, None)
    members = _members(tracker, live, place, root) if eligible else ()
    return Origin(module, place, members, tuple(sorted(eligible.items())) if members else ())


def freeze(tracker, root="."):
    """Snapshot local authority before a draft, without creating game state."""
    from core.managers.campaign_manager import _party_module_transition_lock

    module, place = _module_and_place(tracker)
    try:
        with _party_module_transition_lock(os.path.join(root, "party_tracker.json")):
            recover_locked(root)
            coordinator = _coordinator(root)
            live = coordinator.read_snapshot(occupants.document_path(root))
            _, ledger = _ledger(coordinator, root)
            return _origin(root, tracker, live.value, ledger["subjects"])
    except (OSError, ValueError, TypeError, KeyError, TransactionError) as exc:
        warning("EVENT XP: origin unavailable (%s)" % exc, category="xp_tracking")
        return Origin(module, place, (), ())


def _resolution(params):
    oid, outcome = params.get("occupantId"), params.get("outcome")
    if "resolutionMethod" not in params:
        # Match the occupant engine's normalization of the two typed fields.
        oid = oid.strip() if isinstance(oid, str) else oid
        outcome = outcome.strip().lower() if isinstance(outcome, str) else outcome
    return oid, outcome


def derived_method(action):
    if not isinstance(action, dict) or action.get("action") != "resolveOccupant":
        return None
    params = action.get("parameters")
    if not isinstance(params, dict) or "resolutionMethod" in params:
        return None
    _, outcome = _resolution(params)
    return DERIVED_METHODS.get(outcome) if isinstance(outcome, str) else None


def is_settlement(action, origin=None):
    if not isinstance(action, dict) or action.get("action") != "resolveOccupant":
        return False
    params = action.get("parameters")
    if not isinstance(params, dict):
        return False
    return "resolutionMethod" in params or (
        origin is not None and derived_method(action) is not None
        and any(oid == _resolution(params)[0] for oid, _ in origin.eligible)
    )


def problem(actions, origin):
    actions = [action for action in actions if isinstance(action, dict)]
    if any(action.get("action") == "awardExperience" for action in actions):
        return REFUSE_AWARD
    selected = [action for action in actions if is_settlement(action, origin)]
    if not selected:
        return None
    allowed = dict(origin.eligible) if origin is not None else {}
    if any(action.get("action") in INCOMPATIBLE for action in actions):
        return INVALID
    targets = set()
    for action in selected:
        params = action["parameters"]
        oid, outcome = _resolution(params)
        method = params.get("resolutionMethod", derived_method(action))
        count = params.get("count")
        if (not isinstance(oid, str) or oid not in allowed or oid in targets
                or not isinstance(method, str) or outcome not in OUTCOMES.get(method, ())
                or ("count" in params and (type(count) is not int or count != 1))):
            return INVALID
        if occupants.dm_action_line("resolveOccupant", params, origin.module)[1]:
            return INVALID
        targets.add(oid)
    for action in actions:
        params = action.get("parameters")
        if (action.get("action") == "resolveOccupant" and not is_settlement(action, origin)
                and isinstance(params, dict)):
            oid, _ = _resolution(params)
            if isinstance(oid, str) and oid in targets:
                return INVALID
    return None


def _participant(coordinator, path, kind, before, after):
    return coordinator.participant(path, kind, before, coordinator.snapshot(after))


def _sheet_parts(coordinator, paths, amount, request):
    if amount == 0:
        return []
    result = []
    for path, expected_cid in paths:
        before = coordinator.read_snapshot(path)
        sheet = before.value
        if not isinstance(sheet, dict):
            raise SettlementChanged("Missing XP recipient")
        cid = genesis.character_id(sheet)
        if expected_cid is not None and cid != expected_cid:
            raise SettlementChanged("XP recipient changed")
        applied = experience.award(sheet, amount, request_id=f"{request}:{cid}")
        if not applied.ok or applied.after != applied.before + amount:
            raise SettlementChanged("Engine could not price an XP recipient")
        result.append(_participant(coordinator, path, ParticipantKind.CHARACTER, before, applied.sheet))
    return result


def _execute(coordinator, operation, parts, current, root):
    plan = coordinator.build_plan(transaction_key="event-" + uuid.uuid4().hex, operation=operation, participants=parts)
    current()
    try:
        coordinator.execute(plan, check_authority=current)
    except TransactionError as exc:
        recover_locked(root)
        if isinstance(exc, TransactionRecoveryRequiredError) and _all_postimages(coordinator, plan.participants):
            return
        current()
        if isinstance(exc.__cause__, _LedgerWriteFailed):
            try:
                _mark_abandoned(coordinator, root, plan.participants)
            except (OSError, ValueError, TransactionError) as mark_error:
                warning("EVENT XP: abandoned credit could not be recorded (%s)" % type(mark_error).__name__,
                        category="xp_tracking")
        raise


def commit(candidate, action, approval, *, current, root="."):
    """Apply one settlement at its reviewed action position before publication."""
    from core.managers.campaign_manager import _party_module_transition_lock

    if approval is None or approval.candidate != candidate:
        raise SettlementChanged("Candidate has no event XP approval")
    actions = json.loads(candidate).get("actions", [])
    if not is_settlement(action, approval.origin) or action not in actions or problem(actions, approval.origin):
        raise SettlementChanged("Action has no event XP approval")
    with _party_module_transition_lock(os.path.join(root, "party_tracker.json")):
        current()
        recover_locked(root)
        coordinator = _coordinator(root)
        ledger_before, ledger = _ledger(coordinator, root)
        tracker = coordinator.read_snapshot(os.path.join(root, "party_tracker.json")).value
        live_path = occupants.document_path(root)
        before = coordinator.read_snapshot(live_path)
        live = before.value
        origin = _origin(root, tracker, live, ledger["subjects"])
        if (origin.module, origin.place, origin.members) != (
                approval.origin.module, approval.origin.place, approval.origin.members):
            raise SettlementChanged("Event origin or party changed")
        params = action["parameters"]
        oid, outcome = _resolution(params)
        price = dict(origin.eligible).get(oid)
        if price is None or price != dict(approval.origin.eligible)[oid]:
            raise SettlementChanged("Event target changed")
        occupant = occupants.world_occupant(live, oid)
        if outcome == "died" and (occupants._present_person_hp(occupant, origin.place, root) or 0) > 0:
            raise SettlementChanged("Living person cannot be resolved as died")
        line, objection = occupants.dm_action_line("resolveOccupant", params, origin.module)
        if objection:
            raise SettlementChanged("Engine settlement arguments changed")
        world, _, _ = occupants._world(root, probe_live=live)
        request = "event-xp:" + uuid.uuid4().hex
        reply = occupants._call(world, live, line, request, [origin.place])
        after = reply.get("live_state")
        if (not reply.get("ok") or reply.get("historical") or not isinstance(after, dict)
                or after.get("clock") != live.get("clock")
                or occupants._party_in_document(after) != occupants._party_in_document(live)):
            raise SettlementChanged("Engine did not produce a fresh settlement")
        row = occupants.world_occupant(after, oid) or {}
        tally = row.get("tally") or []
        if (row.get("count") != 0 or row.get("location") != origin.place or len(tally) != 1
                or tally[0].get("outcome") != outcome or tally[0].get("count") != 1):
            raise SettlementChanged("Engine did not settle the exact target")
        ledger["subjects"][oid] = {
            "source": "settlement", "xp": price,
            "method": params.get("resolutionMethod", derived_method(action)),
            "methodSource": "given" if "resolutionMethod" in params else "derived",
        }
        parts = [
            _participant(coordinator, live_path, ParticipantKind.ENCOUNTER, before, after),
            _participant(coordinator, os.path.join(root, LEDGER_PATH), ParticipantKind.STORAGE, ledger_before, ledger),
        ]
        parts.extend(_sheet_parts(coordinator, origin.members, price // len(origin.members), request))
        _execute(coordinator, "settlement-xp", parts, current, root)


def settle_combat(encounter_path, character_paths, *, fence=None, root="."):
    """Price a typed fight under the same claim boundary as a story award."""
    from core.combat.invocation import fence_mark
    from core.managers.campaign_manager import _party_module_transition_lock
    from core.managers.combat_state import ensure_combat_state
    from core.managers.combat_transaction import _raise_if_completion_stopped, apply_combat_rewards

    if fence is None:
        fence = fence_mark()

    def current():
        _raise_if_completion_stopped(fence)

    with _party_module_transition_lock(os.path.join(root, "party_tracker.json")):
        current()
        recover_locked(root)
        coordinator = _coordinator(root)
        before = coordinator.read_snapshot(encounter_path)
        encounter = before.value
        completion = ensure_combat_state(encounter)["completion"]
        tracker = coordinator.read_snapshot(os.path.join(root, "party_tracker.json")).value
        if (tracker.get("worldConditions") or {}).get("activeCombatEncounter") != encounter.get("encounterId"):
            raise SettlementChanged("Combat XP encounter is no longer active")
        try:
            live = coordinator.read_snapshot(occupants.document_path(root)).value
            ledger_before, ledger = _ledger(coordinator, root)
            module, place = _module_and_place(tracker)
            bound = _combat_ids(encounter, _subjects(root, module), _exact_rows(live or {}), place) if live else {}
        except (OSError, ValueError, TransactionError) as exc:
            warning("EVENT XP: combat rewards withheld (%s)" % type(exc).__name__, category="xp_tracking")
            return _combat_without_rewards(encounter_path, character_paths, encounter, tracker, fence)
        if "combat:" + encounter["encounterId"] in ledger["subjects"]:
            return _combat_without_rewards(encounter_path, character_paths, encounter, tracker, fence)
        previously_credited = set(ledger["subjects"]) - set(completion.get("eventXpSubjects") or [])
        excluded = {index for index, oid in bound.items() if oid in previously_credited}
        priced = {}
        narrative, amount = combat_award(encounter, tracker, excluded=excluded, priced=priced)
        if completion.get("rewardsApplied"):
            return narrative, encounter, amount
        credits = {oid: {"source": "combat", "xp": priced[index]} for index, oid in bound.items()
                   if index in priced}
        if isinstance(completion.get("pendingRewards"), dict):
            # A legacy journal already fixed its per-recipient totals. Resume it
            # as recorded; do not infer per-subject payment from its totals.
            encounter = apply_combat_rewards(
                encounter_path, character_paths, amount, timeout_seconds=None, fence=fence,
            )
            return narrative, encounter, amount
        paths = {os.path.realpath(path) for path in character_paths.values()}
        request = "combat-xp:" + uuid.uuid4().hex
        try:
            if amount and (not paths or len(paths) != len(character_paths)):
                raise SettlementChanged("Combat XP recipients changed")
            parts = _sheet_parts(coordinator, [(path, None) for path in sorted(paths)], amount, request)
        except (SettlementChanged, OSError, ValueError) as exc:
            warning("EVENT XP: combat rewards withheld (%s)" % type(exc).__name__, category="xp_tracking")
            return _combat_without_rewards(encounter_path, character_paths, before.value, tracker, fence)
        completion["rewardsApplied"] = True
        completion["appliedRewards"] = {name: amount for name in character_paths}
        completion["pendingRewards"] = None
        if credits:
            ledger["subjects"].update(credits)
            completion["eventXpSubjects"] = sorted(credits)
            parts.append(_participant(
                coordinator, os.path.join(root, LEDGER_PATH), ParticipantKind.STORAGE, ledger_before, ledger,
            ))
        parts.append(_participant(coordinator, encounter_path, ParticipantKind.ENCOUNTER, before, encounter))
        try:
            _execute(coordinator, "combat-xp", parts, current, root)
        except (SettlementChanged, TransactionError, OSError, ValueError) as exc:
            warning("EVENT XP: combat rewards withheld (%s)" % type(exc).__name__, category="xp_tracking")
            return _combat_without_rewards(encounter_path, character_paths, before.value, tracker, fence)
        return narrative, encounter, amount


def _combat_without_rewards(encounter_path, character_paths, encounter, tracker, fence):
    from core.combat.invocation import InvocationSupersededError
    from core.managers.combat_transaction import completion_lease
    from utils.transient_filesystem import ReadOnlySaveStop

    try:
        with completion_lease(encounter_path, timeout_seconds=0, fence=fence) as current:
            completion = current["combatState"]["completion"]
            if not completion.get("rewardsApplied"):
                completion.update(rewardsApplied=True, pendingRewards=None,
                                  appliedRewards={name: 0 for name in character_paths})
            encounter = current
    except (InvocationSupersededError, ReadOnlySaveStop):
        raise
    except Exception as exc:
        warning("EVENT XP: combat receipt unavailable (%s)" % type(exc).__name__, category="xp_tracking")
    narrative, amount = combat_award(encounter, tracker, excluded=range(len(encounter["creatures"])))
    return narrative, encounter, amount
