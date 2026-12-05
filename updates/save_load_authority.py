# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
"""Read the selected authority without publishing or recovering campaign files."""
import json
from fnmatch import fnmatch
from functools import partial
from io import BytesIO, TextIOWrapper
from pathlib import Path
from tempfile import TemporaryDirectory

from core.nql import apply, occupants, party_helpers
from utils.encoding_utils import safe_json_load, sanitize_text
from utils.file_operations import safe_read_json


class _SelectedFiles:
    """Open frozen files with the same modes as the live game's readers."""

    def __init__(self, selected, preserves):
        self._bytes = {Path(name): raw for name, (_, raw) in selected.items()}
        for path in Path("characters").glob("*.json"):
            if path not in self._bytes and preserves(path) and path.is_file():
                self._bytes[path] = path.read_bytes()

    def exists(self, path):
        return Path(path) in self._bytes

    def open(self, path, mode="r", *, encoding=None, errors=None):
        try:
            stream = BytesIO(self._bytes[Path(path)])
        except KeyError:
            raise FileNotFoundError(path) from None
        return stream if mode == "rb" else TextIOWrapper(stream, encoding=encoding, errors=errors)

    def character_paths(self, root):
        directory = Path(root, "characters")
        return [str(path) for path in self._bytes if path.parent == directory
                and (path.name == ".json"
                     or not path.name.startswith(".") and fnmatch(path.name, "*.json"))]


def _put(root, path, raw):
    dest = root / path
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(raw)


def _known_outside_party(world, ident):
    if not world or not isinstance(ident, str) or not ident:
        return False
    person = party_helpers.person(world, ident)
    if (not person or person.get("outcome") == "joined" or occupants.joined_entry(person)
            or person.get("location") not in world["places"]):
        return False
    count = person.get("count")
    if type(count) is not int:
        return False
    if count == 1:
        return True
    return count == 0 and any(
        isinstance(entry, dict) and entry.get("outcome") in occupants.OUTCOMES and entry.get("count") == 1
        for entry in person.get("tally") or []
    )


def ordinary_sheets_ok(tracker, files, world, *, allow_missing):
    from core.managers.name_migration import _load, _roster_renames
    from updates.update_character_info import find_character_file_fuzzy, ordinary_sheet_bound

    roster = tracker.get("partyNPCs")
    # A resumed fight can bind via its typed sheet reference, and startup
    # defers legacy name migration. Leave that boundary to combat as before.
    if not isinstance(roster, list) or (tracker.get("worldConditions") or {}).get("activeCombatEncounter"):
        return True

    # Startup migration reads the original typography. The running game
    # reads the resulting roster through the sanitizing tracker reader.
    migration_tracker = _load("party_tracker.json", open_file=files.open)
    renamed = {}
    if isinstance(migration_tracker, dict):
        renamed = {slot: sanitize_text(new) for _, slot, _, new in _roster_renames(
            migration_tracker, find_sheet=partial(find_character_file_fuzzy, files=files),
            report=lambda *args, **kwargs: None,
        )}
    for index, row in enumerate(roster):
        if not isinstance(row, dict) or party_helpers.FIELD in row:
            continue
        if _known_outside_party(world, row.get("occupantId")):
            continue
        name = row.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        name = renamed.get(f"partyNPCs[{index}]", name)
        if not ordinary_sheet_bound(name, files, allow_missing=allow_missing):
            return False
    return True


def _world_input(path):
    from utils.path_encounter_analyzer import _AREA_FILE_RE

    parts = path.parts
    if path in (Path("party_tracker.json"), Path(occupants.DOCUMENT),
                Path("modules/world_registry.json")):
        return True
    if not parts or parts[0] != "modules":
        return False
    if len(parts) == 3:
        # Rebuild from the selected state and areas without reading installed declarations.
        return path.name in ("module_plot.json", "module_plot_BU.json") or bool(
            _AREA_FILE_RE.fullmatch(path.name)
        )
    return len(parts) == 4 and parts[2] == "areas" and path.suffix == ".json"


def _selected_source(root, selected, live, cleaned_area, preserves):
    from utils import travel_map

    # Files outside the cleared played areas stay unless the selection replaces
    # them. Installed masters have already won during the selection freeze.
    installed = [Path("modules/world_registry.json"), *Path("modules").glob("*/*.json"),
                 *Path("modules").glob("*/areas/*.json")]
    for area in Path("modules").glob("*/areas"):
        if area.is_dir():
            (root / area).mkdir(parents=True, exist_ok=True)
    for path in installed:
        if (str(path) not in selected and _world_input(path) and path.is_file()
                and (path.parent != cleaned_area or preserves(path))):
            _put(root, path, path.read_bytes())
    for name, (_, raw) in selected.items():
        if _world_input(Path(name)):
            _put(root, name, raw)
    try:
        source, places, _ = occupants._world(str(root), probe_live=live)
    finally:
        # The travel source caches routes by module directory, which is
        # temporary here and will never be read a second time.
        for directory in root.glob("modules/*"):
            travel_map._ROUTES.pop(str(directory), None)
    return source, set(places)


def _world_verdict(files, selected, current_module, preserves):
    """Return a definite rejection, or the accepted selected document."""
    from core.nql.posted_return import _ENGINE_TIMEOUT

    try:
        if not files.exists(occupants.DOCUMENT) or not Path(apply.binary_path()).is_file():
            return False, None
        live = safe_read_json(occupants.DOCUMENT, open_file=files.open, quiet=True)
        if not isinstance(live, dict):
            return False, None
        cleaned_area = Path("modules", current_module, "areas") if current_module else None
        with TemporaryDirectory(prefix="neq-load-") as temp:
            source, declared = _selected_source(Path(temp), selected, live, cleaned_area, preserves)
            held = live.get("places")
            if isinstance(held, list):
                source += "".join("location %s named %s;\n" % (json.dumps(place), json.dumps(place))
                                  for place in held if isinstance(place, str) and place not in declared)
            response = apply.call({"world": source, "live_state": live}, timeout=_ENGINE_TIMEOUT,
                                  on_timeout="raise")
        if (response.get("ok") is True and isinstance(response.get("live_state"), dict)
                and isinstance(live.get("occupants"), list) and isinstance(live.get("places"), list)):
            # Use the accepted input, which cannot contain a person first
            # introduced by compiling the current installed source.
            return False, live
        fault = response.get("fault")
        # Binding disagreements can come from changed module declarations.
        rejected = (response.get("ok") is False and response.get("phase") == "live_state"
                    and isinstance(fault, dict) and fault.get("code") == "E_LIVE_STATE"
                    and isinstance(fault.get("field"), str) and bool(fault["field"])
                    and fault["field"] not in ("place", "party", "character"))
        return rejected, None
    except Exception:
        # An unavailable probe leaves world membership undecided.
        return False, None


def selection_ok(selected, current_module, preserves):
    files = _SelectedFiles(selected, preserves)
    tracker = safe_json_load("party_tracker.json", open_file=files.open, quiet=True)
    if not isinstance(tracker, dict) or not tracker.get("partyMembers"):
        return True
    rejected, world = _world_verdict(files, selected, current_module, preserves)
    return not rejected and ordinary_sheets_ok(
        tracker, files, world,
        allow_missing=world is None and files.exists(occupants.DOCUMENT),
    )
