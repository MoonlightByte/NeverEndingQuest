# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
"""The character under construction, block by block (D-CREATE-FLEX-1..3, #2090).

A reply names only what it adds or changes. Each block (an identity key, the picks of one choice id, the ability
scores, a package, a slot, what is worn, one creative field) is checked alone, with the same rules the finalize
uses, and kept; the rest stays as it was. Three layers:

- ``held``: what the last published turn left;
- ``standing``: held plus what this turn's replies have populated so far;
- the reply itself.

Absent keeps the standing value. null or "" goes back to the held value. A value replaces; a list replaces its
list and [] clears it. Nothing here reads prose: only typed keys and ids, compared whole.

Slot picks and worn items named before their package WAIT: they are stored with the others and become filled when
the package they belong to is known. Nothing marks a waiting id; ``checked`` derives it on every read, and only
what ``checked`` returns is filled.
"""
import copy
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from core.nql import creation_build, creation_scope, item_catalog, startup_rows
from core.nql.creation_scope import _Data, _class_points
from core.nql.startup_rows import _package_items

IDENTITY = ("class_key", "species_key", "background_key")
PACKAGES = ("background_package", "class_package")
# The items the note offers to ask next: three or four related ones per exchange (creation speed 5).
NEXT_LIMIT = 4


# The wear decision is optional. None means no decision; a supplied list
# (including a deliberate []) replaces it. The engine's filtered worn rows
# are not a decision. Losing the last chosen id cancels that choice.
def _retained_wear(decision: Optional[List[str]], remaining: List[str]) -> Optional[List[str]]:
    if not decision:
        return decision
    return remaining or None


def empty() -> Dict[str, Any]:
    return {"intent": dict({key: None for key in IDENTITY}, choices={}, ability_scores=None,
                           considering={"class_keys": [], "species_keys": [], "background_keys": []}),
            "starting_equipment": {"background_package": None, "class_package": None, "slot_picks": [], "equipped": None},
            "creative": {}}


class Merge(NamedTuple):
    standing: Dict[str, Any]          # the blocks after this reply
    problems: List[Dict[str, Any]]    # what this reply sent that the engine refuses, by block id
    unwritten: List[str]              # creative fields this reply sent that were not written
    aside: List[str]                  # blocks sent before what they belong to, and not kept
    dropped: Dict[str, List[Any]]     # what stood and no longer belongs, by block id
    leftovers: Dict[str, List[Any]]   # what this reply sent for a choice the build has left, not kept
    unfolded: Optional[Dict[str, Any]]  # an assignment sent with the background increase in it, kept as its base
    carried_left: List[str]  # carried-only ids sent in equipped and granted by the current build


class _Facts:
    """The data one merge reads, once."""

    def __init__(self) -> None:
        self.d = _Data()
        records = startup_rows.package_records()
        self.classes = records.classes if records else {}
        self.backgrounds = records.backgrounds if records else {}
        # Each slot: who can own it and in which package, with its item entry.
        self.slots: Dict[str, List[tuple]] = {}
        for kind, owners in (("class", self.classes),
                             ("background", {k: b["equipment_options"] for k, b in self.backgrounds.items()})):
            for owner, options in owners.items():
                for package, option in options.items():
                    for slot, item in startup_rows.package_slots(_package_items(option, kind)).items():
                        self.slots.setdefault(slot, []).append((kind, owner, package, item))
        self.ok = self.d.ok and records is not None

    def options(self, kind: str, intent: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if kind == "class":
            return self.classes.get(intent.get("class_key"))
        return (self.backgrounds.get(intent.get("background_key")) or {}).get("equipment_options")

    def class_package_id(self, cls: Any) -> Optional[str]:
        """The choice id that is the class's starting package (its typed shape, not its name)."""
        if not self.d.ok or cls not in self.d.classes():
            return None
        return next((cid for cid, point in _class_points(cls, self.d) if isinstance(point.get("option_items"), dict)), None)


def _package_option(facts: _Facts, kind: str, blocks: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    options = facts.options(kind, blocks["intent"]) or {}
    return options.get(blocks["starting_equipment"].get(kind + "_package"))


def _chosen_items(facts: _Facts, blocks: Dict[str, Any]) -> List[tuple]:
    out = []
    for kind in ("class", "background"):
        option = _package_option(facts, kind, blocks)
        if option is not None:
            out += _package_items(option, kind)
    return out


def _bound_pick(facts: _Facts, blocks: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The slot a background's tool choice binds ("same as above"), filled with the player's own tool pick once that
    is known and the chosen package has the slot. Never the other way: a slot's text says nothing about the tool."""
    background = facts.backgrounds.get(blocks["intent"].get("background_key")) or {}
    slot = (background.get("tool_choice") or {}).get("binds_slot")
    if not slot or slot not in startup_rows.package_slots(_chosen_items(facts, blocks)):
        return None
    picks = blocks["intent"]["choices"].get(creation_scope.background_tool_id(background))
    return {"slot": slot, "display_name": picks[0]} if picks else None


def _slot_state(facts: _Facts, blocks: Dict[str, Any], pick: Dict[str, Any]) -> tuple:
    """("filled" | "waiting" | "gone" | "refused", why). gone: its owner is known and is another."""
    slot = pick.get("slot")
    owners = facts.slots.get(slot) if isinstance(slot, str) else None
    if set(pick) not in ({"slot", "catalog_id"}, {"slot", "display_name"}) or not all(isinstance(v, str) for v in pick.values()):
        return "refused", "a slot pick is an object with slot and either catalog_id or display_name"
    if not owners:
        return "refused", "slot_picks names slot %r, which no package has" % slot
    chosen = startup_rows.package_slots(_chosen_items(facts, blocks))
    if slot in chosen:
        problem = startup_rows.slot_pick_problem(slot, chosen[slot], pick)
        return ("refused", problem) if problem else ("filled", None)
    possible, other_owner = [], False
    for kind, owner, package, item in owners:
        named = blocks["intent"].get(kind + "_key")
        if named is not None and named != owner:
            other_owner = True
        elif blocks["starting_equipment"].get(kind + "_package") is None:
            possible.append(item)
    if possible:
        problems = [startup_rows.slot_pick_problem(slot, item, pick) for item in possible]
        return ("refused", problems[0]) if all(problems) else ("waiting", None)
    if other_owner:
        return "gone", None
    return "refused", "slot_picks names slot %r, which the chosen packages do not have" % slot


def _worn_state(facts: _Facts, blocks: Dict[str, Any], item_id: Any, filled: List[Dict[str, Any]]) -> tuple:
    if not isinstance(item_id, str) or item_catalog.entry(item_id) is None:
        return "refused", "equipped lists %r, which the item catalog does not have" % (item_id,)
    if any(_package_option(facts, kind, blocks) is None for kind in ("class", "background")):
        return "waiting", None
    items = _chosen_items(facts, blocks)
    ids = [i["catalog_id"] for _, i in items if isinstance(i.get("catalog_id"), str)
           and not isinstance(i.get("choose_one"), list)]
    ids += [p["catalog_id"] for p in filled if "catalog_id" in p]
    if not startup_rows.outside_items([item_id], ids):
        return "filled", None
    done = {p["slot"] for p in filled}
    for slot, item in startup_rows.package_slots(items).items():
        if slot not in done and item_id in (item.get("choose_one") or []):
            return "waiting", None  # its slot is not picked yet
    return "refused", "equipped lists %r, which the chosen packages do not give" % (item_id,)


def _gear(facts: _Facts, blocks: Dict[str, Any]) -> Dict[str, Any]:
    """The gear blocks sorted by state: filled picks and worn ids, the waiting ones, and the rest."""
    equipment = blocks["starting_equipment"]
    out: Dict[str, Any] = {"slots": [], "worn": [], "waiting_slots": [], "waiting_worn": [], "gone": [], "refused": []}
    bound = _bound_pick(facts, blocks)
    seen = {bound["slot"]} if bound else set()
    out["slots"] += [bound] if bound else []
    for pick in equipment.get("slot_picks") or []:
        if bound and pick.get("slot") == bound["slot"]:
            continue
        state, why = _slot_state(facts, blocks, pick)
        if isinstance(pick.get("slot"), str) and pick["slot"] in seen:
            state, why = "refused", "slot_picks names slot %r twice; give one pick per slot" % pick.get("slot")
        seen.add(pick.get("slot") if isinstance(pick.get("slot"), str) else None)
        if state in ("filled", "waiting"):
            out["slots" if state == "filled" else "waiting_slots"].append(pick)
        else:
            out[state].append(("slot", pick, why))
    for item_id in equipment.get("equipped") or []:
        state, why = _worn_state(facts, blocks, item_id, out["slots"])
        if state in ("filled", "waiting"):
            out["worn" if state == "filled" else "waiting_worn"].append(item_id)
        else:
            out[state].append(("worn", item_id, why))
    return out


def checked(blocks: Dict[str, Any], facts: Optional[_Facts] = None) -> Dict[str, Any]:
    """The same blocks with only what is filled: the waiting slot picks and worn items left out. Everything
    that shows, counts, compares or grants the gear reads this."""
    facts = facts or _Facts()
    gear = _gear(facts, blocks)
    out = copy.deepcopy(blocks)
    out["starting_equipment"]["slot_picks"] = copy.deepcopy(gear["slots"])
    if blocks["starting_equipment"].get("equipped") is not None:
        out["starting_equipment"]["equipped"] = _retained_wear(
            blocks["starting_equipment"]["equipped"], list(gear["worn"]))
    return out


def waiting(blocks: Dict[str, Any], facts: Optional[_Facts] = None) -> List[str]:
    gear = _gear(facts or _Facts(), blocks)
    return [p["slot"] for p in gear["waiting_slots"]] + list(gear["waiting_worn"])


def starting_wear(blocks: Dict[str, Any], sheet: Dict[str, Any]) -> List[str]:
    """An explicit loadout (even []) wins. Only an undecided loadout has both hands free by default."""
    from core.nql.class_conditions import unarmored_formulas

    gear = blocks["starting_equipment"]
    if gear.get("equipped") is not None:
        return list(gear["equipped"])
    training = (sheet.get("proficiencies") or {}).get("armor") or []
    strength = (sheet.get("abilities") or {}).get("strength")
    unarmored = {cls: shield for cls, _, shield in unarmored_formulas()}
    cls = blocks["intent"]["class_key"]
    slots = {p["slot"]: p.get("catalog_id") for p in gear["slot_picks"]}
    worn = {}
    for _, item in _chosen_items(_Facts(), blocks):
        key = item.get("catalog_id") or slots.get(item.get("slot"))
        entry = item_catalog.entry(key) if key else None
        if not entry or entry.get("kind") != "armor":
            continue
        category = (entry.get("neq_armor") or {}).get("armor_category")
        if creation_build.ARMOR_LABELS.get(category) not in training:
            continue
        shield = category == "shield"
        if cls in unarmored and not (shield and unarmored[cls]):
            continue
        minimum = item_catalog.armor_strength(entry)
        if minimum and (type(strength) is not int or strength < minimum):
            continue
        worn.setdefault("shield" if shield else "body", key)
    return list(worn.values())


def gear_preview(blocks: Dict[str, Any], sheet: Dict[str, Any]) -> Tuple[List[str], Dict[str, Any]]:
    """The chosen gear lines and the sheet used to preview what is worn."""
    facts = _Facts()
    gear = _gear(facts, blocks)
    picked = {p["slot"]: p for p in gear["slots"]}
    lines = []
    for kind in ("class", "background"):
        option = _package_option(facts, kind, blocks)
        label = "%s package" % kind.capitalize()
        if option is None:
            lines.append("%s: not chosen yet" % label)
            continue
        names = []
        for _, item in _package_items(option, kind):
            slot = item.get("slot") if isinstance(item.get("slot"), str) else None
            pick = picked.get(slot)
            if slot and pick is None:
                name = "%s (not chosen yet)" % (item.get("uncatalogued") or "one of: %s" % ", ".join(
                    facts.d.catalog.get(i, i) for i in item.get("choose_one") or []))
            elif slot:
                name = pick.get("display_name") or facts.d.catalog.get(pick.get("catalog_id"), "")
            else:
                name = facts.d.catalog.get(item.get("catalog_id")) or item.get("uncatalogued") or ""
            count = int(item.get("quantity") or 1)
            names.append("%s x%d" % (name, count) if count > 1 else name)
        gold = int((option.get("coins") or {}).get("gp") or 0)
        lines.append("%s %s: %s" % (label, blocks["starting_equipment"][kind + "_package"], ", ".join(
            [n for n in names if n] + (["%d gold" % gold] if gold else []))))
    # #2147: a carried-only item (a focus, a holy symbol) is told from the chosen packages, whatever equipped says, so
    # the sheet reads the same whether or not the guide lists it; the worn and held lines and their form leave it out.
    equipped = starting_wear(blocks, sheet) if blocks["starting_equipment"].get("equipped") is None else gear["worn"]
    worn = [i for i in equipped if i not in facts.d.carried]
    never = _carried_only(facts, blocks, picked)
    if not worn:
        return lines + _worn_lines(facts, [], never), sheet
    rows, trial = startup_rows.worn_preview(sheet, _chosen_items(facts, blocks), gear["slots"], worn)
    return lines + _worn_lines(facts, rows, never), trial


def _carried_only(facts: _Facts, blocks: Dict[str, Any], picked: Dict[str, Dict[str, Any]]) -> List[str]:
    """The chosen packages' items whose catalog type is carried, never worn or held (#2147), in package order: a
    fixed item by its catalog id, a slot by its filled pick (a slot not picked yet gives none)."""
    out: List[str] = []
    for _, item in _chosen_items(facts, blocks):
        slot = item.get("slot") if isinstance(item.get("slot"), str) else None
        item_id = (picked.get(slot) or {}).get("catalog_id") if slot else item.get("catalog_id")
        if item_id in facts.d.carried and item_id not in out:
            out.append(item_id)
    return out


def _worn_lines(facts: _Facts, worn: List[Tuple[str, bool, Optional[bool]]], never: List[str]) -> List[str]:
    """What is worn and what is held, split by the save's hand rule (worn_preview); one line while nothing is
    equipped, or without the sheet (no hand rule to read). The chosen packages' carried-only items (#2147: a focus;
    not ammunition, which keeps its own handling) are in their own tail, apart from the hands-full one."""
    names = lambda rows: ", ".join(facts.d.catalog.get(i, i) for i in rows)
    rest = [w for w in worn if w[0] not in facts.d.carried]
    full = names(i for i, carried, _ in rest if carried)
    tail = "; carried (hands full): %s" % full if full else ""
    if never:
        tail += "; carried, never worn or held: %s" % names(never)
    if not worn or any(hand is None for _, _, hand in worn):
        return ["Worn or held: %s%s" % (names(i for i, carried, _ in rest if not carried) or "nothing chosen yet", tail)]
    return ["Worn: %s" % (names(i for i, carried, hand in rest if not carried and not hand) or "nothing"),
            "Held: %s%s" % (names(i for i, carried, hand in rest if not carried and hand) or "nothing", tail)]


_METHODS = {"standard_array": "Standard Array", "point_buy": "Point Buy", "random": "Rolled"}


def _class_name(facts: _Facts, key: str) -> str:
    return ((facts.d.progression.get("classes") or {}).get(key) or {}).get("name") or key.capitalize()


def _choice_label(facts: _Facts, intent: Dict[str, Any], cid: str, issued: Dict[str, Dict[str, Any]]) -> str:
    """The choice's name; where two issued choices share it, with where this one comes from."""
    point = issued[cid]
    if [p["name"] for p in issued.values()].count(point["name"]) < 2:
        return point["name"]
    source = point.get("feature")
    if not source and cid.startswith("species."):
        source = facts.d.species()[intent["species_key"]]["name"]
    if not source:
        ref = (facts.d.backgrounds()[intent["background_key"]].get("feat_ref") or {}).get("feat_key")
        source = next((f["name"] for f in facts.d.choices["feats"] if f.get("key") == ref), None)
    return "%s (%s)" % (point["name"], source) if source else point["name"]


def _option_name(facts: _Facts, point: Dict[str, Any], pick: Any) -> str:
    spell = point.get("from_spellbook") or isinstance(point.get("options"), list)
    return facts.d.spell_name.get(pick, str(pick)) if spell else str(pick)


# --- dropping what no longer belongs ---

def _values(blocks: Dict[str, Any]) -> Dict[str, List[Any]]:
    """Every gated block as {block id: values}; the shape a drop is reported in."""
    intent, equipment = blocks["intent"], blocks["starting_equipment"]
    out = {cid: list(picks) for cid, picks in intent["choices"].items()}
    if (intent["ability_scores"] or {}).get("assignment"):
        out["ability_scores.assignment"] = [intent["ability_scores"]["assignment"]]
    if equipment["background_package"] is not None:
        out["starting_equipment.background_package"] = [equipment["background_package"]]
    for pick in equipment["slot_picks"]:
        out["starting_equipment.slot:%s" % pick.get("slot")] = [pick.get("catalog_id") or pick.get("display_name")]
    if equipment["equipped"]:
        out["starting_equipment.equipped"] = list(equipment["equipped"])
    return out


def _lost(before: Dict[str, List[Any]], after: Dict[str, List[Any]]) -> Dict[str, List[Any]]:
    out = {key: [v for v in values if v not in after.get(key, [])] for key, values in before.items()}
    return {key: values for key, values in out.items() if values}


def still_lost(lost: Dict[str, List[Any]], held: Dict[str, Any], standing: Dict[str, Any]) -> Dict[str, List[Any]]:
    """Of what a turn's replies dropped: what the player had when the turn began and has nothing in place of now."""
    # checked() adds the slot the tool choice fills; what is stored (waiting gear too) comes first.
    was, now = _values(held), dict(_values(checked(standing)), **_values(standing))
    out = {key: [v for v in values if v in was.get(key, [])] for key, values in lost.items()
           if key not in now or key == "starting_equipment.equipped"}
    return {key: values for key, values in _lost(out, now).items()}


def _remaining_equipped(facts: _Facts, blocks: Dict[str, Any]) -> List[str]:
    """Keep hand order and only as many copies as the unchanged package grants."""
    equipment = blocks["starting_equipment"]
    slots = {p["slot"]: p.get("catalog_id") for p in equipment["slot_picks"]}
    remaining = []
    for _, item in _chosen_items(facts, blocks):
        item_id = item.get("catalog_id") or slots.get(item.get("slot"))
        if item_id:
            remaining.extend([item_id] * (item.get("quantity") or 1))
    kept = []
    for item_id in equipment["equipped"]:
        if item_id in remaining:
            kept.append(item_id)
            remaining.remove(item_id)
    return kept


def _switch(facts: _Facts, blocks: Dict[str, Any], key: str, value: Any,
            held: Dict[str, Any], wear_choice: Optional[List[str]]) -> None:
    """Set an identity key. A change from one value to another drops the gear of the old one and the picks it
    issued; a change back to the held value brings back what the player had under it. Arrival (from null) drops
    nothing."""
    intent, equipment = blocks["intent"], blocks["starting_equipment"]
    old = intent[key]
    if value == old:
        return
    kind = {"class_key": "class", "background_key": "background"}.get(key)
    mine = {slot for slot, owners in facts.slots.items() if any(k == kind for k, _, _, _ in owners)}
    if old is not None:
        if kind:
            equipment[kind + "_package"] = None
            equipment["slot_picks"] = [p for p in equipment["slot_picks"] if p.get("slot") not in mine]
            if equipment["equipped"]:
                equipment["equipped"] = _remaining_equipped(facts, blocks) or None
    before = set(creation_scope.issued_points(intent, facts.d)) if old is not None else set()
    intent[key] = value
    if old is not None:
        after = creation_scope.issued_points(intent, facts.d)
        intent["choices"] = {c: p for c, p in intent["choices"].items() if c not in before or c in after}
    if value is None or value != held["intent"][key]:
        return
    issued = creation_scope.issued_points(held["intent"], facts.d)
    for cid, picks in held["intent"]["choices"].items():
        if cid in issued and cid not in intent["choices"]:
            intent["choices"][cid] = list(picks)
    if kind:
        was = held["starting_equipment"]
        equipment[kind + "_package"] = equipment[kind + "_package"] or was[kind + "_package"]
        have = {p.get("slot") for p in equipment["slot_picks"]}
        equipment["slot_picks"] += [copy.deepcopy(p) for p in was["slot_picks"]
                                    if p.get("slot") in mine and p.get("slot") not in have]
        # Undo the identity, not a separate decision on this player turn.
        # _settle checks the retained ids against the restored packages.
        equipment["equipped"] = copy.deepcopy(was["equipped"] if wear_choice is None else wear_choice)


def _tie_class_package(facts: _Facts, blocks: Dict[str, Any]) -> None:
    """The class package is one block written in two places: its choice id and class_package."""
    cid = facts.class_package_id(blocks["intent"]["class_key"])
    picks = blocks["intent"]["choices"].get(cid) if cid else None
    blocks["starting_equipment"]["class_package"] = picks[0] if picks else None


def _settle(facts: _Facts, blocks: Dict[str, Any], rolled: Optional[List[int]]) -> None:
    """Drop every block the engine would refuse now, until none is left. Used on blocks this reply did not send."""
    intent, equipment = blocks["intent"], blocks["starting_equipment"]
    while True:
        problems = creation_scope.choice_problems(intent, facts.d)
        if not problems:
            break
        _drop_refused(intent["choices"], problems)
    _tie_class_package(facts, blocks)
    for kind in ("class", "background"):
        if equipment[kind + "_package"] is not None and _package_option(facts, kind, blocks) is None:
            equipment[kind + "_package"] = None
    scores = intent["ability_scores"]
    if scores and scores.get("assignment") is not None and creation_build.base_scores(facts.d, scores, rolled)[1]:
        scores["assignment"] = None
    bound = _bound_pick(facts, blocks)
    if bound:  # a pick that stood for the bound slot and is not the tool pick is gone, and reported as dropped
        equipment["slot_picks"] = [p for p in equipment["slot_picks"] if p == bound or p.get("slot") != bound["slot"]]
    while True:
        gear = _gear(facts, blocks)
        if not gear["gone"] and not gear["refused"]:
            break
        equipment["slot_picks"] = gear["slots"] + gear["waiting_slots"]
        equipment["equipped"] = _retained_wear(equipment["equipped"], gear["worn"] + gear["waiting_worn"])


def _drop_refused(choices: Dict[str, Any], problems: List[Dict[str, Any]]) -> None:
    """Take the refused picks out. What is no longer offered, repeated or not held goes first; what is left may then
    fit its count. A list that is too long is dropped whole: the engine never chooses among the player's picks."""
    for problem in [p for p in problems if "options" in p] or problems:
        picks = choices.pop(problem["choice_id"], None) or []
        rest = (creation_scope.distinct(picks) if problem["problem"] == "repeated" else
                [p for p in picks if p not in problem["options"]] if "options" in problem else [])
        if rest:
            choices[problem["choice_id"]] = rest


def settle(blocks: Dict[str, Any], *, rolled: Optional[List[int]] = None) -> tuple:
    """(blocks read back from a saved interview as the engine would hold them now, what was dropped). Data that
    cannot be read changes nothing."""
    facts = _Facts()
    out = copy.deepcopy(blocks)
    if facts.ok:
        cls, package = out["intent"]["class_key"], out["starting_equipment"]["class_package"]
        cid = facts.class_package_id(cls)
        picks = out["intent"]["choices"].get(cid) if cid else None
        if picks and package is not None and picks != [package]:
            # An interview saved before the two were one block: neither record can be trusted.
            del out["intent"]["choices"][cid]
        elif cid and not picks and package is not None:
            out["intent"]["choices"][cid] = [package]
        for key, keys in (("class_key", facts.d.classes()), ("species_key", facts.d.species()),
                          ("background_key", facts.d.backgrounds())):
            if out["intent"][key] not in keys:
                out["intent"][key] = None
        _settle(facts, out, rolled)
    return out, _lost(_values(blocks), _values(out))


# --- one reply ---

def merge(held: Dict[str, Any], standing: Dict[str, Any], reply: Dict[str, Any], *, rolled: Optional[List[int]] = None,
          previous=frozenset, alignments: Optional[List[str]] = None, held_preview_matches=None,
          wear_choice: Optional[List[str]] = None) -> Merge:
    """The blocks after this reply. previous(): the choice ids earlier scopes of this interview issued; a pick
    under one the new scope does not issue is a switch's leftover, dropped and never refused."""
    facts = _Facts()
    sent = reply.get("intent") or {}
    if sent.get("start_over") is True:
        # The player starts over: nothing of the old build stands or comes back; the engine's roll and the
        # adventure are not in the blocks and stay. The rest of this reply is the new character's.
        held, standing, wear_choice = empty(), empty(), None
    if held["starting_equipment"]["equipped"] is None and wear_choice is None:
        wear_choice = standing["starting_equipment"]["equipped"]
    out = copy.deepcopy(standing)
    intent, equipment = out["intent"], out["starting_equipment"]
    problems: List[Dict[str, Any]] = []
    aside: List[str] = []
    leftovers: Dict[str, List[Any]] = {}
    lost: Dict[str, List[Any]] = {}
    stood = _values(out)

    for key in IDENTITY:
        if key in sent:
            _switch(facts, out, key, sent[key] if sent[key] else held["intent"][key], held, wear_choice)
    lost.update(_lost(stood, _values(out)))
    if "considering" in sent:
        intent["considering"] = dict(intent["considering"], **copy.deepcopy(sent["considering"]))
    unfolded: List[Dict[str, Any]] = []
    _merge_scores(facts, held, intent, sent, rolled, problems, aside, unfolded,
                  final=reply.get("decision") == "finalize_character", held_preview_matches=held_preview_matches)
    gear = reply.get("starting_equipment") or {}
    _merge_choices(facts, held, out, sent.get("choices") or {}, gear, previous, problems, leftovers, lost)
    _merge_gear(facts, held, out, gear, problems, aside, leftovers)
    _asked_and_sent(facts, standing, out, reply, problems)
    carried_left: List[str] = []
    if facts.ok:
        now = _values(out)
        _settle(facts, out, rolled)
        for key, values in _lost(now, _values(out)).items():
            lost[key] = lost.get(key, []) + values
        equipped = equipment["equipped"] or []
        if any(isinstance(i, str) and i in facts.d.carried for i in equipped):
            # Wait for normal validation to finish so a refused or waiting id keeps its usual path.
            carried = facts.d.carried.intersection(_gear(facts, out)["worn"])
            equipment["equipped"] = _retained_wear(equipped, [i for i in equipped if i not in carried])
            carried_left = list(dict.fromkeys(
                i for i in gear.get("equipped") or [] if isinstance(i, str) and i in carried
            ))
    unwritten = _merge_creative(held, out["creative"], reply.get("creative") or {}, alignments)
    return Merge(out, problems, unwritten, aside, lost, leftovers, unfolded[-1] if unfolded else None, carried_left)


def _asked_and_sent(facts, standing, out, reply, problems) -> None:
    """#2090 (D-AUTH-1): a reply that asks the player about a choice and fills it in the same answer guessed it. Its
    picks for that id are not kept: the value before this reply stands, and the problem names what was sent. A
    choice the reply leaves short of its count, or that was full before this reply, is not this case."""
    asks = (reply.get("choice_turn") or {}).get("asks") or []
    if not asks:
        return
    issued = creation_scope.issued_points(out["intent"], facts.d)
    before = standing["intent"]["choices"]
    reverted = False
    for cid in dict.fromkeys(a for a in asks if isinstance(a, str)):
        point = issued.get(cid)
        now = creation_scope.distinct(out["intent"]["choices"].get(cid))
        was = creation_scope.distinct(before.get(cid))
        if point is None or len(now) < point["count"] or len(was) >= point["count"]:
            continue
        sent = list(out["intent"]["choices"].get(cid) or [])
        if cid in before:
            out["intent"]["choices"][cid] = copy.deepcopy(before[cid])
        else:
            out["intent"]["choices"].pop(cid, None)
        problems.append({"choice_id": cid, "problem": "asked_and_sent", "options": sent})
        reverted = True
    if reverted:
        _tie_class_package(facts, out)


def _merge_scores(facts, held, intent, sent, rolled, problems, aside, unfolded, final=False, held_preview_matches=None) -> None:
    if "ability_scores" not in sent:
        return
    if sent["ability_scores"] is None:
        intent["ability_scores"] = copy.deepcopy(held["intent"]["ability_scores"])
        return
    now = dict(intent["ability_scores"] or {"method": None, "assignment": None})
    new = sent["ability_scores"]
    if new.get("method") and new["method"] != now.get("method"):
        now = {"method": new["method"], "assignment": None}
    if "assignment" in new:
        if new["assignment"] is None:
            old = held["intent"]["ability_scores"] or {}
            now["assignment"] = copy.deepcopy(old.get("assignment")) if old.get("method") == now["method"] else None
        elif now["method"] is None or (now["method"] == "random" and rolled is None):
            aside.append("ability_scores.assignment")  # no method, or the engine has not rolled yet: a guess
        else:
            trial = {"method": now["method"], "assignment": new["assignment"]}
            refused = creation_build.base_scores(facts.d, trial, rolled)[1] if facts.ok else None
            if (facts.ok and _summary_echo(facts, held["intent"], now, new["assignment"])
                    and (refused or (now["method"] == "point_buy" and held_preview_matches and held_preview_matches()))):
                # the shown totals sent back: nothing changed, also when point buy would take them as a base (#2112)
                aside.append("ability_scores.summary_echo")
            elif refused:
                found = _unfold(facts, intent, sent, now["method"], new["assignment"], rolled) if facts.ok else None
                old = held["intent"]["ability_scores"] or {}
                approved = old.get("assignment") if old.get("method") == now["method"] else None
                if found is not None and final and found["assignment"] != approved:
                    # unfold r3: in an interview the set is the base it encodes, as that base sent legally would be;
                    # a finalize never changes the held scores (the player approved another build)
                    found = None
                if found is None:
                    problem = {"choice_id": "ability_scores.assignment", "problem": "refused", "why": refused["problem"]}
                    if now["method"] == "random" and isinstance(rolled, list):
                        problem["rolled"] = list(rolled)  # #2090: the numbers it must be, as "offered" names a menu's
                    problems.append(problem)
                else:
                    now = {"method": now["method"], "assignment": found["assignment"]}
                    aside.append("ability_scores.unfolded")
                    unfolded.append(found)
            else:
                now = copy.deepcopy(trial)
    intent["ability_scores"] = now if now["method"] else None


def _unfold(facts, intent, sent, method, assignment, rolled) -> Optional[Dict[str, Any]]:
    """A refused assignment that is exactly one legal base for the method plus one background increase (#2090, owner
    ruling pending): {"assignment": the base, "increase": the option, "chosen": whether the player chose it}. The
    increase is the one this reply sends, else the one held; with none chosen, every listed option is tried and exactly
    one must fit. It is never recorded here: an unchosen increase stays an open choice. Typed numbers only; None (the
    refusal stands) when it is not exact or not unique."""
    key = intent.get("background_key")
    background = facts.d.backgrounds().get(key) if isinstance(key, str) else None
    if (not background or not isinstance(assignment, dict) or set(assignment) != set(creation_build.ABILITIES)
            or any(type(v) is not int for v in assignment.values())):
        return None
    bid = "background.%s.ability-scores" % key
    picks = sent.get("choices") if isinstance(sent.get("choices"), dict) else {}
    if bid in picks:
        pick = picks[bid]
        chosen = pick[0] if isinstance(pick, list) and len(pick) == 1 else None
    else:
        chosen = ((intent.get("choices") or {}).get(bid) or [None])[0]
    fits = []
    for option in [chosen] if chosen is not None else creation_scope._ability_options(background):
        raised = creation_build.raised_scores(background, option, {a: 0 for a in creation_build.ABILITIES})
        if raised is None:
            continue
        base = {a: assignment[a] - raised[1].get(a, 0) for a in creation_build.ABILITIES}
        if (creation_build.base_scores(facts.d, {"method": method, "assignment": base}, rolled)[1] is None
                and creation_build.raised_scores(background, option, base)[0] == assignment):
            fits.append((base, option))
    if len(fits) != 1:
        return None
    return {"assignment": fits[0][0], "increase": fits[0][1], "choice_id": bid, "chosen": chosen is not None}


def _summary_echo(facts, held, now, sent) -> bool:
    """Whether a sent assignment is the held base scores with the held background increase added, score for score:
    what the summary shows. Only while the held scores still stand. Refused or legal for the method, it is no change
    (#2112, D-2112-1)."""
    if not now.get("assignment") or now != held["ability_scores"] or held["background_key"] is None:
        return False
    background = facts.d.backgrounds().get(held["background_key"]) or {}
    picks = held["choices"].get("background.%s.ability-scores" % held["background_key"]) or [None]
    raised = creation_build.raised_scores(background, picks[0], now["assignment"])
    return (raised is not None and isinstance(sent, dict) and sent == raised[0]
            and all(type(v) is int for v in sent.values()))


def _merge_choices(facts, held, out, sent, gear, previous, problems, leftovers, lost) -> None:
    intent, equipment = out["intent"], out["starting_equipment"]
    before = copy.deepcopy(intent["choices"])
    sent = dict(sent)
    # The class package: one block, in the choice id or in class_package.
    cid = facts.class_package_id(intent["class_key"])
    letter = gear.get("class_package") or None
    if cid and letter is not None:
        if cid in sent and list(sent[cid]) != [letter]:
            problems.append({"choice_id": cid, "problem": "two_values", "options": list(sent.pop(cid)) + [letter]})
        else:
            sent[cid] = [letter]
    elif cid and "class_package" in gear and cid not in sent and cid in held["intent"]["choices"]:
        sent[cid] = list(held["intent"]["choices"][cid])  # null: back to held
    # #1368: the background package is recorded only in starting_equipment; its mirror under a choice id is redundant.
    mirror = "background.%s.starting-equipment" % intent["background_key"]
    if mirror in sent and sent[mirror] == [gear.get("background_package") or equipment["background_package"]]:
        del sent[mirror]
    for key, picks in sent.items():
        if picks:
            intent["choices"][key] = creation_scope.distinct(picks)  # a repeat fills nothing: the choice stays open
        else:
            intent["choices"].pop(key, None)
    if not facts.d.ok:
        return
    issued = creation_scope.issued_points(intent, facts.d)
    stray = [k for k in sent if k in intent["choices"] and k not in issued]
    earlier = previous() if stray else ()
    for key in stray:
        if key in earlier:
            leftovers[key] = intent["choices"].pop(key)
            before.pop(key, None)
            sent.pop(key)
    for key in [k for k in sent if k in intent["choices"] and k in issued]:
        # #2090: an option sent by its display name (as open_choices lists it) is written as its key.
        intent["choices"][key] = creation_scope.distinct(
            creation_scope.keyed_picks(key, intent["choices"][key], intent, issued))
    refused: List[Dict[str, Any]] = []
    kept: Dict[str, List[Any]] = {}
    while True:
        found_now = creation_scope.choice_problems(intent, facts.d, before)
        bad: Dict[str, List[Dict[str, Any]]] = {}
        for problem in found_now:
            if problem["choice_id"] in sent:
                bad.setdefault(problem["choice_id"], []).append(problem)
        if found_now and not bad:
            # What stood and cannot stay beside what was sent goes now, so the rest is judged on what is left.
            was = copy.deepcopy(intent["choices"])
            _drop_refused(intent["choices"], found_now)
            for key, values in _lost(was, intent["choices"]).items():
                lost[key] = lost.get(key, []) + values
            continue
        if not bad:
            break
        for key, found in bad.items():  # one id can have two problems (too many, and one not offered)
            kept[key] = _good_part(intent["choices"].pop(key), found, before.get(key) or [])
            refused += [p for p in found if p["problem"] != "too_many"] if kept[key] else found
            if kept[key]:
                intent["choices"][key] = list(kept[key])  # judged again: what is kept can meet a later rule
                continue
            sent.pop(key)
            if key in before:
                intent["choices"][key] = before[key]
    problems += [dict(p, kept=list(kept[p["choice_id"]])) if kept[p["choice_id"]] else p for p in refused]


def _good_part(picks: List[Any], found: List[Dict[str, Any]], stood: List[Any]) -> List[Any]:
    """What is kept of a refused list: the options its choice offers, when they fit its count (a list too long keeps
    none: the engine never chooses among the player's picks) and take nothing the player already had."""
    outside = [o for p in found for o in p.get("options") or []]
    good = [p for p in picks if p not in outside]
    limit = next((p["count"] for p in found if p["problem"] == "too_many"), len(good))
    return good if outside and len(good) <= limit and all(p in good for p in stood) else []


def _merge_gear(facts, held, out, gear, problems, aside, leftovers) -> None:
    intent, equipment = out["intent"], out["starting_equipment"]
    old = held["starting_equipment"]
    if "class_package" in gear and gear["class_package"] and not facts.class_package_id(intent["class_key"]):
        aside.append("starting_equipment.class_package")  # a letter means nothing before its class
    if "background_package" in gear:
        letter = gear["background_package"]
        options = facts.options("background", intent)
        if not letter:
            if old["background_package"] is not None and intent["background_key"] == held["intent"]["background_key"]:
                equipment["background_package"] = old["background_package"]
        elif options is None:
            aside.append("starting_equipment.background_package")
        elif letter not in options:
            problems.append({"choice_id": "starting_equipment.background_package", "problem": "not_offered",
                             "options": [letter], "offered": sorted(options)})
        else:
            equipment["background_package"] = letter
    if not facts.ok:
        return
    _tie_class_package(facts, out)
    for field in ("slot_picks", "equipped"):
        if field not in gear:
            continue
        if gear[field] is None:
            equipment[field] = copy.deepcopy(old[field])
            continue
        before, equipment[field] = equipment[field], copy.deepcopy(gear[field])
        if field == "slot_picks":
            bound = _bound_pick(facts, out)
            other = [p for p in equipment[field] if bound and p.get("slot") == bound["slot"] and p != bound]
            if other:  # the tool pick decides it: the author changes that pick or tells the player
                problems.append({"choice_id": "starting_equipment.slot:%s" % bound["slot"], "problem": "follows_choice",
                                 "follows": creation_scope.background_tool_id(facts.backgrounds[out["intent"]["background_key"]]),
                                 "held": [bound["display_name"]]})
            equipment[field] = [p for p in equipment[field] if p not in other]
        sorted_gear = _gear(facts, out)
        if field == "slot_picks":
            for _, pick, _ in sorted_gear["gone"]:
                equipment[field].remove(pick)
                leftovers["starting_equipment.slot:%s" % pick.get("slot")] = [pick.get("catalog_id") or pick.get("display_name")]
        bad = [(kind, value, why) for kind, value, why in sorted_gear["refused"]
               if (kind == "slot") == (field == "slot_picks")]
        for kind, value, why in bad:
            problems.append({"choice_id": ("starting_equipment.slot:%s" % value.get("slot")) if kind == "slot"
                             else "starting_equipment.equipped", "problem": "refused", "why": why})
        if bad:
            refused = [value for _, value, _ in bad]
            kept = [v for v in equipment[field] if v not in refused]
            if field == "slot_picks":
                # A refused pick leaves the one that stood; the good ones of the same list are kept.
                names = [v.get("slot") for v in refused]
                have = [v["slot"] for v in kept]
                kept += [v for v in before if v["slot"] in names and v["slot"] not in have]
            equipment[field] = kept if field == "slot_picks" else _retained_wear(gear[field], kept)


def _merge_creative(held, creative, sent, alignments) -> List[str]:
    """Each field alone. Text is kept as sent and never read; a field that is not its type is not written."""
    unwritten = []
    for field, value in sent.items():
        if field == "alignment" and isinstance(value, str) and alignments and value not in alignments:
            # #2090: the enum value it equals apart from letter case (a typed field against its own enum, nothing else).
            same = [a for a in alignments if isinstance(a, str) and a.casefold() == value.casefold()]
            value = same[0] if len(same) == 1 else value
        if field not in creation_build.CREATIVE_FIELDS + creation_build.OPTIONAL_CREATIVE_FIELDS:
            unwritten.append(field)
        elif value is None or (isinstance(value, str) and not value.strip()):
            creative.pop(field, None)
            if field in held["creative"]:
                creative[field] = copy.deepcopy(held["creative"][field])
        elif field == "feature_descriptions":
            if isinstance(value, dict) and all(isinstance(v, str) for v in value.values()):
                creative[field] = copy.deepcopy(value)
            else:
                unwritten.append(field)
        elif not isinstance(value, str) or (field == "alignment" and alignments and value not in alignments):
            unwritten.append(field)
        elif field == "name" and _name_refused(value):
            unwritten.append(field)
        else:
            creative[field] = value
    return unwritten


def fold_creative(creative: Dict[str, Any], saved: Dict[str, Any]) -> None:
    """Fold one saved item's details in: text replaces text; a null or empty one changes nothing."""
    _merge_creative({"creative": creative}, creative, {k: v for k, v in saved.items() if v}, None)


def _name_refused(value: str) -> bool:
    from updates.update_character_info import name_refusal
    return bool(name_refusal(value))


# --- what the author and the player are told ---

def needed(blocks: Dict[str, Any], *, facts: Optional[_Facts] = None, scope: Optional[Dict[str, Any]] = None) -> List[str]:
    """What the build still needs, in a fixed order, from the engine's own lists and the name."""
    facts = facts or _Facts()
    full = checked(blocks, facts)
    intent = full["intent"]
    scope = scope if scope is not None else (creation_scope.creation_scope(intent, facts.d) or {})
    out = [key for key in IDENTITY if intent[key] is None]
    out += creation_scope.open_choice_ids(intent, facts.d)
    out += [e["id"] for e in creation_scope.unanswered_required(scope, intent, full["starting_equipment"])]
    return out + ([] if blocks["creative"].get("name") else ["name"])


def open_without_id(blocks: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The choices the build needs that have options and no choice id in the scope, in the form of
    creation_scope.open_choices: how to get the ability scores, and the background's gear."""
    facts = _Facts()
    full = checked(blocks, facts)
    scope = creation_scope.creation_scope(full["intent"], facts.d) or {}
    ids = [e["id"] for e in creation_scope.unanswered_required(scope, full["intent"], full["starting_equipment"])]
    out = []
    if "ability_scores.method" in ids:
        out.append({"id": "ability_scores.method", "name": "Ability Score Method", "count": 1, "chosen": [],
                    "options": list(_METHODS)})
    if "starting_equipment.background_package" in ids:
        out.append({"id": "starting_equipment.background_package", "name": "Starting Equipment", "count": 1,
                    "chosen": [], "packages": creation_scope._packages(
                        scope["background"]["equipment_options"], facts.d)})
    return out


LIST_LIMIT = 20


def still_needed_lines(blocks: Dict[str, Any]) -> List[str]:
    """What the build still needs, for the player, in names; then what the first of it offers (a longer list is asked
    for). Empty when nothing is needed."""
    facts = _Facts()
    if not facts.ok:
        return []
    intent = checked(blocks, facts)["intent"]
    issued = creation_scope.issued_points(intent, facts.d)
    opened = {entry["id"]: entry for entry in creation_scope.open_choices(intent)}
    package_id = facts.class_package_id(intent["class_key"])
    labels, first = [], None
    for item in needed(blocks, facts=facts):
        offered: List[str] = []
        left = 0
        if item in IDENTITY:
            label = item[:-len("_key")]
            offered = [{"class_key": lambda k: _class_name(facts, k), "species_key": lambda k: facts.d.species()[k]["name"],
                        "background_key": lambda k: facts.d.backgrounds()[k]["name"]}[item](k)
                       for k in {"class_key": facts.d.classes, "species_key": facts.d.species,
                                 "background_key": facts.d.backgrounds}[item]()]
        elif item == package_id or item.startswith("starting_equipment."):
            label = "starting gear"
        elif item.startswith("ability_scores."):
            label = "ability scores"
            offered = list(_METHODS.values()) if item.endswith(".method") else []
        elif item in issued:
            left = issued[item]["count"] - len(opened[item]["chosen"])
            label = _choice_label(facts, intent, item, issued)
            chosen = [_option_name(facts, issued[item], p) for p in opened[item]["chosen"]]
            offered = [o for o in opened[item].get("options") or [] if o not in chosen]
        else:
            label = item  # "name"
        counted = label + (" (%d)" % left if left > 1 else "")
        if counted not in labels:
            labels.append(counted)
        if first is None:
            first = (label, offered)
    if not labels:
        return []
    lines = ["Still needed: %s." % ", ".join(labels)]
    if len(first[1]) > LIST_LIMIT:
        lines.append("Ask for the list of %s." % first[0])
    elif first[1]:
        lines.append("For %s you can choose: %s." % (first[0], ("; " if any("," in o for o in first[1]) else ", ").join(first[1])))
    return lines


def state(blocks: Dict[str, Any]) -> Dict[str, Any]:
    """The request-only item: what is filled, what waits, what is needed, what may be written at finalize, and the
    first few to ask next, with the values: no other place of the request holds them."""
    facts = _Facts()
    full = checked(blocks, facts)
    intent, equipment = full["intent"], full["starting_equipment"]
    filled: Dict[str, Any] = {k: intent[k] for k in IDENTITY if intent[k] is not None}
    if blocks["creative"].get("name"):
        filled["name"] = blocks["creative"]["name"]
    for cid, picks in intent["choices"].items():
        filled[cid] = picks
    if intent["ability_scores"]:
        filled["ability_scores"] = intent["ability_scores"]
    for key in ("background_package", "class_package", "slot_picks", "equipped"):
        if equipment[key]:
            filled["starting_equipment." + key] = equipment[key]
    filled.update({f: v for f, v in blocks["creative"].items() if f != "name"})
    need = needed(blocks, facts=facts)
    out = {"filled": filled, "needed": need,
           "may_write_at_finalize": [f for f in creation_build.CREATIVE_FIELDS
                                     if f != "name" and f not in blocks["creative"]],
           "next": need[:NEXT_LIMIT]}
    if any((intent.get("considering") or {}).values()):
        out["considering"] = intent["considering"]
    wait = waiting(blocks, facts)
    if wait:
        out["waiting"] = wait
    repeats = creation_scope.repeated_for_room(intent) + creation_scope.known_cantrip_repeats(intent)
    if repeats:
        out["adds_nothing_new"] = {
            "picks": [{"choice_id": cid, "option": pick} for cid, pick in repeats],
            "meaning": "Each is also held by another choice, so it gives the character nothing more; tell the player."}
    return out
