# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
"""A short or long rest for the whole party (the rest action).

The engine refills every pool the rest recovers on every party sheet in one
request (core/nql/resources.rest): a long rest restores hit points, spell slots
and every feature use pool; a short rest restores the pools tagged shortRest
and, for a pact caster, spell slots. Hit dice are an engine pool per character
(``hitdice:d<N>``, maximum = level, the sheet's ``hitDice``; a long rest restores
all of them). On a short rest an eligible hurt companion spends one by
default. Explicit ``hitDice`` counts take priority. The engine rolls them
(7b-host): a hit-die Ability spends one die from the pool and heals the class die plus the Constitution
modifier, at least 1, refusing a spend the pool cannot pay (#840, D-KWA-7). A die
certain to heal nothing is never rolled: each die heals at least 1, so a
character spends at most the hit points they are missing in dice, and the dice
named beyond that are refused before rolling with a typed record the DM is told
about (#1239). The
player's own dice take the faces the player typed, or the engine's draw; every
other character's dice are the engine's. Any other extra healing the table
narrates on a short rest is an ordinary updateCharacterInfo change. Rest-bound
temporary effects are cleared by the effects lifecycle after the sheets are
written. All sheets are written together or none is.
"""
import json
from typing import Any, Dict, List, Optional, Tuple

from core.combat.bonus_actions import repair_missing_second_wind_pool
from core.leveling import tables as leveling_tables
from core.managers.currency_transfer import _run
from core.nql import game_clock
from core.nql import resources as nql_resources
from utils.encoding_utils import safe_json_load
from utils.enhanced_logger import info


# A committed rest ends a retry opportunity even if the date and every pool stay the same.
REST_BOUNDARY = object()


def _party_paths(party: Dict[str, Any]) -> List[str]:
    from core.managers.effects_runtime import _party_sheets

    _sheets, paths = _party_sheets(party)
    return sorted(set(paths.values()))


def _sheets_with_id(sheets: List[Dict[str, Any]], character_id: Any) -> List[Dict[str, Any]]:
    """The resting sheets whose engine id (``genesis.character_id``, the id Party
    stats shows the DM) is ``character_id``: a typed id compare, never a name
    read (D-KW-12)."""
    from core.nql import genesis

    return [s for s in sheets if genesis.character_id(s) == character_id]


def _party_root(sheets: List[Dict[str, Any]], party: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The player's resting sheet: the sheet whose engine id is the id of the
    party tracker's first member: two engine ids from the engine's own key
    derivation (genesis.character_id) over code-written game files, an id
    compare, never a read of model or player text."""
    from core.nql import genesis

    names = list(party.get("partyMembers") or [])
    if not names:
        return None
    found = _sheets_with_id(sheets, genesis.character_id({"name": names[0]}))
    return found[0] if len(found) == 1 else None


def _refusal(name: str, reason: str, hit_points: int, maximum: int, dice: int, can_heal: int) -> str:
    """The typed record of hit dice refused before rolling (#1239, D-1239-3 B):
    the model words it; no code reads it back. It says nothing of what was then
    spent: the engine may still refuse the dice that can heal, and the Rest line
    and receipt say what was."""
    return "hit dice refused before rolling: " + json.dumps({
        "character": name, "reason": reason, "hitPoints": hit_points, "maxHitPoints": maximum,
        "dice": dice, "diceThatCanHeal": can_heal})


def dice_that_can_heal(sheet: Dict[str, Any]) -> Optional[int]:
    """At most how many hit dice can heal ``sheet`` (#1239): each heals at least 1, so the hit points it is
    missing; None without whole hit points and a maximum of at least 1."""
    hit_points, maximum = sheet.get("hitPoints"), sheet.get("maxHitPoints")
    if type(hit_points) is not int or type(maximum) is not int or maximum < 1:
        return None
    return max(0, maximum - hit_points)


def hit_dice_spends(sheets: List[Dict[str, Any]],
                    hit_dice: Any) -> Tuple[Optional[Dict[str, int]], Dict[str, str], str]:
    """The hit dice a short rest spends, keyed by sheet name: ({name: count}, refused, "") or (None, {}, why).

    ``hit_dice`` maps a resting character's engine id (``char:...``, shown to the
    DM in Party stats) to how many dice they spend (D-KW-12).
    A character needs a known class and at least 1 hit point to spend them.
    How many dice are left is the engine's pool; nothing is rolled here.
    A character spends no more dice than the hit points they are missing, since
    each die heals at least 1 (#1239, D-1239-1 B). The dice named beyond that
    are refused and the rest goes ahead without them (D-1239-2 B): the
    character offers only the dice that can heal (D-1239-5), none at full hit
    points, and ``refused`` maps their name to the typed record.
    """
    if not hit_dice:
        return {}, {}, ""
    if not isinstance(hit_dice, dict):
        return None, {}, ('hitDice must key each character by their id from Party stats and give how many dice '
                          'they spend, e.g. {"char:bryn-ashwood": 1}')
    from core.nql import genesis

    resting = ", ".join(f"{genesis.character_id(s)} ({s.get('name')})" for s in sheets)
    spends: Dict[str, int] = {}
    refused: Dict[str, str] = {}
    for key, count in hit_dice.items():
        found = _sheets_with_id(sheets, key)
        if len(found) != 1:
            return None, {}, (f"no single resting party character has the id {key!r}; key each character by "
                              f"their id from Party stats: {resting}")
        sheet = found[0]
        name = str(sheet.get("name"))
        if type(count) is not int or count < 1:
            return None, {}, f"{name}'s hit dice must be a whole number of at least 1, not {count!r}"
        if leveling_tables.class_key(sheet) is None:
            return None, {}, f"{name}'s class {sheet.get('class')!r} has no known hit die"
        if type(sheet.get("hitPoints")) is not int:
            return None, {}, f"{name}'s sheet has no hit points to heal"
        maximum = sheet.get("maxHitPoints")
        can_heal = dice_that_can_heal(sheet)
        if can_heal is not None:
            if count > can_heal:
                refused[name] = _refusal(name, "full_hit_points" if can_heal == 0 else "more_dice_than_missing",
                                         sheet["hitPoints"], maximum, count, can_heal)
                count = can_heal
        if count:
            spends[name] = count
    return spends, refused, ""


def hit_dice_receipt(name: str, rolls: List[Dict[str, Any]], before: Any, after: Any, maximum: Any,
                     left: Any = None) -> str:
    """The player-facing line for one character's spent hit dice, from the engine's roll records."""
    die = rolls[0].get("sides")
    modifier = rolls[0].get("bonus")
    sign = f"+{modifier}" if type(modifier) is int and modifier >= 0 else str(modifier)
    dice = "die" if len(rolls) == 1 else "dice"
    rolled = ", ".join(", ".join(str(face) for face in roll.get("faces") or [])
                       + (" (the game rolled)" if roll.get("engine_drawn") or roll.get("source") == "agent" else "")
                       for roll in rolls)
    gained = after - before if type(after) is int and type(before) is int else sum(r["actual"] for r in rolls)
    line = (f"{name} spends {len(rolls)} hit {dice} (d{die} {sign} Constitution each, at least 1): "
            f"rolled {rolled}, regains {gained} hit point{'' if gained == 1 else 's'}")
    if type(after) is int and type(maximum) is int:
        line += f" ({after}/{maximum})"
    if type(left) is int:
        line += f"; d{die} hit dice left: {left}"
    return line + "."


def player_hit_dice(party: Dict[str, Any], hit_dice: Any) -> Optional[Tuple[str, int, int]]:
    """(player's full name, die, count) when the rest spends the player's hit dice and their pool can pay,
    so the rest is held for the player's answer (#1118 item 3); None otherwise (the engine rolls or refuses
    the rest now). The count is the dice that can heal (#1239): none at full hit points, so no hold."""
    from core.managers.effects_runtime import _party_sheets
    from core.nql import genesis

    if not party.get("partyMembers") or not hit_dice:
        return None
    sheets, _paths = _party_sheets(party)
    spends, _refused, _why = hit_dice_spends(list(sheets.values()), hit_dice)
    player = _party_root(list(sheets.values()), party)
    if not spends or player is None or str(player.get("name")) not in spends or player["hitPoints"] < 1:
        return None
    die = genesis.hit_die(player)
    left = {rid: cur for rid, cur, _ in genesis.pool_resources(player, [])}.get(genesis.hit_dice_resource_id(die))
    count = spends[str(player.get("name"))]
    if type(left) is not int or left < count:
        return None
    return str(player.get("name")), die, count


def rest_outcome_lines(result: Dict[str, Any]) -> Dict[str, Any]:
    """What a rest result gives its two callers (the rest action and a settled hit-die answer, #1118 item 3):
    The DM's line includes any roll or refusal detail. The player sees a newly applied short rest's
    summary and any roll receipt as separate outputs."""
    if result.get("success"):
        receipts = result.get("hit_dice_receipts") or []
        summary = result.get("short_rest_summary")
        return {"line": f"Rest: {result.get('message')}", "summary": f"Rest: {summary}" if summary else None,
                "receipt": " ".join(receipts) or None, "refused": bool(result.get("hit_dice_refused"))}
    return {"line": f"Rest Error: {result.get('error') or 'the rest was refused'}", "summary": None,
            "receipt": None, "refused": False}


def open_offer(party: Dict[str, Any], rest_id: Any, operation: Any = None) -> Optional[Dict[str, Any]]:
    """The open Hit Die offer ``rest_id`` names, settled at the clock now (#1472); None when it is not open.
    An offer not yet stamped (no DM Note built since its rest) counts only inside its rest's own operation:
    anywhere else its rest turn's end cannot be shown, so it closes."""
    from core.managers import checks_state

    offer = next((o for o in checks_state.settle_rest_offers(game_clock.clock_tick(), stamp=False)
                  if o.get("restId") == rest_id), None)
    if offer is not None and offer.get("tick") is None and not (operation and offer.get("operation") == operation):
        checks_state.close_rest_offers(rest_id=rest_id)
        return None
    return offer


def _offer_after_rest(party: Dict[str, Any], hit_dice: Any, grace_seconds: int,
                      operation: Any) -> Optional[Dict[str, Any]]:
    """After a short rest: open the player's Hit Die offer when they are hurt, have 1 or more hit points and
    hit dice left, and spent none in the rest (#1472, the owner's rule: the DM is told and decides). Any
    older offer of theirs is replaced or closed. Return the new offer, if any. Its tick is stamped later,
    at the end of the rest turn."""
    from core.managers import checks_state
    from core.managers.effects_runtime import _party_sheets
    from core.nql import genesis

    sheets, _paths = _party_sheets(party)
    player = _party_root(list(sheets.values()), party)
    if player is None:
        return
    cid = genesis.character_id(player)
    checks_state.close_rest_offers(character_id=cid)
    if isinstance(hit_dice, dict) and any(_sheets_with_id([player], key) for key in hit_dice):
        return
    die = genesis.hit_die(player)
    left = {rid: cur for rid, cur, _ in genesis.pool_resources(player, [])}.get(genesis.hit_dice_resource_id(die)) \
        if die else None
    can_heal = dice_that_can_heal(player)
    if type(left) is not int or left < 1 or not can_heal or player.get("hitPoints", 0) < 1:
        return
    rest_tick = game_clock.clock_tick()
    if type(rest_tick) is not int:
        return
    return checks_state.open_rest_offer({
        "kind": "hitDiceUnspent", "characterId": cid, "name": str(player.get("name")), "die": die, "left": left,
        "diceThatCanHeal": can_heal, "offer": min(left, can_heal), "hp": player.get("hitPoints"),
        "maxHp": player.get("maxHitPoints"), "restTick": rest_tick, "graceSeconds": max(0, int(grace_seconds)),
        "operation": operation or None, "tick": None})


def _can_spend_companion_die(sheet):
    from core.combat import sleeper
    from core.managers.combat_state import sheet_is_down
    from core.nql import genesis

    if not dice_that_can_heal(sheet) or sheet_is_down(sheet):
        return False
    if sheet.get("temporaryEffects") and not isinstance(sheet["temporaryEffects"], list):
        return False
    if sleeper.states_unconscious(sheet) or sleeper.effect_states_unconscious(sheet):
        return False
    abilities = sheet.get("abilities")
    if not isinstance(abilities, dict) or type(abilities.get("constitution")) is not int:
        return False
    die = genesis.hit_die(sheet)
    if not die:
        return False
    # A legacy sheet without the field starts full. Do not auto-spend
    # a guessed or clamped value from a damaged stored pool.
    key = f"d{die}"
    stored = sheet.get(genesis.HIT_DICE_FIELD, {key: sheet.get("level")})
    if not isinstance(stored, dict) or type(stored.get(key)) is not int:
        return False
    pool = genesis.hit_dice_resource_id(die)
    return any(rid == pool and left == stored[key] and left > 0
               for rid, left, _ in genesis.pool_resources(sheet, []))


def _with_companion_dice(sheets, party, hit_dice):
    """Decide once from the locked resting sheets. Never amend a held player request."""
    from collections import Counter
    from core.nql import genesis

    if hit_dice is not None and not isinstance(hit_dice, dict):
        return hit_dice
    spends = dict(hit_dice or {})
    players = {genesis.character_id({"name": name}) for name in party["partyMembers"]}
    companions = Counter(genesis.character_id(row) for row in party.get("partyNPCs") or []
                          if isinstance(row, dict) and row.get("name"))
    for cid, count in companions.items():
        if count != 1 or cid in players or cid in spends:
            continue
        matches = _sheets_with_id(sheets, cid)
        if len(matches) == 1 and _can_spend_companion_die(matches[0]):
            spends[cid] = 1
    return spends


def _verified_dice(sheet, *, legacy=False):
    from core.nql import genesis

    die, level = genesis.hit_die(sheet), sheet.get("level")
    if not die or type(level) is not int or level <= 0:
        return None
    key = f"d{die}"
    pool = sheet.get(genesis.HIT_DICE_FIELD, {key: level} if legacy else None)
    if not isinstance(pool, dict) or set(pool) != {key} or type(pool[key]) is not int:
        return None
    expected = (genesis.hit_dice_resource_id(die), pool[key], level)
    if 0 <= pool[key] <= level and expected in genesis.pool_resources(sheet, []):
        return pool[key]
    return None


def _rest_hints(party, sheets, paths, verified):
    from collections import Counter
    from core.combat import sleeper
    from core.managers.combat_state import sheet_is_down
    from core.nql import genesis

    roster = [{"name": name} for name in party.get("partyMembers") or []]
    roster.extend(row for row in party.get("partyNPCs") or [] if isinstance(row, dict) and row.get("name"))
    counts = Counter(genesis.character_id(row) for row in roster)
    # Rest-bound effects have now expired. Check the current sheet before advising.
    for sheet, path in zip(sheets, paths):  # _run commits in sorted path order
        if sheet.get("name") not in verified or _verified_dice(sheet) != 0:
            continue
        cid = genesis.character_id(sheet)
        if counts[cid] != 1 or len(_sheets_with_id(sheets, cid)) != 1:
            continue
        live = safe_json_load(path, quiet=True)
        if not isinstance(live, dict) or live.get("name") != sheet["name"]:
            continue
        if live.get("temporaryEffects") and not isinstance(live["temporaryEffects"], list):
            continue
        hp, maximum = live.get("hitPoints"), live.get("maxHitPoints")
        if (type(hp) is int and type(maximum) is int and 0 < 2 * hp < maximum
                and not sheet_is_down(live) and not sleeper.states_unconscious(live)
                and not sleeper.effect_states_unconscious(live) and _verified_dice(live) == 0):
            yield f"{live['name']} has no Hit Dice left. A long rest restores HP and Hit Dice."


def execute_rest(rest_type: Any, party_tracker: Optional[Dict[str, Any]] = None,
                 conversation_history: Optional[list] = None, hit_dice: Any = None,
                 faces: Optional[Dict[str, List[Any]]] = None, after_rest: Any = None,
                 grace_seconds: int = 0, operation: Any = None) -> Dict[str, Any]:
    """``faces``: the player's hit dice by full name, one entry per die: the face the player rolled, or
    "engine" to let the engine roll it. Without it the engine rolls every die. ``after_rest``: the restId of
    an open Hit Die offer (#1472); only the player's hit dice are spent, nothing is refilled, the clock is
    not moved. ``grace_seconds``: the time the rest turn's actions after this rest declare. ``operation``: the
    accepted turn's logical invocation id, which ties an offer to its rest's own operation."""
    from core.managers import checks_state

    kind = str(rest_type or "").strip().lower()
    if kind not in nql_resources.REST_KINDS:
        return {"success": False, "error": f"rest needs restType short or long, not {rest_type!r}"}
    if hit_dice and kind != "short":
        return {"success": False, "error": "hit dice are spent on a short rest; a long rest already restores "
                                           "every hit point, so leave hitDice out"}
    party = party_tracker or safe_json_load("party_tracker.json") or {}
    offer = None
    if after_rest is not None:
        if kind != "short" or not hit_dice:
            return {"success": False, "error": "afterRest spends the hit dice of an open REST offer: restType "
                                               "short with hitDice"}
        offer = open_offer(party, after_rest, operation)
        if offer is None:
            return {"success": False, "error": f"no open REST offer {after_rest!r}: the rest has ended or its "
                                               "hit die was already spent; the Hit Die is kept"}
        if not isinstance(hit_dice, dict) or set(hit_dice) != {offer["characterId"]}:
            return {"success": False, "error": f"afterRest spends only {offer['name']}'s hit dice: key hitDice "
                                               f"by {offer['characterId']}"}
    paths = _party_paths(party)
    if not paths:
        return {"success": False, "error": "no party character sheet could be found"}
    spent: Dict[str, Any] = {}

    def build(sheets, location):
        # Write-back can normalize malformed counters. Remember only sound input pools.
        if kind == "short" and offer is None:
            spent["verified"] = {s.get("name") for s in sheets if _verified_dice(s, legacy=True) is not None}
        root = _party_root(sheets, party)
        requested = hit_dice
        automatic_ids = ()
        if kind == "short" and offer is None and root is not None:
            requested = _with_companion_dice(sheets, party, hit_dice)
            # An explicit entry owns that member's spend even if refused.
            # Never silently substitute a smaller roll for a refused request.
            if isinstance(requested, dict):
                automatic_ids = tuple(cid for cid in requested if cid not in (hit_dice or {}))
        spends, refused, why = hit_dice_spends(sheets, requested)
        if spends is None:
            return nql_resources.RestOutcome(False, reason=why)
        if offer is not None and not spends:
            return nql_resources.RestOutcome(False, reason=" ".join(refused.values()) or "no hit die can heal")
        if offer is None:
            for sheet in sheets:
                repair_missing_second_wind_pool(sheet)
        spent["refused"] = refused
        root_name = str(root.get("name")) if root else None
        spent["before"] = {str(s.get("name")): s.get("hitPoints") for s in sheets}
        return nql_resources.rest(sheets, kind, location=location, hit_dice=spends, root=root_name,
                                  automatic_ids=automatic_ids,
                                  faces=(faces or {}).get(root_name) if root_name in spends else None,
                                  clock_tick=game_clock.declared_tick(party), refill=offer is None)

    result = _run(paths, build, party)
    if not result.get("success"):
        return result
    if offer is None:  # Spending a die from an earlier rest is not another rest.
        global REST_BOUNDARY
        REST_BOUNDARY = object()
    outcome = result["outcome"]
    after = {str(s.get("name")): s for s in outcome.sheets}
    short_rest = kind == "short" and offer is None
    opened_offer = None
    note = None
    if offer is not None:
        checks_state.close_rest_offers(rest_id=offer["restId"])
    else:
        if short_rest:
            opened_offer = _offer_after_rest(party, hit_dice, grace_seconds, operation)
        else:
            checks_state.close_rest_offers()
            checks_state.note_long_rest()  # #2127: an open advancement offer may be raised again
        from core.managers.effects_runtime import process_effect_lifecycle

        note = process_effect_lifecycle(conversation_history, rest_kind=f"{kind}_rest")

    spend = None
    if opened_offer is not None:
        # Rest-bound effects may have ended. Use the same live readiness check
        # as the action that actually takes the offer.
        spend = player_hit_dice(party, {opened_offer["characterId"]: opened_offer["offer"]})
    parts = []
    for name, restored in outcome.restored.items():
        labels = list(restored)
        if spend is not None and name == spend[0]:
            count = spend[2]
            labels.append(f"{count} Hit {'Die' if count == 1 else 'Dice'} left to spend")
        if not labels:
            sheet = after.get(name) or {}
            hp, maximum = sheet.get("hitPoints"), sheet.get("maxHitPoints")
            if type(hp) is int and type(maximum) is int and 0 <= hp < maximum:
                labels.append(f"HP {hp}/{maximum}")
        parts.append(f"{name}: {', '.join(labels) if labels else 'nothing to recover'}")
    message = (f"{kind} rest applied by the rules engine. " if offer is None else
               "hit dice spent at the end of the short rest already applied (no new rest, clock unmoved). ")
    details = "; ".join(parts) + "."
    message += details
    summary = None
    if short_rest:
        # A refill-only retry is still a rest for the DM. Show the player
        # only actual outcomes and offers when no die was spent.
        summary = message if outcome.rolls else details
        for hint in _rest_hints(party, outcome.sheets, paths, spent["verified"]):
            summary += " " + hint
    receipts = []
    for name in dict.fromkeys(roll["name"] for roll in outcome.rolls):
        rolls = [roll for roll in outcome.rolls if roll["name"] == name]
        sheet = after.get(name) or {}
        receipts.append(hit_dice_receipt(name, rolls, spent["before"].get(name), sheet.get("hitPoints"),
                                         sheet.get("maxHitPoints"),
                                         (sheet.get("hitDice") or {}).get(f"d{rolls[0].get('sides')}")))
    if receipts:
        message += " Hit dice rolled by the rules engine (the player sees this receipt): " + " ".join(receipts)
    for name, why in outcome.refused.items():
        message += f" {name}'s hit dice were not spent ({why}); {name}'s hit points and hit dice are unchanged."
    refused = dict(outcome.refused)
    for name, record in spent["refused"].items():
        # #1239: the dice beyond those that can heal; the rest went ahead without them.
        message += f" {name}'s hit dice beyond those that can heal were not spent ({record})."
        refused[name] = f"{refused[name]}; {record}" if name in refused else record
    info(f"REST: {message}", category="character_updates")
    result = {"success": True, "message": message, "effects_note": note, "restored": outcome.restored,
              "hit_dice_receipts": receipts, "hit_dice_refused": refused}
    if offer is None:
        result["short_rest_summary"] = summary
    return result
