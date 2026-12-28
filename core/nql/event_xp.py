"""One XP credit per listed threat, shared by combat and verified settlements."""
import collections
import glob
import json
import os
from pathlib import Path
import uuid
from dataclasses import dataclass, field
from functools import cached_property
from types import SimpleNamespace

from core.nql import checks, experience, genesis, occupants
from utils import xp_notice
from utils.enhanced_logger import info, warning
from utils.module_path_manager import ModulePathManager, character_sheet_path
from utils.roster_conversion import DECLARATION, Game, load, seeds
from utils.state_transaction import (
    JournalPhase, ParticipantKind, StateTransactionCoordinator, TransactionError,
    TransactionBlockedError, TransactionRecoveryRequiredError, _durable_sync_directory, _durable_write_json,
    _load_json_strict,
)
from utils.transient_filesystem import retry_transient_filesystem
from utils.xp import combat_award, get_xp_for_cr, load_json_file, person_hint_cr

LEDGER_PATH = "modules/event_xp.json"
INVALID = "Use an eligible occupant ID and matching resolutionMethod."
SETTLED = "%s is already settled in the game's records: %s."
NOTHING_LEFT = " Nothing is left to record. Leave resolveOccupant out and tell the scene."
CANNOT_SHARE = " cannot share a reply with: "
BESIDE = "resolveOccupant" + CANNOT_SHARE
BESIDE_PUZZLE = "resolvePuzzle" + CANNOT_SHARE
UNTIL_SCORED = " out until it is scored."
STALE = "The event changed. Use its current state."
REFUSE_AWARD = "Remove awardExperience. The engine awards XP."
PUZZLE_ID = "Use a listed local puzzle ID."
PUZZLE_LINK = "Settle the linked occupant before recording the solve."
PAY_LEVELS = "payLevels"  # in a declaration: {areaId: level}, where an area pays by another level than is written on it
PUZZLE_CR = {"minor": 0.5, "standard": 1, "major": 2, "milestone": 4}
_EPOCH_UNAVAILABLE = object()
# A creature that can be paid for but has no stat block yet, so no amount either.
UNRATED = -1
OUTCOMES = {
    "parley": ("departed", "surrendered"),
    "submission": ("surrendered",),
    "takedown": ("defeated", "died"),
    "flight": ("fled",),
}
# What became of a foe is the storyteller's to say, how that is booked is the engine's (#2577).
DERIVED_METHODS = {"departed": "parley", "surrendered": "submission", "defeated": "takedown", "died": "takedown",
                   "fled": "flight"}
INCOMPATIBLE = frozenset((
    "transitionLocation", "moveToLocation", "createEncounter", "createNewModule",
    "updatePartyNPCs", "moveOccupant", "returnOccupant", "setOccupantAttitude",
    "updateCharacterInfo", "rollCheck", "campaignEnd", "levelUp", "updatePartyTracker",
    "saveGame", "restoreGame", "rest", "moveBackgroundNPC", "exit", "useItem",
))
# Beside settlements that open a travel reply: the move, and what may ride on
# it. The travel checks own these rows (an escort's destination, a scored check).
WITH_DEPARTURE = frozenset(("transitionLocation", "moveOccupant", "updateCharacterInfo"))
# A threat that stands down stays, so the same reply may also heal someone.
WITH_STAND_DOWN = frozenset(("updateCharacterInfo", "useItem"))
# What a carried sheet change may be taken past: nothing it could build on.
PASSED = frozenset(("updatePlot", "updateTime", "moveOccupant"))
# A check that looks for something cannot decide what becomes of anybody, so its
# die may wait behind a settlement of the same reply. Any other check may be the
# very one the settlement hangs on.
SEARCHES = frozenset(("skill:investigation", "skill:perception"))
STAND_DOWN = "standDown"
# The checks that deal with a foe. Any other may only have got the party past them.
DEALS = frozenset(("skill:animal-handling", "skill:persuasion", "skill:intimidation"))


class SettlementChanged(RuntimeError):
    """The reviewed draft has no current settlement authority."""


class _EventTransactions(StateTransactionCoordinator):
    def __init__(self, root):
        super().__init__(root, journal_root="modules/event-xp-transactions")
        self.ledger_path = os.path.realpath(os.path.join(root, LEDGER_PATH))
        self.campaign_path = os.path.join(root, "modules/campaign.json")

    def epoch(self):
        from core.managers.campaign_manager import _load_campaign_lifecycle_epoch

        return _load_campaign_lifecycle_epoch(self.campaign_path)

    @cached_property
    def receipt_epoch(self):
        try:
            return retry_transient_filesystem(self.epoch, attempts=3, backoff_seconds=0.025)
        except OSError:
            return _EPOCH_UNAVAILABLE

    def _journal_for_plan(self, plan):
        journal = super()._journal_for_plan(plan)
        if self.receipt_epoch is not _EPOCH_UNAVAILABLE:
            journal["campaign_epoch"] = self.receipt_epoch
        return journal

    def _assert_no_unresolved_overlap(self, participants):
        epoch = self.receipt_epoch
        if epoch is _EPOCH_UNAVAILABLE:
            return
        wanted = _closed_claims(self.ledger_path, participants)
        for path in self._active_journal_paths():
            try:
                journal, active = self._load_journal(path)
                if not _same_epoch(journal, epoch) or journal["completion_acknowledged"]:
                    continue
                claims = _closed_claims(self.ledger_path, active)
            except (OSError, TransactionError, AttributeError, KeyError, TypeError):
                continue
            if wanted.keys() & claims.keys():
                raise TransactionBlockedError("XP subject has an unresolved receipt")

    def _apply_snapshot(self, path, snapshot):
        # A snapshot's fields are sorted. The file keeps its own order, so a paid
        # sheet reads the same to every model but for the XP and level facts.
        if snapshot.exists:
            try:
                current = _load_json_strict(path)
            except (OSError, ValueError):
                current = None
            snapshot = SimpleNamespace(exists=True, value=_in_order(snapshot.value, current))
        super()._apply_snapshot(path, snapshot)

    def _write_order(self, plan):
        ordered = sorted(super()._write_order(plan), key=lambda item: (
            item[1].canonical_path != self.ledger_path, item[1].kind is ParticipantKind.ENCOUNTER,
        ))
        if plan.operation != "puzzle-xp":
            return ordered
        # The ledger claim protects the sheets. Publish the solved status in the
        # same locked ledger participant only after the outcome has landed.
        index, ledger = ordered[0]
        claim = self._puzzle_claim_image(plan.transaction_id, ledger)
        if claim is None:
            return [*ordered[1:], (index, ledger)]
        provisional = self.participant(self.ledger_path, ledger.kind, ledger.before, claim)
        return [(index, provisional), *ordered[1:], (index, ledger)]

    def _puzzle_claim_image(self, transaction_id, ledger):
        subjects = _closed_claims(self.ledger_path, (ledger,))
        if not subjects:
            return None
        pending = ledger.before.value or {"version": 1, "subjects": {}}
        pending["subjects"].update(dict.fromkeys(subjects, _provisional_puzzle_claim(transaction_id)))
        return self.snapshot(pending)

    def _matches_rollback_intermediate(self, journal, participant, digest):
        if journal["operation"] != "puzzle-xp" or participant.canonical_path != self.ledger_path:
            return False
        claim = self._puzzle_claim_image(journal["transaction_id"], participant)
        return claim is not None and claim.digest == digest


def _in_order(value, like):
    """`value` with the fields of each object in the order `like` has them."""
    if isinstance(value, dict) and isinstance(like, dict):
        keys = [key for key in like if key in value] + [key for key in value if key not in like]
        return {key: _in_order(value[key], like.get(key)) for key in keys}
    if isinstance(value, list) and isinstance(like, list):
        return [_in_order(item, like[index] if index < len(like) else None) for index, item in enumerate(value)]
    return value


@dataclass(frozen=True)
class Puzzle:
    puzzle_id: str
    label: str
    solved: bool
    price: int
    linked_id: str = ""
    resolution: str = ""
    solved_when: str = field(default="", compare=False, repr=False)

    def context(self):
        result = {"puzzleId": self.puzzle_id, "label": self.label, "status": "solved" if self.solved else "open"}
        if self.linked_id:
            result.update(linkedOccupantId=self.linked_id, resolution=self.resolution)
        return result


@dataclass(frozen=True)
class Group:
    """A listed creature group here, for paying its members once each."""
    present: object  # None until counted; then low and high bound the first count
    low: int
    high: int
    gone: int
    paid: int

    def size(self, members):
        """How many are here before these members go. An uncounted group is counted
        for it: as the least written, but never as fewer than go."""
        return max(self.low, members) if self.present is None else self.present

    def members(self, count):
        """How many members a settlement with this count settles, or None. One of a
        group may go, counted or not; without a count all who are here do."""
        if count is None:
            return self.size(0)
        return count if type(count) is int and 1 <= count <= self.high else None

    def payable(self, members):
        return max(0, min(members, self.size(members) + self.gone - self.paid))


@dataclass(frozen=True)
class Origin:
    module: str
    place: str
    members: tuple
    eligible: tuple
    puzzles: tuple = ()
    puzzle_members: tuple = ()
    reward_note: str = field(default="", compare=False)
    # (occupant id, Group) of each eligible id that is a group, and of each paid
    # group that stood down and is still here: nothing more is payable for it.
    groups: tuple = ()
    # Who is here, payable or not, and who of them stood down for pay.
    standing: tuple = field(default=(), compare=False, repr=False)
    stood_down: tuple = field(default=(), compare=False, repr=False)
    # Who of the eligible is a foe: a creature, or a person whom the module or the record calls hostile.
    foes: tuple = field(default=(), compare=False, repr=False)
    # Who of the foes, still hostile on the record, has never noticed the party: it hides here.
    unaware: tuple = field(default=(), compare=False, repr=False)
    # (occupant id, the engine's row) of each foe who is hostile on the record.
    hostile: tuple = field(default=(), compare=False, repr=False)
    # Who is here, not hostile on the record, and nobody the module lists as a threat.
    bystanders: tuple = field(default=(), compare=False, repr=False)
    # Whose fate at this place is on the record: (occupant id, name, outcome, kind).
    settled: tuple = field(default=(), compare=False, repr=False)
    # (occupant id, how many) of each creature of which none stands here and some lie beaten.
    beaten: tuple = field(default=(), compare=False, repr=False)
    # (occupant id, outcome) of each creature group of which nobody is left here and all went the same way.
    cleared: tuple = field(default=(), compare=False, repr=False)

    # Evidence for one correction only. Neither field grants settlement authority.
    historical_ids: tuple = field(default=(), compare=False, repr=False)
    show_empty_eligibility: bool = field(default=False, compare=False, repr=False)

    def with_puzzle_ends(self, note, *, review=False):
        """Append local outcomes to this request only. They give no authority to award XP."""
        from utils.encoding_utils import sanitize_text

        def clean(text, limit):
            value = sanitize_text(text).strip()
            return value if value.isprintable() and len(value) <= limit else ""

        ends = []
        for p in self.puzzles:
            if p.solved or p.linked_id or not p.solved_when:
                continue
            try:
                p.label.encode("utf-8")
            except UnicodeEncodeError:
                continue  # Do not silently rename a puzzle by dropping a lone surrogate.
            label = clean(p.label, 100)
            end = clean(p.solved_when, 240)
            if label and end:
                if review:
                    ends.append('Engine note: the puzzle "%s" here is open. It counts as solved once %s, '
                                'by any means that brings that about, and not before.' % (label, end))
                else:
                    ends.append('Engine note: the puzzle "%s" here is open. It is solved when %s, and not before.'
                                % (label, end))
        return " ".join(filter(None, (note, *ends))) if ends else note

    def context(self):
        context = {}
        if self.eligible or (self.show_empty_eligibility and self.historical_ids):
            context["eligibleOccupantIds"] = [oid for oid, _ in self.eligible]
        if self.puzzles:
            context["puzzles"] = [puzzle.context() for puzzle in self.puzzles]
        return "EVENT XP\n" + json.dumps(context, separators=(",", ":")) if context else None


@dataclass(frozen=True)
class Approval:
    candidate: str
    origin: Origin


def _coordinator(root):
    return _EventTransactions(root)


def _same_epoch(journal, epoch):
    # None is the existing fresh-campaign epoch. Receipts without the field have no authority.
    return "campaign_epoch" in journal and journal["campaign_epoch"] == epoch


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
    return claims


def _sheets_still_unpaid(coordinator, participants):
    for part in participants:
        if part.kind is ParticipantKind.CHARACTER:
            sheet = coordinator.read_snapshot(part.canonical_path).value
            if not isinstance(sheet, dict) or sheet.get("experience_points", 0) != part.before.value.get("experience_points", 0):
                return False
    return True


def _provisional_puzzle_claim(transaction_id):
    return {"source": "abandoned", "xp": 0, "claim": transaction_id}


def _close_claims(coordinator, root, participants, *, unpaid, puzzle_claim=None, unstamped=False):
    claims = _closed_claims(coordinator.ledger_path, participants)
    if not claims or (unstamped and not unpaid):
        return
    _, ledger = _ledger(coordinator, root)
    subjects = ledger["subjects"]
    if unpaid:
        provisional = [oid for oid, attempted in claims.items()
                       if (puzzle_claim is not None and subjects.get(oid) == puzzle_claim)
                       or (not unstamped and subjects.get(oid) == attempted)]
        if provisional:
            for oid in provisional:
                del subjects[oid]
            _durable_write_json(coordinator.ledger_path, ledger)
        return
    abandoned = {claim: {"source": "abandoned", "xp": 0} for claim, attempted in claims.items()
                 if subjects.get(claim) in (None, attempted, puzzle_claim)}
    if abandoned:
        subjects.update(abandoned)
        _durable_write_json(coordinator.ledger_path, ledger)


def recover_locked(root="."):
    """Close interrupted XP receipts without replaying any gameplay write. A
    settlement stopped halfway is taken back, so the reply may be made again,
    while every file still is as it was before that write or after it."""
    try:
        coordinator = _coordinator(root)
        active = coordinator._active_journal_paths()
        if not active:
            return
        try:
            epoch = coordinator.epoch()
        except OSError:
            epoch = _EPOCH_UNAVAILABLE
        closed = os.path.join(coordinator.journal_root, "closed")
        for path in active:
            participants = ()
            reason = "unreadable"
            exact = False
            unpaid = False
            puzzle_claim = None
            unstamped = False
            try:
                journal, participants = coordinator._load_journal(path)
                if journal["operation"] == "puzzle-xp":
                    puzzle_claim = _provisional_puzzle_claim(journal["transaction_id"])
                    unstamped = "campaign_epoch" not in journal
                if not _same_epoch(journal, epoch) and not unstamped:
                    continue
                reason = "incomplete"
                # Acknowledgement means an earlier check already found exact postimages.
                exact = journal["completion_acknowledged"]
                with coordinator.ordered_leases(participants, timeout_seconds=0):
                    exact = exact or _all_postimages(coordinator, participants)
                    if exact and unstamped:
                        # A completed unstamped receipt has no recovery authority.
                        reason = "exact-postimage"
                    elif exact:
                        reason = "exact-postimage"
                        journal.update(phase=JournalPhase.COMMITTED.value, recovery_action="COMMIT",
                                       completion_acknowledged=True, pending_receipt=None)
                        coordinator._write_journal(path, journal)
                        coordinator._move_resolved(journal, path)
                        continue
                    if not exact and journal["operation"] == "settlement-xp":
                        undone = coordinator._recover_loaded_locked(
                            journal, participants, path, recovered_after_crash=True)
                        if undone.phase is JournalPhase.ABORTED:
                            continue
                    if not exact:
                        unpaid = _sheets_still_unpaid(coordinator, participants)
                        if unstamped and unpaid:
                            # This can only remove this receipt's exact private claim.
                            _close_claims(coordinator, root, participants, unpaid=True,
                                          puzzle_claim=puzzle_claim, unstamped=True)
            except Exception as exc:
                warning("EVENT XP: closing interrupted receipt (%s)" % type(exc).__name__,
                        category="xp_tracking")

            if not exact and not unstamped:
                try:
                    _close_claims(coordinator, root, participants, unpaid=unpaid, puzzle_claim=puzzle_claim)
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
            or data["version"] != 1 or not isinstance(data.get("subjects"), dict)
            or not isinstance(data.get("owed", []), list)):
        raise ValueError("Invalid event XP ledger")
    for oid, row in data["subjects"].items():
        if not isinstance(row, dict) or type(row.get("xp")) is not int:
            raise ValueError("Invalid event XP subject")
        # Old private wildcard rows load without matching any payable subject.
        if row.get("source") == "abandoned" and row["xp"] == 0 and (
                oid == "*" or oid.startswith(("occ:", "combat:", "puzzle:", "quest:"))):
            continue
        if oid.startswith("puzzle:") and row.get("source") == "puzzle" and row["xp"] >= 0:
            continue
        if oid.startswith("quest:") and row.get("source") == "quest" and row["xp"] >= 0:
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


def _is_group(seed):
    return seed.kind == "creatures" and seed.range not in (None, (1, 1))


def _subjects(root, module, *, groups=False):
    """Who can be paid for. A person the module rates may become an opponent, whatever it
    says of how they feel at first."""
    game = Game(root, [module])
    listed = {
        seed.id: seed
        for seed in seeds(game, [])
        if (seed.kind == "creatures" and seed.range == (1, 1))
        or (seed.kind == "person" and (
            seed.attitude == "hostile" or _person_rating(seed, root) is not None))
        or (groups and _is_group(seed))
    }
    unrated = [seed for seed in listed.values() if seed.kind == "person" and _person_rating(seed, root) is None]
    crowd = collections.Counter(seed.loc for seed in unrated)
    for seed in unrated:
        seed.among = crowd[seed.loc]
    return listed


def _group_key(oid, first, last):
    """The ledger key of one group payment. Each payment is its own subject, so
    an interrupted one is closed like any other, and the key counts it."""
    return "%s#%d-%d" % (oid, first, last)


def _settled_members(paid, oid):
    return sum(int(last) - int(first) + 1 for first, last in (
        key[len(oid) + 1:].split("-") for key in paid if key.startswith(oid + "#")))


def _sheet_path(seed, root):
    if seed.kind == "creatures":
        return os.path.join(root, ModulePathManager(seed.module).get_monster_path(seed.monster_key()))
    return character_sheet_path(seed.name, root=root)


def _heads(tracker):
    """How many share what a fight pays."""
    return max(1, len(tracker.get("partyMembers") or []) + len(tracker.get("partyNPCs") or []))


def _price(seed, root, heads=1):
    """What a settlement with them is worth, by whatever way."""
    try:
        with open(_sheet_path(seed, root), encoding="utf-8") as stream:
            cr = json.load(stream).get("challengeRating")
        xp = get_xp_for_cr(cr) if type(cr) in (int, float, str) else 0
    except (OSError, ValueError, TypeError, ZeroDivisionError, AttributeError):
        xp = 0
    return xp or get_xp_for_cr(_own_or_place_rating(seed, root, heads))


def _person_rating(seed, root):
    """The challenge rating a module gives a person, or None. A sheet made for a
    person seldom has one. It stands on the row that says how they feel about
    the party, or is the one the creator gave its boss."""
    if seed.kind != "person":
        return None
    try:
        declared = load(os.path.join(root, "modules", seed.module, DECLARATION))
        rows = [row for row in declared.get("dispositions") or []
                if (row.get("location"), row.get("name")) == (seed.loc, seed.name)]
        rating = person_hint_cr(rows[0].get("challengeRating")) if len(rows) == 1 else None
        if rating is not None:
            return rating
        boss = {"locationId": seed.loc, "occupant": seed.id.rsplit("/", 1)[-1]}
        hint = declared.get("bossPersonCR") or {}
        if boss in (declared.get("bossEncounters") or []) and boss.items() <= hint.items():
            return person_hint_cr(hint.get("challengeRating"))
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


def _own_or_place_rating(seed, root, heads):
    own = _person_rating(seed, root)
    return _place_rating(seed, root, heads) if own is None else own


def _place_rating(seed, root, heads):
    """An enemy whom nobody rated is worth what a foe of their place would be, or None (#2577). `_subjects` lists an
    unrated person only when the module calls them hostile. Several at one place share that worth, so a crowd is worth
    no more than a fight there."""
    if seed.kind != "person":
        return None
    from core.combat.boss_budget import rating_for

    try:
        level = _area_level(root, seed.module, seed.loc)
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        warning("EVENT XP: level of %s not read (%s)" % (seed.place, type(exc).__name__), category="xp_tracking")
        return None
    return rating_for(1 if level is None else level, heads, among=seed.among)


def _area_level(root, module, place):
    """The level by which an area pays, by its own id or by one of its locations, or None: what the declaration keeps
    for it, else its recommended level."""
    for path in sorted(glob.glob(os.path.join(root, "modules", glob.escape(module), "areas", "*.json"))):
        with open(path, encoding="utf-8") as stream:
            area = json.load(stream)
        if place and (area.get("areaId") == place
                      or any(row.get("locationId") == place for row in area.get("locations") or [])):
            path = os.path.join(root, "modules", module, DECLARATION)
            kept = load(path).get(PAY_LEVELS) if os.path.exists(path) else None
            level = (kept or {}).get(area.get("areaId"), area.get("recommendedLevel"))
            if type(level) is int:
                return level
    return None


def _unrated(seed, root):
    """Whether a fight with this creature would have to make its stat block first."""
    return seed.kind == "creatures" and not os.path.exists(_sheet_path(seed, root))


def rate(actions, origin):
    """Before a reviewed reply settles with creatures that have no stat block,
    make the one their fight would use: same key, name and party level. Peace
    then pays what winning pays, and a later fight finds the same block. This
    asks a model, so no lock is held. A failure costs the pay, never the peace,
    and the first request without an answer is the last of this turn."""
    unrated = {oid for oid, price in origin.eligible if price == UNRATED} if origin else set()
    wanted = {_resolution(action["parameters"])[0] for action in actions if unrated and is_settlement(action, origin)
              and not is_puzzle(action) and not left_behind(action, actions)} & unrated
    if not wanted:
        return
    from utils.enhanced_logger import game_logger, set_script_name

    script = game_logger.script_name
    try:
        from core.generators.combat_builder import _get_party_level
        from core.generators.monster_builder import build_monster_file, load_schema

        set_script_name(script)  # importing a builder renames the log prefix
        listed = _subjects(".", origin.module, groups=True)
        for oid in sorted(wanted):
            seed = listed[oid]
            if not build_monster_file(seed.name, load_schema("schemas/mon_schema.json"), _get_party_level(),
                                      ModulePathManager(seed.module), key=seed.monster_key()):
                warning("EVENT XP: no stat block for %s, so it pays nothing" % oid, category="xp_tracking")
    except Exception as exc:  # no answer, or a stopped turn: that is seen again before anything applies
        set_script_name(script)
        warning("EVENT XP: stat blocks not made (%s)" % type(exc).__name__, category="xp_tracking")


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


def _fallen_members(root, groups, rows, place, *, skip=None):
    """Members of each group beaten in recorded fights, by the test that pays
    them (utils.xp), so a member who came back is not paid again."""
    from utils.xp import is_defeated

    fallen = collections.Counter()
    location = place.rsplit("/", 1)[-1]
    for path in glob.iglob(os.path.join(root, "modules", "encounters", "encounter_*.json")):
        try:
            with open(path, encoding="utf-8") as stream:
                encounter = json.load(stream)
        except (OSError, ValueError):
            continue
        if skip is not None and encounter.get("encounterId") == skip:
            continue
        same_place = str(encounter.get("encounterId") or "").rsplit("-E", 1)[0] == location
        bound = _combat_ids(encounter, groups, rows, place) if same_place else {}
        for index, row in enumerate(encounter.get("creatures") or []):
            if isinstance(row, dict) and row.get("type") == "enemy" and is_defeated(str(row.get("status") or "")):
                oid = row.get("occupantId") or bound.get(index)
                if isinstance(oid, str) and oid in groups:
                    fallen[oid] += 1
    return fallen


def _gone(row):
    return sum(entry["count"] for entry in row.get("tally") or [])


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
                if row.get("type") == "npc" and row.get("faction") != "hostile":
                    continue  # fell or fled at the party's side: nobody beat them
                oid = row.get("occupantId")
                if isinstance(oid, str) and oid in subjects:
                    found.add(oid)
                elif index in bound:
                    found.add(bound[index])
                elif same_place and row.get("type") == "enemy" and not oid:
                    found.update(oid for oid, seed in subjects.items()
                                 if _combat_row_matches(row, seed, rows, place))
    return found


def _puzzle_key(module, puzzle_id):
    return f"puzzle:{module}/{puzzle_id}"


def _on_record(root):
    """The ledger to look things up in. One that cannot be read says nothing: a quest that is over by another record
    still ends (#2577). Paying reads it by `_ledger`, which refuses."""
    try:
        return _ledger(_coordinator(root), root)[1]
    except ValueError as exc:
        warning("EVENT XP: the record cannot be read (%s)" % exc, category="xp_tracking")
        return {"subjects": {}}


def solved_puzzles(module, root="."):
    """The ids of the module's puzzles that are on record as solved."""
    prefix = _puzzle_key(module, "")
    return {key[len(prefix):] for key, row in _on_record(root)["subjects"].items()
            if key.startswith(prefix) and row.get("source") == "puzzle"}


def stood_down(root="."):
    """The ids of the foes whose standing down is on record: paid, or `owed` where nobody knows their worth. It stays
    there when they turn hostile again."""
    ledger = _on_record(root)
    return {key.split("#", 1)[0] for key, row in ledger["subjects"].items()
            if row.get("source") == "settlement" and row.get("method") == STAND_DOWN} | set(ledger.get("owed", ()))


def _puzzle_members(tracker, members):
    from core.nql.party_helpers import tagged

    helpers = {genesis.character_id({"name": row["name"]}) for row in tagged(tracker.get("partyNPCs"))}
    return tuple((path, cid) for path, cid in members if cid not in helpers)


def _puzzles(root, module, place, rows, paid, local_types):
    from core.validation.module_hazards import read_puzzles

    directory = Path(root) / "modules" / module
    try:
        declared, diagnostics = read_puzzles(directory, module=module)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        warning("EVENT XP: puzzles unavailable (%s)" % type(exc).__name__, category="xp_tracking")
        return ()
    for diagnostic in diagnostics:
        warning(diagnostic, category="xp_tracking")
    puzzle_rows = [row for row in declared if occupants.place_id(module, row["locationId"]) == place]
    if not puzzle_rows:
        return ()
    try:
        linked = _subjects(root, module) if any("rewardOccupant" in row for row in puzzle_rows) else {}
        history = _previous_combat(root, linked, rows, place) if linked else set()
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        warning("EVENT XP: puzzle links unavailable (%s)" % type(exc).__name__, category="xp_tracking")
        linked, history = {}, set()
    puzzles = []
    for row in puzzle_rows:
        puzzle_id = row["id"]
        receipt = paid.get(_puzzle_key(module, puzzle_id), {})
        solved = receipt.get("source") == "puzzle"
        reward = row.get("rewardOccupant")
        if reward is None:
            price = get_xp_for_cr(PUZZLE_CR[row["xpTier"]]) if not receipt else 0
            puzzles.append(Puzzle(puzzle_id, row["label"], solved, price,
                                  solved_when=row.get("solvedWhen", "").strip()))
            continue
        oid = f"occ:{module}/{row['locationId']}/{reward['id']}"
        if solved:
            puzzles.append(Puzzle(puzzle_id, row["label"], True, 0, oid, reward["resolution"]))
            continue
        seed, target = linked.get(oid), rows.get(oid, {})
        if (seed is None or target.get("location") != place or target.get("kind") != seed.kind
                or (seed.kind == "creatures" and (target.get("type") != seed.monster_key()
                                                 or local_types[seed.monster_key()] != 1))):
            continue
        price = _price(seed, root)
        if price <= 0:
            warning("EVENT XP: unpriced puzzle link %s" % oid, category="xp_tracking")
            continue
        puzzles.append(Puzzle(puzzle_id, row["label"], False,
                              0 if receipt or oid in paid or oid in history else price, oid, reward["resolution"]))
    return tuple(puzzles)


def _historical_ids(live, rows, place):
    """Only prove an empty roster from complete, unambiguous local records."""
    raw = live.get("occupants")
    if not isinstance(raw, list) or len(rows) != len(raw) or not place.split("/")[-1]:
        return ()
    ids = []
    for oid, row in rows.items():
        if not isinstance(row.get("location"), str) or not row["location"]:
            return ()
        if row["location"] != place:
            continue
        tally = row.get("tally")
        if (not isinstance(oid, str) or not oid or row.get("kind") not in ("person", "creatures")
                or type(row.get("count")) is not int or row["count"] != 0
                or not isinstance(tally, list) or not tally
                or not all(isinstance(item, dict) and item.get("outcome") in occupants.OUTCOMES
                           and type(item.get("count")) is int and item["count"] > 0 for item in tally)):
            return ()
        ids.append(oid)
    return tuple(ids)


def _settled(rows, place):
    """Everyone who stands here alone in the record and whose one outcome it holds. Whoever joined is with the party."""
    found = []
    for oid, row in rows.items():
        tally = row.get("tally")
        if (row.get("location") == place and type(row.get("count")) is int and row["count"] == 0
                and isinstance(row.get("name"), str) and isinstance(tally, list) and len(tally) == 1
                and isinstance(tally[0], dict) and tally[0].get("count") == 1
                and tally[0].get("outcome") in occupants.OUTCOMES and tally[0]["outcome"] != "joined"):
            found.append((oid, row["name"], tally[0]["outcome"], row.get("kind")))
    return tuple(found)


def _beaten(rows, place):
    return tuple((oid, sum(entry["count"] for entry in lying)) for oid, lying in (
        (oid, occupants.beaten_here(row, place)) for oid, row in rows.items()) if lying)


def _cleared(rows, place):
    """The creature groups that stood here, with the one outcome the record holds for all of them."""
    found = []
    for oid, row in rows.items():
        if (row.get("location") != place or row.get("kind") != "creatures"
                or type(row.get("count")) is not int or row["count"]):
            continue
        ways = {entry.get("outcome") for entry in row.get("tally") or []}
        if len(ways) == 1 and ways <= set(occupants.OUTCOMES) - {"joined"} and _gone(row) > 1:
            found.append((oid, *ways))
    return tuple(found)


def _already_settled(origin, oid, outcome):
    """What the storyteller is told about a settlement that is on the record already, or None. Another outcome is not
    told so: whoever surrendered may still leave."""
    for known, name, stands, _ in origin.settled if origin is not None else ():
        if known == oid and stands == outcome:
            return SETTLED % (name, stands) + NOTHING_LEFT
    return None


def targets_history(actions, origin):
    if not origin or not origin.historical_ids or origin.eligible:
        return False
    return any(is_settlement(action, origin) and action.get("action") == "resolveOccupant"
               and _resolution(action["parameters"])[0] in origin.historical_ids
               for action in actions)


def _unseen(tracker):
    """Whether the engine's own record says that the party hides here. In doubt it does not, and a foe pays."""
    from core.managers import checks_state

    try:
        return checks_state.unseen_at(tracker.get("module"), (tracker.get("worldConditions") or {}).get("currentLocationId"))
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        warning("EVENT XP: standing Stealth record not read (%s)" % type(exc).__name__, category="xp_tracking")
        return False


def _origin(root, tracker, live, paid, owed=()):
    module, place = _module_and_place(tracker)
    if (not module or not live or live.get("format") != "nql-live-state"
            or (tracker.get("worldConditions") or {}).get("activeCombatEncounter")):
        return Origin(module, place, (), ())
    rows = _exact_rows(live)
    locals_ = {oid: row for oid, row in rows.items()
               if row.get("location") == place and type(row.get("count")) is int
               and row["count"] == 1 and not row.get("tally") and oid not in paid}
    local_types = collections.Counter(
        row.get("type") for row in rows.values()
        if row.get("location") == place and row.get("kind") == "creatures"
    )
    puzzles = _puzzles(root, module, place, rows, paid, local_types)
    standing = tuple(oid for oid, row in rows.items() if row.get("location") == place
                     and (type(row.get("count")) is int and row["count"] > 0 or "count" not in row))
    stood_down = tuple(oid for oid in standing if any(
        row.get("method") == STAND_DOWN for key, row in paid.items() if key == oid or key.startswith(oid + "#")))
    group_rows = {oid: row for oid, row in rows.items()
                  if row.get("location") == place and row.get("kind") == "creatures"
                  and (type(row.get("count")) is int and row["count"] > 0
                       or "count" not in row and isinstance(row.get("range"), dict))}
    if not locals_ and not group_rows:
        members = _members(tracker, live, place, root) if puzzles else ()
        return Origin(module, place, (), (), puzzles, _puzzle_members(tracker, members) if puzzles else (),
                      historical_ids=_historical_ids(live, rows, place), standing=standing, stood_down=stood_down,
                      settled=_settled(rows, place), beaten=_beaten(rows, place), cleared=_cleared(rows, place))
    listed = _subjects(root, module, groups=True)
    bystanders = tuple(oid for oid in standing if oid not in listed
                       and rows[oid].get("attitude") in ("friendly", "indifferent"))
    subjects = {oid: seed for oid, seed in listed.items() if not _is_group(seed)}
    candidates = {**{oid: row for oid, row in locals_.items() if oid in subjects},
                  **{oid: row for oid, row in group_rows.items() if oid in listed and oid not in subjects}}
    eligible, heads = {}, _heads(tracker)
    for oid, row in candidates.items():
        seed = listed[oid]
        if (row.get("kind") != seed.kind or row.get("attitude") == "friendly" and oid not in owed
                or seed.entry.get("disposition") in ("friendly", "indifferent")):
            continue
        if seed.kind == "creatures" and (
                row.get("type") != seed.monster_key() or local_types[seed.monster_key()] != 1):
            continue
        xp = UNRATED if _unrated(seed, root) else _price(seed, root, heads)
        if xp:
            eligible[oid] = xp
    if eligible:
        for oid in _previous_combat(root, subjects, rows, place):
            eligible.pop(oid, None)
    groups = {}
    local_groups = {oid: listed[oid] for oid in eligible if oid not in subjects}
    fallen = _fallen_members(root, local_groups, rows, place) if local_groups else {}
    for oid in local_groups:
        row = rows[oid]
        low, high = (row["range"]["min"], row["range"]["max"]) if "count" not in row else (1, row["count"])
        group = Group(row.get("count"), low, high, _gone(row), _settled_members(paid, oid) + fallen[oid])
        if group.payable(high) > 0:
            groups[oid] = group
        else:
            del eligible[oid]
    for oid in stood_down:
        row = rows[oid]
        if oid not in eligible and oid in listed and _is_group(listed[oid]) and "count" in row:
            groups[oid] = Group(row["count"], 1, row["count"], _gone(row), row["count"] + _gone(row))
    foes = tuple(oid for oid in eligible if listed[oid].kind == "creatures"
                 or "hostile" in (listed[oid].attitude, rows[oid].get("attitude")))
    unaware = tuple(oid for oid in foes if rows[oid].get("attitude") == "hostile") if foes and _unseen(tracker) else ()
    members = _members(tracker, live, place, root) if eligible or puzzles else ()
    return Origin(module, place, members, tuple(sorted(eligible.items())) if members else (), puzzles,
                  _puzzle_members(tracker, members) if puzzles else (),
                  groups=tuple(sorted(groups.items())), standing=standing, stood_down=stood_down,
                  foes=foes, unaware=unaware,
                  hostile=tuple((oid, rows[oid]) for oid in foes if rows[oid].get("attitude") == "hostile"),
                  bystanders=bystanders, settled=_settled(rows, place), beaten=_beaten(rows, place),
                  cleared=_cleared(rows, place))


def freeze(tracker, root=".", bounded=False):
    """Snapshot local authority before a draft, without creating game state.
    With ``bounded`` (S8 R7, the turn's draft) the transition fence is waited
    for at most the fail-fast bound, and a busy fence raises
    TransitionFenceBusy, so the turn ends before its draft instead of losing
    the turn's event XP to an empty origin. Without it (the other reviews,
    S8 class 4) the wait is visible ("awarding experience") and an interrupt
    between its tries ends the review; it is not an empty origin."""
    from core.managers.campaign_manager import (
        TransitionFenceBusy, _bounded_transition_lock, _visible_transition_lock,
        pass_visible_wait_interrupt,
    )

    module, place = _module_and_place(tracker)
    tracker_path = os.path.join(root, "party_tracker.json")
    try:
        with (_bounded_transition_lock(tracker_path) if bounded
              else _visible_transition_lock("experience", tracker_path)) as held:
            if held is None:
                raise TransitionFenceBusy("The transition fence stayed busy before the draft")
            recover_locked(root)
            coordinator = _coordinator(root)
            live = coordinator.read_snapshot(occupants.document_path(root))
            _, ledger = _ledger(coordinator, root)
            return _origin(root, tracker, live.value, ledger["subjects"], ledger.get("owed", ()))
    except (OSError, ValueError, TypeError, KeyError, TransactionError) as exc:
        pass_visible_wait_interrupt(exc)
        warning("EVENT XP: origin unavailable (%s)" % exc, category="xp_tracking")
        return Origin(module, place, (), ())


def _resolution(params):
    oid, outcome = params.get("occupantId"), params.get("outcome")
    if "resolutionMethod" not in params or params["resolutionMethod"] == STAND_DOWN:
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


def left_behind(action, actions):
    """Whether this foe goes, by no method the reply names, in the very reply in which
    the party leaves. It may only have been walked past, so that pays nothing."""
    return derived_method(action) == "parley" and any(
        isinstance(row, dict) and row.get("action") == "transitionLocation" for row in actions)


def is_puzzle(action):
    return isinstance(action, dict) and action.get("action") == "resolvePuzzle"


def is_stand_down(action):
    """The typed claim that a threat gave up its hostility and stays. Any other
    method on an attitude change is left alone, and pays nothing."""
    if not isinstance(action, dict) or action.get("action") != "setOccupantAttitude":
        return False
    params = action.get("parameters")
    return (isinstance(params, dict) and params.get("resolutionMethod") == STAND_DOWN
            and str(params.get("attitude") or "").strip().lower() in ("friendly", "indifferent"))


def befriends(action):
    """Someone becomes friendly, and the reply names no stand-down."""
    params = action.get("parameters") if isinstance(action, dict) else None
    return (isinstance(params, dict) and action.get("action") == "setOccupantAttitude" and not is_stand_down(action)
            and str(params.get("attitude") or "").strip().lower() == "friendly")


def undecided(actions):
    """The reply makes a friend beside a check that may decide it, or a fight that it opens: nobody is won over yet."""
    return any(map(befriends, actions)) and any(
        isinstance(action, dict) and (action.get("action") == "createEncounter"
                                      or action.get("action") == "rollCheck" and not is_search(action)) for action in actions)


def before_the_die(actions, tracker):
    """What a named stand-down of the same foe would hear in such a reply (`problem`), or None: the die comes first."""
    if not undecided(actions):
        return None
    origin = freeze(tracker)
    rows = _friends_named(actions, origin)
    return problem(rows, origin) if rows is not actions else None


def _friends_named(actions, origin):
    """The rows, where a foe who becomes friendly stands down by name; the very same list when there is none."""
    won = [befriends(action) and isinstance(action["parameters"].get("occupantId"), str)
           and action["parameters"]["occupantId"].strip() in origin.foes for action in actions]
    return [dict(action, parameters=dict(action["parameters"], resolutionMethod=STAND_DOWN)) if friend else action
            for action, friend in zip(actions, won)] if any(won) else actions


def joiners(actions):
    """The ids of those whom a reply takes into the party."""
    rows = [action["parameters"] for action in actions if isinstance(action, dict)
            and action.get("action") == "updatePartyNPCs" and isinstance(action.get("parameters"), dict)]
    return [row["occupantId"].strip() for row in rows
            if row.get("operation") == "add" and isinstance(row.get("occupantId"), str)]


def with_friends_made(actions, origin):
    """An approved reply's rows, where a foe who becomes friendly stands down: they are befriended, so they are paid as
    any other threat that gives up (#2577). Settlements come first, as ever. The rows stay as they are where the reply
    has no use for that; `win_over` then settles it when the row is applied, or before the party leaves."""
    kinds = [action.get("action") if isinstance(action, dict) else None for action in actions]
    if "transitionLocation" in kinds and not settled_before_travel(actions, origin):
        return actions
    rows = _friends_named(actions, origin)
    if rows is actions or any(map(is_puzzle, actions)):
        return actions
    settled = [is_settlement(action, origin) for action in rows]
    rows = [row for first in (True, False) for row, own in zip(rows, settled) if own is first]
    return actions if problem(rows, origin) is not None else rows


def needs_origin(action):
    """Whether only the state of the place says if this action is a settlement."""
    return is_puzzle(action) or is_stand_down(action) or bool(derived_method(action))


def without_stand_downs(candidate):
    """The reply with its stand-downs as ordinary attitude changes, unpaid."""
    reply = json.loads(candidate)
    for action in reply.get("actions", []):
        if is_stand_down(action):
            del action["parameters"]["resolutionMethod"]
    return json.dumps(reply)


def plain_departures(actions, origin):
    """The reply's rows, where a parley with someone who is no threat and goes in
    peace is the ordinary departure it is: it pays nothing, so it needs no
    method. So is what becomes later of a single creature that surrendered here,
    or of a person who gave up or was beaten here: they leave, or die; and of
    members that lie beaten here: they are killed, or set free. A flight never needs a method: the storyteller has no word for it,
    and each reviewer asked for another one (#2577). Nor does any other end of a foe
    whose named method does not fit it: what became of the foe stands, and the
    engine books it. Every other row stays as it stands, for `problem` to judge."""
    held = {oid: stands for oid, _, stands, kind in (origin.settled if origin is not None else ())
            if stands == "surrendered" or kind == "person" and stands in occupants.RETURNABLE_OUTCOMES}
    lying = dict(origin.beaten) if origin is not None else {}
    leaving = any(action.get("action") == "transitionLocation" for action in actions if isinstance(action, dict))

    def later(oid, outcome, count):
        if oid in lying:
            return outcome in occupants.AFTER_DEFEAT and (
                count is None or type(count) is int and 1 <= count <= lying[oid])
        return (oid in held and outcome in occupants.AFTER_SURRENDER and outcome != held[oid]
                and (count is None or count == 1))

    def plain(action):
        params = action.get("parameters")
        if (origin is None or action.get("action") != "resolveOccupant" or not isinstance(params, dict)
                or "resolutionMethod" not in params or not isinstance(params.get("occupantId"), str)):
            return action
        method, oid, outcome = params["resolutionMethod"], params["occupantId"], params.get("outcome")
        in_peace = (method, outcome) == ("parley", "departed") and oid in origin.bystanders
        runs = str(outcome).strip().lower() == "fled" and oid.strip() in origin.standing
        after = not runs and isinstance(method, str) and later(oid, outcome, params.get("count"))
        misfit = (isinstance(outcome, str) and outcome in DERIVED_METHODS and oid in origin.foes
                  and not (isinstance(method, str) and outcome in OUTCOMES.get(method, ())))
        if not in_peace and not runs and not after and not misfit:
            return action
        rest = {key: value for key, value in params.items() if key != "resolutionMethod"}
        if (misfit and not after and outcome == "departed" and (oid in origin.unaware or leaving)
                and isinstance(method, str) and method in OUTCOMES):
            # Without a method these would count as passed by; one of the engine's own says that they were dealt with.
            rest["resolutionMethod"] = DERIVED_METHODS[outcome]
        if after and occupants.dm_action_line("resolveOccupant", rest, origin.module)[1]:
            return action
        return dict(action, parameters=rest)

    return [plain(action) for action in actions]


def without_repeats(actions, origin):
    """The reply's rows without those that state again what the record already holds: a solved puzzle, or the one
    outcome of somebody settled here, or of a whole group of which nobody is left. Whoever lies beaten here and is
    tied up is said to surrender: that is no news either. Such a row would pay nothing and change nothing, so the
    reply goes on without it, and what it says beside becomes of them is judged alone. It stays where the same reply
    brings them back, or an open puzzle hangs on them. A person's outcome without a method stays too: the record
    takes it, with its new reason."""
    if origin is None:
        return list(actions)
    fates = {oid: (outcome, kind) for oid, _, outcome, kind in origin.settled}
    cleared, lying = dict(origin.cleared), dict(origin.beaten)
    solved = {puzzle.puzzle_id for puzzle in origin.puzzles if puzzle.solved}
    busy = {puzzle.linked_id for puzzle in origin.puzzles if not puzzle.solved}

    def repeats(action):
        params = action.get("parameters")
        if not isinstance(params, dict):
            return False
        if is_puzzle(action):
            return set(params) == {"puzzleId"} and isinstance(params["puzzleId"], str) and params["puzzleId"] in solved
        oid, outcome = _resolution(params)
        if action.get("action") != "resolveOccupant" or not isinstance(oid, str):
            return False
        count = params.get("count", 1)
        if type(count) is not int or count < 1:
            return False
        # However many are said to be tied up or to go, nobody of them stands here any more.
        if oid in lying and outcome == "surrendered":
            return True
        if oid in cleared:
            return outcome == cleared[oid]
        stands, kind = fates.get(oid, (None, None))
        if kind == "person" and "resolutionMethod" not in params:
            return False
        return stands is not None and count == 1 and (outcome == stands or (stands, outcome) == ("defeated", "surrendered"))

    again = [repeats(action) for action in actions]
    for action in actions:
        params = action.get("parameters")
        if action.get("action") == "returnOccupant" and isinstance(params, dict) and isinstance(params.get("occupantId"), str):
            busy.add(params["occupantId"].strip())
    return [action for action, repeat in zip(actions, again)
            if not repeat or not is_puzzle(action) and _resolution(action["parameters"])[0] in busy]


def is_settlement(action, origin=None):
    if is_puzzle(action):
        return True
    if is_stand_down(action):
        # Where nobody here can be paid it is an attitude change like any other.
        # Else whoever is here goes with the paid ones, all or none.
        return origin is None or bool(origin.eligible) and _resolution(action["parameters"])[0] in origin.standing
    if not isinstance(action, dict) or action.get("action") != "resolveOccupant":
        return False
    params = action.get("parameters")
    if not isinstance(params, dict):
        return False
    if "resolutionMethod" in params:
        return True
    if origin is None or derived_method(action) is None:
        return False
    oid, outcome = _resolution(params)
    group = dict(origin.groups).get(oid)
    # Whoever is no foe may just go or run: that is worth something only as the parley the reply says it was.
    # A foe that goes while the party hides from it has only passed by.
    # A number or a reason that does not fit is for the engine to name: it says what is wrong.
    return (any(oid == payable for payable, _ in origin.eligible)
            and (outcome not in ("departed", "fled") or oid in origin.foes)
            and (outcome != "departed" or oid not in origin.unaware)
            and (group is None or group.members(params.get("count")) is not None)
            and not occupants.dm_action_line("resolveOccupant", params, origin.module)[1])


def departure_settlements(actions, party, origin, project):
    """The settlements a reply that makes one move from here lists after that
    move but can only mean here: those accepted before it, beside the rows
    `project` keeps for the travel. Only occupants of this place are payable,
    so the occupant's own place decides, never the row's position. Every other
    row, an unusable settlement too, is left to the caller as it stands."""
    here = (party.get("worldConditions") or {}).get("currentLocationId")

    def leaves(action):
        params = action.get("parameters")
        return action.get("action") == "transitionLocation" or (
            action.get("action") == "updatePartyTracker" and isinstance(params, dict)
            and params.get("module") in (None, "", party.get("module"))
            and params.get("currentLocationId") not in (None, here))

    moves = [index for index, action in enumerate(actions) if leaves(action)]
    if origin is None or len(moves) != 1 or any(map(is_puzzle, actions)):
        return []
    settlements = [action for action in actions if is_settlement(action, origin)]
    if settlements == actions[:len(settlements)]:
        return []  # none is listed after the move
    rest = [action for action in actions if not any(action is row for row in settlements)]
    project(rest)
    rest = [{"action": "transitionLocation", "parameters": {}} if leaves(action) else action for action in rest]
    usable = []
    for action in settlements:
        if problem(usable + [action] + rest, origin) is None:
            usable.append(action)
    return usable


def settlements_before_goodbyes(actions, party, origin):
    """The settlements a reply lists after a quest update while a task helper is
    in the party. That update may end the task and send the helper home, and the
    settlement was approved for the party as it stands, so it comes first. A
    reply that is no use in that order either is left as it stands, and so is
    one whose first quest update is refused: it goes back with nothing applied."""
    from core.nql.party_helpers import tagged
    from utils import quest_record

    if origin is None or not tagged(party.get("partyNPCs")):
        return []
    settlements = [action for action in actions if is_settlement(action, origin)]
    updates = [index for index, action in enumerate(actions) if action.get("action") == "updatePlot"]
    if not settlements or not updates or not any(is_settlement(action, origin) for action in actions[updates[0]:]):
        return []
    rest = [action for action in actions if not any(action is row for row in settlements)]
    if (problem(settlements + rest, origin) is not None
            or quest_record.refused(actions[updates[0]].get("parameters"), origin.module)):
        return []
    return settlements


def settlements_first(actions, origin):
    """The settlements of a reply that stays here, and the changes they carry,
    where it lists a stand-down or such a change after something else, or any
    settlement after a search: they come first, so the order of the reply never
    matters. A reply that is no use in that order is left as it stands."""
    from utils import quest_record

    settlements = [action for action in actions if is_settlement(action, origin)]
    taken = []
    for action in actions:
        if is_sheet_change(action) or is_attitude_change(action, origin):
            taken.append(action)
        elif not is_settlement(action, origin) and action.get("action") not in PASSED:
            break
    taken = _taken_along(taken, settlements)
    first = settlements + taken
    searches = [index for index, action in enumerate(actions) if is_search(action)]
    waits = searches and any(is_settlement(action, origin) for action in actions[searches[0]:])
    if (origin is None or not settlements or any(map(is_puzzle, settlements)) or first == actions[:len(first)]
            or not taken and not waits and not any(map(is_stand_down, settlements))):
        return []
    rest = [action for action in actions if not any(action is row for row in first)]
    update = next((action for action in rest if action.get("action") == "updatePlot"), None)
    if (problem(first + rest, origin) is not None
            or update is not None and quest_record.refused(update.get("parameters"), origin.module)):
        return []
    return first


def is_sheet_change(action):
    """A change of one named character's sheet, such as coins that change hands."""
    params = action.get("parameters") if isinstance(action, dict) else None
    return (isinstance(params, dict) and action.get("action") == "updateCharacterInfo"
            and isinstance(params.get("characterName"), str) and bool(params["characterName"].strip())
            and isinstance(params.get("changes"), (str, dict)) and bool(params["changes"]))


def is_attitude_change(action, origin):
    """Someone who is here changes heart beside a settlement, for no pay."""
    params = action.get("parameters") if isinstance(action, dict) else None
    return (isinstance(params, dict) and action.get("action") == "setOccupantAttitude" and origin is not None
            and not is_settlement(action, origin) and _resolution(params)[0] in origin.standing
            and not occupants.dm_action_line("setOccupantAttitude", params, origin.module)[1])


def is_search(action):
    """A check whose typed stat says that it only looks for something. A hazard's
    own check brings its damage along, so it is none."""
    if not isinstance(action, dict) or action.get("action") != "rollCheck":
        return False
    params = action.get("parameters")
    if not isinstance(params, dict) or "hazardId" in params or checks.stat_id(params.get("stat")) not in SEARCHES:
        return False
    if "doorId" in params:
        from core.managers import check_doors, checks_runtime

        try:
            place = checks_runtime.current_place()
        except Exception:
            return True
        if check_doors.match(params, place):
            return False
    return True


def _taken_along(changes, settlements):
    """The changes that are one with these settlements. A peace holds by
    itself: a heal or coins beside it follow it, as any other sheet change,
    and may fail alone."""
    if all(map(is_stand_down, settlements)):
        return [change for change in changes if not is_sheet_change(change)]
    return changes


def carried(actions, origin):
    """The sheet changes, and the attitudes of others who are here, right
    behind the settlements that open a reply. They are written with the first
    payment, all or none and once: a bargain, what changes hands in it and how
    the others take it are one event."""
    lead = 0
    while lead < len(actions) and is_settlement(actions[lead], origin):
        lead += 1
    if not lead or any(map(is_puzzle, actions)):
        return []
    end = lead
    while end < len(actions) and (is_sheet_change(actions[end]) or is_attitude_change(actions[end], origin)):
        end += 1
    return _taken_along(actions[lead:end], actions[:lead])


def settled_before_travel(actions, origin):
    """How many rows open a reply that then makes its one move, else 0: its
    settlements and what they carry. They are settled and paid where the party
    stands, before it leaves."""
    kinds = [action.get("action") if isinstance(action, dict) else None for action in actions]
    if kinds.count("transitionLocation") != 1:
        return 0
    lead = kinds.index("transitionLocation")
    settlements = sum(is_settlement(action, origin) for action in actions)
    opening = settlements + len(carried(actions, origin))
    return lead if (lead == opening and all(is_settlement(action, origin) for action in actions[:settlements])
                    and not any(map(is_puzzle, actions))) else 0


def puzzle_plan(actions, origin):
    """Return the action positions for open puzzle settlements."""
    selected = [(index, action) for index, action in enumerate(actions) if is_puzzle(action)]
    if not selected:
        return None, {}
    local = {puzzle.puzzle_id: puzzle for puzzle in origin.puzzles} if origin else {}
    if not local:
        return PUZZLE_ID, {}
    action_names = (action.get("action") for action in actions
                    if isinstance(action, dict) and not (is_stand_down(action) and is_settlement(action, origin)))
    waiting = list(dict.fromkeys(name for name in action_names if isinstance(name, str) and name in INCOMPATIBLE))
    plan, used, paired = {}, set(), set()
    for index, action in selected:
        params = action.get("parameters")
        puzzle_id = params.get("puzzleId") if isinstance(params, dict) else None
        if (not isinstance(puzzle_id, str) or set(params) != {"puzzleId"}
                or puzzle_id not in local):
            return PUZZLE_ID, {}
        puzzle = local[puzzle_id]
        if puzzle.solved:
            continue
        if puzzle_id in used:
            return PUZZLE_ID, {}
        used.add(puzzle_id)
        if waiting:
            continue
        occupant_index = None
        if puzzle.linked_id:
            matches = []
            for other, proposed in enumerate(actions):
                if not isinstance(proposed, dict) or proposed.get("action") != "resolveOccupant":
                    continue
                occupant_params = proposed.get("parameters")
                if isinstance(occupant_params, dict) and _resolution(occupant_params)[0] == puzzle.linked_id:
                    matches.append((other, occupant_params))
            terminal = puzzle.resolution == "terminal"
            if not matches and terminal:
                # A terminal claim alone leaves the puzzle open.
                continue
            if matches:
                error = PUZZLE_LINK if terminal else INVALID
                if len(matches) != 1 or matches[0][0] in paired:
                    return error, {}
                occupant_index, occupant_params = matches[0]
                _, outcome = _resolution(occupant_params)
                method = occupant_params.get("resolutionMethod")
                outcomes = ("departed", "surrendered", "defeated", "died") if terminal else occupants.OUTCOMES
                if (outcome not in outcomes
                        or ("resolutionMethod" in occupant_params and
                            (not isinstance(method, str) or outcome not in OUTCOMES.get(method, ())))
                        or ("count" in occupant_params and
                            (type(occupant_params["count"]) is not int or occupant_params["count"] != 1))
                        or occupants.dm_action_line("resolveOccupant", occupant_params, origin.module)[1]):
                    return error, {}
                paired.add(occupant_index)
        # The linked pair lands together at the earlier action's position.
        dispatch = index if occupant_index is None else min(index, occupant_index)
        plan[dispatch] = (index, occupant_index)
    if used and waiting:
        return _beside_puzzle(waiting), {}
    return None, plan


def _beside(names):
    """The correction for a settlement that is right, beside an action that must wait."""
    return (BESIDE + ", ".join(names) + ". Keep resolveOccupant as it is. Leave the other action and its result "
            "out of the narration, and let the player take it up next turn.")


def _after_the_check(names):
    """The correction for a settlement beside a check that it may hang on: the die comes first. It names the
    actions which this reply settles with."""
    left = names[0] + " and its result" if len(names) == 1 else "both and their results"
    return " and ".join(names) + CANNOT_SHARE + "rollCheck. Ask for the check, and leave " + left + UNTIL_SCORED


def _beside_puzzle(names):
    """The same for a puzzle. Only its ID is known to be right here: whether it is solved is for the
    reviewer to say, and a check beside it may be what solves it."""
    if "rollCheck" in names:
        return (BESIDE_PUZZLE + "rollCheck. Ask for the check, and leave the solve and its result "
                "out of the narration until it is scored.")
    # It says that the rest stays: told only what to leave out, the storyteller left out the
    # guardian's surrender too.
    result, them = ("its result", "it") if len(names) == 1 else ("their results", "them")
    left = " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))
    return (BESIDE_PUZZLE + ", ".join(names) + ". Leave out only " + left + " and " + result + ", and let the player "
            "take " + them + " up next turn. Keep every other action and the puzzle ID as they are.")


def is_correction(text):
    """Whether this is one of the engine's own corrections, sent as it stands."""
    return text in (INVALID, STALE, REFUSE_AWARD, PUZZLE_ID, PUZZLE_LINK) or (
        isinstance(text, str) and (text.startswith((BESIDE, BESIDE_PUZZLE)) or text.endswith((NOTHING_LEFT, UNTIL_SCORED))))


def problem(actions, origin):
    actions = [action for action in actions if isinstance(action, dict)]
    leaving = settled_before_travel(actions, origin)
    if any(action.get("action") == "awardExperience" for action in actions):
        return REFUSE_AWARD
    objection, puzzles = puzzle_plan(actions, origin)
    if objection:
        return objection
    paired = {index for _, index in puzzles.values() if index is not None}
    actions = [action for index, action in enumerate(actions) if index not in paired and not is_puzzle(action)]
    selected = [action for action in actions if is_settlement(action, origin)]
    if not selected:
        return None
    allowed = dict(origin.eligible) if origin is not None else {}
    groups = dict(origin.groups) if origin is not None else {}
    beside = WITH_DEPARTURE if leaving else (
        WITH_STAND_DOWN if all(map(is_stand_down, selected)) and selected == actions[:len(selected)] else ())
    taken = carried(actions, origin)
    stays = all(action.get("action") != "transitionLocation" for action in actions)
    refused = [name for name in (action.get("action") for action in actions if not is_settlement(action, origin)
                                 and not any(action is row for row in taken) and not (stays and is_search(action)))
               if isinstance(name, str) and name in INCOMPATIBLE and name not in beside]
    targets = set()
    for action in selected:
        params = action["parameters"]
        oid, outcome = _resolution(params)
        if is_stand_down(action):
            if origin is None or oid not in origin.standing or oid in targets:
                return INVALID
            targets.add(oid)
            continue
        already = _already_settled(origin, oid, outcome)
        if already:
            return already
        method = params.get("resolutionMethod", derived_method(action))
        count = params.get("count")
        if (not isinstance(oid, str) or oid in targets
                or oid not in allowed and (origin is None or oid not in origin.stood_down)
                or not isinstance(method, str) or outcome not in OUTCOMES.get(method, ())
                or (groups[oid].members(count) is None if oid in groups
                    else "count" in params and (type(count) is not int or count != 1))):
            return INVALID
        if occupants.dm_action_line("resolveOccupant", params, origin.module)[1]:
            return INVALID
        targets.add(oid)
    for action in actions:
        params = action.get("parameters")
        if is_attitude_change(action, origin):
            oid, _ = _resolution(params)
            if oid in targets:
                return INVALID
            targets.add(oid)
            continue
        if (isinstance(params, dict) and (action.get("action") == "moveOccupant"
                or action.get("action") == "resolveOccupant" and not is_settlement(action, origin))):
            oid, _ = _resolution(params)
            if isinstance(oid, str) and oid in targets:
                return INVALID
    if refused:
        if any(action.get("action") == "rollCheck" and not is_search(action) for action in actions):
            return _after_the_check(list(dict.fromkeys(action["action"] for action in selected)))
        # A move that is refused stands in the wrong place, which these words do not say.
        named = [name for name in dict.fromkeys(refused) if name != "transitionLocation"]
        return _beside(named) if named and not any(map(is_stand_down, selected)) else INVALID
    return None


def _participant(coordinator, path, kind, before, after):
    return coordinator.participant(path, kind, before, coordinator.snapshot(after))


def _changed_sheets(root, changes):
    """{sheet: (as it was, as it becomes)} of the prepared changes, in their order."""
    sheets = {}
    for change in changes:
        path = os.path.realpath(os.path.join(root, change["path"]))
        before, latest = sheets.get(path, (change["before"], change["before"]))
        if latest != change["before"]:
            raise SettlementChanged("The sheet changes do not follow each other")
        sheets[path] = (before, change["after"])
    return sheets


def _sheet_parts(coordinator, paths, amount, request, *, verify_zero=False, changed=None):
    """Each member's share, on top of what the reply changes on that sheet."""
    changed = changed or {}
    payees = dict(paths) if amount or verify_zero else {}
    result = []
    for path in [*payees, *(path for path in changed if path not in payees)]:
        before = coordinator.read_snapshot(path)
        sheet = before.value
        if not isinstance(sheet, dict):
            raise SettlementChanged("Missing XP recipient")
        cid = genesis.character_id(sheet)
        if payees.get(path) is not None and cid != payees[path]:
            raise SettlementChanged("XP recipient changed")
        if path in changed:
            was, sheet = changed[path]
            if was != before.value:
                raise SettlementChanged("The sheet changed after its change was worked out")
        if path in payees and amount:
            applied = experience.award(sheet, amount, request_id=f"{request}:{cid}")
            if not applied.ok or applied.after != applied.before + amount:
                raise SettlementChanged("Engine could not price an XP recipient")
            sheet = applied.sheet
        if coordinator.snapshot(sheet).digest != before.digest:
            result.append(_participant(coordinator, path, ParticipantKind.CHARACTER, before, sheet))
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
        raise


def _stage_terminal(root, live, origin, params, request, group=None):
    oid, outcome = _resolution(params)
    occupant = occupants.world_occupant(live, oid)
    if group is not None:
        params = dict(params, count=group.members(params.get("count")))
    if outcome == "died" and (occupants._present_person_hp(occupant, origin.place, root) or 0) > 0:
        raise SettlementChanged("Living person cannot be resolved as died")
    line, objection = occupants.dm_action_line("resolveOccupant", params, origin.module)
    if objection:
        raise SettlementChanged("Engine settlement arguments changed")
    if group is not None and group.present is None:
        line = occupants.count_line(oid, group.size(params["count"])) + line
    world, places, _ = occupants._world(root, probe_live=live)
    world = occupants._with_held_places(world, places, live)
    reply = occupants._call(world, live, line, request, [origin.place])
    after = reply.get("live_state")
    if (not reply.get("ok") or reply.get("historical") or not isinstance(after, dict)
            or after.get("clock") != live.get("clock")
            or occupants._party_in_document(after) != occupants._party_in_document(live)):
        raise SettlementChanged("Engine did not produce a fresh settlement")
    row = occupants.world_occupant(after, oid) or {}
    tally = row.get("tally") or []
    if group is not None:
        def settled(entries):
            return sum(entry["count"] for entry in entries or [] if entry.get("outcome") == outcome)

        members = params["count"]
        if (row.get("count") != group.size(members) - members or row.get("location") != origin.place
                or _gone(row) != group.gone + members
                or settled(tally) != settled(occupant.get("tally")) + members):
            raise SettlementChanged("Engine did not settle the exact members")
        return after
    if (row.get("count") != 0 or row.get("location") != origin.place or len(tally) != 1
            or tally[0].get("outcome") != outcome or tally[0].get("count") != 1):
        raise SettlementChanged("Engine did not settle the exact target")
    return after


def _standing_count(group, params):
    """How many a stand-down settles: all of them. An uncounted group is counted
    as the reply says when it may be that size, else as the least written."""
    if group is None:
        return None
    return group.size(group.members(params.get("count")) or 0)


def _stage_stand_down(root, live, origin, params, request, group=None):
    oid, _ = _resolution(params)
    before = occupants.world_occupant(live, oid) or {}
    attitude = str(params["attitude"]).strip().lower()
    line = ""
    if group is not None and group.present is None:
        line = occupants.count_line(oid, _standing_count(group, params))
    if before.get("attitude") != attitude:
        change, objection = occupants.dm_action_line("setOccupantAttitude", params, origin.module)
        if objection:
            raise SettlementChanged("Engine attitude arguments changed")
        line += change
    if not line:
        return live
    world, places, _ = occupants._world(root, probe_live=live)
    if origin.place not in places:
        # Their own room lost its files since the review. Without them nobody here has a price, and
        # a friend recorded for nothing now could never be paid again.
        raise SettlementChanged("The place is not declared now, so nobody could be paid")
    world = occupants._with_held_places(world, places, live)
    reply = occupants._call(world, live, line, request, [origin.place])
    after = reply.get("live_state")
    if (not reply.get("ok") or reply.get("historical") or not isinstance(after, dict)
            or after.get("clock") != live.get("clock")
            or occupants._party_in_document(after) != occupants._party_in_document(live)):
        raise SettlementChanged("Engine did not produce a fresh attitude")
    row = occupants.world_occupant(after, oid) or {}
    size = before.get("count") if group is None else _standing_count(group, params)
    if (row.get("attitude") != attitude or row.get("count") != size or row.get("location") != origin.place
            or row.get("tally") != before.get("tally")):
        raise SettlementChanged("Engine did not record who stood down")
    return after


def _stage(root, live, origin, action, request, group=None):
    stage = _stage_stand_down if is_stand_down(action) else _stage_terminal
    return stage(root, live, origin, action["parameters"], request, group)


@xp_notice.batch()
def dealt_with(won, root="."):
    """A won check deals with the foe at whom it was aimed (#2577): one of the kinds in DEALS, that an open part of a quest
    names beside a foe of the same place. It hangs on the check alone, whatever becomes of the part. ``won``: the check's
    typed record (checks_runtime._won_record), or None."""
    if not isinstance(won, dict) or won.get("missed") or won["stat"] not in DEALS:
        return
    from core.combat.invocation import InvocationSupersededError
    from utils import quest_parts
    from utils.capture.live_provider_call import LiveProviderSuperseded
    from utils.transient_filesystem import ReadOnlySaveStop

    try:
        foes = quest_parts.aimed_at(won, root=root)
    except (InvocationSupersededError, LiveProviderSuperseded, ReadOnlySaveStop):
        raise  # these end the turn by design (#1108)
    except Exception as exc:  # fail forward: the check stands
        warning("EVENT XP: the foe of a won check was not read (%s: %s)" % (type(exc).__name__, exc), category="xp_tracking")
        return
    for oid in foes:
        win_over(oid, "indifferent", hostile=True, root=root)


def win_over(oid, attitude="friendly", *, joined=False, hostile=False, root="."):
    """A listed foe at the party's place becomes a friend, joins, or was dealt with by a won check: their stand-down is
    recorded and paid here, once, as if a reply had named it (#2577). True when it was. Nobody else is touched, and a
    fault costs only the pay. ``joined``: they are on the roster already and share nothing. ``hostile``: only one who is
    hostile on the record."""
    from core.combat.invocation import InvocationSupersededError
    from utils.capture.live_provider_call import LiveProviderSuperseded
    from utils.transient_filesystem import ReadOnlySaveStop, raise_if_save_stopped

    try:
        without = oid if joined else None
        tracker = _without(load_json_file(os.path.join(root, "party_tracker.json")) or {}, without)
        origin = freeze(tracker, root)
        if oid not in origin.foes or hostile and oid not in dict(origin.hostile):
            return False
        action = {"action": "setOccupantAttitude", "parameters": {
            "occupantId": oid, "attitude": attitude, "resolutionMethod": STAND_DOWN}}
        rate([action], origin)
        candidate = json.dumps({"actions": [action]})
        commit(candidate, action, Approval(candidate, origin), current=raise_if_save_stopped, root=root, without=without)
        info("EVENT XP: %s was won over" % oid, category="xp_tracking")
        return True
    except (InvocationSupersededError, LiveProviderSuperseded, ReadOnlySaveStop):
        raise  # these end the turn by design (#1108)
    except Exception as exc:
        warning("EVENT XP: %s was won over and not paid (%s: %s)" % (oid, type(exc).__name__, exc), category="xp_tracking")
        return False


def _without(tracker, oid):
    """The tracker without the companion who has this occupant id."""
    if oid is None:
        return tracker
    return dict(tracker, partyNPCs=[row for row in tracker.get("partyNPCs") or []
                                    if not (isinstance(row, dict) and row.get("occupantId") == oid)])


def commit(candidate, action, approval, *, current, root=".", changes=(), without=None):
    """Apply one settlement at its reviewed action position before publication.
    The first one of a reply takes what it carries into the same write; the
    caller has prepared the sheet changes. ``without``: a companion who has no part in it."""
    from core.managers.campaign_manager import _visible_transition_lock

    if approval is None or approval.candidate != candidate:
        raise SettlementChanged("Candidate has no event XP approval")
    actions = json.loads(candidate).get("actions", [])
    if not is_settlement(action, approval.origin) or action not in actions or problem(actions, approval.origin):
        raise SettlementChanged("Action has no event XP approval")
    taken = carried(actions, approval.origin) if action == actions[0] else []
    if len(changes) != sum(map(is_sheet_change, taken)):
        raise SettlementChanged("The reply's sheet changes are not prepared")
    with _visible_transition_lock("experience", os.path.join(root, "party_tracker.json")):
        current()
        recover_locked(root)
        coordinator = _coordinator(root)
        ledger_before, ledger = _ledger(coordinator, root)
        tracker = _without(coordinator.read_snapshot(os.path.join(root, "party_tracker.json")).value, without)
        live_path = occupants.document_path(root)
        before = coordinator.read_snapshot(live_path)
        live = before.value
        origin = _origin(root, tracker, live, ledger["subjects"], ledger.get("owed", ()))
        params = action["parameters"]
        oid, _ = _resolution(params)
        stands = is_stand_down(action)
        price = dict(origin.eligible).get(oid)
        # Who is here but cannot be paid (again) is recorded with the others, for nothing.
        unpaid = price is None and oid in (origin.standing if stands else origin.stood_down)
        if (origin.module, origin.place) != (approval.origin.module, approval.origin.place) or (
                not unpaid and origin.members != approval.origin.members):
            raise SettlementChanged("Event origin or party changed")
        group = dict(origin.groups).get(oid)
        if not unpaid:
            if price is None or dict(approval.origin.eligible).get(oid) not in (price, UNRATED):
                raise SettlementChanged("Event target changed")
            if group != dict(approval.origin.groups).get(oid):
                raise SettlementChanged("Event group changed")
            # Its stat block could not be made, or nobody can say that the party sent it away.
            unpaid = price == UNRATED or left_behind(action, actions)
        # Who stays without that pay may still earn it, even as a friend.
        owed = stands and price == UNRATED and oid not in ledger.get("owed", ())
        if owed:
            ledger["owed"] = [*ledger.get("owed", ()), oid]
        request = "event-xp:" + uuid.uuid4().hex
        after = _stage(root, live, origin, action, request, group)
        for index, other in enumerate(taken):
            if not is_sheet_change(other):
                after = _stage_stand_down(root, after, origin, other["parameters"], "%s:other:%d" % (request, index))
        # The reply's later settlements must be possible too, or none is made.
        paired = {other for _, other in puzzle_plan(actions, approval.origin)[1].values()}
        ahead = after
        for index in range(actions.index(action) + 1, len(actions)):
            later = actions[index]
            if index not in paired and not is_puzzle(later) and is_settlement(later, approval.origin):
                target = _resolution(later["parameters"])[0]
                ahead = _stage(root, ahead, origin, later, "%s:%d" % (request, index),
                               dict(origin.groups).get(target))
        subject = oid
        if unpaid:
            price = 0
        elif group is not None:
            payable = group.payable(_standing_count(group, params) if stands else group.members(params.get("count")))
            price *= payable
            already = _settled_members(ledger["subjects"], oid)
            subject = _group_key(oid, already + 1, already + payable)
        if price:
            ledger["subjects"][subject] = {
                "source": "settlement", "xp": price,
                "method": params.get("resolutionMethod", derived_method(action)),
                "methodSource": "given" if "resolutionMethod" in params else "derived",
            }
        parts = [_participant(coordinator, live_path, ParticipantKind.ENCOUNTER, before, after)] if after is not live else []
        if price or owed:
            parts.append(_participant(
                coordinator, os.path.join(root, LEDGER_PATH), ParticipantKind.STORAGE, ledger_before, ledger))
        share = 0 if unpaid else price // len(origin.members)
        parts.extend(_sheet_parts(
            coordinator, () if unpaid else origin.members, share, request,
            changed=_changed_sheets(root, changes)))
        if not parts:
            return
        _execute(coordinator, "settlement-xp", parts, current, root)
    xp_notice.shared(tracker, origin.members, share, "trouble settled without a fight")


def commit_puzzle(candidate, index, approval, *, current, root="."):
    """Settle one reviewed puzzle and its optional terminal result together."""
    from utils.path_transaction_lock import path_transaction_lock

    if approval is None or approval.candidate != candidate:
        raise SettlementChanged("Candidate has no puzzle approval")
    actions = json.loads(candidate).get("actions", [])
    issue, plan = puzzle_plan(actions, approval.origin)
    if issue or index not in plan:
        raise SettlementChanged("Puzzle position changed")
    puzzle_index, occupant_index = plan[index]
    puzzle_id = actions[puzzle_index]["parameters"]["puzzleId"]
    recorded = {puzzle.puzzle_id: puzzle for puzzle in approval.origin.puzzles}[puzzle_id]
    tracker_path = os.path.join(root, "party_tracker.json")
    with path_transaction_lock(tracker_path, suffix=".module-transition.lock", timeout_seconds=0) as acquired:
        if acquired is None:
            raise SettlementChanged("Puzzle origin is busy")
        current()
        recover_locked(root)
        coordinator = _coordinator(root)
        ledger_before, ledger = _ledger(coordinator, root)
        tracker = coordinator.read_snapshot(tracker_path).value
        live_path = occupants.document_path(root)
        before = coordinator.read_snapshot(live_path)
        live = before.value
        origin = _origin(root, tracker, live, ledger["subjects"], ledger.get("owed", ()))
        if (origin.module, origin.place, origin.puzzle_members) != (
                approval.origin.module, approval.origin.place, approval.origin.puzzle_members):
            raise SettlementChanged("Puzzle origin or party changed")
        puzzle = next((row for row in origin.puzzles if row.puzzle_id == puzzle_id), None)
        if (puzzle is None or (puzzle.label, puzzle.linked_id, puzzle.resolution) !=
                (recorded.label, recorded.linked_id, recorded.resolution)):
            raise SettlementChanged("Puzzle declaration changed")
        if puzzle.solved or not origin.puzzle_members or puzzle.price not in (0, recorded.price):
            raise SettlementChanged("Puzzle eligibility changed")

        request = "puzzle-xp:" + uuid.uuid4().hex
        parts, price = [], puzzle.price
        if puzzle.linked_id:
            target = occupants.world_occupant(live, puzzle.linked_id)
            over = target is not None and target.get("count") == 0 and target.get("tally")
            if over and occupant_index is None:
                price = 0  # they are gone from here already: the puzzle is solved, and pays nothing for them (#2577)
            elif target is None or target.get("count") != 1 or target.get("tally"):
                raise SettlementChanged("Puzzle target is no longer present")
            if occupant_index is not None and not occupants.joined_in_name_only(
                    target, actions[occupant_index]["parameters"]):
                after = _stage_terminal(root, live, origin, actions[occupant_index]["parameters"], request)
                parts.append(_participant(coordinator, live_path, ParticipantKind.ENCOUNTER, before, after))
            if price:
                ledger["subjects"][puzzle.linked_id] = {"source": "settlement", "xp": price, "method": "puzzle"}
        share = price // len(origin.puzzle_members)
        receipt = {"source": "puzzle", "xp": price, "location": origin.place,
                   "recipients": [{"characterId": cid, "xp": share} for _, cid in origin.puzzle_members]}
        if puzzle.linked_id:
            receipt.update(linkedOccupantId=puzzle.linked_id, resolution=puzzle.resolution)
        ledger["subjects"][_puzzle_key(origin.module, puzzle_id)] = receipt
        parts.extend(_sheet_parts(coordinator, origin.puzzle_members, share, request, verify_zero=True))
        parts.append(_participant(coordinator, os.path.join(root, LEDGER_PATH), ParticipantKind.STORAGE,
                                  ledger_before, ledger))
        _execute(coordinator, "puzzle-xp", parts, current, root)
    xp_notice.shared(tracker, origin.puzzle_members, share, "a puzzle solved")


def _paid_members_in_fight(root, encounter, bound, groups, rows, place, paid):
    """Creatures of a group that was settled or beaten before, past its unpaid members.
    Beaten ones fight again only when the record shows them back; where it shows nobody,
    or was never counted, the foes of this fight are others and are paid (#2577)."""
    from utils.xp import is_defeated

    here = {oid: groups[oid] for oid in set(bound.values()) if oid in groups}
    if not here:
        return set()
    earlier = _fallen_members(root, here, rows, place, skip=encounter.get("encounterId"))
    settled = [oid for oid in here if _settled_members(paid, oid) or earlier[oid] and rows[oid].get("count")]
    excluded = set()
    for oid in settled:
        size = rows[oid].get("count", 0) + _gone(rows[oid])
        unpaid = max(0, size - _settled_members(paid, oid) - earlier[oid])
        fallen = [index for index, found in sorted(bound.items())
                  if found == oid and is_defeated(str(encounter["creatures"][index].get("status") or ""))]
        excluded.update(fallen[unpaid:])
    return excluded


def settle_combat(encounter_path, character_paths, *, fence=None, root="."):
    """Price only unpaid subjects and let the normal combat journal apply XP."""
    from core.combat.invocation import fence_mark
    from core.managers.combat_transaction import apply_combat_rewards

    if fence is None:
        fence = fence_mark()
    coordinator = _coordinator(root)
    try:
        epoch = coordinator.epoch()
        known_epoch = True
    except OSError:
        epoch, known_epoch = None, False
    encounter = load_json_file(encounter_path)
    tracker = load_json_file(os.path.join(root, "party_tracker.json"))
    bound, paid, settled_members, ratings = {}, {}, set(), {}
    try:
        _, ledger = _ledger(coordinator, root)
        paid = ledger["subjects"]
        live = coordinator.read_snapshot(occupants.document_path(root)).value
        module, place = _module_and_place(tracker)
        if live:
            rows = _exact_rows(live)
            listed = _subjects(root, module, groups=True)
            groups = {oid: seed for oid, seed in listed.items() if _is_group(seed)}
            found = _combat_ids(encounter, listed, rows, place)
            bound = {index: oid for index, oid in found.items() if oid not in groups}
            settled_members = _paid_members_in_fight(root, encounter, found, groups, rows, place, paid)
            heads = _heads(tracker)
            ratings = {index: _own_or_place_rating(listed[oid], root, heads) for index, oid in bound.items()}
    except (OSError, ValueError, TransactionError, TypeError, AttributeError, KeyError) as exc:
        warning("EVENT XP: combat credit lookup skipped (%s)" % type(exc).__name__, category="xp_tracking")

    encounter_id = encounter.get("encounterId")
    completion = (encounter.get("combatState") or {}).get("completion") or {}
    previous = set(completion.get("eventXpSubjects") or ())
    excluded = {index for index, oid in bound.items()
                if oid in paid and oid not in previous and paid[oid].get("encounterId", "") != encounter_id}
    excluded |= settled_members
    priced = {}
    narrative, amount = combat_award(encounter, tracker, excluded=excluded, priced=priced, ratings=ratings)
    credits = {oid: {"source": "combat", "xp": priced[index], "encounterId": encounter_id}
               for index, oid in bound.items() if index in priced and oid not in paid}
    encounter = apply_combat_rewards(encounter_path, character_paths, amount, timeout_seconds=None, fence=fence)
    applied = encounter["combatState"]["completion"].get("appliedRewards") or {}
    # A resumed reward already has its own fixed per-recipient totals.
    if (known_epoch and credits and not completion.get("rewardsApplied")
            and not isinstance(completion.get("pendingRewards"), dict) and any(value > 0 for value in applied.values())):
        _record_combat_credits(coordinator, root, epoch, credits)
    return narrative, encounter, amount


def _record_combat_credits(coordinator, root, epoch, credits):
    from utils.path_transaction_lock import path_transaction_lock

    try:
        # Combat completion already committed. This optional ledger write must
        # neither wait behind a lifecycle operation nor cross into its world.
        with path_transaction_lock(os.path.join(root, "party_tracker.json"),
                                   suffix=".module-transition.lock", timeout_seconds=0) as acquired:
            if acquired is None or coordinator.epoch() != epoch:
                return
            _, ledger = _ledger(coordinator, root)
            subjects = ledger["subjects"]
            fresh = {oid: credit for oid, credit in credits.items() if oid not in subjects}
            if fresh:
                subjects.update(fresh)
                _durable_write_json(coordinator.ledger_path, ledger)
    except (OSError, ValueError, TransactionError) as exc:
        warning("EVENT XP: combat credit record skipped (%s)" % type(exc).__name__, category="xp_tracking")
