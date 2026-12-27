# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
"""Location rosters through the rules engine: the live_state document.

The engine (bin/firelight-apply) keeps every location's monster groups and people
as occupants: where they are, how many are left and how each one left
(defeated, fled, surrendered, departed with a reason, joined, died). The
record is ``live_state.json`` at the game root, written only by the engine
and passed back whole on every call (Firelight docs/LIVE_STATE.md). The world
source for each call is rebuilt from the installed modules' authored masters
(``areas/*_BU.json``) by utils/roster_conversion.py, so a place the document
does not hold yet (a newly installed module) takes its seeds, and a place it
holds keeps what play made of it.

Three entry points for the host:

- ``resolve_combat(encounter_id)`` after a fight: every enemy of the
  encounter file that is down, fled or yielded is resolved on its occupant,
  by the typed fields the combat engine wrote (``status``, ``resolution``),
  never by prose. An uncounted group is counted from everyone the fight
  held, so the enemies still standing stay in the record. One deterministic
  request per completed fight, so a retry after a crash is answered as
  already applied.
- ``location_record(location_id)`` for the DM context: what became of each
  group at the place (the engine's tally) in place of the per-fight
  encounter entries, and the module's groups at large (fled or departed)
  only when there are any.
- ``request(actions, request_id)`` for typed occupant actions, with the
  fail-forward ladder of LIVE_STATE.md: a refusal naming a place the world
  dropped declares it again; a damaged document retries with its ``.bak``;
  a document refused twice is set aside and re-created from the seeds, and
  the loss is logged. The game never stops over the document.

The document is created on the first call: through the conversion rules
when the game has fights on record (the report lands in
``modules/logs/roster_conversion/``), else bare from the seeds.
"""
import functools
import glob
import os
import time
from typing import Any, Dict, List, Optional, Tuple

from utils.enhanced_logger import debug, info, warning
from utils.file_operations import safe_read_json, safe_write_json
from core.nql import apply, game_clock

DOCUMENT = "live_state.json"
CONVERSION_DIR = os.path.join("modules", "logs", "roster_conversion")

# A creature's typed end in the fight -> the occupant outcome.
RESOLUTION_OUTCOME = {"fled": "fled", "yielded": "surrendered"}


def _visible_step(key):
    """S8 class 4: the function's engine requests wait visibly and can be
    interrupted, under ``key``'s line (campaign_manager.default_visible_waits:
    an outer step's line stays)."""
    def wrap(function):
        @functools.wraps(function)
        def run(*args, **kwargs):
            from core.managers.campaign_manager import default_visible_waits

            with default_visible_waits(key):
                return function(*args, **kwargs)
        return run
    return wrap


def _interrupts():
    """The interrupts a visible wait raises (S8 class 4): a fail-forward
    catch lets them through."""
    from utils.capture.live_provider_call import LiveProviderSuperseded
    from utils.transient_filesystem import ReadOnlySaveStop

    return (LiveProviderSuperseded, ReadOnlySaveStop)


def document_path(root: str = ".") -> str:
    return os.path.join(root, DOCUMENT)


def _modules(root: str) -> List[str]:
    """The modules the world declares: those whose place ids are final (#572)."""
    from utils import roster_conversion
    notes: List[Tuple[str, str]] = []
    modules = roster_conversion.world_modules(root, notes)
    for _, text in notes:
        warning("OCCUPANTS: %s" % text, category="location_transitions")
    return modules


def _world(root: str, joins: Tuple[Tuple[str, str, int], ...] = (), *, posts=None, probe_live=None):
    """The world source and the places it declares, from the masters, with
    the cross-module `joins` a module switch declares (C12). A Load probe
    supplies its decoded document and requires a source without I/O fallbacks."""
    from utils import roster_conversion
    notes: List[Tuple[str, str]] = []
    probing = probe_live is not None
    modules = roster_conversion.world_modules(root, require_readable=True) if probing else _modules(root)
    game = roster_conversion.Game(root, modules)
    for module in modules:
        if not probing and not game.masters[module]:
            warning(
                "OCCUPANTS: module %s has no authored masters (areas/*_BU.json); "
                "its places come from the played files with no seeds" % module,
                category="location_transitions",
            )
    seed_list = roster_conversion.seeds(game, notes, posts=posts, require_readable=probing)
    if probing:
        held = _party_in_document(probe_live) if probe_live.get("format") == "nql-live-state" else None
    else:
        held = _held_party(root)
    world, places = roster_conversion.world_source(game, seed_list, held, notes, joins, quiet=probing)
    if not probing:
        for kind, text in notes:
            debug("OCCUPANTS: seed note (%s): %s" % (kind, text), category="location_transitions")
    return world, places, game


def _with_held_places(world: str, places: List[str], live: Optional[Dict[str, Any]]) -> str:
    """The world with every place the document holds and the world does not
    declare (a module removed, given other place ids, not published, or seeded
    before #572) declared bare. Without it the engine refuses the document,
    whatever is asked of it, so each caller that sends `_world` and a document
    to the engine needs it. A bare place has no seeds and no routes. The
    document keeps its record and learns nothing about the place, so a module
    that comes back is declared in full at the next call. An area file that is
    there but cannot be read never comes this far: `_world` raises."""
    declared = {p[0] if isinstance(p, tuple) else p for p in places}
    held = [p for p in (live or {}).get("places") or [] if isinstance(p, str) and p not in declared]
    if not held:
        return world
    by_module: Dict[str, int] = {}
    for place in held:
        module = place.partition(":")[2].split("/", 1)[0]
        by_module[module] = by_module.get(module, 0) + 1
    info("OCCUPANTS: the document holds %d places the world does not declare (%s); "
         "declared bare, their record kept" % (
             len(held), ", ".join("%s %d" % kv for kv in sorted(by_module.items()))),
         category="location_transitions")
    return world + "".join('location "%s" named "%s";\n' % (p, p) for p in held)


def own_posts(root: str = ".") -> Dict[str, str]:
    """{occupant id: place id} for everybody whom a module declares at a post of
    their own (a being with `recruitable: false`, at its home)."""
    posts: Dict[str, str] = {}
    _world(root, posts=posts)
    return posts


def _held_party(root: str) -> Optional[Dict[str, Any]]:
    """The document's party and character places (C10a), so the world keeps
    declaring a member the document's party still holds."""
    return _party_in_document(_load(root))


def _party_in_document(live):
    if not live:
        return None
    return {
        "party": list((live.get("map") or {}).get("party") or []),
        "characters": {c.get("id"): c.get("location") for c in live.get("characters") or []
                       if isinstance(c, dict)},
    }


def _load(root: str) -> Optional[Dict[str, Any]]:
    data = safe_read_json(document_path(root))
    return data if isinstance(data, dict) and data.get("format") == "nql-live-state" else None


def _write(root: str, live: Dict[str, Any]) -> None:
    if not safe_write_json(document_path(root), live):
        warning("OCCUPANTS: live_state.json could not be written; the engine's "
                "next answer will carry the same document again", category="location_transitions")


def _create(root: str, world: str, places: List[str]) -> Optional[Dict[str, Any]]:
    """The first document: conversion when fights are on record, else seeds."""
    encounters = glob.glob(os.path.join(root, "modules", "encounters", "encounter_*.json"))
    if encounters:
        from utils import roster_conversion
        out = os.path.join(root, CONVERSION_DIR)
        try:
            problems, live, _ = roster_conversion.run(root, out, modules=_modules(root))
            info("OCCUPANTS: live_state.json created by conversion of %d encounter files; "
                 "report at %s (%d expectation problems)" % (len(encounters), out, len(problems)),
                 category="location_transitions")
            return live
        except SystemExit as exc:
            warning("OCCUPANTS: conversion refused (%s); the document starts from the seeds "
                    "and the fights on record are not reflected" % exc, category="location_transitions")
        except Exception as exc:  # fail forward: a bad file must not stop play
            warning("OCCUPANTS: conversion failed (%s); the document starts from the seeds"
                    % exc, category="location_transitions")
    response = apply.call({"world": world, "new_live_state": True})
    if not response.get("ok"):
        warning("OCCUPANTS: the engine refused the world source: %s" % response.get("error"),
                category="location_transitions")
        return None
    info("OCCUPANTS: live_state.json created from the seeds of %d places" % len(places),
         category="location_transitions")
    return response.get("live_state")


def _actor_of(world: str) -> Dict[str, str]:
    from utils import roster_conversion
    return {"kind": "character", "id": roster_conversion.ACTOR}


def _call(world: str, live: Dict[str, Any], actions: Optional[str], request_id: Optional[str],
          view: List[str], quests: List[str] = (), actor: Optional[str] = None,
          map_view: List[str] = (), journal_view: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    body: Dict[str, Any] = {"world": world, "live_state": live}
    if actions:
        who = {"kind": "character", "id": actor} if actor else _actor_of(world)
        body.update({"actions": actions, "actor": who, "request": request_id})
    if view:
        body["locations"] = list(view)
    if quests:
        body["quests"] = list(quests)
    if map_view:
        body["map"] = list(map_view)
    if journal_view is not None:
        body["journal"] = dict(journal_view)
    return apply.call(body)


def _send_quest_requests(root: str, world: str, live: Dict[str, Any],
                         requests: List[Tuple[str, str]], label: str) -> Tuple[Dict[str, Any], bool]:
    """Send typed quest requests on the document, one after the other,
    writing each accepted result. Returns (document, all accepted). A
    refusal stops the series and is logged; play goes on (fail forward)."""
    for request_id, text in requests:
        response = _call(world, live, text, request_id, [])
        if not response.get("ok"):
            warning("OCCUPANTS: %s request %s refused (%s)" % (label, request_id, response.get("error")),
                    category="plot_updates")
            return live, False
        if response.get("historical"):
            continue
        live = response["live_state"]
        _write(root, live)
    return live, True


def _convert_quests(root: str, world: str, live: Dict[str, Any], why: str) -> Dict[str, Any]:
    """QS: the one-time conversion of the played plot (module_plot.json) into
    the engine's quest record, when the document was just made or holds no
    quests yet. The report goes to debug/quest_conversion.json. Refused or
    unavailable: the quests stay as declared (unstarted), logged."""
    from utils import quest_record
    try:
        modules = _modules(root)
        quests, extra, actions, notes = quest_record.conversion(root, modules)
        requests = quest_record.conversion_requests(actions)
        live, accepted = _send_quest_requests(root, world, live, requests, "quest conversion")
        outcome = "converted" if accepted else "refused"
        quest_record.write_conversion_report(root, quests, extra, notes, requests, outcome)
        info("OCCUPANTS: quest record %s (%s): %d quests declared, %d actions in %d requests, %s"
             % (outcome, why, len(quests), len(actions), len(requests),
                "every played status carried" if accepted else "the rest of the played statuses are not carried"),
             category="plot_updates")
    except Exception as exc:  # fail forward: the quests stay as declared
        warning("OCCUPANTS: quest conversion failed (%s); the quests start as declared" % exc,
                category="plot_updates")
    return live


def _carry_quests(root: str, world: str, live: Dict[str, Any], old: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """D3: a set-aside document's quest logs replay on the new one. When the
    old document has none, or the replay is refused, the record is rebuilt
    from module_plot.json as a last resort (logged quest_record_rebuilt_from_plot)."""
    from utils import quest_record
    actions: List[str] = []
    try:
        actions = quest_record.carry_actions(old)
    except Exception as exc:  # a refused document may hold anything
        warning("OCCUPANTS: the set-aside document's quests could not be read (%s)" % exc,
                category="plot_updates")
    if actions:
        requests = [("quest-carry:%d" % (i // quest_record.MAX_OPS + 1),
                     "\n".join(actions[i:i + quest_record.MAX_OPS]))
                    for i in range(0, len(actions), quest_record.MAX_OPS)]
        live, accepted = _send_quest_requests(root, world, live, requests, "quest carry")
        if accepted:
            info("OCCUPANTS: %d quest log entries carried from the set-aside document" % len(actions),
                 category="plot_updates")
            return live
    warning("OCCUPANTS: quest_record_rebuilt_from_plot: the quest record is rebuilt from "
            "module_plot.json (as played at the switch); changes since are not carried",
            category="plot_updates")
    return _convert_quests(root, world, live, "rebuilt after set-aside")


def _carry_journal(root: str, world: str, live: Dict[str, Any], old: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """J2: a set-aside document's journal carries to the new one, declared
    once with its seqs, ticks and next (a new document holds no journal, so
    it takes them). Refused (the journal itself may be why the old document
    was refused) or unreadable: the new document starts without it, logged;
    the prose stays in journal.json by entry id."""
    from core.nql import journal
    try:
        declared = journal.declarations(old)
    except Exception as exc:  # a refused document may hold anything
        warning("OCCUPANTS: the set-aside document's journal could not be read (%s); the new "
                "document starts without it" % exc, category="location_transitions")
        return live
    if not declared:
        return live
    response = _call(world + declared, live, None, None, [])
    if not response.get("ok"):
        warning("OCCUPANTS: the set-aside document's journal was refused (%s); the new document "
                "starts without it" % response.get("error"), category="location_transitions")
        return live
    carried = response.get("live_state") or live
    _write(root, carried)
    info("OCCUPANTS: %d journal entries carried from the set-aside document"
         % len((carried.get("journal") or {}).get("entries") or []), category="location_transitions")
    return carried


def _set_aside(root: str) -> None:
    path = document_path(root)
    aside = "%s.refused-%d" % (path, int(time.time()))
    try:
        os.replace(path, aside)
        warning("OCCUPANTS: the document was refused twice and set aside as %s; a new one "
                "starts from the seeds. Lost: every roster change since the game began "
                "that the conversion rules cannot recover from the files" % aside,
                category="location_transitions")
    except OSError as exc:
        warning("OCCUPANTS: could not set the refused document aside (%s)" % exc,
                category="location_transitions")


def request(actions: Optional[str] = None, request_id: Optional[str] = None, *,
            view: Tuple[str, ...] = (), quests: Tuple[str, ...] = (), root: str = ".",
            create: bool = True, actor: Optional[str] = None,
            align: bool = True, map_view: Tuple[str, ...] = (),
            joins: Tuple[Tuple[str, str, int], ...] = (),
            journal_view: Optional[Dict[str, Any]] = None,
            bounded: bool = False,
            busy_raises: Optional[type] = None) -> Optional[Dict[str, Any]]:
    """One engine call on the document. Returns the response (ok or a refusal
    of the actions, which the caller reconciles), or None when the engine is
    unavailable or the document could not be made. Writes the next document
    when it changed. With create=False a missing document is None (a reader
    never writes; the DM turn makes the document). `quests` asks for the
    quests view of these ids (QS). `actor` is the acting character (default
    the roster actor). A call with actions first brings the document's party
    to the tracker when another writer moved it (core/nql/travel.py);
    align=False is travel's own call. `map_view` asks for the map view of
    these characters (C10b). `joins` are cross-module routes declared for
    this call only (C12: a module switch's view and trip). `journal_view`
    is a journal view filter (J2, core/nql/journal.py).

    S8 R7: a call waits for the transition fence as before unless the
    caller passes ``bounded=True``. Then it waits at most the fail-fast
    bound, and when the fence stays busy the call is None, or, with
    ``busy_raises`` (an exception class), that exception is raised. Only a
    caller that loses nothing passes the bound: a pass that runs again
    (None), or a step that then stops cleanly (busy_raises). A read that
    guards or starts a commit, such as a fight's end or a DM action, keeps
    the wait (H1)."""
    from core.nql.event_xp import recover_locked

    from core.managers.campaign_manager import visible_wait_lock

    if bounded:
        from core.managers.campaign_manager import _bounded_transition_lock

        fence = _bounded_transition_lock(game_clock._tracker_path(root))
    else:
        # S8 class 4: inside a visible_waits step the wait is shown and can
        # be interrupted (Quit, Load, a newer turn, a save stop).
        fence = visible_wait_lock(game_clock._tracker_path(root)) or game_clock._lock(root)
    # The adapter can write even on a view. Hold the same boundary as the
    # clock, travel, and event XP through the document read and projection.
    with fence as held:
        if held is None:
            warning("OCCUPANTS: the transition lock stayed busy; no engine call this time",
                    category="location_transitions")
            if busy_raises is not None:
                raise busy_raises("The transition fence stayed busy; no engine call this time")
            return None
        recover_locked(root)
        return _request_locked(
            actions, request_id, view=view, quests=quests, root=root,
            create=create, actor=actor, align=align, map_view=map_view,
            joins=joins, journal_view=journal_view,
        )


def _request_locked(actions, request_id, *, view, quests, root, create,
                    actor, align, map_view, joins, journal_view):
    try:
        world, places, game = _world(root, tuple(joins))
        live = _load(root)
        created = False
        if live is None:
            if not create:
                return None
            live = _create(root, world, places)
            if live is None:
                return None
            _write(root, live)
            created = True
        # In one pass, as the refusal ladder below would one call at a time.
        world = _with_held_places(world, places, live)
        if created or "quests" not in live:
            # QS: the switch. A new document, or one from before the quest
            # record (v2), takes the played plot once, before this turn's call.
            live = _convert_quests(root, world, live, "new document" if created else "document without quests")
        if create:
            # D4: a writer's call starts with the tracker and the document at
            # the same time (core/nql/game_clock.py). A reader never writes.
            caught = game_clock.reconcile(root, world, live,
                                          lambda w, d, a, i: _call(w, d, a, i, []))
            if caught is not live:
                _write(root, caught)
                live = caught
        if actions and align:
            live = _align(root, world, live, game)
        tried_bak = False
        recreated = False
        redeclared: set = set()
        on_disk = live
        while True:
            response = _call(world, live, actions, request_id, list(view), list(quests), actor,
                             list(map_view), journal_view)
            if response.get("ok"):
                # Written when the engine changed it, or when the file holds
                # a refused document and this one (the .bak) is good.
                if response.get("live_state") != on_disk:
                    _write(root, response["live_state"])
                # D4: the tracker's time follows the document's clock, on a
                # historical answer too (it repairs a crash between the two
                # writes on the retry).
                tick = game_clock.document_tick(response.get("live_state"))
                if create and tick is not None:
                    game_clock.project(root, tick)
                return response
            fault = response.get("fault") or {}
            if response.get("phase") != "live_state":
                return response
            subject = fault.get("subject")
            if fault.get("field") == "place" and subject and subject not in redeclared:
                # The source dropped a place the document holds (a module
                # removed or renamed): declare it again, bare, and keep the
                # document and its record.
                redeclared.add(subject)
                warning("OCCUPANTS: the world no longer declares %s; declared again"
                        % subject, category="location_transitions")
                world += 'location "%s" named "%s";\n' % (subject, subject)
                continue
            bak = safe_read_json(document_path(root) + ".bak")
            if not tried_bak and isinstance(bak, dict) and bak != live:
                tried_bak = True
                warning("OCCUPANTS: the document was refused (%s); retrying with the "
                        "previous one" % response.get("error"), category="location_transitions")
                live = bak
                if "quests" not in live:
                    live = _convert_quests(root, world, live, "previous document without quests")
                continue
            if recreated:
                warning("OCCUPANTS: the re-created document was refused too (%s)"
                        % response.get("error"), category="location_transitions")
                return None
            recreated = True
            old = live
            _set_aside(root)
            live = _create(root, world, places)
            if live is None:
                return None
            _write(root, live)
            live = _carry_quests(root, world, live, old)
            live = _carry_journal(root, world, live, old)
            on_disk = live
    except apply.EngineUnavailable as exc:
        warning("OCCUPANTS: engine unavailable (%s); the roster record is not updated this turn"
                % exc, category="location_transitions")
        return None


def _align(root: str, world: str, live: Dict[str, Any], game) -> Dict[str, Any]:
    """C10a: before a writer's call, the document's party follows the
    tracker when another writer moved it (the wizard, a module switch, a
    restore). `move` marks nothing, so travel.align_actions marks the place
    visited in the same request (#641); a committed in-module move is walked
    by core/nql/travel.realign. A refusal keeps the document as it is."""
    from core.nql import travel
    actions = travel.align_actions(live, game.tracker or {})
    if not actions:
        return live
    from utils.roster_conversion import ACTOR
    rid = travel.align_id()
    response = _call(world, live, "\n".join(actions), rid, [], [], ACTOR)
    if not response.get("ok"):
        warning("OCCUPANTS: aligning the party (%s) was refused: %s" % (rid, response.get("error")),
                category="location_transitions")
        return live
    info("OCCUPANTS: the engine party follows the tracker (%s): %s" % (rid, " ".join(actions)),
         category="location_transitions")
    _write(root, response["live_state"])
    return response["live_state"]


def view(places: List[str], root: str = ".") -> List[Dict[str, Any]]:
    """The locations view for these places (each: location, present, resolved)."""
    response = request(view=tuple(places), root=root)
    if not response or not response.get("ok"):
        return []
    return response.get("locations") or []


def place_id(module: str, location_id: str) -> str:
    return "loc:%s/%s" % ((module or "").replace(" ", "_"), location_id)


# Combat end ---------------------------------------------------------------

def creature_outcome(creature: Dict[str, Any]) -> Optional[str]:
    """How an enemy left the fight, from the typed fields the combat engine
    wrote, or None while it stands."""
    status = str(creature.get("status") or "").lower()
    hp = creature.get("currentHitPoints")
    hp = hp if isinstance(hp, int) else 0
    if status in ("dead", "unconscious") or (status and hp <= 0 and status != "alive"):
        return "defeated"
    if status == "defeated":
        return RESOLUTION_OUTCOME.get(str(creature.get("resolution") or "").lower(), "defeated")
    if status == "alive" and hp <= 0:
        return "defeated"
    return None


def _present_groups(live: Dict[str, Any], place: str) -> List[Dict[str, Any]]:
    out = []
    for occupant in live.get("occupants") or []:
        if occupant.get("location") != place or occupant.get("kind") != "creatures":
            continue
        if occupant.get("count") == 0:
            continue
        out.append(occupant)
    return out


def _type_slug(creature: Dict[str, Any]) -> str:
    slug = creature.get("monsterType")
    if isinstance(slug, str) and slug.strip():
        return slug.strip().lower()
    return ""


def _standing(live: Dict[str, Any], creatures: List[Dict[str, Any]], by_id: Dict[str, Dict[str, Any]],
              by_type: Dict[str, List[Dict[str, Any]]], tallies: Dict[str, Dict[str, int]],
              departed: Any) -> Dict[str, int]:
    """How many members of each present group the fight ended with on their
    feet (#1783), matched as the fallen are. Not one who left the scene
    (``departed``), nor a person: ``joined_person_actions`` keeps their end."""
    from core.managers.combat_state import is_combatant_targetable

    people = {o.get("id") for o in live.get("occupants") or [] if o.get("kind") == "person"}
    standing: Dict[str, int] = {}
    for creature in creatures:
        if creature.get("type") != "enemy" or creature.get("combatantId") in departed:
            continue
        if creature.get("occupantId") in people:
            continue
        if creature_outcome(creature) is not None or not is_combatant_targetable(creature):
            continue
        occupant = by_id.get(creature.get("occupantId"))
        if occupant is None:
            candidates = by_type.get(_type_slug(creature)) or []
            occupant = next((g for g in candidates if _room(
                g, {**tallies.get(g["id"], {}), "standing": standing.get(g["id"], 0)})), None)
        if occupant is not None:
            standing[occupant["id"]] = standing.get(occupant["id"], 0) + 1
    return standing


def combat_actions(live: Dict[str, Any], place: str, creatures: List[Dict[str, Any]],
                   departed: Any = (), marked: Any = ()) -> Tuple[str, List[str]]:
    """The typed actions that record this fight's enemies on their occupants,
    and the enemies no occupant matched. An enemy names its occupant by
    ``occupantId`` or by its typed slug equal to a present group's type at
    the place (value equality, never a name match). ``departed`` holds the
    combatant IDs that left the scene."""
    groups = _present_groups(live, place)
    by_id = {g["id"]: g for g in groups}
    by_type: Dict[str, List[Dict[str, Any]]] = {}
    for g in groups:
        by_type.setdefault(str(g.get("type") or "").lower(), []).append(g)
    recorded = {str(o.get("type") or "").lower() for o in live.get("occupants") or []
                if o.get("location") == place and o.get("count") == 0}
    tallies: Dict[str, Dict[str, int]] = {}
    unmatched: List[str] = []
    for creature in creatures:
        if creature.get("type") != "enemy":
            continue
        outcome = creature_outcome(creature)
        if outcome is None:
            continue
        occupant = by_id.get(creature.get("occupantId"))
        if occupant is None:
            candidates = by_type.get(_type_slug(creature)) or []
            # The first group of that type that still has room for one more.
            occupant = next((g for g in candidates if _room(g, tallies.get(g["id"], {}))), None)
        if occupant is None:
            if _type_slug(creature) in recorded:
                # Its group is already fully resolved here (the conversion
                # recorded this fight, or a retry after the record was written).
                continue
            unmatched.append(str(creature.get("name")))
            continue
        if occupant["id"] in marked and str(creature.get("status") or "").strip().lower() == "dead":
            # #1837: a person the area marks (``marked``) falls unconscious at
            # 0, so "defeated" there means alive; a dead one (a slot not
            # declared by id fights unmarked) is recorded as having died.
            outcome = "died"
        tally = tallies.setdefault(occupant["id"], {})
        tally[outcome] = tally.get(outcome, 0) + 1
    standing = _standing(live, creatures, by_id, by_type, tallies, departed)
    lines: List[str] = []
    for oid in list(tallies) + [oid for oid in standing if oid not in tallies]:
        occupant = by_id[oid]
        tally = tallies.get(oid, {})
        if "count" not in occupant:
            # An uncounted group is counted first, within its range, by what
            # the fight showed, fallen and standing (#1783), even if none of
            # it fell; the engine refuses a resolve on an uncounted group.
            seen = sum(tally.values()) + standing.get(oid, 0)
            rng = occupant.get("range") or {}
            size = seen
            if isinstance(rng.get("min"), int) and isinstance(rng.get("max"), int):
                size = min(max(seen, rng["min"]), rng["max"])
            lines.append('count occupant "%s" as %d;' % (oid, size))
            present = size
        else:
            present = int(occupant.get("count") or 0)
        left = present
        for outcome in ("defeated", "surrendered", "fled", "died"):
            n = min(tally.get(outcome, 0), left)
            if n <= 0:
                continue
            lines.append('resolve occupant "%s" as %s%s;' % (oid, outcome, "" if n == left else " by %d" % n))
            left -= n
    return "\n".join(lines), unmatched


def joined_person_actions(live: Dict[str, Any], place: str, encounter: Dict[str, Any]) -> str:
    """The typed actions that record the fight's end on each person occupant
    who joined it against the party (#1415 follow-up; ruling on #1403).

    A creature counts when its sceneFacts row carries ``joinedHostile`` or
    the DM's typed ``side`` "hostile" (#1449: a person who fights the party
    from the start), and it has an ``occupantId`` naming a person occupant
    at the place (by id, never a name). The outcome is ``died`` for a dead creature, else
    ``creature_outcome``; one still standing gives no line. An uncounted
    person is counted as 1 first. An occupant that is gone (absent, moved,
    count 0, or already tallied) is skipped, since the engine refuses a
    second resolve. Never an attitude: the DM decides what a betrayal means."""
    from core.managers.combat_state import normalize_status

    rows = ((encounter or {}).get("sceneFacts") or {}).get("participants") or []
    joined = {row.get("combatantId") for row in rows
              if isinstance(row, dict)
              and (isinstance(row.get("joinedHostile"), dict) or row.get("side") == "hostile")}
    people = {o.get("id"): o for o in live.get("occupants") or []
              if isinstance(o, dict) and o.get("kind") == "person"}
    lines: List[str] = []
    for creature in (encounter or {}).get("creatures") or []:
        if not isinstance(creature, dict) or creature.get("combatantId") not in joined:
            continue
        occupant = people.get(creature.get("occupantId"))
        if occupant is None or occupant.get("location") != place:
            continue
        settled = sum(int(e.get("count") or 0) for e in occupant.get("tally") or [] if isinstance(e, dict))
        if occupant.get("count") == 0 or settled >= int(occupant.get("count", 1) or 0):
            continue
        if normalize_status(creature.get("status")) == "dead":
            outcome = "died"
        else:
            outcome = creature_outcome(creature)
        if outcome is None:
            continue
        if "count" not in occupant:
            lines.append('count occupant "%s" as 1;' % occupant["id"])
        lines.append('resolve occupant "%s" as %s;' % (occupant["id"], outcome))
    return "\n".join(lines)


def _room(occupant: Dict[str, Any], tally: Dict[str, int]) -> bool:
    used = sum(tally.values())
    if "count" in occupant:
        return used < int(occupant.get("count") or 0)
    rng = occupant.get("range") or {}
    return used < int(rng.get("max") or 1000000000)


@_visible_step("fight_end")
def resolve_combat(encounter_id: str, *, root: str = ".") -> Optional[Dict[str, Any]]:
    """Record a completed fight on the occupants of its place. Reads the
    encounter file's typed creature fields; never stops the game, except
    that an interrupted visible wait (S8 class 4) ends the step."""
    from utils.capture.live_provider_call import LiveProviderSuperseded
    from utils.transient_filesystem import ReadOnlySaveStop

    try:
        encounter = safe_read_json(os.path.join(root, "modules", "encounters", "encounter_%s.json" % encounter_id))
        if not isinstance(encounter, dict):
            debug("OCCUPANTS: no encounter file for %s; nothing to record" % encounter_id,
                  category="location_transitions")
            return None
        tracker = safe_read_json(os.path.join(root, "party_tracker.json")) or {}
        world_conditions = tracker.get("worldConditions") or {}
        module = tracker.get("module") or ""
        location_id = str(encounter.get("encounterId") or encounter_id).rsplit("-E", 1)[0]
        if not location_id:
            location_id = world_conditions.get("currentLocationId") or ""
        place = place_id(module, location_id)
        completion = ((encounter.get("combatState") or {}).get("completion") or {})
        record_id = completion.get("recordId") or encounter.get("combatCompletionId") or "0"
        request_id = "combat-end:%s:%s" % (encounter_id, record_id)
        # The document first, so the actions see the groups present now.
        current = request(view=(place,), root=root)
        if not current or not current.get("ok"):
            return current
        live = current.get("live_state") or _load(root) or {}
        departed = {row.get("combatantId") for row in (encounter.get("sceneFacts") or {}).get("participants") or []
                    if isinstance(row, dict) and row.get("participation") == "departed"}
        # #1837: the creature groups here the area marks a person, by id.
        marked = {o.get("id") for o in live.get("occupants") or []
                  if isinstance(o, dict) and o.get("location") == place and o.get("kind") == "creatures"
                  and authored_person(module, location_id, str(o.get("id") or ""), root=root)}
        actions, unmatched = combat_actions(live, place, encounter.get("creatures") or [], departed, marked=marked)
        joined = joined_person_actions(live, place, encounter)
        actions = "\n".join(part for part in (actions, joined) if part)
        if unmatched:
            info("OCCUPANTS: %s: no occupant at %s for enemies %s (free-name fight; recorded in "
                 "the encounter summary only)" % (encounter_id, place, ", ".join(unmatched)),
                 category="location_transitions")
        if not actions:
            return current
        response = request(actions, request_id, view=(place,), root=root)
        if response is None:
            return None
        if not response.get("ok"):
            warning("OCCUPANTS: %s: the engine refused the combat record (%s); the fight stays "
                    "in the encounter summary only" % (encounter_id, response.get("error")),
                    category="location_transitions")
        elif response.get("historical"):
            debug("OCCUPANTS: %s already recorded" % request_id, category="location_transitions")
        else:
            info("OCCUPANTS: %s recorded: %s" % (request_id, actions.replace("\n", " ")),
                 category="location_transitions")
        return response
    except (LiveProviderSuperseded, ReadOnlySaveStop):
        # S8 class 4: an interrupted wait ends the step; the record is not
        # skipped as if the engine were down.
        raise
    except Exception as exc:  # fail forward
        warning("OCCUPANTS: combat record for %s skipped (%s)" % (encounter_id, exc),
                category="location_transitions")
        return None


# Fight declaration --------------------------------------------------------

def _unique_id(place: str, slug_text: str, taken: set) -> str:
    base = "occ:%s/%s" % (place.split(":", 1)[1], slug_text)
    ident, n = base, 2
    while ident in taken:
        ident, n = "%s-%d" % (base, n), n + 1
    return ident


def declare_encounter(encounter_id: str, *, root: str = ".") -> Optional[Dict[str, Any]]:
    """Give every enemy of a freshly built encounter its occupant before the
    fight: the ID the DM declared (when the document holds it at the place),
    else the present group of its type at the place, else a new occupant
    created for the free name in one request. Writes the stamped IDs into
    the encounter file. Never stops the fight: an unknown ID is dropped and
    settled like a free name; an engine refusal leaves the enemy to the
    combat-end type match. The one stop (S8 R7): a transition lock busy past
    the fail-fast bound raises CombatLeaseBusy, so the fight does not start."""
    try:
        path = os.path.join(root, "modules", "encounters", "encounter_%s.json" % encounter_id)
        encounter = safe_read_json(path)
        if not isinstance(encounter, dict):
            return None
        tracker = safe_read_json(os.path.join(root, "party_tracker.json")) or {}
        module = tracker.get("module") or ""
        location_id = str(encounter.get("encounterId") or encounter_id).rsplit("-E", 1)[0]
        place = place_id(module, location_id)
        # S8 R7: a busy fence stops the fight's start (the existing failure
        # line), never a fight with enemies the engine was not told of.
        from core.managers.combat_transaction import CombatLeaseBusy

        current = request(view=(place,), root=root, bounded=True, busy_raises=CombatLeaseBusy)
        if not current or not current.get("ok"):
            return current
        live = current.get("live_state") or _load(root) or {}
        at_place = [o for o in live.get("occupants") or [] if o.get("location") == place]
        here_ids = {o["id"] for o in at_place}
        taken = {o["id"] for o in live.get("occupants") or []}
        by_type: Dict[str, List[Dict[str, Any]]] = {}
        for o in at_place:
            if o.get("kind") == "creatures" and o.get("count") != 0:
                by_type.setdefault(str(o.get("type") or "").lower(), []).append(o)
        changed = False
        to_create: Dict[str, Dict[str, Any]] = {}  # slug -> {"id", "name", "creatures"}
        for creature in encounter.get("creatures") or []:
            if creature.get("type") != "enemy":
                continue
            declared = creature.get("occupantId")
            if declared in here_ids:
                continue
            if declared:
                info("OCCUPANTS: %s: declared occupant %s is not at %s; settled by type"
                     % (encounter_id, declared, place), category="location_transitions")
                creature.pop("occupantId", None)
                changed = True
            slug_text = _type_slug(creature)
            present = by_type.get(slug_text)
            if present:
                creature["occupantId"] = present[0]["id"]
                changed = True
                continue
            if not slug_text:
                continue
            entry = to_create.get(slug_text)
            if entry is None:
                from utils.roster_conversion import base_name
                ident = _unique_id(place, slug_text, taken)
                taken.add(ident)
                entry = to_create[slug_text] = {"id": ident, "name": base_name(str(creature.get("name") or slug_text)), "creatures": []}
            entry["creatures"].append(creature)
        if to_create:
            from utils.roster_conversion import q
            lines = []
            for slug_text, entry in to_create.items():
                lines.append('create occupant %s named %s at %s { creatures %d; attitude hostile; type %s; };'
                             % (q(entry["id"]), q(entry["name"]), q(place), len(entry["creatures"]), q(slug_text)))
            response = request("\n".join(lines), "encounter:%s" % encounter_id, view=(place,), root=root)
            if response and response.get("ok"):
                for entry in to_create.values():
                    for creature in entry["creatures"]:
                        creature["occupantId"] = entry["id"]
                changed = True
                info("OCCUPANTS: %s: created %s at %s for the free-name fight"
                     % (encounter_id, ", ".join(e["id"] for e in to_create.values()), place),
                     category="location_transitions")
            else:
                warning("OCCUPANTS: %s: the engine refused the free-name occupants (%s); the fight runs "
                        "and its end is matched by type" % (encounter_id, (response or {}).get("error")),
                        category="location_transitions")
        if changed and not safe_write_json(path, encounter):
            warning("OCCUPANTS: %s: encounter file could not be rewritten with occupant IDs"
                    % encounter_id, category="location_transitions")
        return current
    except Exception as exc:  # fail forward
        from core.managers.campaign_manager import pass_visible_wait_interrupt

        pass_visible_wait_interrupt(exc)
        from core.managers.combat_transaction import CombatLeaseBusy

        if isinstance(exc, CombatLeaseBusy):
            raise
        warning("OCCUPANTS: declaration for %s skipped (%s)" % (encounter_id, exc),
                category="location_transitions")
        return None


# DM context ---------------------------------------------------------------

def present_roster(place_view: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The present occupants of a place for the DM context: the IDs a fight
    or a story outcome is declared with."""
    out = []
    for o in place_view.get("present") or []:
        entry: Dict[str, Any] = {"id": o.get("id"), "name": o.get("name"), "kind": o.get("kind"),
                                 "attitude": o.get("attitude")}
        if o.get("kind") == "creatures" and isinstance(o.get("type"), str) and o["type"]:
            # The stat block's key behind this group (#293/typed-monster-key).
            entry["monsterKey"] = o["type"]
        if "count" in o:
            entry["count"] = o["count"]
        elif o.get("range"):
            entry["count"] = "%d to %d" % (o["range"].get("min", 0), o["range"].get("max", 0))
        out.append(entry)
    return out


# #2577: the languages of the creatures at the party's place, for the reviewer alone: told to the storyteller, they
# brought creatures on stage that nobody had seen (kits 295 and 296). The replayed wording (kits 296 and 300), byte
# for byte: a changed word needs a new replay.
_LANGUAGES_REVIEWER = (
    "Engine note for this review. The languages of the creatures here, by their stat sheets: %s.")


def languages_note(tracker: Any, *, root: str = ".", busy_raises: Optional[type] = None) -> Optional[str]:
    """The reviewer's note with the name and the `languages` line that stand on the stat sheet of each kind of creature
    at the party's place, or None: a fight, no creature here, or no sheet with such a line."""
    world = tracker.get("worldConditions") if isinstance(tracker, dict) else None
    if not isinstance(world, dict) or world.get("activeCombatEncounter"):
        return None
    module = str(tracker.get("module") or "").replace(" ", "_")
    here = (module_roster(module, root=root, busy_raises=busy_raises) or {}).get(world.get("currentLocationId")) or {}
    told = []
    for key in dict.fromkeys(row["monsterKey"] for row in here.get("present") or [] if row.get("monsterKey")):
        sheet = safe_read_json(os.path.join(root, "modules", module, "monsters", key + ".json"), quiet=True)
        name, line = (" ".join(value.split()) if isinstance(value, str) else "" for value in (
            (sheet.get("name"), sheet.get("languages")) if isinstance(sheet, dict) else (None, None)))
        if name and line:
            told.append('%s: "%s"' % (name, line))
    return _LANGUAGES_REVIEWER % "; ".join(told) if told else None


def boss_view_roster(present, module, location_id, tracker, *, root="."):
    """Copy only narrowed count values when the presentation matches live state."""
    if (not isinstance(present, list) or not all(isinstance(row, dict) for row in present)
            or not any(isinstance(row.get("count"), str) for row in present)):
        return present
    live = safe_read_json(document_path(root), quiet=True)
    if not isinstance(live, dict) or live.get("format") != "nql-live-state":
        return present
    place = place_id(module, location_id)
    rows = live.get("occupants")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return present
    here = [row for row in rows if row.get("location") == place and row.get("count") != 0]
    if (len(here) != len(present) or not all(isinstance(row.get("id"), str) for row in here)
            or not all(isinstance(row.get("id"), str) for row in present)):
        return present
    by_id = {row["id"]: row for row in here}
    if len(by_id) != len(here) or set(by_id) != {row["id"] for row in present}:
        return present
    from core.combat.boss_budget import view_counts

    try:
        raw = {row["id"]: row for row in present_roster({"present": here})}
        if any(any(row.get(key) != value for key, value in raw[row["id"]].items())
               for row in present):
            return present
        counts = view_counts(module, location_id, by_id, tracker, root=root)
    except (OSError, TypeError, ValueError, AttributeError, KeyError):
        return present
    if not counts:
        return present
    return [dict(row, count=counts[row["id"]]) if row["id"] in counts else row for row in present]


def present_people(tracker: Dict[str, Any], *, root: str = ".", gone: bool = False) -> List[Dict[str, Any]]:
    """The person occupants present now (count above 0) at the party's current
    place, from the engine view (#1469). Empty when the engine or the
    document is unavailable. With ``gone`` also a person on record there as
    departed: they may have gone with an earlier action of this reply. One who
    was defeated, or left in any other way, is never among them."""
    location_id = (tracker.get("worldConditions") or {}).get("currentLocationId") or ""
    if not location_id:
        return []
    place = place_id(tracker.get("module") or "", location_id)
    response = request(view=(place,), root=root, create=False)
    if not response or not response.get("ok"):
        return []
    return [
        o for o in (response.get("live_state") or {}).get("occupants") or []
        if isinstance(o, dict) and o.get("location") == place and o.get("kind") == "person"
        and isinstance(o.get("count", 1), int) and (o.get("count", 1) > 0 or gone and _recorded_departed(o))
    ]


def _recorded_departed(occupant: Dict[str, Any]) -> bool:
    return {e.get("outcome") for e in occupant.get("tally") or [] if isinstance(e, dict)} == {"departed"}


def _recorded_defeated(occupant: Dict[str, Any]) -> bool:
    return any(isinstance(e, dict) and e.get("outcome") == "defeated" for e in occupant.get("tally") or [])


def downed_at_place(tracker: Dict[str, Any], *, root: str = ".",
                    busy_raises: Optional[type] = None) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """#1837: who may lie at 0 HP at the party's current place, from the
    engine view: (persons, marked creatures). Persons are the person
    occupants present (count above 0) or recorded defeated there; marked
    creatures are creature occupants the area data marks a person
    (``authored_person``) that a fight recorded defeated there. Empty when
    the engine or the document is unavailable. With ``busy_raises`` the read
    is bounded (S8 R7) and a fence busy past the bound raises it."""
    location_id = (tracker.get("worldConditions") or {}).get("currentLocationId") or ""
    if not location_id:
        return [], []
    module = tracker.get("module") or ""
    place = place_id(module, location_id)
    response = request(view=(place,), root=root, create=False,
                       bounded=busy_raises is not None, busy_raises=busy_raises)
    if not response or not response.get("ok"):
        return [], []
    here = [o for o in (response.get("live_state") or {}).get("occupants") or []
            if isinstance(o, dict) and o.get("location") == place]
    persons = [o for o in here if o.get("kind") == "person" and (
        (isinstance(o.get("count", 1), int) and o.get("count", 1) > 0) or _recorded_defeated(o))]
    marked = [o for o in here if o.get("kind") == "creatures" and _recorded_defeated(o)
              and authored_person(module, location_id, str(o.get("id") or ""), root=root)]
    return persons, marked


def id_stem(occupant: Dict[str, Any]) -> str:
    """The last segment of an occupant id: the sheet stem it is linked to (#1450)."""
    return str(occupant.get("id") or "").rsplit("/", 1)[-1]


def is_present_person(name: Any, people: List[Dict[str, Any]]) -> bool:
    """Whether a sheet name names one of these people by the #1450 typed
    link: the name's slug is the occupant id's last segment. A display name
    is never matched."""
    if not isinstance(name, str) or not name.strip():
        return False
    from utils.roster_conversion import slug

    stem = slug(name)
    return any(id_stem(o) == stem for o in people)


def _tally_text(occupant: Dict[str, Any]) -> str:
    parts = []
    for entry in occupant.get("tally") or []:
        text = "%d %s" % (entry.get("count", 0), entry.get("outcome"))
        if entry.get("reason"):
            text += " (%s)" % entry["reason"]
        parts.append(text)
    return ", ".join(parts)


# #1953: the tally outcomes of creatures that left alive and may come back.
ALIVE_OUTCOMES = ("fled", "departed", "surrendered")


def _record_line(occupant: Dict[str, Any]) -> str:
    """One rosterRecord line for an occupant with a tally. A person's line
    carries their id (#1837): an add, or a resolve, of a person recorded
    surrendered or defeated names it. The DM's view and the validator's
    read this one form (#1876). So does a creature group's: members that left
    alive may be brought back by it (#1953), and the beaten may be killed or
    set free (#2577, `beaten_here`)."""
    name = occupant.get("name")
    if occupant.get("id"):
        name = "%s [%s]" % (name, occupant["id"])
    text = "%s: %s" % (name, _tally_text(occupant))
    left = occupant.get("count")
    if isinstance(left, int) and left > 0:
        text += "; %d still here" % left
    return text


def location_record(location_id: str, module: str, *, root: str = ".",
                    busy_raises: Optional[type] = None) -> Optional[Dict[str, Any]]:
    """What the engine records for this place, for the DM context: one line
    per group with a tally (resolved, or partly), and the module's groups at
    large (fled or departed elsewhere) when there are any. None when the
    engine or the document is unavailable. S8 R7: with ``busy_raises`` the
    read waits at most the fail-fast bound and raises that class when the
    transition fence stays busy."""
    place = place_id(module, location_id)
    response = request(view=(place,), root=root, bounded=busy_raises is not None, busy_raises=busy_raises)
    if not response or not response.get("ok"):
        return None
    views = response.get("locations") or []
    if not views:
        return None
    here = views[0]
    record = record_lines(here)
    present = present_roster(here)
    describe(present, module, location_id, root=root)
    out: Dict[str, Any] = {"rosterRecord": record, "occupants": present}
    at_large: List[str] = []
    prefix = "loc:%s/" % (module or "").replace(" ", "_")
    from utils.roster_conversion import DEFAULT_REASON
    for occupant in (response.get("live_state") or {}).get("occupants") or []:
        if occupant.get("location") == place or not str(occupant.get("location", "")).startswith(prefix):
            continue
        # At large: fled, or departed for a stated reason. A conversion
        # departure with the default reason is an unknown, not a threat.
        gone = [e for e in occupant.get("tally") or []
                if e.get("outcome") == "fled"
                or (e.get("outcome") == "departed" and e.get("reason") != DEFAULT_REASON)]
        if gone:
            at_large.append("%s (%s) from %s: %s" % (
                occupant.get("name"), occupant.get("id"),
                str(occupant.get("location")).split("/", 1)[1],
                ", ".join("%d %s%s" % (e.get("count", 0), e.get("outcome"),
                                       " (%s)" % e["reason"] if e.get("reason") else "") for e in gone)))
    if at_large:
        out["atLarge"] = at_large
    return out


# DM story outcomes --------------------------------------------------------
#
# The DM declares what the story made of an occupant with a typed action by
# its ID (resolveOccupant, setOccupantAttitude, moveOccupant, returnOccupant);
# T067 owns the interpretation and T065 validates it. The host turns the
# action into one engine line and relays a refusal as a correction naming the
# present IDs, never as a stop. A party join or leave (updatePartyNPCs) keeps
# the person's occupant in step.

DM_ACTIONS = ("resolveOccupant", "setOccupantAttitude", "moveOccupant", "returnOccupant")
OUTCOMES = ("defeated", "fled", "surrendered", "departed", "joined", "died")
ATTITUDES = ("friendly", "indifferent", "hostile")
REASON_BYTES = 200


def _reason(text: Any) -> str:
    text = " ".join(str(text or "").split())
    while len(text.encode("utf-8")) > REASON_BYTES:
        text = text[:-1]
    return text.strip()


def _members(value: Any) -> Tuple[Optional[int], str]:
    """An optional member count: (n, "") or (None, problem)."""
    if value in (None, ""):
        return None, ""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None, "count must be a whole number of members"
    if n < 1:
        return None, "count must be at least 1"
    return n, ""


def count_line(occupant_id: str, size: int) -> str:
    """The engine line that counts an uncounted group. The engine refuses a
    size outside the authored range, and a resolve on an uncounted group."""
    from utils.roster_conversion import q
    return "count occupant %s as %d;" % (q(occupant_id), size)


def dm_action_line(action_type: str, parameters: Any, module: str) -> Tuple[str, str]:
    """The engine line for one typed DM action: (line, "") or ("", problem)."""
    from utils.roster_conversion import q
    p = parameters if isinstance(parameters, dict) else {}
    oid = str(p.get("occupantId") or "").strip()
    if not oid.startswith("occ:"):
        if action_type == "resolveOccupant":
            return "", ("occupantId must be an id from the location data's occupants list, or the id "
                        "on the rosterRecord line of a person recorded surrendered or defeated, copied whole")
        return "", "occupantId must be an id from the location data's occupants list"
    if action_type == "resolveOccupant":
        outcome = str(p.get("outcome") or "").strip().lower()
        if outcome not in OUTCOMES:
            return "", "outcome must be one of %s" % ", ".join(OUTCOMES)
        n, problem = _members(p.get("count"))
        if problem:
            return "", problem
        reason = _reason(p.get("reason"))
        if outcome == "departed" and not reason:
            return "", "a departed outcome needs a reason (why they left)"
        line = "resolve occupant %s as %s" % (q(oid), outcome)
        if n is not None:
            line += " by %d" % n
        if reason:
            line += " because %s" % q(reason)
        return line + ";", ""
    if action_type == "setOccupantAttitude":
        attitude = str(p.get("attitude") or "").strip().lower()
        if attitude not in ATTITUDES:
            return "", "attitude must be one of %s" % ", ".join(ATTITUDES)
        return "set occupant %s attitude %s;" % (q(oid), attitude), ""
    if action_type == "moveOccupant":
        location_id = str(p.get("locationId") or "").strip()
        if not location_id:
            return "", "locationId must be a location id of this module"
        return "move occupant %s to %s;" % (q(oid), q(place_id(module, location_id))), ""
    if action_type == "returnOccupant":
        outcome = str(p.get("outcome") or "").strip().lower()
        if outcome not in OUTCOMES:
            return "", "outcome must be one of %s" % ", ".join(OUTCOMES)
        if outcome == "died":
            # #1902: a recorded death stands; members who died never come back.
            return "", ("outcome died cannot be returned: a death stands, and returnOccupant brings "
                        "back only members who left (fled, departed, surrendered, defeated, joined). "
                        "Narrate the scene without bringing the dead back")
        if outcome == "departed":
            from utils.roster_conversion import declared_not_recruitable
            kept = declared_not_recruitable(module).get(oid)
            if kept:
                # #2127: the module declares this person never joins; their leaving stands.
                return "", ("%s left by their own choice and is not someone who joins the party; "
                            "that stands. Narrate the scene without bringing them back" % kept["name"])
        n, problem = _members(p.get("count"))
        if problem:
            return "", problem
        reason = _reason(p.get("reason"))
        line = "return occupant %s from %s" % (q(oid), outcome)
        if reason:
            line += " %s" % q(reason)
        if n is not None:
            line += " by %d" % n
        return line + ";", ""
    return "", "unknown occupant action %s" % action_type


# #1837: the outcomes code brings a person back from before the DM's action on
# them (an add by id, a resolve), so the DM names a person who yielded or was
# beaten in one action, by the id on their rosterRecord line.
RETURNABLE_OUTCOMES = ("surrendered", "defeated")


def returnable_entry(occupant: Any, place: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The one tally entry code returns first (#1837): a person with none
    left (count 0) and exactly one entry, of one member, recorded
    surrendered or defeated; at ``place`` when one is given. None otherwise."""
    if not isinstance(occupant, dict) or occupant.get("kind") != "person" or occupant.get("count") != 0:
        return None
    if place is not None and occupant.get("location") != place:
        return None
    tally = [e for e in occupant.get("tally") or [] if isinstance(e, dict)]
    if len(tally) != 1 or tally[0].get("outcome") not in RETURNABLE_OUTCOMES or tally[0].get("count") != 1:
        return None
    return tally[0]


# #2577: what may still become of a single creature that surrendered.
AFTER_SURRENDER = ("departed", "fled", "defeated", "died")


def _surrendered_alone(occupant: Any, place: str) -> Optional[Dict[str, Any]]:
    """The tally entry of a single creature recorded here as surrendered, and
    as nothing else; None for a group, a person or any other record."""
    if not isinstance(occupant, dict) or occupant.get("kind") != "creatures" or occupant.get("count") != 0 \
            or occupant.get("location") != place:
        return None
    tally = [e for e in occupant.get("tally") or [] if isinstance(e, dict)]
    return tally[0] if len(tally) == 1 and (tally[0].get("outcome"), tally[0].get("count")) == ("surrendered", 1) else None


# #2577: what may still become of a beaten creature: it is killed where it lies, or set free.
AFTER_DEFEAT = ("died", "departed")


def beaten_here(occupant: Any, place: str) -> List[Dict[str, Any]]:
    """The tally entries of a creature's members recorded beaten at this
    place, when none of it stands here. [] for a person, whose record is one
    member (``returnable_entry``), and where some still stand: an outcome
    then means those."""
    if not isinstance(occupant, dict) or occupant.get("kind") != "creatures" or occupant.get("count") != 0 \
            or occupant.get("location") != place:
        return []
    return [e for e in occupant.get("tally") or [] if isinstance(e, dict)
            and e.get("outcome") == "defeated" and type(e.get("count")) is int and e["count"] > 0]


def return_line(occupant_id: str, entry: Dict[str, Any], members: Optional[int] = None) -> str:
    """The engine line that brings back the member ``entry`` records, or this
    many of its members, under the entry's own reason (#1837)."""
    from utils.roster_conversion import q
    return "return occupant %s from %s%s%s;" % (
        q(occupant_id), entry["outcome"], " %s" % q(entry["reason"]) if entry.get("reason") else "",
        " by %d" % members if members is not None else "")


def _beaten_lines(occupant_id: str, beaten: List[Dict[str, Any]], members: Optional[int]) -> str:
    """The engine lines that bring back this many of the beaten, or all of
    them. A number above theirs brings all back: the engine then refuses the
    resolve behind it, and the whole request with it."""
    lines, left = "", sum(e["count"] for e in beaten) if members is None else members
    for entry in beaten:
        n = min(left, entry["count"])
        if n:
            lines += return_line(occupant_id, entry, n)
            left -= n
    return lines


@_visible_step("what_happened")
def wake_return(tracker: Dict[str, Any], name: Any, request_id: Optional[str], *,
                root: str = ".") -> Optional[str]:
    """#1875 (D-1875-1): a person outside the party whom a committed heal has
    just brought above 0 HP is back in the record. The person downed_at_place
    lists whose id stem is the name's slug (#1450), with a returnable record
    at the party's place, is returned by #1837's own line. Returns the line
    applied (or taken as applied), or None. A refusal or an unavailable
    engine is a warning: the sheet stays committed, and a later join or
    resolve still returns the person first."""
    from utils.roster_conversion import slug
    location_id = (tracker.get("worldConditions") or {}).get("currentLocationId") or ""
    if not location_id or not isinstance(name, str) or not name.strip():
        return None
    place = place_id(tracker.get("module") or "", location_id)
    persons, _marked = downed_at_place(tracker, root=root)
    found = [o for o in persons if id_stem(o) == slug(name)]
    if len(found) != 1:
        return None
    entry = returnable_entry(found[0], place)
    if entry is None:
        return None
    line = return_line(str(found[0].get("id")), entry)
    response = request(line, request_id, view=(place,), root=root)
    if response is None:
        warning("OCCUPANTS: %s not sent, the engine is unavailable (%s)" % (request_id, line),
                category="location_transitions")
        return None
    if response.get("ok"):
        info("OCCUPANTS: %s %s: %s" % (request_id, "already applied" if response.get("historical") else "applied",
                                        line), category="location_transitions")
        return line
    fault = response.get("fault") or {}
    if fault.get("code") in ("E_NO_CHANGE", "E_REQUEST_REUSE"):
        info("OCCUPANTS: %s %s; taken as applied (%s)" % (request_id, fault.get("code"), line),
             category="location_transitions")
        return line
    warning("OCCUPANTS: %s refused: %s (%s)" % (
        request_id, str(fault.get("message") or response.get("error") or "the engine refused it"), line),
        category="location_transitions")
    return None


def _resolved_as(occupant: Any, place: str, parameters: Any) -> bool:
    """The record already shows this resolve here (#1837): none left, and a
    tally entry with its outcome and reason, of as many members."""
    if not isinstance(occupant, dict) or occupant.get("kind") not in ("person", "creatures") \
            or occupant.get("count") != 0 or occupant.get("location") != place:
        return False
    p = parameters if isinstance(parameters, dict) else {}
    outcome, reason = str(p.get("outcome") or "").strip().lower(), _reason(p.get("reason"))
    return any(isinstance(e, dict) and e.get("outcome") == outcome and _reason(e.get("reason")) == reason
               and e.get("count", 1) >= (_members(p.get("count"))[0] or 1) for e in occupant.get("tally") or [])


def joined_in_name_only(occupant: Any, parameters: Any) -> bool:
    """A resolve as "joined" of a person who is here, or already with the
    party. It changes nothing: people join only through updatePartyNPCs, and
    whoever only offers help would vanish from their place. A creature's
    "joined" stands, since creatures join as someone new."""
    p = parameters if isinstance(parameters, dict) else {}
    return (isinstance(occupant, dict) and occupant.get("kind") == "person"
            and str(p.get("outcome") or "").strip().lower() == "joined"
            and (occupant.get("count") != 0 or joined_entry(occupant) is not None))


def _present_lines(here: Optional[Dict[str, Any]]) -> str:
    entries = present_roster(here or {})
    if not entries:
        return "none"
    return "; ".join("%s (%s, %s, %s)" % (e["id"], e["name"], e.get("count", "?"), e.get("attitude"))
                     for e in entries)


def _present_person_hp(occupant: Any, place: str, root: str) -> Optional[int]:
    """#1921: the sheet hit points of a present person occupant (kind person,
    at this place, a count above 0), read from the sheet its id's stem names
    (#1450), never from a display name. None when it is not a present
    person, the sheet cannot be read, or its hitPoints is not an int."""
    import json

    if not isinstance(occupant, dict) or occupant.get("kind") != "person" or occupant.get("location") != place:
        return None
    count = occupant.get("count")
    if not isinstance(count, int) or isinstance(count, bool) or count < 1:
        return None
    from utils.module_path_manager import character_sheet_path

    try:
        with open(os.path.join(root, character_sheet_path(id_stem(occupant))), "r", encoding="utf-8") as handle:
            hp = json.load(handle).get("hitPoints")
    except (OSError, ValueError, AttributeError):
        return None
    return hp if isinstance(hp, int) and not isinstance(hp, bool) else None


# #1921 (D-1921-2, form A): a died resolve on a present person above 0 HP is
# refused; the correction keys its exits on the player's last action.
ALIVE_PROBLEM = '%s (occupantId "%s") is present at %d HP, so their death is not a story outcome yet'
ALIVE_ENDING = (
    "Answer the player's last action again; the player's choice stands, and their character does what the "
    "player said. If the player's last action aims a spell or weapon at them, send createEncounter with them "
    "in npcs and \"%s\" in occupantIds, the attack as openingAction (openingActionSource "
    "\"latest_player_message\"), and narration \"\" with no attack roll, hit or damage before the fight. "
    "Only if they die from something no one in the party does (a fall, a poison, someone outside the party), "
    "first send an updateCharacterInfo on them that brings their hitPoints to 0, then this resolveOccupant. "
    "Otherwise they are alive: do not narrate their death."
)


def correction(action_type: str, problem: str, here: Optional[Dict[str, Any]], *,
               recorded: Optional[str] = None, ending: Optional[str] = None) -> str:
    """The message that sends a refused occupant action back to the DM.
    ``recorded`` (#1837) is the rosterRecord line of the person the action
    named, shown in place of the present list: they are not present.
    ``ending`` (#1921) replaces the generic last clause."""
    listing = ("Recorded at this location: %s" % recorded if recorded is not None
               else "Present occupants at this location: %s" % _present_lines(here))
    if recorded is None and action_type == "resolveOccupant":
        # #1876: a person recorded surrendered or defeated is not present;
        # a resolve names them by the id on their record line.
        people = [_record_line(o) for o in list((here or {}).get("resolved") or [])
                  + list((here or {}).get("present") or []) if returnable_entry(o) is not None]
        if people:
            listing += "; recorded here (resolve by this id): %s" % "; ".join(people)
    tail = ("; issue the action again with an id and values from this list, or narrate the outcome "
            "without it." if ending is None else ". " + ending)
    return (
        "Occupant Error: %s was refused: %s. Nothing changed in the roster record. "
        "%s. Later actions from this response have not "
        "executed. Do not repeat earlier completed actions%s"
        % (action_type, problem, listing, tail)
    )


def _here(root: str, place: str) -> Optional[Dict[str, Any]]:
    views = view([place], root=root)
    return views[0] if views else None


def _kept_elsewhere(live, occupant_id: str, module: str, location_id: str, root: str) -> Tuple[str, bool]:
    """(the id the engine has, whether they still stand at another place) for a person whom the
    author places here too: the engine keeps them once, at their home (roster_conversion.declared_homes),
    so the story may call them by that id or by the one that this place would give."""
    from utils.quest_record import declared_people

    module = (module or "").replace(" ", "_")
    here = {"occ:%s/%s/%s" % (module, room, name): home
            for (room, name), home in declared_people(module, root=root).items() if room == location_id}
    known = occupant_id if world_occupant(live, occupant_id) else here.get(occupant_id, occupant_id)
    person = world_occupant(live, known) if known in here.values() else None
    return known, bool(person) and person.get("count") != 0 and person.get("location") != place_id(module, location_id)


# #1953: the refusal of a return from defeated on a creature group.
BEATEN_RETURN_PROBLEM = "%s is a creature group, and members recorded defeated stay beaten and are not brought back"


def _beaten_return_ending(group: Dict[str, Any]) -> str:
    left = ", ".join("%d %s" % (entry.get("count", 0), entry.get("outcome"))
                     for entry in group.get("tally") or [] if entry.get("outcome") in ALIVE_OUTCOMES)
    if left:
        return ("Only the members it records as left alive can come back (%s): send returnOccupant on this id "
                "with that outcome and the count beside it, or narrate the scene without bringing the beaten "
                "back." % left)
    return "None of it left alive; narrate the scene without bringing the beaten back."


@_visible_step("what_happened")
def apply_dm_action(action_type: str, parameters: Any, request_id: str, module: str,
                    location_id: str, *, root: str = ".",
                    companion_ids: frozenset = frozenset()) -> Dict[str, Any]:
    """Send one typed DM action to the engine. Returns {"ok": bool,
    "correction": text or None}: a refusal comes back as a correction for
    the DM; an unavailable engine is logged and the turn goes on.
    `companion_ids` are the occupant ids the party roster carries (read by
    the caller): a move or return of one of them is refused, since a
    companion leaves the party only through updatePartyNPCs."""
    if action_type == "resolveOccupant" and isinstance(parameters, dict) and "resolutionMethod" in parameters:
        from core.nql.event_xp import INVALID

        return {"ok": False, "correction": INVALID}
    place = place_id(module, location_id)
    try:
        from utils.roster_conversion import q

        line, problem = dm_action_line(action_type, parameters, module)
        if problem:
            return {"ok": False, "correction": correction(action_type, problem, _here(root, place))}
        oid = str((parameters or {}).get("occupantId") or "").strip()
        if action_type in ("moveOccupant", "returnOccupant") and oid in companion_ids:
            return {"ok": False, "correction": correction(
                action_type,
                "%s is a party companion. To part ways, use updatePartyNPCs remove. If they "
                "travel with the party but are not shown as joined, add them again by this id" % oid,
                _here(root, place))}
        if action_type == "returnOccupant" and str(
                (parameters if isinstance(parameters, dict) else {}).get("outcome") or "").strip().lower() == "defeated":
            # #1953: a creature group's members recorded defeated stay beaten;
            # a return would revive them past B's refusal. Persons as before.
            current = request(view=(place,), root=root)
            group = world_occupant((current or {}).get("live_state"), oid) if current and current.get("ok") else None
            if isinstance(group, dict) and group.get("kind") == "creatures":
                return {"ok": False, "correction": correction(
                    action_type, BEATEN_RETURN_PROBLEM % oid, None, recorded=_record_line(group),
                    ending=_beaten_return_ending(group))}
        recorded = occupant = None
        if action_type == "resolveOccupant":
            # #1837: a person recorded here as one who yielded or was beaten
            # is not present; code brings them back first, under the entry's
            # own reason, then the DM's resolve: one request. A join goes
            # through updatePartyNPCs; they are one member.
            current = request(view=(place,), root=root)
            occupant, bring = None, ""
            if current and current.get("ok"):
                known, away = _kept_elsewhere(current.get("live_state"), oid, module, location_id, root)
                if known != oid:
                    oid, parameters = known, {**parameters, "occupantId": known}
                    line = dm_action_line(action_type, parameters, module)[0]
                occupant = world_occupant(current.get("live_state"), oid)
                if away:  # the party met them here: here it is recorded, as after a fight or a join
                    bring = "move occupant %s to %s;" % (q(oid), q(place))
                    occupant = {**occupant, "location": place}
            entry = returnable_entry(occupant, place)
            if joined_in_name_only(occupant, parameters):
                info("OCCUPANTS: %s: %s as joined changes nothing; a person joins only through updatePartyNPCs"
                     % (request_id, oid), category="location_transitions")
                return {"ok": True, "correction": None}
            outcome = str((parameters if isinstance(parameters, dict) else {}).get("outcome") or "").strip().lower()
            if entry is None and outcome in AFTER_SURRENDER:
                # #2577: so does a single creature that surrendered and now leaves.
                entry = _surrendered_alone(occupant, place)
            # Members of a creature that lie beaten here may be killed or set
            # free: they come back and go in this one request, so none of them
            # ever stands here again (#1953).
            beaten = beaten_here(occupant, place) if outcome in AFTER_DEFEAT else []
            if entry is None and outcome == "died":
                # #1921: a present person above 0 HP is not killed by a story
                # outcome; by id and sheet only, failing open.
                hp = _present_person_hp(occupant, place, root)
                if hp is not None and hp > 0:
                    return {"ok": False, "correction": correction(
                        action_type, ALIVE_PROBLEM % (occupant.get("name"), oid, hp),
                        (current.get("locations") or [None])[0], ending=ALIVE_ENDING % oid)}
            if entry is not None:
                recorded = "%s [%s]: %s" % (occupant.get("name"), oid, _tally_text(occupant))
                p = parameters if isinstance(parameters, dict) else {}
                if str(p.get("outcome") or "").strip().lower() == "joined":
                    return {"ok": False, "correction": correction(action_type, (
                        "%s is not present; they join the party only through updatePartyNPCs add with "
                        "this id (the engine brings them back first)" % oid), None, recorded=recorded)}
                if _members(p.get("count"))[0] not in (None, 1):
                    return {"ok": False, "correction": correction(action_type, (
                        "%s is one person, not present; resolve this id with no count (the engine "
                        "brings them back first)" % oid), None, recorded=recorded)}
                line = return_line(oid, entry) + line
            elif beaten:
                recorded = "%s [%s]: %s" % (occupant.get("name"), oid, _tally_text(occupant))
                line = _beaten_lines(oid, beaten, _members(parameters.get("count"))[0]) + line
            elif (isinstance(occupant, dict) and occupant.get("kind") == "creatures" and occupant.get("location") == place
                    and "count" not in occupant and isinstance(occupant.get("range"), dict)):
                # Counted first: as the least authored, but never as fewer than the DM's number that goes.
                line = count_line(oid, max(_members(parameters.get("count"))[0] or 0, occupant["range"]["min"])) + line
            line = bring + line
        if action_type == "moveOccupant":
            current = request(view=(place,), root=root)
            if not current or not current.get("ok"):
                return {"ok": False, "correction": None}
            target = place_id(module, str((parameters or {}).get("locationId") or "").strip())
            if target not in ((current.get("live_state") or {}).get("places") or []):
                here = (current.get("locations") or [None])[0]
                return {"ok": False, "correction": correction(
                    action_type, "locationId %s is not a location of this module"
                    % (parameters or {}).get("locationId"), here)}
        response = request(line, request_id, view=(place,), root=root)
        if response is None:
            return {"ok": False, "correction": None}
        if response.get("ok"):
            if response.get("historical"):
                debug("OCCUPANTS: %s already applied" % request_id, category="location_transitions")
            else:
                info("OCCUPANTS: %s applied: %s" % (request_id, line), category="location_transitions")
            return {"ok": True, "correction": None}
        fault = response.get("fault") or {}
        if fault.get("code") == "E_NO_CHANGE":
            info("OCCUPANTS: %s changes nothing (%s); taken as applied" % (request_id, line),
                 category="location_transitions")
            return {"ok": True, "correction": None}
        if fault.get("code") == "E_REQUEST_REUSE" and _resolved_as(occupant, place, parameters):
            # #1837: a retried turn's resolve that returned somebody first was
            # sent with its return; the record already shows it.
            info("OCCUPANTS: %s already applied with its return (%s)" % (request_id, line),
                 category="location_transitions")
            return {"ok": True, "correction": None}
        problem = str(fault.get("message") or response.get("error") or "the engine refused it")
        if action_type == "moveOccupant" and world_occupant(current.get("live_state"), oid) is None and _parts(oid):
            alike = [o["id"] for o in (current.get("live_state") or {}).get("occupants") or []
                     if o.get("count") != 0 and _parts(o.get("id"))[::2] == _parts(oid)[::2]]
            if alike:
                problem += "; the ids on record with that last part: %s" % ", ".join(alike)
        warning("OCCUPANTS: %s refused: %s (%s)" % (request_id, problem, line),
                category="location_transitions")
        if recorded is not None:
            return {"ok": False, "correction": correction(action_type, problem, None, recorded=recorded)}
        return {"ok": False, "correction": correction(action_type, problem, _here(root, place))}
    except _interrupts():
        raise
    except Exception as exc:  # fail forward
        warning("OCCUPANTS: %s skipped (%s)" % (action_type, exc), category="location_transitions")
        return {"ok": False, "correction": None}


def _person_matches(occupant: Dict[str, Any], want: str) -> bool:
    from utils.roster_conversion import slug
    if occupant.get("kind") != "person":
        return False
    names = [occupant.get("name")] + list(occupant.get("aliases") or [])
    return any(slug(n) == want for n in names if n)


def settle_person(live: Dict[str, Any], module: str, place: str, npc_name: str) -> Optional[Dict[str, Any]]:
    """The present person occupant a name settles on: by slug equality with
    its name or an alias, at this place first, else the module's only one."""
    from utils.roster_conversion import slug
    want = slug(npc_name)
    prefix = "loc:%s/" % (module or "").replace(" ", "_")
    present = [o for o in live.get("occupants") or []
               if o.get("count") != 0 and str(o.get("location") or "").startswith(prefix)
               and _person_matches(o, want)]
    here = [o for o in present if o.get("location") == place]
    if here:
        return here[0]
    if len(present) == 1:
        return present[0]
    return None


def recorded_ids(actions: Any, module: str, location_id: str, *, root: str = ".") -> Dict[str, str]:
    """{id as a reply writes it: id on record} for each person of this reply whose id no record has (#2577). An id
    keeps the place where somebody was first recorded, so away from home it is easily written with another place.
    The one person with the same last part who stands at the party's place is meant; for a move, else the only one
    in this adventure. Ids are compared by their typed parts alone. An id on record is always left as it is, and so
    is one that could mean two, or a creature: the caller's own check refuses it."""
    module = (module or "").replace(" ", "_")
    named = [(oid, action.get("action") == "moveOccupant") for action, _, _, oid in _named_ids(actions)
             if _parts(oid)[:1] == [module]]
    if not named:
        return {}
    from utils.quest_record import declared_people

    world = [o for o in (party_world(module, location_id, create=False, root=root) or {}).get("occupants") or []
             if isinstance(o, dict)]
    known, place = {o.get("id") for o in world}, place_id(module, location_id)
    found: Dict[str, str] = {}
    for oid, moves in named:
        if oid in known:
            continue
        _, room, tail = _parts(oid)
        alike = [o for o in world if _parts(o.get("id"))[::2] == [module, tail]]
        meant = [o for o in alike if o.get("location") == place] or (alike if moves else [])
        home = declared_people(module, root=root).get((room, tail))
        if (len(meant) == 1 and meant[0].get("kind") == "person" and meant[0].get("count") != 0
                and home in (None, meant[0]["id"])):
            found[oid] = meant[0]["id"]
    return found


def with_ids(actions: Any, ids: Dict[str, str], *, only: Optional[str] = None) -> None:
    """Write these ids into the rows in place; with ``only``, into the rows of that action alone."""
    for action, holder, key, oid in _named_ids(actions):
        if oid in ids and only in (None, action.get("action")):
            holder[key] = ids[oid]


def _parts(occupant_id: Any) -> List[str]:
    """[module, place, last part] of an occupant id, or []."""
    parts = occupant_id[4:].split("/") if isinstance(occupant_id, str) and occupant_id.startswith("occ:") else []
    return parts if len(parts) == 3 and all(parts) else []


def _named_ids(actions: Any) -> List[Tuple[Dict[str, Any], Dict[str, Any], str, str]]:
    """(row, where it stands, its key, the id) for each typed occupant id of a reply's rows."""
    rows = []
    for action in actions if isinstance(actions, list) else []:
        parameters = action.get("parameters") if isinstance(action, dict) else None
        if not isinstance(parameters, dict):
            continue
        slots = parameters.get("occupantIds")
        for holder, keys in ((parameters, ["occupantId"]), (slots, list(slots) if isinstance(slots, dict) else [])):
            rows += [(action, holder, key, holder[key].strip()) for key in keys if isinstance(holder.get(key), str)]
    return rows


def is_fallback_id(occupant_id: str) -> bool:
    """An id a party add built while no world could be read: its last part
    ends with the typed suffix -c<8 hex>i<index> (a turn's or a checkpoint's
    hex and the action index). No authored record carries such an id."""
    tail = str(occupant_id or "").rsplit("/", 1)[-1].rpartition("-")[2]
    return (len(tail) > 10 and tail[0] == "c" and tail[9] == "i"
            and all(c in "0123456789abcdef" for c in tail[1:9]) and tail[10:].isdigit())


def person_identity(module: str, occupant_id: str, *, root: str = ".") -> Optional[Dict[str, Any]]:
    """The authored record of the person an occupant id names, for the NPC
    builder (#534): {"name", "description", "attitude"} from the npcs entry
    at the location the id was authored at (its own location segment), as
    written. None for a fallback id, when the document holds no such person
    or no authored entry matches, or there is no document or engine; a
    reader, so the document is never created."""
    try:
        module = (module or "").replace(" ", "_")
        oid = str(occupant_id or "")
        prefix = "occ:%s/" % module
        if not oid.startswith(prefix) or is_fallback_id(oid):
            return None
        home = oid[len(prefix):].split("/", 1)[0]
        live = party_world(module, home, create=False, root=root) or {}
        person = next((o for o in live.get("occupants") or [] if o.get("id") == oid), None)
        if person is None or person.get("kind") != "person":
            return None
        authored = _authored_entry(_authored(root).get(module, {}).get(home), oid)
        if not authored:
            return None
        identity = {key: authored[key] for key in ("name", "description", "attitude")
                    if isinstance(authored.get(key), str) and authored[key].strip()}
        return identity or None
    except Exception as exc:  # fail forward: the NPC is built without it
        from core.managers.campaign_manager import pass_visible_wait_interrupt

        pass_visible_wait_interrupt(exc)
        warning("OCCUPANTS: authored record for %s unavailable (%s)" % (occupant_id, exc),
                category="location_transitions")
        return None


# Party companions ---------------------------------------------------------
#
# A companion's roster entry carries the occupant id of its person
# (partyNPCs[].occupantId). The party change is planned by id in
# core/ai/action_handler.py on the world read below; this module only
# answers the typed reads and sends the planned lines.

def party_world(module: str, location_id: str, *, create: bool = True,
                root: str = ".", busy_raises: Optional[type] = None) -> Optional[Dict[str, Any]]:
    """The document a party change is planned on (occupants with id, kind,
    location, count and tally): the engine's answer, else live_state.json
    as it stands when the engine is unavailable, else None. With
    create=False a missing document is never made. With ``busy_raises`` the
    read is bounded (S8 R7) and a fence busy past the bound raises it; the
    file on disk is not used in its place."""
    try:
        response = request(view=(place_id(module, location_id),), root=root, create=create,
                           bounded=busy_raises is not None, busy_raises=busy_raises)
        if response and response.get("ok") and isinstance(response.get("live_state"), dict):
            return response["live_state"]
    except Exception as exc:  # fail forward: the file on disk, or nothing
        from core.managers.campaign_manager import pass_visible_wait_interrupt

        pass_visible_wait_interrupt(exc)
        if busy_raises is not None and isinstance(exc, busy_raises):
            raise
        warning("OCCUPANTS: the party world read failed (%s)" % exc, category="location_transitions")
    return _load(root)


def world_occupant(world: Optional[Dict[str, Any]], occupant_id: str) -> Optional[Dict[str, Any]]:
    """The occupant record this id names in the document, or None."""
    for occupant in (world or {}).get("occupants") or []:
        if isinstance(occupant, dict) and occupant.get("id") == occupant_id:
            return occupant
    return None


def joined_entry(occupant: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The occupant's "joined" tally entry, or None."""
    return next((e for e in occupant.get("tally") or []
                 if isinstance(e, dict) and e.get("outcome") == "joined"), None)


def party_orphans(world: Optional[Dict[str, Any]], module: str,
                  carried: Any) -> List[Dict[str, Any]]:
    """Joined people of this module that no roster row carries, by id: the
    world's joined tally minus the roster's ids."""
    prefix = "loc:%s/" % (module or "").replace(" ", "_")
    carried = set(carried or ())
    return [o for o in (world or {}).get("occupants") or []
            if isinstance(o, dict) and o.get("kind") == "person"
            and str(o.get("location") or "").startswith(prefix)
            and joined_entry(o) is not None and o.get("id") not in carried]


def party_change(engine_lines: List[str], request_id: str, *, reason: Any = None,
                 root: str = ".") -> Optional[Dict[str, Any]]:
    """Send the engine lines a party change was planned with (join, leave,
    a re-join of a companion whose person was left behind). Nothing is
    resolved here. A refusal or an unavailable engine is logged and never
    undoes the roster change."""
    if not engine_lines:
        return None
    text = "\n".join(engine_lines)
    why = _reason(reason)
    label = "%s (party change%s)" % (request_id, ": %s" % why if why else "")
    try:
        response = request(text, request_id, root=root)
        if response is None:
            return None
        if response.get("ok"):
            info("OCCUPANTS: %s: %s" % (label, text.replace("\n", " ")), category="location_transitions")
        else:
            warning("OCCUPANTS: %s refused: %s (%s)" % (label, response.get("error"), text.replace("\n", " ")),
                    category="location_transitions")
        return response
    except Exception as exc:  # fail forward
        from core.managers.campaign_manager import pass_visible_wait_interrupt

        pass_visible_wait_interrupt(exc)
        warning("OCCUPANTS: %s skipped (%s)" % (label, exc), category="location_transitions")
        return None


@_visible_step("what_happened")
def legacy_move(parameters: Any, module: str, location_id: str, *, root: str = ".") -> Dict[str, Any]:
    """The retired moveBackgroundNPC action: forwarded to moveOccupant when
    it names an occupant (by id, or a present person by name) and a
    destination, else answered with a correction that lists the ids."""
    p = parameters if isinstance(parameters, dict) else {}
    place = place_id(module, location_id)
    try:
        current = request(view=(place,), root=root)
        here = (current.get("locations") or [None])[0] if current and current.get("ok") else None
        live = (current or {}).get("live_state") or {}
        oid = str(p.get("occupantId") or "").strip()
        if not oid and p.get("npcName"):
            person = settle_person(live, module, place, str(p.get("npcName")))
            oid = person["id"] if person else ""
        destination = str(p.get("locationId") or p.get("newLocation") or "").strip()
        if oid and destination:
            return {"forward": {"occupantId": oid, "locationId": destination}, "correction": None}
        problem = ("it is retired; say what became of the occupant with resolveOccupant "
                   "(occupantId, outcome, reason), setOccupantAttitude (occupantId, attitude) or "
                   "moveOccupant (occupantId, locationId)")
        if p.get("npcName") and not oid:
            problem = "no present occupant here is named %s; %s" % (p.get("npcName"), problem)
        return {"forward": None, "correction": correction("moveBackgroundNPC", problem, here)}
    except _interrupts():
        raise
    except Exception as exc:  # fail forward
        warning("OCCUPANTS: moveBackgroundNPC forwarding skipped (%s)" % exc, category="location_transitions")
        return {"forward": None, "correction": None}


# Travel receipts (P4-g) ----------------------------------------------------
#
# An occupant action staged behind transitionLocation rides the travel
# checkpoint like the other siblings: prepared before movement, applied in
# order after arrival, replay-safe by its request id. Only an escort is
# travel-owned: a moveOccupant of an occupant present at the origin to the
# committed destination. Anything else is recorded as refused with its
# reason and never applied. A roster is never a reason to stop travel.

TRAVEL_FAMILIES = ("moveOccupant", "resolveOccupant", "setOccupantAttitude", "returnOccupant")


def prepare_travel_action(action_type: str, parameters: Any, request_id: str, module: str,
                          origin_location_id: str, destination_location_id: str, *,
                          root: str = ".") -> Dict[str, Any]:
    """The receipt for one occupant action staged behind a within-module
    travel: status "staged" (an escort, applied after arrival) or "refused"
    (reason recorded, nothing applied)."""
    p = parameters if isinstance(parameters, dict) else {}
    receipt: Dict[str, Any] = {
        "kind": action_type,
        "status": "refused",
        "reason": None,
        "request_id": request_id,
        "occupant_id": str(p.get("occupantId") or "").strip(),
        "occupant_name": None,
        "origin_location_id": origin_location_id,
        "destination_location_id": destination_location_id,
        "line": None,
        "escort": False,
    }
    try:
        if action_type != "moveOccupant":
            receipt["reason"] = ("%s is not travel-owned; a travel turn carries only an escort "
                                 "(moveOccupant to the destination)" % action_type)
            return receipt
        line, problem, present = _escort(p, module, origin_location_id, destination_location_id, root)
        receipt["line"] = line or None
        if problem:
            receipt["reason"] = problem
            return receipt
        if present is not None:
            receipt["occupant_name"] = present.get("name")
        receipt["status"] = "staged"
        receipt["escort"] = True
        return receipt
    except Exception as exc:  # fail forward
        warning("OCCUPANTS: travel %s skipped (%s)" % (action_type, exc), category="location_transitions")
        receipt["reason"] = "could not be prepared (%s)" % exc
        return receipt


def _escort(parameters: Any, module: str, origin_location_id: str, destination_location_id: str,
            root: str) -> Tuple[str, str, Optional[Dict[str, Any]]]:
    """#1841: the one check of a travel escort, shared by the review
    (escort_problem) and the travel receipt: (line, problem, present). `line`
    is the engine line once the action is well formed and goes to the
    destination; `problem` is why the escort cannot come along ("" when it
    can, or when the engine is unavailable and the apply decides); `present`
    is the occupant's roster entry when the engine answered."""
    p = parameters if isinstance(parameters, dict) else {}
    line, problem = dm_action_line("moveOccupant", p, module)
    if problem:
        return "", problem, None
    target = str(p.get("locationId") or "").strip()
    if target != str(destination_location_id or "").strip():
        return "", ("moveOccupant to %s is not the travel destination %s"
                    % (target, destination_location_id)), None
    here = _here(root, place_id(module, origin_location_id))
    if here is None:
        # The engine is unavailable now; the apply decides.
        return line, "", None
    oid = str(p.get("occupantId") or "").strip()
    present = next((o for o in present_roster(here) if o.get("id") == oid), None)
    if present is None:
        return line, ("%s is not present at %s; present: %s"
                      % (oid, origin_location_id, _present_lines(here))), None
    return line, "", present


def escort_problem(parameters: Any, module: str, origin_location_id: str,
                   destination_location_id: str, *, root: str = ".") -> Optional[str]:
    """#1841: why this travel escort cannot come along, or None (it can, or
    the engine is unavailable and the apply decides). The review asks before
    T065, so the DM can correct the id in the same turn."""
    return _escort(parameters, module, origin_location_id, destination_location_id, root)[1] or None


def apply_travel_receipt(receipt: Dict[str, Any], module: str, *, root: str = ".") -> str:
    """Apply a staged travel receipt after arrival: "committed" (applied, or
    already on record under the same request id), "refused" (the engine said
    no; the reason is kept) or "attempted_unavailable" (no engine). The
    receipt is updated in place; the caller writes the checkpoint."""
    if receipt.get("status") in ("committed", "refused", "attempted_unavailable"):
        return str(receipt["status"])
    line = receipt.get("line")
    request_id = str(receipt.get("request_id") or "")
    if not line or not request_id:
        receipt["status"] = "refused"
        receipt["reason"] = receipt.get("reason") or "no engine line was prepared"
        return "refused"
    place = place_id(module, str(receipt.get("origin_location_id") or ""))
    try:
        response = request(line, request_id, view=(place,), root=root)
    except Exception as exc:  # fail forward
        from core.managers.campaign_manager import pass_visible_wait_interrupt

        pass_visible_wait_interrupt(exc)
        warning("OCCUPANTS: travel %s skipped (%s)" % (receipt.get("kind"), exc), category="location_transitions")
        response = None
    if response is None:
        receipt["status"] = "attempted_unavailable"
        info("OCCUPANTS: travel %s %s not applied: engine unavailable" % (receipt.get("kind"), request_id),
             category="location_transitions")
        return "attempted_unavailable"
    fault = response.get("fault") or {}
    if response.get("ok") or fault.get("code") == "E_NO_CHANGE":
        receipt["status"] = "committed"
        info("OCCUPANTS: travel %s %s: %s" % (receipt.get("kind"), request_id, line), category="location_transitions")
        return "committed"
    receipt["status"] = "refused"
    receipt["reason"] = str(fault.get("message") or response.get("error") or "the engine refused it")
    warning("OCCUPANTS: travel %s %s refused: %s (%s)" % (receipt.get("kind"), request_id, receipt["reason"], line),
            category="location_transitions")
    return "refused"


# Readers on the view ------------------------------------------------------
#
# From P4-f on, nothing reads a location's authored `monsters`/`npcs` lists
# for state: who is at a place comes from the engine's locations view. The
# authored entry is joined to a present occupant by its id (the slug the
# seeding gave it) only for its description text.

_ROSTER_CACHE: Dict[Tuple[str, str], Tuple[Any, Dict[str, Dict[str, Any]]]] = {}
_AUTHORED_CACHE: Dict[str, Tuple[Tuple[str, ...], Dict[str, Dict[str, Dict[str, Any]]]]] = {}


def _stamp(root: str):
    try:
        st = os.stat(document_path(root))
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _authored(root: str) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """{module: {location_id: authored location}} from the masters (the
    played file when a master is missing), read once per set of modules."""
    from utils import roster_conversion
    # The world's modules; _world already notes an unreadable registry.
    modules = tuple(roster_conversion.world_modules(root))
    hit = _AUTHORED_CACHE.get(os.path.abspath(root))
    if hit and hit[0] == modules:
        return hit[1]
    game = roster_conversion.Game(root, list(modules))
    out: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for module in modules:
        out[module] = {}
        for loc_id, (_, loc) in game.played[module].items():
            out[module][loc_id] = loc
        for loc_id, (_, loc) in game.masters[module].items():
            out[module][loc_id] = loc
    _AUTHORED_CACHE[os.path.abspath(root)] = (modules, out)
    return out


def _authored_entry(location: Optional[Dict[str, Any]], occupant_id: str) -> Optional[Dict[str, Any]]:
    """The authored monsters/npcs entry an occupant id names: the slug at the
    end of the id (with -N for the Nth repeat at the place), by value."""
    if not isinstance(location, dict) or not occupant_id:
        return None
    from utils.roster_conversion import slug
    import re
    tail = occupant_id.rsplit("/", 1)[-1]
    m = re.match(r"^(.*?)(?:-(\d+))?$", tail)
    want, nth = m.group(1), int(m.group(2) or 1)
    seen = 0
    for field in ("monsters", "npcs"):
        for entry in location.get(field) or []:
            if isinstance(entry, dict) and slug(entry.get("name") or "") == want:
                seen += 1
                if seen == nth:
                    return entry
    return None


def authored_person(module: str, location_id: str, occupant_id: str, *, root: str = ".") -> bool:
    """#1837: whether the area data marks this occupant a person (``"person":
    true`` on its authored entry), found by its id, never by a name. A
    creature so marked falls unconscious at 0 HP, as a person does."""
    location = _authored(root).get((module or "").replace(" ", "_"), {}).get(location_id)
    entry = _authored_entry(location, occupant_id)
    return isinstance(entry, dict) and entry.get("person") is True


def describe(present: List[Dict[str, Any]], module: str, location_id: str, *, root: str = ".") -> None:
    """Attach the authored description (and disposition text) to each present
    occupant entry in place, when its authored entry exists."""
    try:
        location = _authored(root).get((module or "").replace(" ", "_"), {}).get(location_id)
    except Exception:
        location = None
    for entry in present:
        authored = _authored_entry(location, str(entry.get("id") or ""))
        if not authored:
            continue
        for key in ("description", "disposition", "role"):
            if isinstance(authored.get(key), str) and authored[key].strip():
                entry[key] = authored[key]
        if isinstance(authored.get("attitude"), str) and authored["attitude"].strip() \
                and authored["attitude"].strip().lower() not in ATTITUDES:
            entry["attitudeText"] = authored["attitude"]


def record_lines(place_view: Dict[str, Any]) -> List[str]:
    """One line per group with a tally at the place (resolved or partly)."""
    return [_record_line(occupant)
            for occupant in list(place_view.get("resolved") or []) + list(place_view.get("present") or [])
            if occupant.get("tally")]


def place_summary(place_view: Dict[str, Any], module: str, location_id: str, *, root: str = ".") -> Dict[str, Any]:
    present = present_roster(place_view)
    describe(present, module, location_id, root=root)
    return {
        "present": present,
        "people": [e["name"] for e in present if e.get("kind") == "person"],
        "hostile": any(e.get("kind") == "creatures" and e.get("attitude") == "hostile" for e in present),
        "hostiles": [e["name"] for e in present if e.get("kind") == "creatures" and e.get("attitude") == "hostile"],
        "rosterRecord": record_lines(place_view),
    }


# In module_declaration.json: [{"locationId": place id, "occupants": the ends of their ids, in the order to name them}]
PLAIN_SIGHT = "plainSight"


def in_plain_sight(present: List[Dict[str, Any]], module: str, location_id: str, *, root: str = ".") -> List[str]:
    """The names of the enemies the author lets the party see on arriving: only who is
    still here and hostile. No mark, or one that cannot be read, names nobody."""
    from utils.completed_scenes import authored_field

    module = (module or "").replace(" ", "_")
    try:
        ids = ["occ:%s/%s/%s" % (module, location_id, key)
               for row in authored_field(root, module, PLAIN_SIGHT) or [] if row["locationId"] == location_id
               for key in row["occupants"]]
        foes = {o["id"]: o["name"] for o in present
                if o.get("attitude") == "hostile" and o.get("count") != 0} if ids else {}
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RuntimeError):
        return []
    return [foes[ident] for ident in ids if ident in foes]


def module_roster(module: str, *, root: str = ".",
                  busy_raises: Optional[type] = None) -> Optional[Dict[str, Dict[str, Any]]]:
    """Every place of the module from one engine call: {location_id:
    {present, people, hostile, hostiles, rosterRecord}}. Cached until the
    document changes. None when the engine is unavailable or no document
    exists yet (a reader never creates it; callers then fall back to the
    authored lists). S8 R7: with ``busy_raises`` the engine call waits at
    most the fail-fast bound and raises that class when the transition fence
    stays busy (never None for that)."""
    module = (module or "").replace(" ", "_")
    key = (os.path.abspath(root), module)
    stamp = _stamp(root)
    hit = _ROSTER_CACHE.get(key)
    if hit and stamp is not None and hit[0] == stamp:
        return hit[1]
    try:
        _, places, _ = _world(root)
        prefix = "loc:%s/" % module
        mine = [p[0] if isinstance(p, tuple) else p for p in places]
        mine = [p for p in mine if str(p).startswith(prefix)]
        if not mine:
            return None
        response = request(view=tuple(mine), root=root, create=False,
                           bounded=busy_raises is not None, busy_raises=busy_raises)
        if not response or not response.get("ok"):
            return None
        out: Dict[str, Dict[str, Any]] = {}
        for v in response.get("locations") or []:
            place = str((v.get("location") or {}).get("id") or "")
            if "/" not in place:
                continue
            loc_id = place.split("/", 1)[1]
            out[loc_id] = place_summary(v, module, loc_id, root=root)
        _ROSTER_CACHE[key] = (_stamp(root), out)
        return out
    except Exception as exc:  # fail forward
        from core.managers.campaign_manager import pass_visible_wait_interrupt

        pass_visible_wait_interrupt(exc)
        if busy_raises is not None and isinstance(exc, busy_raises):
            raise
        warning("OCCUPANTS: module roster for %s unavailable (%s)" % (module, exc),
                category="location_transitions")
        return None


def place_roster(module: str, location_id: str, *, root: str = ".") -> Optional[Dict[str, Any]]:
    roster = module_roster(module, root=root)
    if roster is None:
        return None
    return roster.get(location_id) or {"present": [], "people": [], "hostile": False, "hostiles": [], "rosterRecord": []}
