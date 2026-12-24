# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""Deterministic, backward-compatible attack-sequence selection."""

import re


DEFAULT_UNKNOWN_MULTIATTACK_SWINGS = 2
_DAMAGE_DICE = re.compile(
    r"^\s*[1-9]\d*d(?:4|6|8|10|12|20|100)(?:\s*[+-]\s*\d+)?\s*$", re.I
)
# Flat damage (NUM-H3c): an engine row such as Unarmed Strike writes "flat" with
# its whole damage in damageBonus. ("0d0" stays the no-roll marker of monster
# save, trait and Multiattack entries, which are not executable attacks.)
FLAT_DAMAGE_DICE = "flat"
UNARMED_STRIKE_ROW = "Unarmed Strike"


def engine_attack_description(parts, use=""):
    return "Engine attack (NUM-H3c): to hit %s.%s" % (", ".join(parts) or "+0", use)


def action_entries(sheet):
    """Return the first supported action-list shape from a character/stat block."""
    for field in ("attacksAndSpellcasting", "actions", "attacks"):
        entries = (sheet or {}).get(field)
        if isinstance(entries, list):
            return [entry for entry in entries if isinstance(entry, dict)]
    return []


def is_multiattack_marker(entry):
    return (
        isinstance(entry, dict)
        and str(entry.get("name") or "").strip().casefold() == "multiattack"
    )


def is_executable_attack(entry):
    """True only when code has enough persisted data to roll attack and damage."""
    if not isinstance(entry, dict) or is_multiattack_marker(entry):
        return False
    return bool(_DAMAGE_DICE.fullmatch(str(entry.get("damageDice") or ""))) or is_flat_attack(entry)


def is_flat_attack(entry):
    """True for a flat-damage row: damageDice exactly "flat"."""
    return isinstance(entry, dict) and str(entry.get("damageDice") or "").strip() == FLAT_DAMAGE_DICE


def damage_text(entry):
    """A row's damage as a player reads it: "1d8+3", "1d6-1", "1d6", and a flat row's number alone."""
    bonus = entry.get("damageBonus") if type(entry.get("damageBonus")) is int else 0
    if is_flat_attack(entry):
        return str(max(0, bonus))
    return "%s%s" % (entry.get("damageDice") or "1d4", "%+d" % bonus if bonus else "")


def executable_attack_names(sheet):
    return [
        entry.get("name")
        for entry in action_entries(sheet)
        if is_executable_attack(entry) and entry.get("name")
    ]


def _find(entries, name):
    wanted = str(name or "").strip().casefold()
    return next(
        (
            entry
            for entry in entries
            if is_executable_attack(entry)
            and str(entry.get("name") or "").strip().casefold() == wanted
        ),
        None,
    )


def typed_multiattack_issue(sheet):
    """The reason a stat block's Multiattack is not typed, or None.

    Builders refuse a block this names, so no new block plays the blank-marker
    fallback: a Multiattack entry needs the top-level multiattackSequence, and
    every item names an executable entry, resolved exactly as attack_sequence
    resolves it (_find). Item shape and counts are the schema's
    (mon_schema multiattackSequence).
    """
    entries = action_entries(sheet)
    sequence = (sheet or {}).get("multiattackSequence")
    if sequence is None:
        if any(is_multiattack_marker(entry) for entry in entries):
            return (
                "the Multiattack entry needs a top-level multiattackSequence: "
                "one {name, count} per component attack, naming this monster's "
                "own attack entries"
            )
        return None
    if not isinstance(sequence, list):
        return "multiattackSequence must be a list of {name, count}"
    attacks = [entry.get("name") for entry in entries if is_executable_attack(entry)]
    for index, item in enumerate(sequence):
        name = item.get("name") if isinstance(item, dict) else None
        if _find(entries, name) is None:
            return (
                "multiattackSequence item %d names %r, which is not one of this "
                "monster's attack entries %s" % (index, name, attacks)
            )
    # #1934: the sequence names its swings, and _find takes the first entry of
    # a name, so two executable entries of one name (after strip and casefold,
    # as _find compares) would leave one of them unplayable.
    seen = set()
    for entry in entries:
        if not is_executable_attack(entry):
            continue
        key = str(entry.get("name") or "").strip().casefold()
        if key in seen:
            return (
                "two attack entries share the name %r; a multiattackSequence "
                "names its swings by name, so every attack entry needs its own "
                "name" % (entry.get("name"),)
            )
        seen.add(key)
    return None


# #1889: a stat-block attack's typed on-hit record. Its dice carry no flat
# part ("NdM"); a flat amount is damageBonus. Conditions are the SRD 5.2.1
# condition names; targetMaxSize gates the conditions only.
ON_HIT_DICE = re.compile(r"^\s*([1-9]\d*)d(4|6|8|10|12|20|100)\s*$", re.I)
SRD_CONDITIONS = frozenset((
    "blinded", "charmed", "deafened", "exhaustion", "frightened", "grappled",
    "incapacitated", "invisible", "paralyzed", "petrified", "poisoned", "prone",
    "restrained", "stunned", "unconscious",
))
CREATURE_SIZES = ("tiny", "small", "medium", "large", "huge", "gargantuan")


def size_rank(value):
    """The index of a size in CREATURE_SIZES, compared casefolded, or None."""
    text = value.strip().casefold() if isinstance(value, str) else ""
    return CREATURE_SIZES.index(text) if text in CREATURE_SIZES else None


def on_hit_spec(entry):
    """(spec, problem) for an attack row's ``onHit``: (None, None) when the
    row has none, (None, reason) when it is malformed, else a spec of
    {damage: [{damageDice, damageBonus, damageType, count, sides}],
    conditions: [...], targetMaxSize: str or None}."""
    if not isinstance(entry, dict) or "onHit" not in entry:
        return None, None
    record = entry.get("onHit")
    name = entry.get("name")
    if not isinstance(record, dict) or not record:
        return None, "%r onHit must be a non-empty object" % (name,)
    unknown = sorted(set(record) - {"damage", "conditions", "targetMaxSize"})
    if unknown:
        return None, "%r onHit has unknown keys %s" % (name, unknown)
    if str(entry.get("kind") or "attack") != "attack" or not is_executable_attack(entry) \
            or is_flat_attack(entry):
        return None, "%r carries onHit but is not a dice attack row" % (name,)
    if not isinstance(record.get("damage", []), list) or not isinstance(record.get("conditions", []), list):
        return None, "%r onHit damage and conditions must be lists" % (name,)
    damage = []
    for index, item in enumerate(record.get("damage") or []):
        if not isinstance(item, dict) or sorted(set(item) - {"damageDice", "damageBonus", "damageType"}):
            return None, "%r onHit damage %d must be {damageDice, damageBonus?, damageType}" % (name, index)
        match = ON_HIT_DICE.match(str(item.get("damageDice") or ""))
        bonus = item.get("damageBonus", 0)
        kind = item.get("damageType")
        if match is None:
            return None, "%r onHit damage %d dice must be NdM" % (name, index)
        if type(bonus) is not int:
            return None, "%r onHit damage %d damageBonus must be an integer" % (name, index)
        if not isinstance(kind, str) or not kind.strip():
            return None, "%r onHit damage %d needs a damageType" % (name, index)
        damage.append({"damageDice": "%sd%s" % match.groups(), "damageBonus": bonus,
                       "damageType": kind.strip().casefold(),
                       "count": int(match.group(1)), "sides": int(match.group(2))})
    conditions = []
    for item in record.get("conditions") or []:
        text = item.strip().casefold() if isinstance(item, str) else ""
        if text not in SRD_CONDITIONS:
            return None, "%r onHit condition %r is not an SRD condition" % (name, item)
        if text not in conditions:
            conditions.append(text)
    size = record.get("targetMaxSize")
    if size is not None:
        if size_rank(size) is None:
            return None, "%r onHit targetMaxSize %r is not a size" % (name, size)
        if not conditions:
            return None, "%r onHit targetMaxSize gates conditions, and there are none" % (name,)
    if not damage and not conditions:
        return None, "%r onHit has no damage and no conditions" % (name,)
    return {"damage": damage, "conditions": conditions,
            "targetMaxSize": size.strip().casefold() if isinstance(size, str) else None}, None


def on_hit_issue(sheet):
    """#1889: the reason a stat block's onHit is malformed, or None. Builders
    refuse a block this names, as they refuse an untyped Multiattack."""
    for family in ("actions", "specialAbilities"):
        for entry in (sheet or {}).get(family) or []:
            _spec, problem = on_hit_spec(entry)
            if problem:
                return problem
    return None


# #1889: mechanics-only keys of a stat-block row. Code reads them; no model is
# shown them, as data or as schema: the row's description already says in
# words what they do. Each entry is a path inside an actions/specialAbilities
# row: (key,) for a row key, (key, nested key) for a key inside a row object.
# A later key is one more entry here and nothing else.
# #1914 (D-1914-1): onFail.tickTrigger is engine-only; no generator is taught it yet.
# #1905 (D-1905-2): rider.exemptTargets is engine-only as well.
# #1901 (Q2): attackKind is engine-only too (the automatic critical's melee test).
MECHANICS_ONLY_ROW_PATHS = (("onHit",), ("rider", "onFail", "tickTrigger"), ("save", "onFail", "tickTrigger"),
                            ("rider", "exemptTargets"), ("attackKind",))
MECHANICS_ONLY_ROW_FAMILIES = ("actions", "specialAbilities")
# #1985: a character sheet's attack rows (char_schema attacksAndSpellcasting).
CHARACTER_ROW_FAMILIES = ("attacksAndSpellcasting",)


# #1901: the typed kind of an attack row, for the SRD's "within 5 feet" of a
# Paralyzed or Unconscious target (decided: every melee attack is within 5 feet).
ATTACK_KINDS = ("melee", "ranged")


def attack_kind(entry):
    """"melee", "ranged" or None for an attack row. A stat-block row states its
    own attackKind (a monster row carries no type: a "ranged" type would spend
    ammunition); a party or spell row has its type, a thrown row being ranged.
    Anything else is None, which never gives an automatic critical."""
    if not isinstance(entry, dict):
        return None
    if "attackKind" in entry:
        return entry["attackKind"] if entry["attackKind"] in ATTACK_KINDS else None
    row_type = entry.get("type")
    if row_type not in ATTACK_KINDS:
        return None
    return "ranged" if entry.get("thrown") is True else row_type


def _row_without(row, paths):
    """A copy of one row without the paths it holds (key order kept); the row
    itself when it holds none."""
    if not isinstance(row, dict):
        return row
    result = row
    for path in paths:
        if not path:
            continue
        parent_keys, last = tuple(path[:-1]), path[-1]
        node = result
        for key in parent_keys:
            node = node.get(key) if isinstance(node, dict) else None
        if not (isinstance(node, dict) and last in node):
            continue
        result = _replace_at(result, parent_keys, {k: v for k, v in node.items() if k != last})
    return result


def _replace_at(value, keys, replacement):
    if not keys:
        return replacement
    head = keys[0]
    return {k: (_replace_at(v, keys[1:], replacement) if k == head else v) for k, v in value.items()}


def without_mechanics_only(sheet, paths=None, families=None):
    """#1889: a stat block as a model may see it: each actions/specialAbilities
    row without MECHANICS_ONLY_ROW_PATHS. Never writes the sheet or its lists
    (they may be the saved sheet's own); rows that hold none of the paths are
    passed as they are, so the rendered text is byte-identical to a block that
    never had the keys. families names other row lists (#1985: a character
    sheet's attacksAndSpellcasting)."""
    paths = MECHANICS_ONLY_ROW_PATHS if paths is None else paths
    families = MECHANICS_ONLY_ROW_FAMILIES if families is None else families
    if not isinstance(sheet, dict):
        return sheet
    result = sheet
    for family in families:
        rows = sheet.get(family)
        if not isinstance(rows, list):
            continue
        stripped = [_row_without(row, paths) for row in rows]
        if any(new is not old for new, old in zip(stripped, rows)):
            if result is sheet:
                result = dict(sheet)
            result[family] = stripped
    return result


def schema_without_mechanics_only(schema, paths=None):
    """#1889: a copy of mon_schema whose actions/specialAbilities row schema
    has no MECHANICS_ONLY_ROW_PATHS property (nor a required entry for it):
    for every schema a model is shown, as contract or as text. The validator
    keeps the full schema, so shipped files carrying the keys still pass."""
    from copy import deepcopy
    paths = MECHANICS_ONLY_ROW_PATHS if paths is None else paths
    result = deepcopy(schema)
    for family in MECHANICS_ONLY_ROW_FAMILIES:
        items = (((result or {}).get("properties") or {}).get(family) or {}).get("items")
        for path in paths:
            node = items
            for key in tuple(path[:-1]):
                node = ((node or {}).get("properties") or {}).get(key) if isinstance(node, dict) else None
            if not isinstance(node, dict) or not path:
                continue
            properties = node.get("properties")
            if isinstance(properties, dict):
                properties.pop(path[-1], None)
            if isinstance(node.get("required"), list) and path[-1] in node["required"]:
                node["required"] = [name for name in node["required"] if name != path[-1]]
    return result


def _explicit_sequence(sheet, marker, override):
    value = override
    if value is None:
        value = (sheet or {}).get("multiattackSequence")
    if value is None and marker:
        value = marker.get("multiattackSequence", marker.get("sequence"))
    return value if isinstance(value, list) else None


def _expand_sequence(entries, specification):
    if not specification:
        return None
    result = []
    for item in specification:
        if isinstance(item, str):
            name, count = item, 1
        elif isinstance(item, dict):
            name, count = item.get("name"), item.get("count", 1)
        else:
            return None
        if type(count) is not int or count < 1:
            return None
        entry = _find(entries, name)
        if entry is None:
            return None
        result.extend([entry] * count)
    return result or None


def _explicit_count(sheet, marker, override):
    values = (
        override,
        (sheet or {}).get("numAttacks"),
        marker.get("numAttacks") if marker else None,
        marker.get("attackCount") if marker else None,
    )
    for value in values:
        if type(value) is int:
            return max(1, value)
    return None


def _warn_unresolved_sequence(sheet, specification):
    """MA-4: a typed sequence combat cannot play is never dropped silently."""
    from utils.enhanced_logger import warning as _warning

    _warning(
        "MA: %s multiattackSequence %r names no playable attack list "
        "(an unknown attack name or a count below 1); the count rules apply"
        % ((sheet or {}).get("name"), specification),
        category="combat",
    )


def attack_sequence(
    sheet,
    selected=None,
    num_attacks=None,
    sequence=None,
):
    """Return the exact typed sequence of executable attack rows, or the count.

    The typed count stands (owner D-MA-3): no swing ceiling. A typed sequence
    that does not resolve is logged, then the count rules below apply.
    Precision fields are additive and optional for old modules. When an old
    stat block contains only a blank Multiattack marker, two swings is the
    measured SRD-default fallback. Code fills distinct attacks in sheet order
    so a weak model cannot double its highest-damage choice. Repetition is used
    only when no distinct executable row remains.
    """
    entries = action_entries(sheet)
    executable = [entry for entry in entries if is_executable_attack(entry)]
    if not executable:
        return []
    marker = next((entry for entry in entries if is_multiattack_marker(entry)), None)

    specification = _explicit_sequence(sheet, marker, sequence)
    exact = _expand_sequence(executable, specification)
    if exact:
        # #1905: a chosen executable row the Multiattack does not swing is its
        # own action (SRD: the ghoul's Claw beside "makes two Bite attacks"):
        # one swing of that row. Found by identity (K1: the typed position),
        # never by name; a row the sequence names, or no choice, swings it all.
        chosen = next((entry for entry in executable if entry is selected), None)
        if chosen is not None and not any(entry is chosen for entry in exact):
            return [chosen]
        return exact
    if specification:
        _warn_unresolved_sequence(sheet, specification)

    count = _explicit_count(sheet, marker, num_attacks)
    if count is None:
        count = DEFAULT_UNKNOWN_MULTIATTACK_SWINGS if marker else 1

    # K1: the chosen row itself (found by its typed position), never a name.
    selected = next((entry for entry in executable if entry is selected), None) or executable[0]
    result = [selected]
    for entry in executable:
        if len(result) >= count:
            break
        if entry is not selected:
            result.append(entry)
    cursor = 0
    while len(result) < count:
        result.append(executable[cursor % len(executable)])
        cursor += 1
    return result
