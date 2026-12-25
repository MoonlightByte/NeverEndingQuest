# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""Class features that put a lasting effect on their user (Rage).

data/srd_feature_effects.json types what the effect does. The engine owns it,
whoever starts it: spending the use starts the effect, and an effect a model
names after the feature is the same start. The numbers never come from a
model. A feature is found by its SRD name on the sheet, as its use pool is.
"""

from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path
import uuid

from core.effects.clock import display_iso_from_scalar

TABLE = Path(__file__).resolve().parents[2] / "data" / "srd_feature_effects.json"
AUTHORS = ("engine", "classifier")
RULE = "featureRule"


@lru_cache(maxsize=1)
def _table():
    with open(TABLE, encoding="utf-8") as handle:
        return json.load(handle)["features"]


def _key(name):
    return " ".join(name.split()).casefold() if isinstance(name, str) else None


def _row(sheet, name):
    """The typed row of a feature the sheet has, or None."""
    row = _table().get(_key(name))
    if row is None or not isinstance(sheet, dict):
        return None
    from core.leveling.tables import pool_feature

    return row if pool_feature(sheet.get("classFeatures"), row["feature"]) else None


def _damage_bonus(sheet, row):
    """The class table's amount. A multiclass sheet has no typed class level: it gets level 1's."""
    from core.leveling.tables import tables
    from core.nql.class_conditions import class_names

    column = tables()["classes"][row["class"]]["table_columns"][row["damageBonus"]["column"]]
    level = sheet.get("level") if class_names(sheet) == [row["class"]] else 1
    return int(column.get(str(level)) or column["1"])


def _fields(sheet, row):
    bonus = _damage_bonus(sheet, row)
    return {
        "description": row["description"].format(bonus="%+d" % bonus),
        "modifiers": [],
        "damageResistances": list(row["damageResistances"]),
        RULE: {"damageBonus": bonus, "damageAbility": row["damageBonus"]["ability"],
               "advantage": list(row["advantage"])},
    }


def typed(sheet, effect):
    """The effect with its feature's own rules, whatever a model wrote into it
    (also a record of an older save); every other effect as it is."""
    if not isinstance(effect, dict) or effect.get("authoredBy") not in AUTHORS:
        return effect
    row = _row(sheet, effect.get("name"))
    if row is None:
        return effect
    fields = _fields(sheet, row)
    return effect if all(effect.get(k) == v for k, v in fields.items()) else dict(effect, **fields)


def running(sheet, row):
    return any(isinstance(e, dict) and e.get("authoredBy") in AUTHORS and _key(e.get("name")) == _key(row["feature"])
               for e in sheet.get("temporaryEffects") or [])


def _record(sheet, row):
    """The effect a start puts on its user, without its clock."""
    return dict(_fields(sheet, row), name=row["feature"], source="%s feature" % row["class"].capitalize(),
                conditions=[], incapacitates=False, concentration=False, onApply=[], onRemove=[],
                duration="%d minutes" % row["minutes"], authoredBy="engine")


def _wears_heavy_armor(sheet):
    return any(isinstance(item, dict) and item.get("equipped") is True and item.get("armor_category") == "heavy"
               for item in sheet.get("equipment") or [])


def refusal(sheet, row):
    """Why the feature cannot start now, or None."""
    if "heavyArmor" in row["endsWhen"] and _wears_heavy_armor(sheet):
        return "%s cannot start in Heavy armor" % row["feature"]
    return None


def owned(sheet, name):
    """Whether the engine puts this feature's effect on its user when it is used."""
    return _row(sheet, name) is not None


def start_refused(sheet, name):
    row = _row(sheet, name)
    return refusal(sheet, row) if row else None


def startable(sheet):
    """The features a player can start now as a Bonus Action: a use is left, it is not running, no Heavy armor."""
    from core.leveling.tables import pool_feature

    out = []
    for row in _table().values() if isinstance(sheet, dict) and sheet.get("character_type") != "npc" else ():
        usage = (pool_feature(sheet.get("classFeatures"), row["feature"]) or {}).get("usage")
        left = usage.get("current") if isinstance(usage, dict) else None
        if type(left) is int and left > 0 and not running(sheet, row) and refusal(sheet, row) is None:
            out.append(row["feature"])
    return out


def fight_start(intent, sheet, actor_id):
    """What the intent holds of a feature's start on its own user: (row, the
    bonusAction names it, its effect ops, its spends), or None."""
    for row in _table().values():
        if _row(sheet, row["feature"]) is None:
            continue
        key, owner = _key(row["feature"]), sheet.get("name")
        bonus = intent.get("bonusAction")
        named = isinstance(bonus, dict) and _key(bonus.get("featureName")) == key
        ops = [op for op in intent.get("effects") or [] if isinstance(op, dict) and op.get("op") == "add"
               and _key((op.get("effect") or {}).get("name")) == key
               and op.get("owner") in (None, owner) and op.get("combatantId") in (None, actor_id)]
        spends = [item for item in intent.get("resources") or [] if isinstance(item, dict)
                  and item.get("kind") == "featureUse" and _key(item.get("name")) == key
                  and item.get("owner") in (None, owner)]
        if named or ops or spends:
            return row, named, ops, spends
    return None


def fight_ruling(sheet, row, actor_id):
    """The ruling a start in a fight resolves as, before the Action: one use
    (when the sheet has a pool) and one typed effect on the rounds' clock."""
    from core.leveling.tables import pool_feature

    feature = pool_feature(sheet["classFeatures"], row["feature"])
    spend = {"owner": sheet["name"], "kind": "featureUse", "name": feature["name"], "delta": -1}
    effect = dict(_record(sheet, row), durationKind="rounds", roundsRemaining=row["minutes"] * 10,
                  tickTrigger="end_of_round")
    return {"actorId": actor_id, "mode": "adjudicated", "action": row["feature"], "ability": row["feature"],
            "description": row["feature"], "targets": [], "resources": [spend] if isinstance(feature.get("usage"), dict) else [],
            "effects": [{"op": "add", "owner": sheet["name"], "effect": effect}]}


def fight_lines(events, encounter, before, after):
    """(began, ended): what the player reads when a feature of their own hero
    starts or stops in committed events. ``before`` and ``after`` are the
    sheets around the commit; only typed fields are read."""
    began, over = [], []
    for creature in encounter.get("creatures") or []:
        name = creature.get("name") if isinstance(creature, dict) and creature.get("type") == "player" else None
        old, new = (before or {}).get(name), (after or {}).get(name)
        if not isinstance(old, dict) or not isinstance(new, dict):
            continue
        for row in _table().values():
            if _row(new, row["feature"]) is None:
                continue
            started = any(op.get("op") == "add" and op.get("owner") == name
                          and _key((op.get("effect") or {}).get("name")) == _key(row["feature"])
                          for event in events or [] for op in event.get("effects") or [])
            if started:
                began.append("Your %s begins." % row["feature"])
            if (started or running(old, row)) and not running(new, row):
                over.append("Your %s ends." % row["feature"])
    return began, over


def start(sheet, updates, operations, clock):
    """One start costs one use and gives one typed effect, whichever of the two
    the change names. While it runs, a second start costs nothing and changes
    nothing. ``clock`` gives the world time, read only for a start. Returns
    (updates, operations, refusal reason or None)."""
    updates, operations = dict(updates or {}), list(operations or [])
    from core.leveling.tables import pool_feature, pool_key

    for row in _table().values():
        if _row(sheet, row["feature"]) is None:
            continue
        uses = dict(updates.get("featureUseDelta")) if isinstance(updates.get("featureUseDelta"), dict) else {}
        spent = [name for name, amount in uses.items()
                 if pool_key(name) == pool_key(row["feature"]) and type(amount) is int and amount < 0]
        named = [op for op in operations if op.get("op") == "add"
                 and _key((op.get("effect") or {}).get("name")) == _key(row["feature"])]
        if not spent and not named:
            continue
        operations = [op for op in operations if op not in named]
        for name in spent:
            uses.pop(name)
        if not running(sheet, row):
            refused = refusal(sheet, row)
            if refused:
                return updates, operations, refused
            if spent or isinstance(pool_feature(sheet["classFeatures"], row["feature"]).get("usage"), dict):
                uses[spent[0] if spent else row["feature"]] = -1
            now = int(clock())
            operations.append({"op": "add", "effect": dict(
                _record(sheet, row), durationKind="minutes",
                expiration=display_iso_from_scalar(now + row["minutes"] * 60),
                effectId="FX-%s" % uuid.uuid4().hex,
                created={"gameTimeScalar": now, "owner": sheet.get("name")})})
        updates.pop("featureUseDelta", None)
        if uses:
            updates["featureUseDelta"] = uses
    return updates, operations, None


def ends_concentration(sheet, operations):
    """The feature these operations start that forbids Concentration, or None."""
    rows = [_row(sheet, (op.get("effect") or {}).get("name")) for op in operations or [] if op.get("op") == "add"]
    return next((row["feature"] for row in rows if row and row["endsConcentration"]), None)


def forbids_concentration(sheet):
    """A feature that forbids Concentration runs on the sheet."""
    return any(row["endsConcentration"] and _row(sheet, row["feature"]) and running(sheet, row)
               for row in _table().values())


def ended(sheet):
    """The ids of the feature effects the sheet's state ends: Incapacitated (0 hit points too) or Heavy armor."""
    from core.nql.stats import concentration_blocked

    out = []
    for effect in (sheet or {}).get("temporaryEffects") or []:
        row = _row(sheet, effect.get("name")) if isinstance(effect, dict) and effect.get("authoredBy") in AUTHORS else None
        if row and ("incapacitated" in row["endsWhen"] and concentration_blocked(sheet)
                    or "heavyArmor" in row["endsWhen"] and _wears_heavy_armor(sheet)):
            out.append(effect.get("effectId"))
    return out


def rolls(effect):
    """The engine stats this effect gives Advantage on."""
    rule = effect.get(RULE)
    return list(rule.get("advantage") or []) if isinstance(rule, dict) else []


def damage_bonus(effect):
    """(ability, amount) of the damage this effect adds to attacks made with one ability, or None."""
    rule = effect.get(RULE)
    return (rule.get("damageAbility"), rule.get("damageBonus")) if isinstance(rule, dict) else None
