# SPDX-License-Identifier: Fair-Source-1.0
"""Public, authored replacements for current scenery. No write or quest transition."""
from collections import Counter
from pathlib import Path

from utils import quest_record


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and value.isprintable()


def clean_scenes(plot, locations):
    """Filter an author's detached plot in place. Never choose between competing rows."""
    entries = quest_record.entries(plot)
    ids = Counter(key for key, _, _ in entries if _text(key))
    rooms = Counter(room for room in locations if _text(room))
    candidates = []
    dropped = []
    for key, _, entry in entries:
        if "completedScenes" not in entry:
            continue
        scenes = entry.pop("completedScenes")
        if not isinstance(scenes, list) or not scenes or not _text(key) or ids[key] != 1:
            dropped.append(key)
            continue
        for row in scenes:
            if (isinstance(row, dict) and set(row) == {"locationId", "description"}
                    and _text(row["description"]) and _text(row["locationId"])
                    and rooms[row["locationId"]] == 1):
                candidates.append((key, entry, row))
            else:
                dropped.append(key)
    targets = Counter(row["locationId"] for _, _, row in candidates)
    for key, entry, row in candidates:
        if targets[row["locationId"]] == 1:
            entry.setdefault("completedScenes", []).append(row)
        else:
            dropped.append(key)
    return dropped


def _direct(parent, name):
    path = parent / name
    if path.parent != parent or path.is_symlink() or path.resolve() != path:
        raise ValueError("indirect scene source")
    return path


def _folder(root, module):
    return _direct(_direct(Path(root).resolve(strict=True), "modules"), module)


def _identity(folder, module):
    from utils.shipped_modules import _declaration_identity

    declaration = quest_record.load(_direct(folder, "module_declaration.json"))
    identity = _declaration_identity(declaration)
    if (not identity or identity[0] != module or not all(map(_text, identity))
            or declaration.get("format") != "neq-module-declaration"
            or type(declaration.get("version")) is not int or declaration["version"] != 1):
        raise ValueError("unknown module identity")
    return identity


def _bindings(plot):
    result = {}
    for key, parent, entry in quest_record.entries(plot):
        if not _text(key) or key in result:
            raise ValueError("ambiguous plot")
        result[key] = (parent, entry.get("location"), entry.get("involvedLocations"),
                       entry.get("nextPoints"), entry.get("prerequisites"))
    return result


def _replacement(module, room):
    from utils import shipped_modules
    from utils.module_lifecycle import validate_module_name

    module = validate_module_name(module.replace(" ", "_"))
    root = Path.cwd().resolve(strict=True)
    local = _folder(root, module)
    installed = _folder(shipped_modules.install_root(), module)
    source = installed if installed.is_dir() else local
    plot = quest_record.load(_direct(source, "module_plot_BU.json"))
    for _, _, entry in quest_record.entries(plot):
        scenes = entry.get("completedScenes")
        if isinstance(scenes, list) and any(
                isinstance(row, dict) and row.get("locationId") == room for row in scenes):
            break
    else:
        return None
    bindings = _bindings(plot)
    if source != local:
        if _identity(source, module) != _identity(local, module):
            return None
        if _bindings(quest_record.load(_direct(local, "module_plot_BU.json"))) != bindings:
            return None
    played = quest_record.load(_direct(local, "module_plot.json"))
    if _bindings(played) != bindings:
        return None

    # Use only the engine document. module_plot() may fall back to played statuses.
    live = quest_record.load(_direct(root, "live_state.json"))
    if live["format"] != "nql-live-state":
        return None
    prefix = "loc:%s/" % module
    clean_scenes(plot, [p[len(prefix):] for p in live["places"] if p.startswith(prefix)])
    for key, _, entry in quest_record.entries(plot):
        for row in entry.get("completedScenes", []):
            if row["locationId"] == room:
                qid = quest_record.quest_id(module, key)
                states = [q["status"] for q in live["quests"] if q["id"] == qid]
                if states == [quest_record.COMPLETED]:
                    return row["description"]
    return None


def project(module, location):
    """Leave historical messages and the played room intact, including on Load."""
    if not isinstance(location, dict) or not _text(location.get("locationId")):
        return location
    try:
        text = _replacement(module, location["locationId"])
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        return location
    if not text:
        return location
    result = dict(location, description=text)
    result.pop("accessibility", None)
    result.pop("adventureSummary", None)
    return result
