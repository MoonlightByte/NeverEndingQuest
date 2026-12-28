# SPDX-License-Identifier: Fair-Source-1.0
"""Public, authored replacements for current scenery. No write or quest transition."""
from collections import Counter
from pathlib import Path

from utils import quest_parts, quest_record


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and value.isprintable()


def _valid_arrival(said):
    """`onArrival`: what the party notices the first time it comes here with the deed done; the
    engine shows it as written. `present`: only while one of these occupants is still here."""
    return (isinstance(said, dict) and not set(said) - {"text", "present"} and _text(said.get("text"))
            and said["text"].isascii() and len(said["text"]) <= 240
            and ("present" not in said or isinstance(said["present"], list) and bool(said["present"])
                 and all(map(_text, said["present"]))))


def _valid_scene(row):
    if (not isinstance(row, dict) or set(row) - {"locationId", "description", "omit", "dmInstructions", "onArrival"}
            or not _text(row.get("locationId")) or not _text(row.get("description"))
            or ("onArrival" in row and not _valid_arrival(row["onArrival"]))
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
    """Filter an author's detached plot in place. Never choose between competing rows: only the
    parts of one quest, and that quest, may each have a scene for the same room, in their order."""
    entries = quest_parts.with_entries(plot)
    ids = Counter(key for key, _, _ in entries if _text(key))
    rooms = Counter(room for room in locations if _text(room))
    candidates = []
    dropped = []
    for key, parent, entry in entries:
        if "completedScenes" not in entry:
            continue
        scenes = entry.pop("completedScenes")
        if not isinstance(scenes, list) or not scenes or not _text(key) or ids[key] != 1:
            dropped.append(key)
            continue
        for row in scenes:
            if _valid_scene(row) and rooms[row["locationId"]] == 1:
                candidates.append((key, parent if entry.get("id") != key else key, entry, row))
            else:
                dropped.append(key)
    owners = {}
    for key, quest, _, row in candidates:
        owners.setdefault(row["locationId"], []).append((quest, key))
    for key, _, entry, row in candidates:
        rivals = owners[row["locationId"]]
        if len({quest for quest, _ in rivals}) == 1 and len(set(rivals)) == len(rivals):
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
    """(the quest or part that is over, its row for this room), or None."""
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

    def over(key):
        return [q["status"] for q in live["quests"] if q["id"] == quest_record.quest_id(module, key)] == [quest_record.COMPLETED]

    whole, own = None, []
    for key, parent, entry in quest_parts.with_entries(plot):
        for row in entry.get("completedScenes", []):
            if row["locationId"] == room and entry.get("id") == key:
                whole = (key, row) if over(key) else None
            elif row["locationId"] == room:
                own.append((key, parent, row))
    if whole or not own:
        return whole
    if not quest_parts.owner(parts, own[0][0]):
        # A game begun before the quest had parts: the whole quest counts, if that says which scene.
        return own[0][1:] if len(own) == 1 and over(own[0][1]) else None
    done = [(key, row) for key, _, row in own if over(key)]
    if not done:
        return None
    # The last one tells the room; what each of them took away stays away.
    omit = {}
    for _, row in done:
        for field, indexes in row.get("omit", {}).items():
            omit[field] = sorted({*omit.get(field, ()), *indexes})
    return done[-1][0], {**done[-1][1], **({"omit": omit} if omit else {})}


PLACES_FILE = "module_finished_places.json"  # beside the plot of an adventure that the game's creator made


def no_places():
    """The file as the creator leaves it: every place with deeds is still owed. An adventure without it is never asked."""
    return {"format": "neq-finished-places", "version": 1, "asked": {}, "places": []}


def places_read(path):
    """The file's document; ValueError when it is not one."""
    found = quest_record.load(path)
    if (not isinstance(found, dict) or set(found) != set(no_places()) or found["format"] != no_places()["format"]
            or found["version"] != 1 or not isinstance(found["asked"], dict) or not isinstance(found["places"], list)
            or not all(type(times) is int for times in found["asked"].values())
            or not all(isinstance(row, dict) and isinstance(row.get("after"), list) and row["after"]
                       and _valid_scene({field: value for field, value in row.items() if field != "after"})
                       for row in found["places"])):
        raise ValueError("no finished places")
    return found


def deeds_at(plot):
    """{place: [(quest id, the deed's full id, the deed)]}, in the order of the story, of the deeds that are more than
    being there: only they change a place."""
    out = {}
    for quest, own in quest_parts.declared(plot).items():
        for key, part in own.items():
            if set(quest_parts.ways(part)) - {"visited"} and _text(part.get("locationId")):
                out.setdefault(part["locationId"], []).append((quest, key, part))
    return out


def _finished(module, room):
    """How a created adventure's place looks once all its deeds are done, whatever quests they belong to
    (core/generators/finished_places.py), or None."""
    from utils.module_lifecycle import validate_module_name

    module = validate_module_name(module.replace(" ", "_"))
    root = Path.cwd().resolve(strict=True)
    path = _direct(_folder(root, module), PLACES_FILE)
    if not path.is_file():
        return None
    rows = [row for row in places_read(path)["places"] if row["locationId"] == room]
    own = deeds_at(quest_record.played_plot(root, module)).get(room, ())
    deeds = [key for _, key, _ in own]
    if len(rows) != 1 or not deeds or rows[0]["after"] != deeds:
        return None
    live = quest_record.load(_direct(root, "live_state.json"))
    if live["format"] != "nql-live-state":
        return None
    for key in deeds:
        if [q["status"] for q in live["quests"] if q["id"] == quest_record.quest_id(module, key)] != [quest_record.COMPLETED]:
            return None
    if _somebody_told_as_gone(module, live, own, root):
        return None
    return {field: value for field, value in rows[0].items() if field != "after"}


def _somebody_told_as_gone(module, live, own, root):
    """Whether one of these deeds was done by its puzzle, or by a truce its author counts, and has its foe still here:
    the text's writer was told that they are gone, unless a check does the deed as well (finished_places.PLACES).
    The place keeps its first text until they go. What the storyteller reported as done is done (#2577)."""
    from core.nql import event_xp

    parts, solved, truce = quest_record.played_parts(root, module), event_xp.solved_puzzles(module, root), event_xp.stood_down(root)
    homes = quest_record.declared_people(module, root=root)
    here = {(row.get("id"), row.get("location")) for row in live.get("occupants") or () if row.get("count") != 0}

    def who(row):
        return {"occ:%s/%s/%s" % (module, row["locationId"], row["occupant"]), homes.get((row["locationId"], row["occupant"]))}

    for quest, key, part in own:
        way, played = quest_parts.ways(part), quest_parts.ways(parts[quest][key])
        if "checks" in way or not way.get("resolved"):
            continue
        if not solved.intersection(played.get("solved", ())) and not any(
                row.get("standsDown") is True and who(row) & truce for row in played["resolved"]):
            continue
        if all(any((ident, "loc:%s/%s" % (module, row["locationId"])) in here for ident in who(row)) for row in way["resolved"]):
            return True
    return False


def arrival_line(module, room):
    """The author's line for the party that has just come to this room, the first time since the
    deed was done, by the engine's journal. None at any other time, or when it cannot be known."""
    from core.nql import occupants

    try:
        key, row = _scene(module, room) or (None, {})
        said, module = row.get("onArrival"), module.replace(" ", "_")
        record = (quest_record.quest_view(module) or {}).get(key) or {}
        ticks = [entry["tick"] for entry in record.get("log") or [] if entry["kind"] == quest_record.COMPLETED]
        if not said or not ticks or quest_record._left_since((room,), ticks[-1], module, "."):
            return None
        if "present" in said:
            place = occupants.place_id(module, room)
            here = {o["id"] for view in occupants.view([place]) or () for o in view.get("present") or ()}
            if not any("occ:%s/%s/%s" % (module, room, name) in here for name in said["present"]):
                return None
        return said["text"]
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        return None


def project(module, location, *, door_turn=None):
    """Leave historical messages and the played room intact, including on Load."""
    if not isinstance(location, dict) or not _text(location.get("locationId")):
        return location
    from core.managers import check_doors

    room = _without_spent_checks(module, _with_scene(module, location))
    if door_turn is None:
        return check_doors.project(module, room)
    if not door_turn.place or not isinstance(module, str) or door_turn.place[0].replace(" ", "_") != module.replace(" ", "_"):
        return room
    return check_doors.project(module, room, view=door_turn.view)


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
        room = location["locationId"]
        _, scene = _scene(module, room) or (None, _finished(module, room))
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
