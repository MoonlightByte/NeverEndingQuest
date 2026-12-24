# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""#2394 D: the player line for a step of the storyteller the engine refused.

Each refusal site that knows its cause returns a typed ``code`` beside its
reason text, with the names this module may show, taken only from typed data:
``itemName`` from the location's listing (a typed row's own name) and
``character`` from a character sheet's ``name``. Nothing here reads model text.
The words are the owner's approved lines (2026-12-11). A code without an
approved line, or a line whose name is missing, gives None, and the caller
keeps its usual line. `not_done` is that line for a turn that ends on a refusal:
the kind of step alone says what did not happen.
"""

from typing import Any, Optional

NOT_LISTED = "not_listed"
TAKEN = "taken"
TOO_FEW = "too_few"
UNRESOLVED = "unresolved"
CANNOT_PAY = "cannot_pay"
NOT_CARRYING = "not_carrying"
NOT_ENOUGH = "not_enough"
HIT_DICE_KEPT = "hit_dice_kept"

_NOT_DONE = {
    "updateCharacterInfo": "That change to the character sheet was not made.",
    "acquireItem": "That item was not added to the pack.",
    "transferItem": "That item was not handed over.",
    "transferCurrency": "Those coins did not change hands.",
    "splitCurrency": "Those coins were not shared out.",
    "storageInteraction": "Nothing was put away or taken out by that.",
    "useItem": "That item was not used.",
    "expendCharges": "No charge was spent on that.",
    "rest": "That rest did not happen.",
    "transitionLocation": "You have not left this place.",
    "updatePartyNPCs": "That change to your party was not made.",
    "updatePlot": "That change to the quest log was not made.",
    "createEncounter": "No fight has started.",
}
_NOT_DONE_ELSE = "The last step of that did not happen."


def _name(value: Any) -> Optional[str]:
    return value.strip() if isinstance(value, str) and value.strip() else None


def player_line(refusal: Any) -> Optional[str]:
    """The approved line for a typed refusal ({"code", "itemName"?, "character"?}), or None."""
    if not isinstance(refusal, dict):
        return None
    code = refusal.get("code")
    item, character = _name(refusal.get("itemName")), _name(refusal.get("character"))
    if code == NOT_LISTED:
        return "That isn't here to take."
    if code == TAKEN and item:
        return f"{item} is already gone; it was taken earlier."
    if code == TOO_FEW and item:
        return f"There aren't that many {item} left here."
    if code == UNRESOLVED:
        return "The game couldn't find that item in this adventure's records, so nothing was picked up."
    if code == CANNOT_PAY and character:
        return f"{character} doesn't have enough coins for that."
    if code == NOT_CARRYING and character:
        return f"{character} isn't carrying that."
    if code == NOT_ENOUGH and item and character and type(refusal.get("held")) is int:
        return f"{item}: {character} has only {refusal['held']}, so nothing was taken from the pack."
    return None


def not_done(action: Any, refusal: Any = None) -> str:
    """What the engine did not do, by the kind of the refused action."""
    if isinstance(refusal, dict) and refusal.get("code") == HIT_DICE_KEPT:
        return "The rest counts, but not every Hit Die could be spent."
    return _NOT_DONE.get(action, _NOT_DONE_ELSE)


def typed(result: Any) -> dict:
    """The typed refusal fields of a refusal result (code and its names), for passing on."""
    if not isinstance(result, dict) or not result.get("code"):
        return {}
    return {key: result[key] for key in ("code", "itemName", "character", "held") if key in result}
