# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""Bring a data root's shipped adventures up to the install's (#1810).

A data root keeps its own copy of each shipped module, so an update never
reached it and a new game or Reset read the old files. Reset now replaces those
files from the install, and a launch with no game on disk runs Reset when one
is out of date. The refresh deletes nothing, and a game in progress is left
alone.

A folder counts as shipped by typed values only: its name is in the install's
modules/ and its declaration names the same module and start. "Out of date" is
a plain compare with the install's file.

A Reset that replaces files writes {"resetInProgress": true} to the tracker
first and {} last, so a stop anywhere between makes the next launch run it
again. That holds only if no new game commits first: commit empties the tracker,
marker included, and no launch runs it then. Every other Reset writes {} as it
always did.
"""

import filecmp
import json
import os

from utils.data_root import hero_game, install_root

RESET_UNFINISHED = {"resetInProgress": True}

_STARTUP_CHECKPOINT = "modules/conversation_history/startup_conversation.json"
_TOP_LEVEL_FILES = (
    "module_declaration.json", "module_plot_BU.json", "party_tracker_BU.json",
    "module_context_BU.json", "PLAYER_GUIDE.md", "README.md",
    # #2127: a module's typed loot items, read by item_catalog in play.
    "module_items.json",
)


def _read_declaration(module_folder):
    try:
        with open(os.path.join(module_folder, "module_declaration.json"),
                  encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def _declaration_identity(declaration):
    start = declaration.get("start") if isinstance(declaration, dict) else None
    if not isinstance(start, dict):
        return None
    return declaration.get("module"), start.get("areaId"), start.get("locationId")


def _identity(module_folder):
    """(module, areaId, locationId) from a folder's declaration, or None."""
    return _declaration_identity(_read_declaration(module_folder))


def boss_encounter_markers(module, root="."):
    """Read the local opt-in or borrow only that field from the matching install."""
    return boss_encounter_snapshot(module, root)[:3]


def boss_encounter_snapshot(module, root="."):
    """Read marker authority and any person hint from a single local snapshot."""
    if not isinstance(module, str) or module in ("", ".", "..") or "/" in module or "\\" in module:
        return None, None, None, None

    def valid(declaration):
        return (isinstance(declaration, dict) and declaration.get("module") == module
                and declaration.get("format") == "neq-module-declaration"
                and type(declaration.get("version")) is int and declaration["version"] == 1)

    local = _read_declaration(os.path.join(root, "modules", module))
    if isinstance(local, dict) and "bossEncounters" in local:
        if not valid(local):
            return None, "local", "invalid_declaration", None
        return local["bossEncounters"], "local", None, local.get("bossPersonCR")

    installed_root = install_root()
    if os.path.realpath(root) == os.path.realpath(installed_root):
        return None, None, None, None
    installed = _read_declaration(os.path.join(installed_root, "modules", module))
    if not isinstance(installed, dict) or "bossEncounters" not in installed:
        return None, None, None, None
    identity = _declaration_identity(local)
    if (not valid(local) or not valid(installed) or not identity
            or not all(isinstance(value, str) and value for value in identity)
            or identity != _declaration_identity(installed)):
        return None, "installed", "identity_mismatch", None
    return installed["bossEncounters"], "installed", None, None


def _shipped_files(module_folder):
    """Paths under a module folder that the install owns; played files are not listed."""
    for directory, _, filenames in os.walk(module_folder):
        for filename in filenames:
            path = os.path.relpath(os.path.join(directory, filename), module_folder)
            parts = path.split(os.sep)
            if parts[0] in ("monsters", "media"):
                yield path
            elif parts[0] == "areas" and len(parts) == 2 and filename.endswith("_BU.json"):
                yield path
            elif len(parts) == 1 and (filename in _TOP_LEVEL_FILES or (
                    filename.startswith("map_") and filename.endswith("_BU.json"))):
                yield path


def stale_files(root="."):
    """(module, path) of each shipped file this root lacks or holds different."""
    installed = os.path.join(install_root(), "modules")
    if os.path.realpath(root) == os.path.realpath(install_root()) or not os.path.isdir(installed):
        return []
    if hero_game(root):
        return [(name, path) for name, path, _ in _slot_updates(root)]
    stale = []
    for name in sorted(os.listdir(installed)):
        shipped = _identity(os.path.join(installed, name))
        if shipped is None or _identity(os.path.join(root, "modules", name)) != shipped:
            continue
        for path in sorted(_shipped_files(os.path.join(installed, name))):
            source = os.path.join(installed, name, path)
            target = os.path.join(root, "modules", name, path)
            if not os.path.isfile(target) or not filecmp.cmp(source, target, shallow=False):
                stale.append((name, path))
    return stale


def _slot_updates(root):
    from pathlib import Path
    from utils.hero_seed import verified_module_files

    try:
        for name, path, payload in verified_module_files():
            target = Path(root) / "modules" / name / path
            if not target.is_file() or target.read_bytes() != payload:
                yield name, path, payload
    except (OSError, ValueError) as exc:
        # The public Reset notice includes str(exc). Keep the path private.
        raise OSError("The game is busy or has changed. Try again.") from exc


def refresh_shipped_files(root="."):
    """Replace each stale shipped file from the install, one whole file at a time."""
    from core.nql import occupants
    from utils.module_lifecycle import ModuleLifecycleStore, copy_file_verified

    if hero_game(root):
        from pathlib import Path
        for name, path, payload in _slot_updates(root):
            target = Path(root) / "modules" / name / path
            target.parent.mkdir(parents=True, exist_ok=True)
            ModuleLifecycleStore._atomic_write_bytes(target, payload)
        occupants._AUTHORED_CACHE.clear()
        return

    installed = os.path.join(install_root(), "modules")
    for name, path in stale_files(root):
        target = os.path.join(root, "modules", name, path)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        copy_file_verified(os.path.join(installed, name, path), target)
    # Keyed by root and module list, not file stamp, so it would keep old masters.
    occupants._AUTHORED_CACHE.clear()


def reset_unfinished(root="."):
    """True when a Reset that replaces shipped files has not reached its last act."""
    try:
        with open(os.path.join(root, "party_tracker.json"), encoding="utf-8") as handle:
            return json.load(handle) == RESET_UNFINISHED
    except (OSError, ValueError):
        return False


def no_game():
    """True only when nothing on disk says a game exists. Unreadable is not absent."""
    if os.path.lexists("party_tracker.json"):
        try:
            with open("party_tracker.json", encoding="utf-8") as handle:
                if json.load(handle) != {}:
                    return False
        except (OSError, ValueError):
            return False
    if any(os.path.lexists(path) for path in (
            "live_state.json", "modules/campaign.json", "player_storage.json")):
        return False
    if os.path.lexists(_STARTUP_CHECKPOINT):
        from utils.startup_contract import parse_startup_checkpoint
        try:
            with open(_STARTUP_CHECKPOINT, encoding="utf-8") as handle:
                progress = parse_startup_checkpoint(json.load(handle))
        except (OSError, ValueError):
            return False
        if not progress or progress.get("phase") != "module_selection" or progress.get("module"):
            return False
    return True


def _launch_reset_needed():
    return reset_unfinished() or (no_game() and bool(stale_files()))


def launch_reset():
    """Finish a stopped Reset, or run one for an update when no game exists.

    The check runs again inside Reset's lock, so a second launch does nothing. A
    Reset that fails shows the failure line and the launch goes on.
    """
    try:
        if _launch_reset_needed():
            from utils.reset_campaign import perform_reset_logic

            perform_reset_logic(only_if=_launch_reset_needed)
    except (OSError, ValueError) as exc:
        from utils.player_notice import show_reset_failed

        show_reset_failed(exc)
