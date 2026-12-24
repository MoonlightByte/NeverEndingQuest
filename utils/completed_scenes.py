# SPDX-License-Identifier: Fair-Source-1.0
"""Public, authored replacements for current scenery. No write or quest transition."""
from collections import Counter
from pathlib import Path

from utils import quest_parts, quest_record


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and value.isprintable()


def _valid_scene(row):
    if (not isinstance(row, dict) or set(row) - {"locationId", "description", "omit", "dmInstructions"}
            or not _text(row.get("locationId")) or not _text(row.get("description"))
            or ("dmInstructions" in row and not _text(row["dmInstructions"]))):
        return False
    if "omit" not in row:
        return True
    omit = row["omit"]
    return (isinstance(omit, dict) and bool(omit)
            and not set(omit) - {"features", "dcChecks", "plotHooks"}
            and all(isinstance(ids, list) and ids
                    and all(type(i) is int and i >= 0 for i in ids)
                    and len(set(ids)) == len(ids) for ids in omit.values()))


def clean_scenes(plot, locations):
    """Filter an author's detached plot in place. Never choose between competing rows."""
    entries = quest_parts.with_entries(plot)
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
            if _valid_scene(row) and rooms[row["locationId"]] == 1:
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
    # Check the supplied path before resolving away a linked install root.
    from utils.module_lifecycle import ModuleLifecycleStore

    root = Path(root).absolute()
    ModuleLifecycleStore._require_plain_directory(root, allow_mount=True)
    if root.resolve(strict=True) != root:
        raise ValueError("indirect scene root")
    return _direct(_direct(root, "modules"), module)


def _identity(folder, module):
    """(module, areaId, locationId) of the declared start, or None where none is declared."""
    from utils.shipped_modules import _declaration_identity

    declaration = quest_record.load(_direct(folder, "module_declaration.json"))
    if (declaration.get("module") != module or declaration.get("format") != "neq-module-declaration"
            or type(declaration.get("version")) is not int or declaration["version"] != 1):
        raise ValueError("unknown module identity")
    if declaration.get("start") is None:
        return None
    identity = _declaration_identity(declaration)
    if not identity or not all(map(_text, identity)):
        raise ValueError("unknown module identity")
    return identity


def _same_start(installed, local, module):
    """The shipped adventures declare a start since 2026-10-25. A game from before that
    has none: its name is enough here, and the caller has to compare the plots."""
    start = _identity(installed, module)
    return start is not None and _identity(local, module) in (None, start)


def authored_field(root, module, field):
    """One field of the author's declaration, or None. A game begun before the field
    existed reads the installed copy of the same adventure."""
    from utils import shipped_modules

    local = _folder(root, module)
    said = quest_record.load(_direct(local, "module_declaration.json"))
    if field not in said:
        installed = _folder(shipped_modules.install_root(), module)
        if (not installed.is_dir() or not _same_start(installed, local, module)
                or (said.get("start") is None and matching_plot(root, module) is None)):
            return None
        said = quest_record.load(_direct(installed, "module_declaration.json"))
    return said.get(field)


def _bindings(plot):
    """What two copies of one adventure have in common. involvedLocations is left out:
    authors corrected such lists after games had begun, and no text or lead is found by it."""
    result = {}
    for key, parent, entry in quest_record.entries(plot):
        if not _text(key) or key in result:
            raise ValueError("ambiguous plot")
        result[key] = (parent, entry.get("location"), entry.get("nextPoints"), entry.get("prerequisites"))
    return result


def _known_bindings(plot, played):
    """The plot's bindings, after leaving out, in place, the side quests that the
    adventure gained after this game began. Everything else must still match."""
    _bindings(plot)  # an id used twice is refused before anything is left out
    for point in plot["plotPoints"]:
        if isinstance(point, dict) and isinstance(point.get("sideQuests"), list):
            point["sideQuests"] = [side for side in point["sideQuests"]
                                   if not isinstance(side, dict) or side["id"] in played]
    return _bindings(plot)


def matching_plot(root, module, wanted=lambda plot: True):
    """The authored plot: the installed copy when this game holds the same
    adventure, else the game's own. A side quest that this game does not know is
    left out. None when the copies differ in their other bindings, or when
    `wanted` finds nothing in it to use."""
    from utils import shipped_modules

    local = _folder(root, module)
    installed = _folder(shipped_modules.install_root(), module)
    source = installed if installed.is_dir() else local
    plot = quest_record.load(_direct(source, "module_plot_BU.json"))
    if not wanted(plot):
        return None
    played = _bindings(quest_record.load(_direct(local, "module_plot.json")))
    if _known_bindings(plot, played) != played:
        return None
    if source != local:
        if not _same_start(source, local, module):
            return None
        if _known_bindings(quest_record.load(_direct(local, "module_plot_BU.json")), played) != played:
            return None
    return plot


def _scene(module, room):
    from utils.module_lifecycle import validate_module_name

    module = validate_module_name(module.replace(" ", "_"))
    root = Path.cwd().resolve(strict=True)

    def has_scene(plot):
        return any(isinstance(row, dict) and row.get("locationId") == room
                   for _, _, entry in quest_parts.with_entries(plot)
                   if isinstance(entry.get("completedScenes"), list) for row in entry["completedScenes"])

    plot = matching_plot(root, module, has_scene)
    if plot is None:
        return None

    # Use only the engine document. module_plot() may fall back to played statuses.
    live = quest_record.load(_direct(root, "live_state.json"))
    if live["format"] != "nql-live-state":
        return None
    prefix = "loc:%s/" % module
    clean_scenes(plot, [p[len(prefix):] for p in live["places"] if p.startswith(prefix)])
    parts = quest_record.played_parts(root, module)
    for key, parent, entry in quest_parts.with_entries(plot):
        for row in entry.get("completedScenes", []):
            if row["locationId"] == room:
                if entry.get("id") != key and not quest_parts.owner(parts, key):
                    key = parent  # a game begun before the quest had parts: the whole quest counts
                qid = quest_record.quest_id(module, key)
                states = [q["status"] for q in live["quests"] if q["id"] == qid]
                if states == [quest_record.COMPLETED]:
                    return row
    return None


def project(module, location):
    """Leave historical messages and the played room intact, including on Load."""
    if not isinstance(location, dict) or not _text(location.get("locationId")):
        return location
    return _without_spent_checks(module, _with_scene(module, location))


def _without_spent_checks(module, location):
    """#2577: a check whose part of a quest is over is not offered again."""
    try:
        return quest_parts.without_spent(location, spent_checks(module, location["locationId"]))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        return location


def spent_checks(module, room):
    """quest_parts.spent_checks by the engine document alone, as the scenes are."""
    module = module.replace(" ", "_")
    root = Path.cwd().resolve(strict=True)
    if not quest_record.played_parts(root, module):
        return {}
    live = quest_record.load(_direct(root, "live_state.json"))
    prefix = quest_record.quest_id(module, "")
    states = {q["id"][len(prefix):]: q["status"] for q in live["quests"] if q["id"].startswith(prefix)}
    return quest_parts.spent_checks(module, room, states, root=root)


def _with_scene(module, location):
    try:
        scene = _scene(module, location["locationId"])
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        return location
    if not scene:
        return location
    if set(scene) == {"locationId", "description"} and scene["description"] == location.get("description"):
        return location  # a game begun before the author's change shows this text already
    result = dict(location, description=scene["description"])
    for field, indexes in scene.get("omit", {}).items():
        rows = location.get(field)
        if isinstance(rows, list) and max(indexes) < len(rows):
            result[field] = [value for i, value in enumerate(rows) if i not in indexes]
    if "dmInstructions" in scene and "dmInstructions" in location:
        result["dmInstructions"] = scene["dmInstructions"]
    result.pop("accessibility", None)
    result.pop("adventureSummary", None)
    return result
