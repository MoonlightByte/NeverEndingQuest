# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""#2394 D: the player line for a take or a give the engine refused.

Each refusal site that knows its cause returns a typed ``code`` beside its
reason text, with the names this module may show, taken only from typed data:
``itemName`` from the location's listing (a typed row's own name) and
``character`` from a character sheet's ``name``. Nothing here reads model text.
The words are the owner's approved lines (2026-12-11). A code without an
approved line, or a line whose name is missing, gives None, and the caller
keeps its usual line.
"""

from typing import Any, Optional

NOT_LISTED = "not_listed"
TAKEN = "taken"
TOO_FEW = "too_few"
UNRESOLVED = "unresolved"
CANNOT_PAY = "cannot_pay"
NOT_CARRYING = "not_carrying"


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
        return f"The {item} is already gone; it was taken earlier."
    if code == TOO_FEW and item:
        return f"There aren't that many {item} left here."
    if code == UNRESOLVED:
        return "The game couldn't find that item in this adventure's records, so nothing was picked up."
    if code == CANNOT_PAY and character:
        return f"{character} doesn't have enough coins for that."
    if code == NOT_CARRYING and character:
        return f"{character} isn't carrying that."
    return None


def typed(result: Any) -> dict:
    """The typed refusal fields of a refusal result (code and its names), for passing on."""
    if not isinstance(result, dict) or not result.get("code"):
        return {}
    return {key: result[key] for key in ("code", "itemName", "character") if key in result}
