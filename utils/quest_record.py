# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
"""Quests in the rules engine: the module plot's status record.

The engine (bin/firelight-apply, Firelight docs/QUESTS.md) keeps each quest's status and
a log of what happened to it, inside the same live_state document that holds
the occupants (core/nql/occupants.py). The host declares every plot point and
side quest of every installed module on every call, from the authored plot
(modules/<M>/module_plot_BU.json), and changes a quest only with typed
actions the DM emits as ``updatePlot``. module_plot.json is authored content
after the switch: play never writes it again.

Four parts:

- the declarations and the one-time conversion of a played plot, a port of
  the engine's internal reference converter (not part of the public release;
  see Firelight docs/QUESTS.md): same function names, same decisions, so the
  reference evidence compares line for line;
- the DM action: ``update_line`` maps updatePlot to one engine line, and
  ``apply_update`` sends it with the occupant ladder; a refusal goes back to
  the DM as a "Quest Error" correction;
- travel: ``prepare_travel_update`` / ``apply_travel_receipt`` stage an
  updatePlot behind a within-module travel (P4-g's pass-through);
- the reader adapter: ``module_plot(module)`` returns the module_plot.json
  shape with status and impact from the engine's quests view, so every
  reader of plot status keeps its code and reads the engine.
"""
import collections
import hashlib
import json
import os
from typing import Any, Dict, List, Optional, Tuple

from utils import quest_parts
from utils.enhanced_logger import debug, info, warning
from utils.file_operations import safe_read_json, safe_write_json

MAX_OPS = 128
MAX_TEXT = 512
MAX_REQUIRES = 16

NOT_STARTED, IN_PROGRESS, COMPLETED = "not started", "in progress", "completed"

RULES = collections.OrderedDict([
    ("1", "not started: declared only"),
    ("2", "in progress: started"),
    ("3", "completed: completed"),
    ("3a", "completed with a requirement not completed: completed ahead"),
    ("4", "a status NEQ does not have: declared only"),
    ("5", "not in the played file: declared only"),
    ("6", "in the played file only: not converted"),
])

# The engine's status -> the plot file's status word.
ENGINE_STATUS = {"unstarted": NOT_STARTED, "started": IN_PROGRESS, "completed": COMPLETED, "failed": "failed"}
# Status words the DM may send, read case and space insensitive.
STATUSES = (IN_PROGRESS, COMPLETED, "failed", "reopened")

CONVERSION_REPORT = os.path.join("debug", "quest_conversion.json")


def q(text):
    """An NQL string: NQL strings are JSON strings."""
    return json.dumps(text)


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def quest_id(module, ident):
    return "quest:%s/%s" % (module, ident)


def clean(text):
    """Agent text as the engine takes it: whitespace runs, line breaks
    included, become one space, and at most 512 bytes. Returns the text, or
    None when blank, and what was changed."""
    if not isinstance(text, str):
        return None, []
    out = " ".join(text.split())
    if not out:
        return None, []
    changes = []
    if out != text.strip():
        changes.append("whitespace collapsed")
    if len(out.encode("utf-8")) > MAX_TEXT:
        cut = out.encode("utf-8")[:MAX_TEXT - 3].decode("utf-8", "ignore").rstrip()
        changes.append("shortened from %d bytes" % len(out.encode("utf-8")))
        out = cut + "..."
    return out, changes


def entries(plot):
    """The plot points and their side quests, in file order, as
    (id, parent id or None, record)."""
    out = []
    points = plot.get("plotPoints") if isinstance(plot, dict) else None
    for p in points or []:
        if not isinstance(p, dict):
            continue
        out.append((p.get("id"), None, p))
        for s in p.get("sideQuests") or []:
            if isinstance(s, dict):
                out.append((s.get("id"), p.get("id"), s))
    return out


def status_of(record):
    s = record.get("status")
    return " ".join(s.lower().split()) if isinstance(s, str) else None


# Quests -------------------------------------------------------------------

class Quest:
    """One authored entry: its declaration and the decision for its played
    state."""

    def __init__(self, module, ident, parent, authored):
        self.module, self.ident, self.parent, self.authored = module, ident, parent, authored
        self.id = quest_id(module, ident)
        self.side_of = quest_id(module, parent) if parent else None
        name, changes = clean(authored.get("title"))
        self.name = name or ident
        self.notes = ["title: " + c for c in changes]
        if name is None:
            self.notes.append("no title: named by its ID")
        self.requires = []
        self.played = None
        self.rule = None
        self.action = None
        self.final = "unstarted"
        self.impact = None
        self.ahead = []

    def declaration(self):
        body = ["requires %s;" % q(r) for r in self.requires]
        if self.side_of:
            body.append("side of %s;" % q(self.side_of))
        if not body:
            return "quest %s named %s;" % (q(self.id), q(self.name))
        return "quest %s named %s { %s }" % (q(self.id), q(self.name), " ".join(body))

    def row(self):
        return {"id": self.id, "neq": self.ident, "name": self.name, "played": status_of(self.played) if self.played else None,
                "rule": self.rule, "action": self.action, "ahead": self.ahead, "notes": self.notes}


def declare(module, authored, notes, parts=None):
    """Every entry of an authored plot, with requirements from nextPoints
    (a point requires the points that name it) and prerequisites. An entry
    also requires each of its own `parts` (played_parts), quests themselves. A
    requirement that would close a cycle, name an unknown entry or pass the
    engine's 16 is left out and noted."""
    quests = collections.OrderedDict()
    for ident, parent, record in entries(authored):
        if not isinstance(ident, str) or not ident.strip():
            notes.append(("declare", "%s: an entry without an ID is skipped" % module))
            continue
        if ident in quests:
            notes.append(("declare", "%s: %s is declared twice; the first is kept" % (module, ident)))
            continue
        quests[ident] = Quest(module, ident, parent, record)
        if parent is not None and parent not in quests:
            quests[ident].side_of = None
            quests[ident].notes.append("its plot point is not declared: no side of")
    own = {ident: rows for ident, rows in (parts or {}).items() if ident in quests and not rows.keys() & quests.keys()}
    for ident, rows in own.items():
        for key, row in rows.items():
            quests[key] = Quest(module, key, ident, {"title": row["label"]})
    wants = collections.defaultdict(list)
    for ident, quest in quests.items():
        record = quest.authored
        for nxt in record.get("nextPoints") or []:
            if nxt not in quests:
                quest.notes.append("next point %s is not declared" % nxt)
            elif nxt != ident:
                wants[nxt].append(ident)
        for pre in record.get("prerequisites") or []:
            if pre not in quests:
                quest.notes.append("prerequisite %s is not declared" % pre)
            elif pre != ident:
                wants[ident].append(pre)
    for ident, quest in quests.items():
        reqs, room = sorted(set(wants[ident])), MAX_REQUIRES - len(own.get(ident, ()))
        if len(reqs) > room:
            quest.notes.append("%d requirements; the first %d by ID are kept" % (len(reqs), room))
            reqs = reqs[:room]
        reqs = sorted([*reqs, *own.get(ident, ())])
        quest.requires = [quest_id(module, r) for r in reqs]
    # Depth-first in ID order, as the engine checks: a requirement still on
    # the path would close a cycle, and is left out.
    by_id = {quest.id: quest for quest in quests.values()}
    state = {}

    for qid in sorted(by_id):
        if qid in state:
            continue
        state[qid] = "path"
        stack = [(by_id[qid], iter(by_id[qid].requires[:]))]
        while stack:
            quest, pending = stack[-1]
            r = next(pending, None)
            if r is None:
                state[quest.id] = "done"
                stack.pop()
            elif state.get(r) == "path":
                quest.requires.remove(r)
                quest.notes.append("requirement %s closes a cycle; left out" % r.rsplit("/", 1)[1])
            elif r not in state:
                state[r] = "path"
                stack.append((by_id[r], iter(by_id[r].requires[:])))
    return quests


def decide(module, quests, played):
    """The decision for each quest from its played entry. Returns the
    played entries that are not authored, and the actions."""
    seen = {}
    extra = []
    for ident, _, record in entries(played):
        if ident in seen:
            continue
        seen[ident] = record
        if ident not in quests:
            extra.append({"module": module, "neq": ident, "status": status_of(record), "rule": "6",
                          "title": record.get("title")})
    for ident, quest in quests.items():
        record = seen.get(ident)
        quest.played = record
        if record is None:
            quest.rule = "5"
            continue
        status = status_of(record)
        impact, changes = clean(record.get("plotImpact"))
        authored, _ = clean(quest.authored.get("plotImpact"))
        if impact is not None and impact == authored:
            # The authored impact is a design note: never play state.
            if status in (IN_PROGRESS, COMPLETED):
                quest.notes.append("impact is the authored note: not converted")
            impact, changes = None, []
        if status == NOT_STARTED:
            quest.rule = "1"
            if impact is not None:
                quest.notes.append("impact on a quest not started: not converted")
        elif status == IN_PROGRESS:
            quest.rule = "2"
            quest.action = "start quest %s%s;" % (q(quest.id), "" if impact is None else " impact %s" % q(impact))
            quest.final = "started"
            quest.notes += ["impact: " + c for c in changes]
        elif status == COMPLETED:
            quest.rule = "3"
            quest.impact = impact
            quest.final = "completed"
            quest.notes += ["impact: " + c for c in changes]
        else:
            quest.rule = "4"
            quest.notes.append("status %r" % record.get("status"))
    # Completions in requirement order: a requirement that ends completed is
    # completed first, and one that does not leaves the quest ahead of it.
    by_id = {quest.id: quest for quest in quests.values()}
    order, done = [], set()

    def place(quest):
        if quest.id in done:
            return
        done.add(quest.id)
        for r in quest.requires:
            place(by_id[r])
        order.append(quest)

    for quest in quests.values():
        place(quest)
    for quest in order:
        if quest.rule != "3":
            continue
        open_ = [by_id[r] for r in quest.requires if by_id[r].final != "completed"]
        text = "" if quest.impact is None else " impact %s" % q(quest.impact)
        if open_:
            quest.rule = "3a"
            quest.ahead = [o.id for o in open_]
            names = [o.ident for o in open_]
            listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
            reason = "converted: %s %s not completed in the played file" % (listed, "was" if len(names) == 1 else "were")
            quest.action = "complete quest %s ahead because %s%s;" % (q(quest.id), q(reason), text)
        else:
            quest.action = "complete quest %s%s;" % (q(quest.id), text)
    starts = [quest.action for quest in quests.values() if quest.rule == "2"]
    completes = [quest.action for quest in order if quest.rule in ("3", "3a")]
    return extra, starts + completes


# The game's files ---------------------------------------------------------

def _plot_paths(root, module):
    base = os.path.join(root, "modules", module)
    return os.path.join(base, "module_plot_BU.json"), os.path.join(base, "module_plot.json")


def authored_plot(root, module, notes=None):
    """The authored plot: the BU file, or the played file with its statuses
    ignored when a module has no BU file (noted)."""
    bu, played = _plot_paths(root, module)
    if os.path.exists(bu):
        try:
            data = load(bu)
            if isinstance(data, dict):
                return data
        except (OSError, ValueError) as exc:
            if notes is not None:
                notes.append(("declare", "%s: module_plot_BU.json unreadable (%s); the played file declares" % (module, exc)))
    if os.path.exists(played):
        try:
            data = load(played)
            if isinstance(data, dict):
                if notes is not None:
                    notes.append(("declare", "%s: no authored plot (module_plot_BU.json); declared from the played file" % module))
                return data
        except (OSError, ValueError):
            pass
    return {}


def played_plot(root, module):
    _, played = _plot_paths(root, module)
    if not os.path.exists(played):
        return {}
    try:
        data = load(played)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def played_parts(root, module):
    """The parts of the module's quests (quest_parts.declared), from the played
    file; before there is one, from the plot it will be a copy of. One about a foe can be done by
    the foe's puzzle too, and the other way round (_puzzles_of_foes)."""
    played = os.path.exists(_plot_paths(root, module)[1])
    plot = played_plot(root, module) if played else authored_plot(root, module)
    parts = quest_parts.declared(plot)
    pairs = _puzzles_of_foes(plot, module, root) if parts else ()
    return {ident: {key: quest_parts.either(part, pairs) for key, part in own.items()} for ident, own in parts.items()} if pairs else parts


def declarations(root, modules):
    """(quests, notes): every quest of these modules, in module order, as
    the world source declares them."""
    notes: List[Tuple[str, str]] = []
    quests: List[Quest] = []
    for m in modules:
        quests += list(declare(m, authored_plot(root, m, notes), notes, played_parts(root, m)).values())
    return quests, notes


def declaration_lines(root, modules):
    return [x.declaration() for x in declarations(root, modules)[0]]


def conversion(root, modules):
    """(quests, extra, actions, notes): the typed actions that bring the
    quests to the game as played, from module_plot.json."""
    notes: List[Tuple[str, str]] = []
    quests: List[Quest] = []
    extra: List[Dict[str, Any]] = []
    actions: List[str] = []
    for m in modules:
        declared = declare(m, authored_plot(root, m, notes), notes, played_parts(root, m))
        more, acts = decide(m, declared, played_plot(root, m))
        quests += list(declared.values())
        extra += more
        actions += acts
    return quests, extra, actions, notes


def conversion_requests(actions):
    """The actions in requests of at most 128 operations: [(id, text)]."""
    return [("quest-conversion:%d" % (i // MAX_OPS + 1), "\n".join(actions[i:i + MAX_OPS]))
            for i in range(0, len(actions), MAX_OPS)]


def write_conversion_report(root, quests, extra, notes, requests, outcome):
    """debug/quest_conversion.json: every decision with its rule and notes."""
    path = os.path.join(root, CONVERSION_REPORT)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    except OSError:
        pass
    report = {
        "outcome": outcome,
        "requests": [{"id": rid, "actions": text} for rid, text in requests],
        "quests": [x.row() for x in quests],
        "not_converted": extra,
        "notes": ["%s: %s" % n for n in notes],
    }
    if not safe_write_json(path, report):
        warning("QUESTS: the conversion report could not be written to %s" % path, category="plot_updates")


def carry_actions(document):
    """The actions that replay a document's quest logs on a new document
    (D3: a set-aside document carries its quests). Quests in requirement
    order (a requirement before the quest that needs it), each log in its
    order; a completion is sent ahead only of requirements the replay has
    not completed by then."""
    quests = [x for x in (document or {}).get("quests") or [] if isinstance(x, dict) and x.get("log")]
    by_id = {x.get("id"): x for x in quests}
    requires = {}
    for x in quests:
        last = [e for e in x.get("log") or [] if isinstance(e, dict) and e.get("ahead")]
        requires[x["id"]] = list(last[-1].get("ahead") or []) if last else []
        # An entry's own parts come before it; it was never completed ahead of one.
        requires[x["id"]] += sorted(key for key in by_id if key.startswith(x["id"] + "."))
    order, done = [], set()

    def place(qid):
        if qid in done:
            return
        done.add(qid)
        for r in requires.get(qid) or []:
            if r in by_id:
                place(r)
        order.append(qid)

    for qid in sorted(by_id):
        place(qid)
    state: Dict[str, str] = {}
    actions = []
    for qid in order:
        for e in by_id[qid].get("log") or []:
            kind = e.get("kind")
            text = e.get("text") if isinstance(e.get("text"), str) and e.get("text") else None
            reason = e.get("reason") if isinstance(e.get("reason"), str) and e.get("reason") else None
            impact = "" if text is None else " impact %s" % q(text)
            if kind == "started":
                actions.append("start quest %s%s;" % (q(qid), impact))
                state[qid] = "started"
            elif kind == "note":
                if text is not None:
                    actions.append("note quest %s impact %s;" % (q(qid), q(text)))
            elif kind == "completed":
                open_ = [r for r in (e.get("ahead") or []) if state.get(r) != "completed"]
                if open_ and reason:
                    actions.append("complete quest %s ahead because %s%s;" % (q(qid), q(reason), impact))
                else:
                    actions.append("complete quest %s%s;" % (q(qid), impact))
                state[qid] = "completed"
            elif kind == "failed":
                actions.append("fail quest %s%s;" % (q(qid), impact))
                state[qid] = "failed"
            elif kind == "reopened":
                actions.append("reopen quest %s because %s;" % (q(qid), q(reason or "carried from the previous record")))
                state[qid] = "started"
    return actions


# The engine's view --------------------------------------------------------

_VIEW_CACHE: Dict[Tuple[str, str], Tuple[Any, Dict[str, Dict[str, Any]]]] = {}
_FALLBACK_LOGGED: set = set()


def _ids(root, module):
    try:
        return [x.id for x in declarations(root, [module])[0]]
    except Exception as exc:  # fail forward
        warning("QUESTS: could not declare %s (%s)" % (module, exc), category="plot_updates")
        return []


def quest_view(module, *, root=".", create=False,
               busy_raises=None) -> Optional[Dict[str, Dict[str, Any]]]:
    """{ident: engine record} for every quest of the module, from one engine
    call, cached until the document changes. None when the engine is
    unavailable or no document exists (a reader never creates it). S8 R7:
    ``busy_raises`` bounds the read and raises that class on a busy fence."""
    from core.nql import occupants
    module = (module or "").replace(" ", "_")
    if not module:
        return None
    key = (os.path.abspath(root), module)
    if not create and not os.path.exists(occupants.document_path(root)):
        return None  # before the first DM turn: nothing to read, nothing to make
    stamp = occupants._stamp(root)
    hit = _VIEW_CACHE.get(key)
    if hit and stamp is not None and hit[0] == stamp:
        return hit[1]
    ids = _ids(root, module)
    if not ids:
        return None
    try:
        response = occupants.request(quests=tuple(ids), root=root, create=create,
                                     bounded=busy_raises is not None, busy_raises=busy_raises)
    except Exception as exc:  # fail forward
        from core.managers.campaign_manager import pass_visible_wait_interrupt

        pass_visible_wait_interrupt(exc)
        if busy_raises is not None and isinstance(exc, busy_raises):
            raise
        warning("QUESTS: view of %s unavailable (%s)" % (module, exc), category="plot_updates")
        return None
    if not response or not response.get("ok"):
        return None
    out: Dict[str, Dict[str, Any]] = {}
    prefix = "quest:%s/" % module
    for record in response.get("quests") or []:
        qid = str(record.get("id") or "")
        if qid.startswith(prefix):
            out[qid[len(prefix):]] = record
    _VIEW_CACHE[key] = (occupants._stamp(root), out)
    return out


def _short(qid):
    return str(qid).rsplit("/", 1)[-1]


def open_quest_impacts(module, live, *, include_progress):
    """Request only. Keep the author's outcome separate from what actually happened.

    Match the same current-module live document as the task ids. A reopened
    quest counts even though its log still contains a terminal entry.
    """
    from pathlib import Path
    from utils.completed_scenes import _direct, _folder
    from utils.module_lifecycle import validate_module_name

    try:
        module = validate_module_name(module.replace(" ", "_"))
        rows = (live or {}).get("quests", [])
        counts = collections.Counter(row["id"] for row in rows)
        active = {row["id"]: row for row in rows
                  if row.get("status") == "started" and counts[row["id"]] == 1
                  and row["id"].startswith(quest_id(module, ""))}
        if not active:
            return {}
        folder = _folder(Path.cwd(), module)
        source = _direct(folder, "module_plot_BU.json")
        # Generated modules can declare directly from module_plot.json.
        # Never promote a legacy played impact to an authored instruction.
        backup = source.is_file()
        plot = load(source if backup else _direct(folder, "module_plot.json"))
        authored = entries(plot)
        ids = collections.Counter(key for key, _, _ in authored)
        impacts, progress = {}, {}
        for key, parent, entry in authored:
            if not isinstance(key, str) or not key or ids[key] != 1:
                continue
            row = active.get(quest_id(module, key))
            impact = entry.get("plotImpact")
            block = entry.get("completion")
            if (not row or not isinstance(impact, str) or not impact.strip()
                    or (not backup and status_of(entry) != NOT_STARTED)
                    or (isinstance(block, dict) and block.get("version") == COMPLETION_VERSION)):
                continue
            impacts[key] = impact
            # T065 already has the full log. T067 omits side-quest progress.
            if include_progress and parent is not None:
                for event in reversed(row.get("log") or []):
                    text = event.get("text")
                    if isinstance(text, str) and text:
                        progress[key] = text
                        break
        facts = {"authoredPlotImpact": impacts} if impacts else {}
        if progress:
            facts["latestPlotImpact"] = progress
        return facts
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RuntimeError):
        return {}


def _overlay(record, view_record, authored_impact, own=(), told=()):
    """The plot entry with the engine's status and the newest impact. Its `own`
    parts are no requirements for a reader: with only them open it can begin.
    `told`: what the storyteller told once the game had closed it (keep_told); it joins
    the log alone, and the impact stays the engine's."""
    log = [e for e in view_record.get("log") or [] if isinstance(e, dict)]
    record["status"] = ENGINE_STATUS.get(str(view_record.get("status")), str(view_record.get("status")))
    texts = [e.get("text") for e in log if isinstance(e.get("text"), str) and e.get("text")]
    if texts:
        record["plotImpact"] = texts[-1]
    elif log:
        record["plotImpact"] = ""
    else:
        record["plotImpact"] = authored_impact if isinstance(authored_impact, str) else ""
    waits = [_short(r) for r in view_record.get("open") or []]
    record["requires"] = [r for r in map(_short, view_record.get("requires") or []) if r not in own]
    record["open"] = [r for r in waits if r not in own]
    record["ready"] = bool(view_record.get("ready")) or bool(
        waits and not record["open"] and view_record.get("status") in ("unstarted", "started"))
    for row in reversed(told):  # each behind the entries that stood when it was told
        log.insert(row["after"], {"kind": "note", "text": row["text"]})
    # The engine's log, as it happened (#544: the journal summarizes this,
    # not the authored description).
    record["log"] = [
        {"kind": str(e.get("kind") or ""), "text": e.get("text") or "",
         "ahead": [_short(r) for r in e.get("ahead") or []], "reason": e.get("reason") or ""}
        for e in log
    ]
    record["bypassed"] = False
    record["bypassedBy"] = []
    ahead = [e for e in log if e.get("kind") == "completed" and e.get("ahead")]
    if ahead:
        record["aheadOf"] = [_short(r) for r in ahead[-1].get("ahead") or []]
        record["aheadReason"] = ahead[-1].get("reason") or ""
    else:
        record.pop("aheadOf", None)
        record.pop("aheadReason", None)
    return record


def _told(module) -> Dict[str, List[Dict[str, Any]]]:
    """{quest's short id: what was told of it once the game had closed it (checks_state.keep_told)}"""
    from core.managers import checks_state

    out: Dict[str, List[Dict[str, Any]]] = {}
    for row in checks_state.load_checks_state().get("questTold") or []:
        if row["quest"].startswith(quest_id(module, "")):
            out.setdefault(_short(row["quest"]), []).append(row)
    return out


def _mark_bypassed(plot):
    """#544: a quest is bypassed while it is not started and a completed
    quest's ahead list names it (the party finished later work by another
    route). Started later, it is an active quest again. Readers leave a
    bypassed quest out of the objectives and the completion checks count it
    as closed."""
    entries_ = []
    for point in plot.get("plotPoints") or []:
        if isinstance(point, dict):
            entries_.append(point)
            entries_ += [sq for sq in point.get("sideQuests") or [] if isinstance(sq, dict)]
    by_id = {e.get("id"): e for e in entries_}
    for e in entries_:
        if e.get("status") != "completed":
            continue
        for entry in e.get("log") or []:
            if entry.get("kind") != "completed":
                continue
            for skipped in entry.get("ahead") or []:
                target = by_id.get(skipped)
                if target is not None and target.get("status") == NOT_STARTED and "bypassed" in target:
                    target["bypassed"] = True
                    if e.get("id") not in target["bypassedBy"]:
                        target["bypassedBy"].append(e.get("id"))
    # #2577: what came before a bypassed step, and was not begun either, went the same way.
    behind = [e for e in entries_ if e.get("bypassed")]
    while behind:
        later = behind.pop()
        for key in later.get("requires") or []:
            target = by_id.get(key)
            if target is not None and target.get("status") == NOT_STARTED and target.get("bypassed") is False:
                target["bypassed"], target["bypassedBy"] = True, list(later["bypassedBy"])
                behind.append(target)


def is_closed(record) -> bool:
    """Completed, failed, or bypassed: nothing left for the party to do."""
    return isinstance(record, dict) and (
        record.get("status") in (COMPLETED, "failed") or bool(record.get("bypassed")))


def module_complete(plot):
    """#2127: (closed, total, complete) of a module's main plot points, the rule main.py's completion
    check and the journal share: only ids starting "PP" count (side quests are optional); a point
    counts when is_closed; complete when there is at least one and all are closed."""
    main_plots = [p for p in plot["plotPoints"] if p.get("id", "").startswith("PP")]
    closed = sum(1 for p in main_plots if is_closed(p))
    return closed, len(main_plots), closed == len(main_plots) and len(main_plots) > 0


def module_plot(module, *, root=".", busy_raises=None, told=False) -> Optional[Dict[str, Any]]:
    """The module_plot.json shape for readers: authored text from the file,
    status and impact from the engine's quests view (plus requires, open,
    ready, aheadOf, aheadReason). Without a document or engine: the file as
    it is, logged once per process. S8 R7: ``busy_raises`` bounds the view's
    read and raises that class on a busy fence (never the file's statuses).
    ``told``: with what was told of a closed quest in its log, for the writer of the
    player's journal alone; no request of the storyteller or the reviewer has it."""
    module = (module or "").replace(" ", "_")
    data = played_plot(root, module)
    if not data:
        return None
    played, places = _played_blocks(data, module, root), _step_places(data)
    for _, _, record in entries(data):
        record.pop("completedScenes", None)
        record.pop("completion", None)  # #1733: the engine's input, not a reader's
        record.pop("publicLead", None)  # #2577: only utils/quest_leads.py reads it
        record.pop("xpTier", None)  # D-XP-9: only core/nql/quest_xp.py reads these two
        record.pop("rewardOccupant", None)
        record.pop(quest_parts.FIELD, None)  # #2577: told in words of its own (utils/quest_parts.py)
        record.pop(quest_parts.WHEN, None)
        record.pop(quest_parts.TELLS, None)
    view = quest_view(module, root=root, busy_raises=busy_raises)
    if view is None:
        # No document yet (before the first DM turn) is silent: the headless
        # `state` command prints its snapshot on stdout. An engine that
        # cannot answer while a document exists is logged once per process.
        key = (os.path.abspath(root), module)
        if key not in _FALLBACK_LOGGED and os.path.exists(os.path.join(root, "live_state.json")):
            _FALLBACK_LOGGED.add(key)
            warning("QUESTS: the engine's quest record for %s could not be read; plot status "
                    "read from module_plot.json" % module, category="plot_updates")
        return data
    parts, late = played_parts(root, module), _told(module) if told else {}
    for point in data.get("plotPoints") or []:
        if not isinstance(point, dict):
            continue
        record = view.get(point.get("id"))
        if record is not None:
            _overlay(point, record, point.get("plotImpact"), parts.get(point.get("id"), ()), late.get(point.get("id"), ()))
        for sq in point.get("sideQuests") or []:
            if isinstance(sq, dict) and view.get(sq.get("id")) is not None:
                _overlay(sq, view[sq.get("id")], sq.get("plotImpact"), parts.get(sq.get("id"), ()), late.get(sq.get("id"), ()))
    _mark_bypassed(data)
    _offer_next(data, module, root, _deeds(played, parts), places, view)
    return data


def logged(module, *, root=".") -> Dict[str, int]:
    """#2577: how many entries the log of each of the module's quests has now, by
    its short id; a quest without an entry is left out."""
    from core.nql import occupants

    prefix = quest_id((module or "").replace(" ", "_"), "")
    return {_short(q["id"]): len(q["log"]) for q in (occupants._load(root) or {}).get("quests") or []
            if q.get("log") and str(q.get("id")).startswith(prefix)}


def plot_digest(plot_data) -> str:
    """The digest of what the readers see: the adapter's JSON, sorted keys. A step that is
    offered only because the party stands at its place (_offer_next) counts as not ready:
    where the party stands is not what the player's journal tells."""
    import hashlib
    points = plot_data.get("plotPoints") if isinstance(plot_data, dict) else None
    if isinstance(points, list):
        plot_data = {**plot_data, "plotPoints": [
            {**p, "ready": False} if isinstance(p, dict) and p.get("ready") is True and p.get("open")
            and p.get("status") == NOT_STARTED else p for p in points]}
    return hashlib.sha256(json.dumps(plot_data, sort_keys=True, ensure_ascii=True).encode("utf-8")).hexdigest()


# The DM action ------------------------------------------------------------

def _status_word(value):
    return " ".join(str(value or "").lower().split())


def _titles(module, root):
    out = {}
    for ident, _, record in entries(authored_plot(root, module)):
        if isinstance(ident, str):
            out[ident] = record.get("title") or ident
    for rows in played_parts(root, module).values():
        out.update({key: row["label"] for key, row in rows.items() if key not in out})
    return out


def _quest_list(module, view, root):
    titles = _titles(module, root)
    parts = []
    for ident, title in titles.items():
        status = ENGINE_STATUS.get(str((view or {}).get(ident, {}).get("status")), NOT_STARTED)
        parts.append("%s (%s) [%s]" % (ident, title, status))
    return ", ".join(parts) or "none"


def _named_quest(parameters, module, known):
    """The quest an updatePlot names. One of this module's own (``known``) may also
    be written out as the engine and the list of started tasks write it, with the
    module and with or without "quest:"; every other text is left as it is."""
    ident = str((parameters if isinstance(parameters, dict) else {}).get("plotPointId") or "").strip()
    return next((own for own in known if ident in (quest_id(module, own), "%s/%s" % (module, own))), ident)


def update_line(module, parameters, view, *, root=".") -> Dict[str, Any]:
    """Map one updatePlot to an engine line. Returns {"line", "reason",
    "guidance", "ident", "status", "notes", "impact"}: a line when the action is
    allowed locally, else the refusal's reason and guidance. An empty line asks
    nothing of the engine: the quest stands as it is."""
    p = parameters if isinstance(parameters, dict) else {}
    titles = _titles(module, root)
    ident = _named_quest(p, module, titles)
    status = _status_word(p.get("newStatus"))
    impact, impact_notes = clean(p.get("plotImpact"))
    ahead_reason, reason_notes = clean(p.get("aheadReason"))
    notes = ["plotImpact: " + c for c in impact_notes] + ["aheadReason: " + c for c in reason_notes]
    out: Dict[str, Any] = {"line": None, "reason": None, "guidance": None, "ident": ident,
                           "status": status, "notes": notes, "impact": impact}
    known = view if view is not None else {}
    if not ident or ident not in titles:
        out["reason"] = "%s is not a quest of %s" % (ident or "(no plotPointId)", module)
        out["guidance"] = "Quest ids here: %s." % _quest_list(module, view, root)
        return out
    parts = played_parts(root, module)
    if status == IN_PROGRESS and quest_parts.owner(parts, ident):
        # A part is open or done, never begun: what is told of it belongs to its quest.
        ident = out["ident"] = quest_parts.owner(parts, ident)
    qid = quest_id(module, ident)
    now = str(known.get(ident, {}).get("status") or "unstarted")
    text = "" if impact is None else " impact %s" % q(impact)
    if status == IN_PROGRESS:
        if now == "started":
            if impact is None:
                out["line"] = ""  # nothing to record: applied
            else:
                out["line"] = "note quest %s impact %s;" % (q(qid), q(impact))
        elif now == "unstarted":
            out["line"] = "start quest %s%s;" % (q(qid), text)
        elif now == "completed":
            out["line"] = ""  # what is told of it is kept (_keep_told)
        else:
            out["line"] = "start quest %s%s;" % (q(qid), text)  # the engine answers E_QUEST status
    elif status == COMPLETED:
        waits = [key for key in parts.get(ident, ()) if known.get(key, {}).get("status") != "completed"]
        if (waits and len(parts[ident]) == 1 and now in ("unstarted", "started")
                and known.get(waits[0], {}).get("status") in ("unstarted", "started")):
            # Its one deed is the quest: the game closes both. What is told stays the quest's (_keep_told).
            out["line"] = "complete quest %s%s;" % (q(quest_id(module, waits[0])), text)
        elif waits:
            # The game closes it with its last part. The rest of the reply stands.
            notes.append("left open: not done yet: %s" % ", ".join(waits))
            out["line"] = ""
        elif now == "completed":
            out["line"] = ""  # the game was first
        elif ahead_reason is not None:
            out["line"] = "complete quest %s ahead because %s%s;" % (q(qid), q(ahead_reason), text)
        else:
            out["line"] = "complete quest %s%s;" % (q(qid), text)
    elif status == "failed":
        out["line"] = "fail quest %s%s;" % (q(qid), text)
    elif status == "reopened":
        if impact is None:
            out["reason"] = '"reopened" needs plotImpact saying why'
            out["guidance"] = ""
            return out
        out["line"] = "reopen quest %s because %s;" % (q(qid), q(impact))
    elif status == NOT_STARTED:
        out["reason"] = "a quest never goes back to not started"
        out["guidance"] = 'Use "failed" or "reopened" if that is what happened.'
    else:
        out["reason"] = "newStatus %r is not one of %s" % (str(p.get("newStatus")), ", ".join('"%s"' % s for s in STATUSES))
        out["guidance"] = 'Use "in progress", "completed", "failed" or "reopened".'
    return out


def correction(ident, reason, guidance) -> str:
    """The message that sends a refused updatePlot back to the DM."""
    return (
        "Quest Error: updatePlot for %s was refused: %s. Nothing changed in the quest record. "
        "%sLater actions from this response have not executed. Do not repeat earlier completed "
        "actions; issue the action again with an id and status the record allows, or narrate "
        "without it." % (ident or "(no plotPointId)", reason, (guidance + " ") if guidance else "")
    )


def travel_refusal_note(receipt) -> str:
    """#1122: the DM-only note for an updatePlot refused during a travel, after the fact. The reason and
    guidance are the engine's and the module's own text, carried as they are."""
    reason = str(receipt.get("reason") or "the engine refused it")
    guidance = str(receipt.get("guidance") or "")
    return (
        "QUEST (refused during the last travel): updatePlot for %s was not recorded: %s. The travel itself "
        "happened and nothing changed in the quest record. %sRecord it on a later turn only when the story "
        "supports it; this is not for the player."
        % (receipt.get("ident") or "(no plotPointId)", reason, (guidance + " ") if guidance else "")
    )


def _engine_refusal(module, fault, view, root):
    """(reason, guidance) for an E_QUEST / E_REFERENCE refusal."""
    field = str(fault.get("field") or "")
    actual = str(fault.get("actual") or "")
    code = str(fault.get("code") or "")
    titles = _titles(module, root)
    if code == "E_REFERENCE":
        return ("%s is not a quest of %s" % (_short(fault.get("subject") or ""), module),
                "Quest ids here: %s." % _quest_list(module, view, root))
    if field == "requires":
        open_ = [a.strip() for a in actual.split(",") if a.strip()]
        listed = ", ".join("%s (%s)" % (_short(r), titles.get(_short(r), _short(r))) for r in open_)
        return ("its requirements are not completed: %s" % listed,
                'Complete them first in the same response only if the story has actually done them. '
                'If the party finished this one without them (out of order, or by another route that '
                'bypassed them), send "completed" again with "aheadReason" saying how. Never complete '
                'a quest the party did not do.')
    if field == "ahead":
        return ("aheadReason was given but no requirement is open", 'Send "completed" without aheadReason.')
    if field == "status":
        return ("it is %s" % ENGINE_STATUS.get(actual, actual),
                'A completed or failed quest comes back only with "reopened" and a plotImpact saying why.')
    if field == "log":
        return ("its log is full of status changes", "Narrate without changing it.")
    message = str(fault.get("message") or "the engine refused it")
    return (message, "")


def apply_update(parameters, request_id, module, *, root=".") -> Dict[str, Any]:
    """_apply_update with its engine requests waiting visibly and
    interruptibly (S8 class 4), under an outer step's line if there is one."""
    from core.managers.campaign_manager import default_visible_waits

    with default_visible_waits("quests"):
        return _apply_update(parameters, request_id, module, root=root)


def _apply_update(parameters, request_id, module, *, root=".") -> Dict[str, Any]:
    """Send one updatePlot to the engine. Returns {"ok": bool, "outcome":
    applied | historical | no_change | refused | unavailable, "correction":
    text or None, "ident": id}. A refusal is a correction for the DM; an
    unavailable engine is logged and the turn goes on (nothing is written to
    module_plot.json)."""
    from core.nql import occupants
    module = (module or "").replace(" ", "_")
    p = parameters if isinstance(parameters, dict) else {}
    ident = str(p.get("plotPointId") or "").strip()
    try:
        view = quest_view(module, root=root, create=True)
        mapped = update_line(module, p, view, root=root)
        ident = mapped["ident"]
        for note in mapped["notes"]:
            info("QUESTS: updatePlot %s: %s" % (ident, note), category="plot_updates")
        if mapped["line"] is None:
            warning("QUESTS: updatePlot %s refused locally: %s" % (ident, mapped["reason"]), category="plot_updates")
            return {"ok": False, "outcome": "refused", "ident": ident,
                    "correction": correction(ident, mapped["reason"], mapped["guidance"])}
        if mapped["line"] == "" and _keep_told(module, ident, mapped["impact"], root):
            return {"ok": True, "outcome": "applied", "ident": ident, "correction": None}
        if mapped["line"] == "":
            info("QUESTS: updatePlot %s: %s; nothing to record"
                 % (ident, "in progress with no impact on a started quest" if mapped["status"] == IN_PROGRESS
                    else "the game closed it, or closes it with its last part"), category="plot_updates")
            return {"ok": True, "outcome": "no_change", "ident": ident, "correction": None}
        response = occupants.request(mapped["line"], request_id, root=root)
        if ((response or {}).get("fault") or {}).get("code") == "E_REQUEST_REUSE":
            # A turn may have several replies (one before a fight or a roll, one after it), and each counts
            # its actions from the first: this is another report, unless its words are on record already.
            log = ((view or {}).get(ident) or {}).get("log") or []
            if mapped["status"] == IN_PROGRESS and mapped["impact"] and mapped["impact"] in [e.get("text") for e in log]:
                debug("QUESTS: %s already applied" % request_id, category="plot_updates")
                return {"ok": True, "outcome": "historical", "ident": ident, "correction": None}
            request_id = "%s:%s" % (request_id, hashlib.sha256(mapped["line"].encode("utf-8")).hexdigest()[:12])
            response = occupants.request(mapped["line"], request_id, root=root)
        if response is None:
            warning("QUESTS: quest_unavailable: updatePlot %s %s not recorded (engine unavailable): %s"
                    % (ident, mapped["status"], mapped["line"]), category="plot_updates")
            return {"ok": False, "outcome": "unavailable", "ident": ident, "correction": None}
        if response.get("ok"):
            if response.get("historical"):
                debug("QUESTS: %s already applied" % request_id, category="plot_updates")
                return {"ok": True, "outcome": "historical", "ident": ident, "correction": None}
            info("QUESTS: %s applied: %s" % (request_id, mapped["line"]), category="plot_updates")
            _taken_back(module, ident, mapped["line"], root)
            _close_with_parts(module, root)
            return {"ok": True, "outcome": "applied", "ident": ident, "correction": None}
        fault = response.get("fault") or {}
        if fault.get("code") == "E_NO_CHANGE":
            info("QUESTS: %s changes nothing (%s); taken as applied" % (request_id, mapped["line"]),
                 category="plot_updates")
            return {"ok": True, "outcome": "no_change", "ident": ident, "correction": None}
        reason, guidance = _engine_refusal(module, fault, view, root)
        warning("QUESTS: %s refused: %s (%s)" % (request_id, reason, mapped["line"]), category="plot_updates")
        return {"ok": False, "outcome": "refused", "ident": ident, "correction": correction(ident, reason, guidance)}
    except Exception as exc:  # fail forward
        from utils.capture.live_provider_call import LiveProviderSuperseded
        from utils.transient_filesystem import ReadOnlySaveStop

        if isinstance(exc, (LiveProviderSuperseded, ReadOnlySaveStop)):
            raise  # S8 class 4: an interrupted wait ends the step
        warning("QUESTS: updatePlot %s skipped (%s)" % (ident, exc), category="plot_updates")
        return {"ok": False, "outcome": "unavailable", "ident": ident, "correction": None}


def _taken_back(module, ident, line, root) -> None:
    """What a part was done by counts no more, when this engine line reopened it."""
    if line.startswith("reopen quest "):
        for own in played_parts(root, module).values():
            if ident in own:
                quest_parts.taken_back(module, own[ident], root=root)


def _keep_told(module, ident, text, root) -> bool:
    """Keep what was told of a quest that the game had closed: the engine's log takes no more
    of it. False when it is not closed so, the words are there already, or they cannot be
    written: that loses the words, and neither the turn nor the arrival."""
    from core.managers import checks_state
    from core.managers.campaign_manager import pass_visible_wait_interrupt
    from utils.capture.live_provider_call import LiveProviderSuperseded
    from utils.transient_filesystem import ReadOnlySaveStop

    try:
        record = (quest_view(module, root=root) or {}).get(ident) or {}
        log = record.get("log") or []
        kept = (record.get("status") == "completed" and text is not None and all(entry.get("text") != text for entry in log)
                and checks_state.keep_told(quest_id(module, ident), text, len(log)))
    except (LiveProviderSuperseded, ReadOnlySaveStop):
        raise  # the turn is over, or the save takes nothing more
    except Exception as exc:  # fail forward
        pass_visible_wait_interrupt(exc)
        warning("QUESTS: what was told of %s is not kept (%s)" % (ident, exc), category="plot_updates")
        return False
    if kept:
        info("QUESTS: %s is closed; what was told of it is kept" % ident, category="plot_updates")
    return kept


def ends_quest(parameters) -> bool:
    """Whether this updatePlot reports a quest as completed or failed."""
    return _status_word(parameters.get("newStatus")) in (COMPLETED, ENGINE_STATUS["failed"])


def repeats_status(parameters, module, earlier=(), *, root=".") -> bool:
    """Whether this updatePlot names the status the engine's record already
    has. False for a quest that is not here, when nothing can be read, and
    when a row before it (``earlier``) is an updatePlot of the same quest:
    the record will be another one by then."""
    module = (module or "").replace(" ", "_")
    view = quest_view(module, root=root) or {}
    ident = _named_quest(parameters, module, view)
    if any(row["action"] == "updatePlot" and _named_quest(row.get("parameters"), module, view) == ident
           for row in earlier):
        return False
    record = view.get(ident)
    return record is not None and _status_word(parameters.get("newStatus")) == ENGINE_STATUS.get(str(record.get("status")))


def refused(parameters, module, *, root=".") -> bool:
    """Whether the record would refuse this updatePlot as it stands. Nothing is
    written; an engine that cannot answer refuses nothing, as in apply_update."""
    import uuid
    from core.nql import occupants
    from core.managers.campaign_manager import pass_visible_wait_interrupt

    module = (module or "").replace(" ", "_")
    try:
        line = update_line(module, parameters, quest_view(module, root=root), root=root)["line"]
        if not line:
            return line is None
        live = occupants._load(root)
        world, places, _ = occupants._world(root, probe_live=live)
        world = occupants._with_held_places(world, places, live)
        reply = occupants._call(world, live, line, "quest-probe:" + uuid.uuid4().hex, [])
        return not reply.get("ok") and (reply.get("fault") or {}).get("code") != "E_NO_CHANGE"
    except Exception as exc:  # fail forward
        pass_visible_wait_interrupt(exc)
        warning("QUESTS: updatePlot could not be tried (%s)" % exc, category="plot_updates")
        return False


# Travel -------------------------------------------------------------------

def prepare_travel_update(parameters, request_id, module, *, root=".") -> Dict[str, Any]:
    """The receipt for an updatePlot staged behind a within-module travel:
    the local checks run before movement; a local refusal is recorded and
    never stops travel. The outcome lives under "quest_status" (prepared |
    refused | committed | attempted_unavailable): the checkpoint owns the
    receipt's "status" field."""
    module = (module or "").replace(" ", "_")
    p = parameters if isinstance(parameters, dict) else {}
    receipt: Dict[str, Any] = {
        "kind": "updatePlot", "module": module, "quest_id": None, "ident": str(p.get("plotPointId") or "").strip(),
        "line": None, "request_id": request_id, "quest_status": "refused", "reason": None, "guidance": None,
    }
    try:
        view = quest_view(module, root=root)
        mapped = update_line(module, p, view, root=root)
        receipt["ident"] = mapped["ident"]
        if mapped["line"] is None:
            receipt["reason"] = mapped["reason"]
            receipt["guidance"] = mapped["guidance"]
            return receipt
        receipt["quest_id"] = quest_id(module, mapped["ident"])
        receipt["line"] = mapped["line"]
        if mapped["status"] in (IN_PROGRESS, COMPLETED):
            receipt["impact"] = mapped["impact"]
        receipt["quest_status"] = "prepared"
        return receipt
    except Exception as exc:  # fail forward
        from core.managers.campaign_manager import pass_visible_wait_interrupt

        pass_visible_wait_interrupt(exc)
        warning("QUESTS: travel updatePlot skipped (%s)" % exc, category="plot_updates")
        receipt["reason"] = "could not be prepared (%s)" % exc
        return receipt


def receipt_from_legacy(receipt, request_id, *, root=".") -> Dict[str, Any]:
    """A checkpoint written before the switch holds a T077 receipt ({kind,
    module, target_id, before, after}); it resolves by mapping after.status
    and after.plotImpact to the engine line."""
    after = receipt.get("after") if isinstance(receipt.get("after"), dict) else {}
    return prepare_travel_update(
        {"plotPointId": receipt.get("target_id"), "newStatus": after.get("status"),
         "plotImpact": after.get("plotImpact")},
        request_id, str(receipt.get("module") or ""), root=root)


def apply_travel_receipt(receipt, *, root=".") -> str:
    """Apply a prepared travel receipt after arrival: "committed" (applied,
    already on record under the same request id, or nothing to record),
    "refused" (the engine's reason kept) or "attempted_unavailable". None
    of them blocks arrival; the caller writes the checkpoint."""
    from core.nql import occupants
    if receipt.get("quest_status") in ("committed", "refused", "attempted_unavailable"):
        return str(receipt["quest_status"])
    line = receipt.get("line")
    request_id = str(receipt.get("request_id") or "")
    if line == "":
        _keep_told(receipt.get("module"), receipt.get("ident"), receipt.get("impact"), root)
        receipt["quest_status"] = "committed"
        return "committed"
    if not line or not request_id:
        receipt["quest_status"] = "refused"
        receipt["reason"] = receipt.get("reason") or "no engine line was prepared"
        return "refused"
    try:
        response = occupants.request(line, request_id, root=root)
    except Exception as exc:  # fail forward
        from core.managers.campaign_manager import pass_visible_wait_interrupt

        pass_visible_wait_interrupt(exc)
        warning("QUESTS: travel updatePlot skipped (%s)" % exc, category="plot_updates")
        response = None
    if response is None:
        receipt["quest_status"] = "attempted_unavailable"
        warning("QUESTS: quest_unavailable: travel updatePlot %s not recorded (engine unavailable): %s"
                % (request_id, line), category="plot_updates")
        return "attempted_unavailable"
    fault = response.get("fault") or {}
    # The arrival may just have closed it (apply_typed_completions): its log takes no more words.
    late = not response.get("ok") and _keep_told(receipt.get("module"), receipt.get("ident"), receipt.get("impact"), root)
    if response.get("ok") or late or fault.get("code") == "E_NO_CHANGE":
        receipt["quest_status"] = "committed"
        if response.get("ok") and not response.get("historical"):
            _taken_back(receipt.get("module"), receipt.get("ident"), line, root)
        info("QUESTS: travel updatePlot %s: %s" % (request_id, line), category="plot_updates")
        return "committed"
    reason, guidance = _engine_refusal(str(receipt.get("module") or ""), fault, None, root)
    receipt["quest_status"] = "refused"
    receipt["reason"] = reason
    receipt["guidance"] = guidance
    warning("QUESTS: travel updatePlot %s refused: %s (%s)" % (request_id, reason, line), category="plot_updates")
    return "refused"


def journal_after_change(module):
    """T090 keeps the player's journal (D4): run after each committed change."""
    from core.combat.invocation import InvocationSupersededError
    from utils.capture.live_provider_call import LiveProviderSuperseded
    from utils.transient_filesystem import ReadOnlySaveStop

    try:
        from utils.quest_player_formatter import format_quests_for_player
        format_quests_for_player((module or "").replace(" ", "_"))
    except (InvocationSupersededError, LiveProviderSuperseded, ReadOnlySaveStop):
        # A superseded turn or a save stop ends the turn, not just the journal (#1108).
        raise
    except Exception as exc:  # fail forward
        warning("QUESTS: player journal not refreshed (%s)" % exc, category="plot_updates")


# Typed completion (#1122, #1733) ------------------------------------------
# A plot point or side quest may carry an authored `completion` block. The
# engine closes the entry at the turn boundary, from state: the places the
# party has visited and how occupants ended. The block is read from the
# played file only, so a save made before a module gained it sees nothing.

COMPLETION_VERSION = 1
_COMPLETION_WARNED = set()
_JOURNAL_OWED = set()
# S8 class 4 (H3): a journal refresh that met a busy engine is owed. The
# flag is a field of the journal file. The journal file is not part of a
# save and a Load leaves it as it is, so a refresh owed before a Load still
# runs after it, against the loaded record. A fresh journal has no such
# field, so the refresh that succeeds clears it.
JOURNAL_OWED_FIELD = "nql_refresh_owed"


def _journal_file_owed(module, root=".") -> bool:
    path = os.path.join(root, "modules", module, "player_quests_%s.json" % module)
    try:
        if not os.path.isfile(path):
            return False
        data = safe_read_json(path, quiet=True)
    except Exception:
        return False
    return isinstance(data, dict) and data.get(JOURNAL_OWED_FIELD) is True


# In module_declaration.json: the ids of the entries that being there completes.
ARRIVALS = "arrivals"


def _declared(root, module, field, unread=()):
    """One list of the author's declaration; () where the author says nothing, or has no such
    file. ``unread``: the answer where there is one that cannot be read, or not just now, for a
    caller that must not take this for silence."""
    from utils.completed_scenes import authored_field
    try:
        named = authored_field(root, module, field)
    except FileNotFoundError:
        return ()
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RuntimeError):
        return unread
    if named is None:
        return ()
    return named if isinstance(named, list) else unread


def _puzzles_of_foes(plot, module, root) -> List[Tuple[str, str, str]]:
    """[(puzzle id, place, occupant id)] of the puzzles by which a foe lets the party pass (`rewardOccupant`). The end
    of the foe and the puzzle are one deed for a step of the plot, whichever comes first (#2577). Not where the author
    gave the foe to one step and the puzzle to another, nor where several main steps meet the same foe."""
    pairs = [(row["id"], row["locationId"], row["rewardOccupant"]["id"]) for row in _declared(root, module, "puzzles")
             if isinstance(row, dict) and isinstance(row.get("rewardOccupant"), dict)
             and all(isinstance(text, str) and text for text in (row.get("id"), row.get("locationId"), row["rewardOccupant"].get("id")))]
    if not pairs:
        return []
    main = {ident for ident, parent, _ in entries(plot) if parent is None}
    steps = [(ident, key, quest_parts.ways(part)) for ident, own in quest_parts.declared(plot).items() for key, part in own.items()]
    steps += [(ident, ident, block) for ident, block in _typed_blocks(plot, module)]

    def one_deed(puzzle, place, occupant):
        solve = {key for _, key, way in steps if puzzle in (way.get("solved") or ())}
        end = {key: ident for ident, key, way in steps if any((row.get("locationId"), row.get("occupant")) == (place, occupant)
                                                              for row in way.get("resolved") or ())}
        return (not solve or end.keys() <= solve and len(solve) == 1) and len(main.intersection(end.values())) < 2

    return [pair for pair in pairs if one_deed(*pair)]


def _played_blocks(plot, module, root) -> List[Tuple[str, Dict[str, Any]]]:
    """The typed blocks with what the author's declaration says: which entries being there
    completes (without that, walking in is not doing it), and whom the engine keeps at
    another place, their home, or by a longer name than the entry says (`home`: their id).
    When a later main step meets them in the same room once more, what became of them there
    the first time is not its deed: it has no `home`, and stays the storyteller's. A side quest
    is judged as the main step it hangs on. `solved`: the puzzles of those whom it names."""
    pairs = _puzzles_of_foes(plot, module, root)
    homes, out, met = declared_people(module, root=root), [], set()
    parents, before = {ident: parent for ident, parent, _ in entries(plot)}, {}
    for ident, block in _typed_blocks(plot, module, _declared(root, module, ARRIVALS)):
        rows = [{**row, "home": homes.get((row.get("locationId"), row.get("occupant")))} for row in block.get("resolved") or []]
        step = parents.get(ident) or ident
        seen = before.setdefault(step, set(met))  # whom the main steps before this one met
        theirs = {(row.get("locationId"), row["home"]) for row in rows}
        rows = [{**row, "home": None if (row.get("locationId"), row["home"]) in seen else row["home"]} for row in rows]
        if step == ident:
            met |= theirs
        puzzles = [puzzle for puzzle, *foe in pairs if foe in [[row.get("locationId"), row.get("occupant")] for row in rows]]
        out.append((ident, {**block, "resolved": rows, "solved": puzzles} if rows else block))
    return out


def declared_people(module, *, root=".") -> Dict[Tuple[str, str], str]:
    """{(place, name slug): occupant id} by the author's declaration, for on_record; read once
    for many rows."""
    from utils.roster_conversion import declared_homes

    return declared_homes(_declared(root, module, "beings"), module)


def called_people(module, live, here, *, root=".") -> Dict[str, set]:
    """{occupant id: the rooms where the engine may find them}: whom the module keeps once, at their home, and
    whose place is ``here`` now that the party comes in. Either a typed deed of a quest that is not over names them in
    this room, and it has no other record by a name of theirs: then they may be in any other room of theirs. Or this is
    their home: then they may be in a room that such a deed names, over or not, where the engine brought them. Only the
    author's own fields and the engine's record (``live``) are read."""
    homes, plot = declared_people(module, root=root), played_plot(root, module)
    if not homes:
        return {}
    deeds = [(ident, block.get("resolved")) for ident, block in _typed_blocks(plot, module)]
    deeds += [(key, quest_parts.ways(part).get("resolved")) for own in played_parts(root, module).values() for key, part in own.items()]
    status = {row["id"]: row.get("status") for row in live["quests"]}
    known = {row["id"] for row in live["occupants"]}
    twice = {(ident, room) for (room, who), ident in homes.items() if {"occ:%s/%s/%s" % (module, room, who)} & known - {ident}}
    named, fetched = {}, set()
    for key, rows in deeds:
        for row in rows or ():
            room, who = row.get("locationId"), row.get("occupant")
            ident = homes.get((room, who))
            if ident is None or ident.split("/")[1] == room or (ident, room) in twice:
                continue
            named.setdefault(ident, set()).add(room)
            if room == here and status.get(quest_id(module, key)) in ("unstarted", "started"):
                fetched.add(ident)
    own = {ident: {room for (room, _), other in homes.items() if other == ident} for ident in named}
    return {ident: own[ident] - {here} if ident in fetched else rooms for ident, rooms in named.items()
            if ident in fetched or ident.split("/")[1] == here}


def on_record(row, module, known, people=None) -> Optional[Dict[str, Any]]:
    """The engine's record of whom a typed `resolved` row names ({"locationId", "occupant"}),
    out of ``known``, the occupants of its document by id; or None. It has them by the row's
    own place and name, or once, at home (``people``: declared_people)."""
    own = known.get("occ:%s/%s/%s" % (module, row.get("locationId"), row.get("occupant")))
    return own if own is not None else known.get(
        row.get("home") or (people or {}).get((row.get("locationId"), row.get("occupant"))))


def lets_pass(deed, module, known, root) -> bool:
    """Whether all whom this typed deed names, and whom nobody has dealt with, are creatures, or
    people whom the engine has as friendly: a party that got past them and went on is past the
    step. Never another person or the declared boss, nor somebody the engine has no record of;
    and never where the author has written which steps end by coming there (`arrivals`), for then
    the others do not. A declaration that cannot be read may say either, so nobody is passed
    until it can. ``known``: as in on_record."""
    rows = (deed or {}).get("resolved") or []
    arrivals = _declared(root, module, ARRIVALS, unread=None)
    great = _declared(root, module, "bossEncounters", unread=None)
    if not rows or arrivals or arrivals is None or great is None:
        return False
    bosses = {"occ:%s/%s/%s" % (module, row.get("locationId"), row.get("occupant"))
              for row in great if isinstance(row, dict)}
    named = [on_record(row, module, known) for row in rows]
    return all(who is not None and (who.get("count") == 0 or who["id"] not in bosses and (
        who.get("kind") == "creatures" or who.get("attitude") == "friendly")) for who in named)


def _typed_blocks(plot, module, arrivals=()) -> List[Tuple[str, Dict[str, Any]]]:
    """[(ident, block)] in authored order. A block of another version is
    skipped with one warning: that entry stays the DM's, as today. So does an
    entry that names only places and is not one of the `arrivals`. One that has
    parts closes with them."""
    out, whole = [], quest_parts.declared(plot)
    for ident, _, record in entries(plot):
        block = record.get("completion")
        if block is None or ident in whole:
            continue
        if isinstance(block, dict) and block.get("version") == COMPLETION_VERSION:
            if ident not in arrivals:
                block = {key: value for key, value in block.items() if key != "visited"}
            if block.get("visited") or block.get("resolved"):
                out.append((ident, block))
        elif (module, ident) not in _COMPLETION_WARNED:
            _COMPLETION_WARNED.add((module, ident))
            warning("QUESTS: %s/%s has a completion block this game does not read; it stays the DM's"
                    % (module, ident), category="plot_updates")
    return out


def typed_open_ids(module, *, root=".") -> List[str]:
    """The typed entries the engine has not closed yet (T065 is told of them)."""
    module = (module or "").replace(" ", "_")
    blocks = _played_blocks(played_plot(root, module), module, root)
    if not blocks:
        return []
    records = {ident: record for ident, _, record in entries(module_plot(module, root=root) or {})}
    return [ident for ident, _ in blocks if not is_closed(records.get(ident))]


def left_to_the_story(module, *, root=".") -> List[Tuple[str, str]]:
    """[(id, title)] of the side quests in progress, with the party at a place that they name, whose end the game cannot
    see: no parts, and no typed end that it closes them by. Only the storyteller's "completed" ends them. A main step is
    none of them: the party's own ways end it (_go_on, _visit_pass)."""
    module = (module or "").replace(" ", "_")
    view = quest_view(module, root=root)
    if not view:
        return []
    plot, titles, here = played_plot(root, module), _titles(module, root), _party_at(module, root)
    seen = {ident for ident, _ in _played_blocks(plot, module, root)} | set(played_parts(root, module))
    return [(ident, titles[ident]) for ident, parent, entry in entries(plot)
            if parent is not None and ident in titles and ident not in seen
            and str((view.get(ident) or {}).get("status")) == "started"
            and (not entry.get("involvedLocations") or here.intersection(entry["involvedLocations"]))]


def parts_marked(module, *, root=".") -> set:
    """The parts that the game has closed by itself, open again or not: it does so once for each (_close_parts)."""
    from core.nql import occupants
    from utils.encoding_utils import safe_json_load

    prefix, live = "part:%s:" % module, safe_json_load(occupants.document_path(root))
    asked = [str(row.get("id")) for row in (live or {}).get("requests") or [] if isinstance(row, dict)]
    return {ident[len(prefix):] for ident in asked if ident.startswith(prefix)}


_BECAME = dict(defeated="was defeated", fled="fled", surrendered="surrendered", departed="left", joined="joined the party", died="died")


ENDED = " How it ended: %s."


def _became(module, row, root) -> str:
    """What the engine has on record of the end of those whom this part names, as a sentence behind its
    label; "" where nobody of them has ended. "Get past the hound" does not say that it was killed."""
    from core.nql import occupants

    rows = quest_parts.ways(row).get("resolved") or []
    if not rows:
        return ""
    known = {o.get("id"): o for o in (occupants._load(root) or {}).get("occupants") or []}
    people, out = declared_people(module, root=root), []
    for who in filter(None, (on_record(foe, module, known, people) for foe in rows)):
        ends = [(e["outcome"], e["count"]) for e in who.get("tally") or [] if e.get("outcome") in _BECAME and e.get("count")]
        if who.get("count") == 0 and ends and who.get("name"):
            alone = sum(count for _, count in ends) == 1
            out.append("%s %s" % (who["name"], _BECAME[ends[0][0]]) if alone else "%s (%s)" % (
                who["name"], ", ".join("%d %s" % (count, outcome) for outcome, count in ends)))
    return ENDED % "; ".join(dict.fromkeys(out)) if out else ""


def _stopped(label) -> str:
    """This label as a sentence with one end: its own ! or ?, else a full stop."""
    text = " ".join(label.split()).rstrip(".")
    return text if text[-1:] in ("!", "?") else text + "."


def _part_done(module, key, row, root) -> bool:
    from core.nql import occupants

    request_id, became = "part:%s:%s" % (module, key), _became(module, row, root)
    text = _stopped(row["label"]) + became if became else row["label"]
    line = "complete quest %s impact %s;" % (q(quest_id(module, key)), q(clean(text)[0]))
    answer = occupants.request(line, request_id, root=root, bounded=True)
    if answer and answer.get("ok"):
        info("QUESTS: part done %s: %s" % (request_id, line), category="plot_updates")
        return True
    warning("QUESTS: part %s not recorded (%s)" % (key, (answer or {}).get("fault")), category="plot_updates")
    return False


def _brought(own, view) -> Optional[str]:
    """What the last of these parts brought is what the quest brought: its newest words, or None."""
    ahead = [quest_parts.before(own, key) for key in own]
    last = [key for key in own if not any(key in keys for keys in ahead)] or own
    texts = [(e.get("tick") or 0, n, e["text"]) for n, key in enumerate(last)
             for e in (view.get(key) or {}).get("log") or [] if e.get("text")]
    return max(texts)[2] if texts else None


# How the writer of the player's journal reads the end of a quest that the engine closed with its parts (#2577). The bare
# label is worded as a task, and was told as one that is still open.
PART_DONE = "Done: %s"
ALL_DONE = " With that, all of it was done."


def _own_words(label, text) -> bool:
    """Whether the engine itself wrote this text at the end of a part with this label (_part_done)."""
    return text == clean(label)[0] or text.startswith(clean(_stopped(label) + ENDED.partition("%s")[0])[0])


def _told_as_done(own, view, log) -> List[Dict[str, Any]]:
    """The log of a quest whose ``own`` parts are all done: what each of them brought, in the order in which they were
    done, and that nothing is left. Only where the quest ended in the engine's own words for one of them."""
    at = max((n for n, entry in enumerate(log) if entry.get("kind") == "completed"), default=None)
    if at is None or log[at].get("ahead"):
        return log
    ends = []
    for n, key in enumerate(own):
        entry = next((e for e in reversed((view.get(key) or {}).get("log") or []) if e.get("kind") == "completed"), {})
        ends.append((entry.get("tick") or 0, n, own[key]["label"], entry.get("text") or ""))
    ends.sort()
    last = next((end for end in reversed(ends) if end[3] == log[at].get("text") and _own_words(end[2], end[3])), None)
    if last is None:
        return log
    told = {entry.get("text") for entry in log}
    texts = [PART_DONE % _stopped(text) if _own_words(label, text) else text
             for _, _, label, text in (end for end in ends if end is not last) if text and text not in told]
    return [*log[:at], *({"kind": "note", "text": text} for text in texts),
            dict(log[at], text=PART_DONE % _stopped(last[3]) + ALL_DONE), *log[at + 1:]]


def as_it_ended(module, quests, *, root=".") -> Dict[str, Any]:
    """The ended ``quests`` ({id: entry}) with parts as the writer of the player's journal reads them: one whose own parts
    are all done was done, and passed over nothing, though the engine closed it before an earlier one; and it is told as
    done, part by part. Where the storyteller said why the story went ahead, that stays as it stands. Never the
    storyteller's or the reviewer's text."""
    module = (module or "").replace(" ", "_")
    parts = {key: own for key, own in played_parts(root, module).items() if (quests.get(key) or {}).get("status") == COMPLETED}
    view, out = quest_view(module, root=root) or {} if parts else {}, dict(quests)
    titles = _titles(module, root) if parts else {}
    engines = {clean(WENT_ON % name)[0] for name in (*titles, *titles.values())}  # its own reasons, as _ahead writes them
    for ident, own in parts.items():
        if all((view.get(key) or {}).get("status") == "completed" for key in own):
            out[ident] = dict(quests[ident], log=_told_as_done(own, view, [
                dict(entry, ahead=[], reason="", text=entry.get("text") or _brought(own, view) or "")
                if entry.get("ahead") and (entry.get("reason") or "") in engines else entry
                for entry in quests[ident].get("log") or []]))
    return out


def _close_with_parts(module, root) -> List[str]:
    """Complete every quest whose parts are all completed, once: one the DM
    reopens stays open. Returns the ids closed here."""
    from core.managers import checks_state
    from core.nql import occupants

    closed: List[str] = []
    for ident, own in played_parts(root, module).items():
        view = quest_view(module, root=root) or {}
        ahead = {key: quest_parts.before(own, key) for key in own}
        for key in own:  # who did a later deed has done what it needs
            record = view.get(key) or {}
            if (record.get("status") in ("unstarted", "started")
                    and any(key in ahead[other] and (view.get(other) or {}).get("status") == "completed" for other in own)
                    and not any(entry.get("kind") == "reopened" for entry in record.get("log") or [])):
                _part_done(module, key, own[key], root)
        view = quest_view(module, root=root) or {}
        record = view.get(ident)
        if (not record or record.get("status") not in ("unstarted", "started")
                or any((view.get(key) or {}).get("status") != "completed" for key in own)):
            continue
        ended = _begun_before(ident, set().union(*map(quest_parts.rooms, own.values())), view, module, root)
        if ended is None:
            continue
        text = _brought(own, view)
        line = _done_line(module, ident, view, ended, text, root)
        request_id = "parts:%s:%s" % (module, ident)
        answer = occupants.request(line, request_id, root=root, bounded=True)
        if not answer or not answer.get("ok") or answer.get("historical"):
            if not (answer or {}).get("historical"):
                warning("QUESTS: %s not closed with its parts (%s)" % (ident, (answer or {}).get("fault")),
                        category="plot_updates")
            continue
        closed += [*ended, ident]
        checks_state.add_quest_note(request_id, _closed_note(ident, text or ""), kind="typed_close")
        info("QUESTS: %s/%s closed with its last part" % (module, ident), category="plot_updates")
    return closed


def _begin_with_parts(module, root) -> None:
    """Begin every main step that is ready and has a part done, once: the party is at it,
    though nobody said so. A side quest is offered by the storyteller, not by a deed."""
    from core.nql import occupants

    view = quest_view(module, root=root) or {}
    waiting = [ident for ident, own in played_parts(root, module).items()
               if (view.get(ident) or {}).get("status") == "unstarted"
               and any((view.get(key) or {}).get("status") == "completed" for key in own)]
    if not waiting:
        return
    for point in (module_plot(module, root=root) or {}).get("plotPoints") or []:
        if point.get("id") in waiting and point.get("ready"):
            request_id = "begun:%s:%s" % (module, point["id"])
            line = "start quest %s;" % q(quest_id(module, point["id"]))
            answer = occupants.request(line, request_id, root=root, bounded=True)
            if answer and answer.get("ok"):
                owe_journal(module, root=root)  # the player's journal tells of it now
                info("QUESTS: %s begun with its first part" % request_id, category="plot_updates")
            else:
                warning("QUESTS: %s not begun (%s)" % (point["id"], (answer or {}).get("fault")), category="plot_updates")


def _completion_places(blocks, module) -> Tuple[str, ...]:
    from core.nql import occupants
    ids = set()
    for _, block in blocks:
        ids.update(block.get("visited") or [])
        ids.update(item.get("locationId") for item in block.get("resolved") or [])
    return tuple(sorted(occupants.place_id(module, i) for i in ids))


def _completion_met(block, module, places, root=None) -> bool:
    """True when any visited place is on the engine's map as visited, or any
    named occupant has ended there, none of it left, by an outcome other than
    fleeing (who fled can come back). With ``root`` also when the engine has it on record that
    a puzzle of `solved` is, or that they stood down (#2577). That only where the author says so by `standsDown`: a
    truce with the villain does not end "Defeat the villain"."""
    from core.nql import event_xp, occupants
    if root is not None and block.get("solved") and event_xp.solved_puzzles(module, root) & set(block["solved"]):
        return True
    for location_id in block.get("visited") or []:
        if (places.get(occupants.place_id(module, location_id)) or {}).get("visited") is True:
            return True
    for item in block.get("resolved") or []:
        place = places.get(occupants.place_id(module, item.get("locationId"))) or {}
        ids = {"occ:%s/%s/%s" % (module, item.get("locationId"), item.get("occupant")), item.get("home")}
        if root is not None and item.get("standsDown") is True and ids & event_xp.stood_down(root):
            return True
        if any(o.get("id") in ids for o in place.get("present") or []):
            continue
        for occupant in place.get("resolved") or []:
            tally = occupant.get("tally") or []
            if occupant.get("id") in ids and any(t.get("outcome") != "fled" for t in tally):
                return True
    return False


def _closed_note(ident, impact) -> str:
    return ("QUEST: %s is complete in the quest record, its authored condition met (%s). Do not send an "
            "updatePlot for it; tell the player only what the scene shows." % (ident, impact))


def _close_parts(module, parts, places, done, root) -> None:
    """Complete each open part that is done by the game's own records, once; what another one
    comes `after` first. The checks made until then are none of its deeds, now or later."""
    from core.managers import checks_state

    view = quest_view(module, root=root) or {}
    seen = quest_parts.Seen(module, places, root=root)
    waiting = {key: own for own in parts.values() for key in own
               if (view.get(key) or {}).get("status") in ("unstarted", "started")}
    too_early, by = dict(seen.checks.get("partsAfter") or {}), {}
    for key, own in sorted(waiting.items(), key=lambda row: len(quest_parts.before(row[1], row[0]))):
        name = "%s/%s" % (module, key)
        after = max([too_early.get(name, quest_parts.NOT_BY_CHECK), quest_parts.without_its_thing(own[key], seen),
                     *(by.get(other, seen.checks.get("placeCount", 0)) for other in quest_parts.needs(own, key, waiting))])
        number = None if "part:%s:%s" % (module, key) in done else quest_parts.met(own[key], seen, _completion_met, after)
        if number is not None and _part_done(module, key, own[key], root):
            by[key] = number
        elif after > 0:
            too_early[name] = after
    checks_state.keep_parts_after(too_early)


# Going on (#2577) ----------------------------------------------------------
# The main line is a chain, and most of its steps close only when the
# storyteller says so. A step that nobody closed must not hold up the story:
# at the place of the next step, that one may be taken up; and once the party is
# past a step, by the engine's own ticks, it is over. Only ids, places, statuses
# and ticks are read. A step whose deed the game can still see undone is passed
# only on ground that is new since it began: not by going home again. One that
# has parts, some of them open, is ended by nothing but a later step that is over.

def _step_places(plot) -> Dict[str, set]:
    """{main step: the rooms of its `completion` and of its parts, or else its location (a room or an area)}."""
    out = {}
    for ident, parent, record in entries(plot):
        if parent is not None or not isinstance(ident, str):
            continue
        block = record.get("completion")
        block = block if isinstance(block, dict) else {}
        rooms = {x for x in block.get("visited") or [] if isinstance(x, str)}
        rooms |= {x.get("locationId") for x in block.get("resolved") or [] if isinstance(x, dict)}
        rooms = rooms.union(*map(quest_parts.rooms, quest_parts.read(record)))
        out[ident] = rooms or {record.get("location")}
    return out


def _party_at(module, root) -> set:
    """The ids of the party's place and area, or nothing when it is not in this module."""
    party = safe_read_json(os.path.join(root, "party_tracker.json"), quiet=True)
    if not isinstance(party, dict) or str(party.get("module") or "").replace(" ", "_") != module:
        return set()
    world = party.get("worldConditions") or {}
    return {world.get("currentLocationId"), world.get("currentAreaId")} - {None, ""}


def _deeds(blocks, parts) -> Dict[str, Dict[str, Any]]:
    """{entry: its typed `completion`, or {"parts": the ids of its parts}}."""
    return {**dict(blocks), **{ident: {"parts": list(own)} for ident, own in parts.items()}}


def _stand(deed, view) -> set:
    """The statuses of the parts of this typed deed; empty when it has none."""
    return {str((view.get(key) or {}).get("status")) for key in (deed or {}).get("parts") or ()}


def _deed(ident, deeds, view, module, root) -> str:
    """What the engine can see of the deed of this step: "done", "undone" (a part is open, or
    somebody whom it names still stands, here or elsewhere, or fled from here; no answer counts
    as undone), "gone": all whom it names have ended somewhere else, in whatever way, or
    "untold": it has no typed deed, names somebody the engine has no record of, or lost a part
    for good."""
    from core.nql import occupants

    block = deeds.get(ident)
    if not block:
        return "untold"
    if "parts" in block:
        stand = _stand(block, view)
        return "done" if stand == {"completed"} else "undone" if stand & {"unstarted", "started"} else "untold"
    answer = occupants.request(view=_completion_places([(ident, block)], module), root=root, bounded=True)
    if not answer or not answer.get("ok"):
        return "undone"
    if _completion_met(block, module, _by_place(answer), root):
        return "done"
    known = {o.get("id"): o for o in (answer.get("live_state") or {}).get("occupants") or []}

    named = [(row, on_record(row, module, known)) for row in block.get("resolved") or []]
    if block.get("visited") or any(person is not None and (
            person.get("count") != 0 or person.get("location") == occupants.place_id(module, row.get("locationId")))
            for row, person in named):
        return "undone"
    return "untold" if any(person is None for _, person in named) else "gone"


def _by_place(response) -> Dict[Any, Dict[str, Any]]:
    out = {}
    for place in response.get("locations") or []:
        ref = place.get("location")
        out[ref.get("id") if isinstance(ref, dict) else ref] = place
    return out


def _new_ground(rooms, since, module, root) -> bool:
    """Whether the party first came where it stands, one of these rooms, after this tick,
    by the engine's journal of its ways. The place it set out from has a departure first."""
    from core.nql import occupants

    for room in rooms:
        answer = occupants.request(journal_view={"place": occupants.place_id(module, room), "kind": ["departure", "arrival"]},
                                   root=root, create=False, bounded=True)
        found = sorted((((answer or {}).get("journal") or {}).get("entries") or []), key=lambda e: e["seq"])
        if found and found[0]["kind"] == "arrival" and since is not None and found[0]["tick"] > since:
            return True
    return False


def _may_pass(ident, rooms, view, deeds, module, root) -> bool:
    """Whether a party at the place of a later step (``rooms``) leaves this begun one behind."""
    return bool(rooms) and (_deed(ident, deeds, view, module, root) != "undone"
                            or _new_ground(rooms, _last(view[ident], "started", "reopened"), module, root))


def _left_since(rooms, since, module, root) -> bool:
    """Whether the party set out from one of these rooms at this tick or later: the clock
    often stands still from an arrival to the next departure."""
    from core.nql import occupants

    for room in rooms if since is not None else ():
        answer = occupants.request(journal_view={"place": occupants.place_id(module, room), "kind": ["departure"]},
                                   root=root, create=False, bounded=True)
        if any(e["tick"] >= since for e in ((answer or {}).get("journal") or {}).get("entries") or []):
            return True
    return False


def _offer_next(plot, module, root, deeds, places, view) -> None:
    """A step not begun is ready as well when the party stands at its place and what it waits
    for holds up nothing: a begun step that may be passed, one that failed, or one whose typed
    deed was done before its turn came. What it waits for stays listed."""
    steps = {p.get("id"): p for p in plot.get("plotPoints") or [] if isinstance(p, dict)}

    def passed(key, rooms):
        step = steps.get(key) or {}
        if step.get("status") == IN_PROGRESS:
            return _may_pass(key, rooms, view, deeds, module, root)
        return step.get("status") == "failed" or step.get("status") == NOT_STARTED and (
            _deed(key, deeds, view, module, root) == "done" and all(passed(x, rooms) for x in step.get("open") or []))

    try:
        waiting = [p for p in steps.values() if p.get("status") == NOT_STARTED and p.get("open")]
        here = _party_at(module, root) if waiting else set()
        for point in waiting:
            rooms = places.get(point.get("id"), set()) & here
            if rooms and all(passed(key, rooms) for key in point["open"]):
                point["ready"] = True
    except Exception as exc:  # fail forward: the step waits, as before
        from core.managers.campaign_manager import pass_visible_wait_interrupt

        pass_visible_wait_interrupt(exc)
        warning("QUESTS: the next step could not be offered (%s)" % exc, category="plot_updates")


def _begun_before(ident, rooms, view, module, root) -> Optional[List[str]]:
    """The begun steps that end with this one, whose typed deed was done in ``rooms``: each may be
    passed, and the party stood there: it is there, and this step is begun as well or some time
    has gone by since that began, or it has left from there since. One that failed is in nobody's
    way. Else None: then the step waits."""
    from core.nql import game_clock

    plot, here, now = played_plot(root, module), rooms & _party_at(module, root), game_clock.clock_tick(root)
    steps, deeds = _step_places(plot), _deeds(_played_blocks(plot, module, root), played_parts(root, module))
    begun = str(view[ident].get("status")) == "started"
    ended = []
    for key in map(_short, view[ident].get("open") or []):
        status = str((view.get(key) or {}).get("status")) if key in steps else None
        if status == "failed":
            continue
        since = _last(view.get(key) or {}, "started", "reopened")
        if status != "started" or since is None:
            return None
        if here and (begun or now is not None and now > since):
            if not _may_pass(key, here, view, deeds, module, root):
                return None
        elif here or _deed(key, deeds, view, module, root) == "undone" or not _left_since(rooms, since, module, root):
            return None
        ended.append(key)
    return ended


def _last(record, *kinds) -> Optional[int]:
    """The tick of the newest log entry of these kinds, or None."""
    return max((e["tick"] for e in record.get("log") or [] if e.get("kind") in kinds and type(e.get("tick")) is int), default=None)


def _end_line(module, ident, view, over, later, titles) -> str:
    """The engine line that ends a begun step without new words: its journal keeps what was told."""
    return "complete quest %s%s;" % (q(quest_id(module, ident)), _ahead(ident, view, over, later, titles))


def _ahead(ident, view, over, later, titles) -> str:
    """Why an entry is completed though it waits for more than ``over``; "" when it does not."""
    waits = [r for r in view[ident].get("open") or [] if _short(r) not in over]
    return " ahead because %s" % q(clean(WENT_ON % (titles.get(later) or later))[0]) if waits else ""


def _done_line(module, ident, view, ended, impact, root) -> str:
    """The engine lines that complete an entry whose deed is done, after the steps that end with it."""
    titles = _titles(module, root) if view[ident].get("open") else {}
    return "".join(_end_line(module, key, view, (), ident, titles) + "\n" for key in ended) + "complete quest %s%s%s;" % (
        q(quest_id(module, ident)), _ahead(ident, view, ended, ident, titles), "" if impact is None else " impact %s" % q(impact))


# Read in the plot as why such a step was completed without one before it.
WENT_ON = "the story went on to %s"


def _go_on(module, root, deeds) -> List[str]:
    """End every begun step that the party is past: a later one is completed, or is begun and
    the party stands at its place. One that failed ends nothing. Returns the closed ids."""
    from core.nql import occupants

    view = quest_view(module, root=root) or {}
    plot = played_plot(root, module)
    places, titles, parts = _step_places(plot), _titles(module, root), played_parts(root, module)
    begun = [ident for ident in places if str((view.get(ident) or {}).get("status")) == "started"]
    if not begun:
        return []
    here = _party_at(module, root)
    before = {ident: [_short(r) for r in (view.get(ident) or {}).get("requires") or []] for ident in places}

    def past(ident):
        since, seen = _last(view[ident], "started", "reopened"), set()
        again = _last(view[ident], "reopened") == since  # reopened: only what comes after it counts
        stand = _stand(deeds.get(ident), view)
        lacks = stand & {"unstarted", "started"} and "failed" not in stand  # it can still be done
        nexts = [key for key in places if ident in before[key]]
        while nexts:
            key = nexts.pop(0)
            if key in seen or key not in view:
                continue
            seen.add(key)
            nexts += [other for other in places if key in before[other]]
            status = str(view[key].get("status"))
            if status == "completed":
                at = _last(view[key], status)
            elif status == "started" and not lacks and _may_pass(ident, places[key] & here, view, deeds, module, root):
                at = _last(view[key], "started", "reopened")
            else:
                continue
            if at is not None and since is not None and (at > since or at == since and status == "completed" and not again):
                return key
        return None

    over: List[str] = []
    left = [(ident, later) for ident, later in ((ident, past(ident)) for ident in begun) if later]
    while left:  # a step after the ones it waits for
        ident, later = next((row for row in left if not any(row2[0] in before[row[0]] for row2 in left)), left[0])
        left.remove((ident, later))
        waits = [r for r in view[ident].get("open") or [] if _short(r) not in over]
        done = _last(view[ident], "reopened") is None and _deed(ident, deeds, view, module, root) == "done"
        if not waits and done:
            continue  # the typed closing that follows has the author's words
        request_id = "went-on:%s:%s:%d" % (module, ident, len(view[ident].get("log") or []))
        line = _end_line(module, ident, view, over, later, titles)
        brought = _brought(parts[ident], view) if done and ident in parts else None
        if brought:  # done before its turn: with what its parts brought, as if nothing had stood open before it
            line = line[:-1] + " impact %s;" % q(brought)
        answer = occupants.request(line, request_id, root=root, bounded=True)
        if not answer or not answer.get("ok"):
            warning("QUESTS: %s not ended (%s)" % (ident, (answer or {}).get("fault")), category="plot_updates")
            continue
        over.append(ident)
        info("QUESTS: the party is past %s, at %s: %s" % (ident, later, line), category="plot_updates")
    return over


# A step of visits (#2577) ----------------------------------------------------
# A main step that names only rooms has no deed the game could see, and a storyteller who
# never says that it is done leaves the party without a way on. The party's own ways end it:
# it was in all the rooms since the step was open to it, and it has gone on. Being there ends
# nothing (see _typed_blocks). So it is with a step that names somebody who has come to
# their end somewhere else since the author wrote it: that deed cannot be done any more. And a
# beast that the party got past, or a friendly person it left, holds up no story (lets_pass):
# the engine has them where they were, and the party's ways show that it has been there and
# stands where the next step is. Nor
# does this end the story: a step that no other one waits for keeps nobody from going on, and
# is the storyteller's to end.

# Read in the plot as what came of a step that nobody had told anything of.
BEEN_THERE = "the party was there and went on"


def _visit_steps(plot) -> Dict[str, List[str]]:
    """{main step: its rooms, those of whom it names among them}, for each with a typed
    `completion`. A step that has parts ends with them."""
    out = {}
    for ident, parent, record in entries(plot):
        block = record.get("completion")
        if (parent is None and isinstance(ident, str) and isinstance(block, dict)
                and block.get("version") == COMPLETION_VERSION and not record.get("parts")):
            out[ident] = list(dict.fromkeys([*(block.get("visited") or []),
                                             *(row.get("locationId") for row in block.get("resolved") or [])]))
    return out


def party_ways(live, module) -> Dict[str, List[Dict[str, Any]]]:
    """{room: when the party came to it and set out from it}, in the order of the engine's
    journal, as its document (``live``) holds it."""
    prefix, out = "loc:%s/" % module, {}
    for entry in ((live or {}).get("journal") or {}).get("entries") or []:
        if entry.get("kind") in ("arrival", "departure") and str(entry.get("place")).startswith(prefix):
            out.setdefault(entry["place"][len(prefix):], []).append(entry)
    return {room: sorted(rows, key=lambda e: e["seq"]) for room, rows in out.items()}


def open_since(record, view) -> Optional[int]:
    """The tick from which being there counts for this step: when all it waits for was over
    (at the very start for the first one), or when it was begun, if that was earlier; a
    reopened step starts anew. None while it waits, or when no log tells."""
    if record.get("open"):
        return None
    again = _last(record, "reopened")
    if again is not None:
        return again
    over = [_last(view.get(_short(r)) or {}, "completed") for r in record.get("requires") or []]
    known = [t for t in (None if None in over else max(over, default=0), _last(record, "started")) if t is not None]
    return min(known, default=None)


def places_owed(rooms, since, ways, here) -> List[str]:
    """Which of these rooms the party has not been in at this tick or later, in the author's
    order; ``here`` is where it stands. Who was there already and left later was there."""
    return [room for room in rooms if room not in here and not any(e["tick"] >= since for e in ways.get(room, ()))]


def _left_last(rooms, since, ways, here, now) -> bool:
    """Whether the party, which was in each of these rooms at this tick or later, is out of
    the one it came to last, at a later minute."""
    came = max(([e for e in ways.get(room, ()) if e["tick"] >= since] for room in rooms if ways.get(room)),
               key=lambda rows: rows[0]["seq"] if rows else -1, default=[])
    return bool(came) and came[0]["place"].rsplit("/", 1)[-1] not in here and now is not None and now > came[-1]["tick"]


def _visit_pass(module, root, plot, deeds) -> List[str]:
    """In authored order: end every step of visits that the party has seen and left since it
    was open to it, never while it stands in the last place: the whole stay is the
    storyteller's to play it. Never one that no other main step waits for. Begin the one that
    is open where the party stands. Whom a step names has to be dealt with, unless they ended
    elsewhere, or let the party pass and it stands where the next step is (lets_pass). One of
    the author's `arrivals` has its typed deed: being there. Returns the ended ids."""
    from core.nql import game_clock, occupants

    steps, places = _visit_steps(plot), _step_places(plot)
    ended, here = [], _party_at(module, root) if steps else set()
    if not here:
        return ended
    live = occupants._load(root) or {}
    ways, now = party_ways(live, module), game_clock.clock_tick(root)
    known = {row.get("id"): row for row in live.get("occupants") or []}
    for ident, rooms in steps.items():
        view = quest_view(module, root=root) or {}
        record = view.get(ident) or {}
        status, log = str(record.get("status")), record.get("log") or []
        since = open_since(record, view) if status in ("unstarted", "started") else None
        if since is None or status == "unstarted" and any(
                ident in map(_short, e.get("ahead") or []) for other in view.values() for e in other.get("log") or []):
            continue  # it waits, is over, or a later one was completed ahead of it: the story is past it
        after = [places[key] for key in places if ident in map(_short, (view.get(key) or {}).get("requires") or [])]
        over = after and not places_owed(rooms, since, ways, here) and _left_last(rooms, since, ways, here, now)
        # Past them: at a place that the next step names, and this one does not.
        past = over and here & set().union(*after) - set(rooms) and lets_pass(deeds.get(ident), module, known, root)
        if not past and (not over and (status != "unstarted" or not here.intersection(rooms)) or _deed(
                ident, deeds, view, module, root) != ("gone" if (deeds.get(ident) or {}).get("resolved") else "untold")):
            continue
        if over:
            told = any(e.get("text") for e in log)  # then its journal keeps what was told
            line = "complete quest %s%s;" % (q(quest_id(module, ident)), "" if told else " impact %s" % q(BEEN_THERE))
        else:
            line = "start quest %s;" % q(quest_id(module, ident))
        request_id = "%s:%s:%s:%d" % ("been-there" if over else "begun", module, ident, len(log))
        answer = occupants.request(line, request_id, root=root, bounded=True)
        if not answer or not answer.get("ok"):
            warning("QUESTS: %s not recorded (%s)" % (request_id, (answer or {}).get("fault")), category="plot_updates")
            continue
        if over:
            ended.append(ident)
        else:
            owe_journal(module, root=root)  # the player's journal tells of it now
        info("QUESTS: by the party's own ways, %s: %s" % (request_id, line), category="plot_updates")
    return ended


def _typed_pass(module, root, blocks, parts) -> List[str]:
    """One pass of the typed closing, in authored order. Returns the closed ids."""
    from core.managers import checks_state
    from core.nql import occupants, things

    closed: List[str] = []
    things.keep(module, quest_parts.ask_for_things(parts), root=root)
    named = [(key, quest_parts.ways(row)) for own in parts.values() for key, row in own.items()]
    # S8 R7: a busy fence gives None here; nothing closes on this pass,
    # and the next pass reads again.
    response = (occupants.request(view=_completion_places(blocks + named, module), root=root, bounded=True)
                if blocks or parts else None)
    if response and response.get("ok"):
        places = _by_place(response)
        live = response.get("live_state") or {}
        done = {r.get("id") for r in live.get("requests") or [] if isinstance(r, dict)}
        if parts:
            _close_parts(module, parts, places, done, root)
            closed += _close_with_parts(module, root)
        for ident, block in blocks:
            request_id = "typed:%s:%s" % (module, ident)
            if request_id in done or not _completion_met(block, module, places, root):
                continue
            record = next((r for i, _, r in entries(module_plot(module, root=root) or {}) if i == ident), None)
            view = quest_view(module, root=root) or {}
            if not record or is_closed(record) or ident not in view:
                continue
            ended = _begun_before(ident, {x.get("locationId") for x in block.get("resolved") or []}, view, module, root)
            if ended is None:
                continue
            impact, _ = clean(block.get("impact"))
            line = _done_line(module, ident, view, ended, impact or "", root)
            # S8 R7: a busy fence leaves it unrecorded; the next turn
            # sends it again under the same request id, so it lands once.
            answer = occupants.request(line, request_id, root=root, bounded=True)
            if not answer or not answer.get("ok"):
                warning("QUESTS: typed completion of %s not recorded (%s)"
                        % (ident, (answer or {}).get("fault")), category="plot_updates")
                continue
            closed += [*ended, ident]
            info("QUESTS: typed completion %s: %s" % (request_id, line), category="plot_updates")
            checks_state.add_quest_note(request_id, _closed_note(ident, impact), kind="typed_close")
        if closed and parts:  # a quest whose parts are done may have waited for one of these
            closed += _close_with_parts(module, root)
        if parts:
            _begin_with_parts(module, root)
    return closed


def owe_journal(module, *, root=".") -> None:
    """The next turn boundary refreshes the journal (a close whose travel
    update did not commit: the travel journal step did not run)."""
    _JOURNAL_OWED.add((os.path.abspath(root), (module or "").replace(" ", "_")))


def apply_typed_completions(module, *, root=".", journal=True) -> List[str]:
    """Close every ready entry whose typed condition is met, in authored
    order, so a chain closes in one pass. Each entry fires once: a quest the
    DM reopens stays open. The DM hears of it in the next DM Note; the player
    hears only what the DM tells them. Returns the closed ids. With
    journal=False the caller owns the journal step."""
    from core.combat.invocation import InvocationSupersededError
    from utils.capture.live_provider_call import LiveProviderSuperseded
    from utils.transient_filesystem import ReadOnlySaveStop
    module = (module or "").replace(" ", "_")
    closed: List[str] = []
    try:
        plot = played_plot(root, module)
        blocks, parts = _played_blocks(plot, module, root), played_parts(root, module)
        # The typed closing comes first and so is spent: what the DM reopens stays open.
        closed += _typed_pass(module, root, blocks, parts)
        passed = _go_on(module, root, _deeds(blocks, parts))
        closed += passed + (_typed_pass(module, root, blocks, parts) if passed else [])
        while True:  # the next step may be over by its typed deed, and one after it open here
            seen = _visit_pass(module, root, plot, _deeds(blocks, parts))
            typed = _typed_pass(module, root, blocks, parts) if seen else []
            closed += seen + typed
            if not typed:
                break
    except (InvocationSupersededError, LiveProviderSuperseded, ReadOnlySaveStop):
        # A superseded turn or a save stop ends the turn, not just the close (#1108).
        raise
    except Exception as exc:  # fail forward: the next turn looks again
        warning("QUESTS: typed completion skipped (%s)" % exc, category="plot_updates")
    key = (os.path.abspath(root), module)
    # S8 class 4 (H3): an owed refresh runs at each turn's upkeep until one
    # succeeds; a busy engine leaves the flag in the journal file.
    if journal and (closed or key in _JOURNAL_OWED or _journal_file_owed(module, root)):
        _JOURNAL_OWED.discard(key)
        journal_after_change(module)
    return closed
