"""Advisory notes for committed typed rewards of open, standalone puzzles."""

from pathlib import Path

from core.nql import event_xp, item_catalog, occupants
from core.validation.module_hazards import DECLARATION, _read_json, _validators, validate_entries
from utils.path_transaction_lock import path_transaction_lock


def _declaration(module):
    if not module or module in (".", "..") or "/" in module or "\\" in module:
        return None
    try:
        return _read_json(Path("modules") / module / DECLARATION)
    except FileNotFoundError:
        return None


def _local_links(module, place):
    declaration = _declaration(module)
    if not isinstance(declaration, dict) or not isinstance(declaration.get("puzzleRewardItems"), dict):
        return {}
    links = declaration["puzzleRewardItems"]
    rows = declaration.get("puzzles")
    if not isinstance(rows, list):
        return {}
    local = {}
    for row in rows:
        if not isinstance(row, dict) or "rewardOccupant" in row:
            continue
        puzzle_id, location = row.get("id"), row.get("locationId")
        if not isinstance(puzzle_id, str) or not isinstance(location, str):
            continue
        item_key = links.get(puzzle_id)
        if isinstance(item_key, str) and occupants.place_id(module, location) == place:
            catalog_id = item_catalog.module_catalog_id(module, item_key)
            if catalog_id:
                local[puzzle_id] = (location, catalog_id)
    return local


def _open_ids(origin):
    return {puzzle.puzzle_id for puzzle in origin.puzzles if not puzzle.solved and not puzzle.linked_id}


def acquisition_keys(party, location, item_key):
    """Read optional receipt tags once, without waiting or recovering XP."""
    if not isinstance(item_key, str) or (party.get("worldConditions") or {}).get("activeCombatEncounter"):
        return []
    module, _ = event_xp._module_and_place(party)
    declaration = _declaration(module)
    if not isinstance(declaration, dict):
        return []
    links, rows = declaration.get("puzzleRewardItems"), declaration.get("puzzles")
    if not isinstance(links, dict) or item_key not in links.values() or not isinstance(rows, list):
        return []
    envelope = {key: declaration.get(key) for key in ("format", "version")}
    if not _validators("puzzles")[0].is_valid(envelope):
        return []
    local, _ = validate_entries(rows, "puzzles", {location})
    keys = sorted(event_xp._puzzle_key(module, row["id"]) for row in local
                  if "rewardOccupant" not in row and links.get(row["id"]) == item_key)
    if not keys:
        return []

    # The target sheet is already leased. Skip the advisory if a lifecycle
    # operation owns this lock, and release it before the sheet write.
    with path_transaction_lock("party_tracker.json", suffix=".module-transition.lock",
                               timeout_seconds=0) as acquired:
        if acquired is None:
            return []
        coordinator = event_xp._coordinator(".")
        live = coordinator.read_snapshot(occupants.document_path()).value
        if not isinstance(live, dict) or live.get("format") != "nql-live-state":
            return []
        _, ledger = event_xp._ledger(coordinator, ".")
        subjects = ledger["subjects"]
        return [key for key in keys if subjects.get(key, {}).get("source") != "puzzle"
                and "claim" not in subjects.get(key, {})]


def turn_note(origin, invocation_id):
    """Prepare the DM note and any keys to acknowledge after delivery."""
    if not invocation_id or not origin.puzzles:
        return "", []
    open_ids = _open_ids(origin)
    if not open_ids:
        return "", []
    from core.managers.checks_state import puzzle_reward_notes_for_turn
    from core.managers.item_acquisition import _campaign_receipts

    links = _local_links(origin.module, origin.place)
    candidates = {event_xp._puzzle_key(origin.module, pid): (pid, *links[pid])
                  for pid in open_ids & links.keys()}
    if not candidates:
        return "", []
    found = {}
    for receipt in _campaign_receipts():
        tags = receipt["source"].get("puzzleRewardKeys")
        quantity = receipt.get("quantity")
        if not isinstance(tags, list) or type(quantity) is not int or quantity < 1:
            continue
        for key in tags:
            if isinstance(key, str) and key in candidates:
                pid, location, item = candidates[key]
                if receipt["source"].get("locationId") == location and receipt.get("catalogId") == item:
                    found[key] = pid
    if not found:
        return "", []
    keys, pending = puzzle_reward_notes_for_turn(sorted(found), invocation_id)
    note = "\n".join(
        f"Engine note: The party took the reward linked to {found[key]}, which is still open. "
        "If their actions solved the puzzle, you may record it with resolvePuzzle."
        for key in keys
    )
    return note, pending


def acknowledge_delivery(keys, invocation_id, *, current):
    """Fence the acknowledgment against Load and allow a later retry on I/O failure."""
    from core.managers.campaign_manager import _party_module_transition_lock
    from core.managers.checks_state import stamp_puzzle_reward_notes

    with _party_module_transition_lock():
        current()
        return stamp_puzzle_reward_notes(keys, invocation_id)
