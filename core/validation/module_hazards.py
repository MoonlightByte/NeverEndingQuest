"""Read and validate the optional typed hazards in a module's declaration."""

from collections import Counter
from functools import lru_cache
import json
from pathlib import Path

from jsonschema import Draft7Validator, validators

DECLARATION = "module_declaration.json"
SCHEMA = Path(__file__).resolve().parents[2] / "schemas" / "module_declaration_schema.json"


@lru_cache(maxsize=1)
def _validators():
    schema = _read_json(SCHEMA)
    strict_types = Draft7Validator.TYPE_CHECKER.redefine(
        "integer", lambda checker, value: type(value) is int)
    validator = validators.extend(Draft7Validator, type_checker=strict_types)
    return (validator(schema), validator(schema["properties"]["hazards"]["items"]))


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


def read_hazards(directory):
    """Return usable rows and diagnostics. Bad rows never arm a check."""
    path = directory / DECLARATION
    try:
        declaration = _read_json(path)
    except FileNotFoundError:
        return (), ()
    except (OSError, ValueError) as exc:
        return (), (f"{DECLARATION}: unreadable ({type(exc).__name__})",)
    if not isinstance(declaration, dict):
        return (), (f"{DECLARATION}: expected an object",)
    if "hazards" not in declaration:
        return (), ()
    try:
        declaration_validator, row_validator = _validators()
    except (OSError, ValueError):
        return (), ("Hazard schema unavailable",)

    hazards = declaration["hazards"]
    # Validate the envelope separately so an invalid row cannot hide good rows.
    envelope = dict(declaration, hazards=[])
    if not declaration_validator.is_valid(envelope) or not isinstance(hazards, list):
        return (), (f"{DECLARATION}: hazards require a version 1 declaration and an array",)
    if not hazards:
        return (), ()
    counts = Counter(row["id"] for row in hazards
                     if isinstance(row, dict) and isinstance(row.get("id"), str))
    known = _location_ids(directory)
    rows, diagnostics = [], []
    for index, row in enumerate(hazards):
        error = next(row_validator.iter_errors(row), None)
        label = f"{DECLARATION}: hazards[{index}]"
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
