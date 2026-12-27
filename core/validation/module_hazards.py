"""Read and validate the optional typed hazards and puzzles in a module declaration."""

from collections import Counter
from functools import lru_cache
import json
from pathlib import Path

from jsonschema import Draft7Validator, validators

DECLARATION = "module_declaration.json"
SCHEMA = Path(__file__).resolve().parents[2] / "schemas" / "module_declaration_schema.json"


@lru_cache(maxsize=4)
def _validators(extension, generation=False):
    schema = _read_json(SCHEMA)
    # T026 must still reject unrequested fields, including authored-only advice.
    if generation and extension == "puzzles":
        schema["properties"]["puzzles"]["items"]["properties"].pop("solvedWhen", None)
    strict_types = Draft7Validator.TYPE_CHECKER.redefine(
        "integer", lambda checker, value: type(value) is int)
    validator = validators.extend(Draft7Validator, type_checker=strict_types)
    return validator(schema), validator(schema["properties"][extension]["items"])


def _read_json(path):
    with path.open(encoding="utf-8") as file:
        return json.load(file)


def _location_ids(directory):
    # Prefer the authored master to a played area of the same name.
    files = {}
    for parent in (directory, directory / "areas"):
        layer = {}
        for path in sorted(parent.glob("*.json")):
            stem = path.stem.removesuffix("_BU")
            if parent == directory and (stem.startswith(("module_", "map_", "party_"))
                                        or stem == "validation_report"):
                continue
            try:
                area = _read_json(path)
            except (OSError, ValueError):
                continue
            if not (isinstance(area, dict) and isinstance(area.get("areaId"), str)
                    and isinstance(area.get("locations"), list)):
                continue
            if path.stem != stem or stem not in layer:
                layer[stem] = area["locations"]
        files.update(layer)
    return {location["locationId"] for area in files.values() for location in area
            if isinstance(location, dict) and isinstance(location.get("locationId"), str)}


def _read_entries(directory, extension):
    path = directory / DECLARATION
    try:
        declaration = _read_json(path)
    except FileNotFoundError:
        return (), ()
    except (OSError, ValueError) as exc:
        return (), (f"{DECLARATION}: unreadable ({type(exc).__name__})",)
    if not isinstance(declaration, dict):
        return (), (f"{DECLARATION}: expected an object",)
    if extension not in declaration:
        return (), ()
    try:
        declaration_validator, _ = _validators(extension)
    except (OSError, ValueError):
        return (), (f"{extension.capitalize()} schema unavailable",)

    entries = declaration[extension]
    # Validate the envelope separately so an invalid row cannot hide good rows.
    envelope = {key: declaration.get(key) for key in ("format", "version")}
    if not declaration_validator.is_valid(envelope) or not isinstance(entries, list):
        return (), (f"{DECLARATION}: {extension} require a version 1 declaration and an array",)
    if not entries:
        return (), ()
    return validate_entries(entries, extension, _location_ids(directory))


def validate_entries(entries, extension, known, *, generation=False):
    """Apply the published row contract to rows in memory or from disk."""
    _, row_validator = _validators(extension, True) if generation else _validators(extension)
    counts = Counter(row["id"] for row in entries
                     if isinstance(row, dict) and isinstance(row.get("id"), str))
    rows, diagnostics = [], []
    for index, row in enumerate(entries):
        error = next(row_validator.iter_errors(row), None)
        # Invalid optional advice must not hide a valid authored puzzle or its XP.
        if (not generation and extension == "puzzles" and error is not None
                and list(error.path) == ["solvedWhen"]):
            row = {key: value for key, value in row.items() if key != "solvedWhen"}
            error = next(row_validator.iter_errors(row), None)
        label = f"{DECLARATION}: {extension}[{index}]"
        if error is not None:
            field = ".".join(map(str, error.path))
            diagnostics.append(f"{label}: invalid {field or 'row'} ({error.validator})")
        elif any(not row[key] or row[key].strip() != row[key] for key in ("id", "locationId", "label")):
            diagnostics.append(f"{label}: id, locationId and label must be nonblank and trimmed")
        elif counts[row["id"]] > 1:
            diagnostics.append(f"{label}: duplicate id {row['id']!r}")
        elif row["locationId"] not in known:
            diagnostics.append(f"{label}: unknown location {row['locationId']!r}")
        else:
            rows.append(row)
    return tuple(rows), tuple(diagnostics)


def read_hazards(directory):
    """Return usable rows and diagnostics. Bad rows never arm a check."""
    return _read_entries(Path(directory), "hazards")


def read_puzzles(directory, *, module=None, subjects=None):
    """Return published puzzle rows with exact canonical links, and diagnostics."""
    from utils.roster_conversion import Game, seeds
    directory = Path(directory)
    module = module or directory.name
    rows, diagnostics = _read_entries(directory, "puzzles")
    if not any("rewardOccupant" in row for row in rows):
        return rows, diagnostics
    if subjects is None:
        try:
            game = Game(directory, [module], paths={module: directory}, tracker={})
            subjects = {seed.id: seed for seed in seeds(game, [])}
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            subjects = {}
    valid, reported = validate_puzzle_rewards(directory, module, rows, subjects)
    return valid, diagnostics + reported


def validate_puzzle_rewards(directory, module, rows, subjects):
    """Check canonical linked subjects and their price against the final world."""
    from utils.module_path_manager import character_sheet_path
    from utils.module_publish import _BUILD_WORKSPACE_PREFIX
    from utils.xp import get_xp_for_cr

    # A reserved candidate is one directory deeper than its installed path.
    modules = directory.parent
    if modules.name.startswith(_BUILD_WORKSPACE_PREFIX):
        modules = modules.parent
    groups = Counter((seed.loc, seed.monster_key()) for seed in subjects.values() if seed.kind == "creatures")
    valid, reported = [], []
    for row in rows:
        reward = row.get("rewardOccupant")
        if not reward:
            valid.append(row)
            continue
        oid = f"occ:{module}/{row['locationId']}/{reward['id']}"
        seed = subjects.get(oid)
        if seed is None or not (seed.kind == "person" and seed.attitude == "hostile"
                or seed.kind == "creatures" and seed.range == (1, 1) and seed.entry.get("disposition")
                not in ("friendly", "indifferent") and groups[(seed.loc, seed.monster_key())] == 1):
            reported.append(f"{DECLARATION}: puzzle {row['id']!r} must link one local threat")
            continue
        sheet = (directory / "monsters" / f"{seed.monster_key()}.json" if seed.kind == "creatures"
                 else Path(character_sheet_path(seed.name, root=modules.parent)))
        try:
            rating = _read_json(sheet).get("challengeRating")
            if type(rating) not in (int, float, str) or not get_xp_for_cr(rating):
                raise ValueError("unpriced link")
        except (OSError, ValueError, TypeError, ZeroDivisionError, AttributeError):
            reported.append(f"{DECLARATION}: puzzle {row['id']!r} must link a priced threat")
        else:
            valid.append(row)
    return tuple(valid), tuple(reported)
