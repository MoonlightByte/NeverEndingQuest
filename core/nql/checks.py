"""Checks and saves through the rules engine (C2a).

The DM names the check by its engine stat (a skill, an ability save or check,
initiative), the difficulty and any situational advantage or disadvantage. The engine adds the
character's total, combines the situation with the conditions' roll modes
(Poisoned: disadvantage on checks; Paralyzed: Strength and Dexterity saves
fail), keeps the right die, and reports total, success and margin. Dice are
the player's faces (typed at the roll prompt) or the world's seeded dice.
No model and no Python arithmetic scores a roll.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from core.nql import srd_stats, stats

MODES = ("advantage", "disadvantage")
DIE = 20


def _q(value: str) -> str:
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


# The engine stats a rollCheck may name (#503, D-KW-5): every SRD skill, every
# ability check and save, and initiative. The DM's `stat` is one of these exactly.
STATS = (tuple("skill:" + s for s in srd_stats.SKILLS) + tuple("check:" + a for a in srd_stats.ABILITIES)
         + tuple("save:" + a for a in srd_stats.ABILITIES) + ("initiative",))


def stat_id(stat: Any) -> Optional[str]:
    """The engine stat a rollCheck names: one of ``STATS`` ('skill:athletics',
    'check:strength', 'save:wisdom', 'initiative'), else None. A typed value; no
    words are read. Capitals, spaces and "_" are read as what they mean, so
    'skill:Animal Handling' is 'skill:animal-handling' (#2577)."""
    if not isinstance(stat, str):
        return None
    plain = ":".join("-".join(side.replace("_", " ").split()) for side in stat.lower().split(":"))
    return plain if plain in STATS else None


def label(stat: str) -> str:
    """'skill:sleight-of-hand' -> 'Sleight of Hand check'; 'save:wisdom' -> 'Wisdom saving throw'."""
    kind, _, name = stat.partition(":")
    if kind == "skill":
        return stats._display(name) + " check"
    if kind == "save":
        return name.capitalize() + " saving throw"
    if kind == "check":
        return name.capitalize() + " check"
    return "Initiative"


def fresh_seed() -> Tuple[int, int]:
    return int.from_bytes(os.urandom(4), "big") % 1000000 + 1, int.from_bytes(os.urandom(4), "big") % 1000000 + 1


@dataclass
class RollMode:
    """The net roll mode of one stat from the character's conditions, before any dice."""
    mode: str                      # "normal" | "advantage" | "disadvantage" | "fail"
    sources: List[str] = field(default_factory=list)   # condition names, e.g. ["poisoned"]
    reason: Optional[str] = None   # engine unavailable / refused
    dice: List[Dict[str, Any]] = field(default_factory=list)  # #889: added dice in force {type, name, count, sides}
    uncounted: List[str] = field(default_factory=list)  # sheet effects meant for this roll that the engine does not hold
    modifier: Optional[int] = None  # the flat number on the roll, the effects in force included


def effect_name(sheet: Dict[str, Any], condition_type: Any) -> str:
    """The sheet effect's name for an engine Condition type ``effect:<effectId>``; else the type."""
    if isinstance(condition_type, str) and condition_type.startswith("effect:"):
        effect_id = condition_type[len("effect:"):]
        for effect in (sheet or {}).get("temporaryEffects") or []:
            if isinstance(effect, dict) and effect.get("effectId") == effect_id and effect.get("name"):
                return str(effect["name"])
    return str(condition_type)


def added_dice(sheet: Dict[str, Any], records: Any) -> List[Dict[str, Any]]:
    """#889: the engine's added dice (a status ``added_dice``, or a check's
    ``added`` with faces, drawn and sum), each named by its sheet effect."""
    out: List[Dict[str, Any]] = []
    for record in records or []:
        if not (isinstance(record, dict) and type(record.get("count")) is int and type(record.get("sides")) is int):
            continue
        entry = {"type": str(record.get("type")), "name": effect_name(sheet, record.get("type")),
                 "count": record["count"], "sides": record["sides"]}
        if "faces" in record:
            entry.update(faces=list(record.get("faces") or []), drawn=bool(record.get("drawn")),
                         sum=int(record.get("sum") or 0))
        out.append(entry)
    return out


def uncounted(world: Any, cid: str, stat: str) -> List[str]:
    """The names of the sheet's effects whose record helps this roll but which the world does not hold
    (genesis ``uncarried``): the roll is made without them, so nothing may say that they applied."""
    return list(dict.fromkeys(name for holder, name, stats_ in world.uncarried if holder == cid and stat in stats_))


def combine(requested: Optional[str], conditions: str) -> str:
    """The engine's rule: fail wins; advantage and disadvantage cancel; neither stacks."""
    if conditions == "fail":
        return "fail"
    modes = {m for m in (requested, conditions) if m in MODES}
    if len(modes) == 2:
        return "normal"
    return modes.pop() if modes else "normal"


def faces_needed(mode: str) -> int:
    return 0 if mode == "fail" else 2 if mode in MODES else 1


def mean_total(net: RollMode) -> float:
    """The total that a roll scored like this brings on average. One that fails by itself, or that the engine cannot
    score, is below every other."""
    if net.reason or net.mode == "fail":
        return float("-inf")
    return ({"advantage": 13.825, "disadvantage": 7.175}.get(net.mode, 10.5) + (net.modifier or 0)
            + sum(die["count"] * (die["sides"] + 1) / 2 for die in net.dice))


def net_mode(sheet: Dict[str, Any], stat: str, requested: Optional[str] = None, *,
             binary: Optional[str] = None) -> RollMode:
    """Read the stat's roll mode from a status view (genesis + status, no action) and combine it with the DM's."""
    from core.nql import apply, genesis

    world = genesis.build_world([sheet], "check")
    cid = genesis.character_id(sheet)
    try:
        response = apply.genesis(world.source, status=[cid], binary=binary)
    except apply.EngineUnavailable as error:
        return RollMode(combine(requested, "normal"), reason=str(error))
    if not response.get("ok"):
        return RollMode(combine(requested, "normal"), reason=f"engine refused the world at {response.get('phase')}")
    conditions = "normal"
    sources: List[str] = []
    dice: List[Dict[str, Any]] = []
    modifier = None
    for status in response.get("status") or []:
        for record in status.get("stats") or []:
            if isinstance(record, dict) and record.get("stat") == stat:
                conditions = record.get("roll") or "normal"
                sources = sorted({effect_name(sheet, src.get("type", "")).replace(stats.STATE_PREFIX, "")
                                  for src in record.get("roll_sources") or [] if isinstance(src, dict)})
                dice = added_dice(sheet, record.get("added_dice"))
                modifier = record.get("effective")
    return RollMode(combine(requested, conditions), sources, dice=dice, uncounted=uncounted(world, cid, stat),
                    modifier=modifier)


@dataclass
class CheckResult:
    ok: bool
    stat: str
    character: str
    dc: Optional[int] = None
    requested: Optional[str] = None
    mode: str = "normal"
    sources: List[str] = field(default_factory=list)
    faces: List[int] = field(default_factory=list)
    drawn: bool = False            # the world's dice rolled (no player faces)
    kept: Optional[int] = None
    bonus: Optional[int] = None
    total: Optional[int] = None
    success: Optional[bool] = None
    margin: Optional[int] = None
    reason: Optional[str] = None
    added: List[Dict[str, Any]] = field(default_factory=list)  # #889: the added dice rolled, in the total
    # #1944: who rolled each face, "player" or "game", in face order, when the caller knows (a fight's save,
    # whose faces the caller sends); None reads the engine's own `drawn`. In memory only, never saved.
    rolled_by: Optional[List[str]] = None
    # The live effects' flat numbers inside ``bonus`` [{name, amount}], and the effects that did not count.
    numbers: List[Dict[str, Any]] = field(default_factory=list)
    uncounted: List[str] = field(default_factory=list)


def resolve(sheet: Dict[str, Any], stat: str, *, dc: Optional[int] = None, mode: Optional[str] = None,
            faces: Optional[List[int]] = None, binary: Optional[str] = None,
            added: Optional[List[Tuple[str, List[int]]]] = None,
            dice_seed: Optional[Tuple[int, int]] = None) -> CheckResult:
    """One `check` action on the sheet's world. Faces are the player's; None lets the world roll.
    ``added`` gives the faces of added dice as [(Condition type, faces)]; a die
    without them is drawn by the world after the d20 (#889)."""
    from core.nql import apply, genesis

    world = genesis.build_world([sheet], "check", dice_seed=dice_seed if dice_seed is not None else fresh_seed())
    cid = genesis.character_id(sheet)
    name = str(sheet.get("name", cid))
    parts = [f"check {_q(cid)} stat {_q(stat)} die {DIE}"]
    if dc is not None:
        parts.append(f"against {int(dc)}")
    if mode in MODES:
        parts.append(mode)
    if faces:
        parts.append("faces " + " ".join(str(int(f)) for f in faces))
    for condition_type, added_faces in added or []:
        parts.append(f"added {_q(condition_type)} " + " ".join(str(int(f)) for f in added_faces))
    action = " ".join(parts) + ";"
    try:
        response = apply.call({"world": world.source, "world_name": "check-genesis.nql", "actions": action,
                               "actions_name": "check.nql", "actor": {"kind": "character", "id": cid},
                               "request": f"check:{os.urandom(8).hex()}", "status": [cid]}, binary=binary)
    except apply.EngineUnavailable as error:
        return CheckResult(False, stat, name, dc, mode, reason=str(error))
    if not response.get("ok"):
        fault = response.get("fault") or {}
        detail = fault.get("message") or response.get("diagnostics") or response.get("error")
        if fault.get("code") == "E_ROLL":
            detail = f"{fault.get('message')}: expected {fault.get('expected')}, got {fault.get('actual')}"
        return CheckResult(False, stat, name, dc, mode, reason=f"engine refused the check: {detail}")
    checks = response.get("checks") or []
    if not checks:
        return CheckResult(False, stat, name, dc, mode, reason="engine returned no check result")
    record = checks[-1]
    sources = sorted({effect_name(sheet, src.get("type", "")).replace(stats.STATE_PREFIX, "")
                      for src in record.get("roll_sources") or [] if isinstance(src, dict)})
    net = record.get("roll") or (mode if mode in MODES and not sources else "normal")
    if record.get("faces") == [] and record.get("kept") is None:
        net = "fail"
    status = next((s for s in response.get("status") or [] if isinstance(s, dict)), {})
    numbers = [{"name": world.effect_names.get(instance, instance), "amount": amount}
               for instance, amount in stats.effect_numbers(status, stat)]
    lost = uncounted(world, cid, stat)
    if lost:
        from utils.enhanced_logger import warning
        warning(f"CHECK: {name} {label(stat)}: {', '.join(lost)} did not count (not held by the engine)",
                category="character_updates")
    return CheckResult(True, stat, name, dc, mode, net, sources, list(record.get("faces") or []),
                       bool(record.get("drawn")), record.get("kept"), record.get("bonus"), record.get("total"),
                       record.get("success"), record.get("margin"), added=added_dice(sheet, record.get("added")),
                       numbers=numbers, uncounted=lost)


ROLLERS = ("player", "game")


def rolled_words(result: CheckResult) -> str:
    """#1944: who rolled the faces, and the faces. With ``rolled_by``, each run of faces is named by its roller in
    face order ("the game rolled 1", "the player rolled 3 and the game rolled 14"); a roller list that is not one
    known roller per face names none ("rolled 3"). Without it, the engine's own flag: it drew the dice, or the
    player gave them."""
    faces = [str(f) for f in result.faces]
    by = result.rolled_by
    if by is None:
        return ("the game rolled " if result.drawn else "the player rolled ") + " and ".join(faces)
    if len(by) != len(faces) or any(who not in ROLLERS for who in by):
        return "rolled " + " and ".join(faces)
    runs: List[Tuple[str, List[str]]] = []
    for who, face in zip(by, faces):
        if runs and runs[-1][0] == who:
            runs[-1][1].append(face)
        else:
            runs.append((who, [face]))
    return " and ".join(f"the {who} rolled {' and '.join(run)}" for who, run in runs)


def added_text(dice: List[Dict[str, Any]]) -> str:
    """' +3 (Bless 1d4, the game rolled)' per added die, or ''."""
    return "".join(f" {int(d.get('sum') or 0):+d} ({d['name']} {d['count']}d{d['sides']}"
                   + (", the game rolled" if d.get("drawn") else "") + ")" for d in dice or [])


def bonus_text(result: CheckResult) -> str:
    """'+1', or '+1 +10 Pass without Trace': the character's own bonus, then each live effect's number by name."""
    own = result.bonus - sum(n["amount"] for n in result.numbers)
    return f"{own:+d}" + "".join(f" {n['amount']:+d} {n['name']}" for n in result.numbers)


def describe(result: CheckResult) -> str:
    """The one line the DM reads: dice, mode and why, bonus, total, verdict."""
    what = label(result.stat)
    if not result.ok:
        return f"{result.character} {what}: not resolved ({result.reason})"
    why = f" from {', '.join(result.sources)}" if result.sources else (" (situation)" if result.requested in MODES and result.mode == result.requested else "")
    if result.mode == "fail":
        return f"{result.character} {what}" + (f" vs DC {result.dc}" if result.dc is not None else "") + f": automatic failure{why} (no dice)"
    modes = f", {result.mode}{why}, kept {result.kept}" if result.mode in MODES else ""
    if result.requested in MODES and result.sources and result.mode == "normal":
        modes = f" ({result.requested} for the situation and {', '.join(result.sources)} cancel)"
    line = f"{result.character} {what}: {rolled_words(result)}{modes}; {result.kept} {bonus_text(result)}{added_text(result.added)} = {result.total}"
    if result.dc is None:
        return line + " (no DC: compare totals)"
    verdict = f"succeeds by {result.margin}" if result.success else f"fails by {-result.margin}"
    return f"{line} vs DC {result.dc}: {verdict}"
