# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""Typed damage riders (#1666, D-1666-1 A).

data/srd_damage_riders.json types the spells whose marked target takes an extra
die from the caster's hits. Code stamps that rider on the effect; the model
never writes it. A spell is found by the repository's canonical key.
Its ``hitSpells`` are cast right after the caster's own melee hit (Divine
Smite): no effect stays, the dice join that one damage roll.
"""

import json
from functools import lru_cache
from pathlib import Path

from core.effects.model import DAMAGE_RIDER_ON, normalize_damage_rider

TABLE = Path(__file__).resolve().parents[2] / "data" / "srd_damage_riders.json"


@lru_cache(maxsize=1)
def _table():
    with open(TABLE, encoding="utf-8") as handle:
        riders = json.load(handle)["riders"]
    return {
        key: normalize_damage_rider({"die": entry["die"], "damageType": entry["damageType"],
                                     "on": DAMAGE_RIDER_ON, "label": entry["label"]})
        for key, entry in riders.items()
    }


@lru_cache(maxsize=1)
def free_uses():
    """{label: the class feature whose use casts the spell without a slot}."""
    with open(TABLE, encoding="utf-8") as handle:
        table = json.load(handle)
    return {entry["label"]: entry["freeUse"] for entry in [*table["riders"].values(), *table["hitSpells"].values()]
            if entry.get("freeUse")}


@lru_cache(maxsize=1)
def hit_spells():
    """{label: the typed row of a spell cast right after the caster's own melee hit}."""
    with open(TABLE, encoding="utf-8") as handle:
        return {entry["label"]: dict(entry, key=key) for key, entry in json.load(handle)["hitSpells"].items()}


def hit_spell_named(name):
    """The hit spell a typed name means, by the repository's canonical key or
    by the class feature that casts it free, or None."""
    from core.ai.srd_reference import load_srd_reference_index

    if not isinstance(name, str) or not name.strip():
        return None
    reference = load_srd_reference_index().reference(name) or {}
    key = reference.get("key") if reference.get("kind") == "spell" else None
    return next((row for row in hit_spells().values() if row["key"] == key or row["freeUse"] == name), None)


@lru_cache(maxsize=1)
def default_abilities():
    """{label of every spell with a rider: the ability it hinders when the player names none, or None}."""
    with open(TABLE, encoding="utf-8") as handle:
        riders = json.load(handle)["riders"]
    return {entry["label"]: entry.get("abilityIfNoneNamed") for entry in riders.values()}


def rider_for(intent, effect):
    """The rider an effect op carries, or None: the cast's typed ``ability``,
    then its ``spellName``, then the effect's own name (T096 words that one
    freely), each looked up by the repository's canonical key."""
    from core.ai.srd_reference import load_srd_reference_index

    names = []
    if isinstance(intent, dict) and intent.get("action") == "cast":
        names += [intent.get("ability"), intent.get("spellName")]
    if isinstance(effect, dict):
        names.append(effect.get("name"))
    index = load_srd_reference_index()
    for name in names:
        if not isinstance(name, str) or not name.strip():
            continue
        reference = index.reference(name)
        if reference and reference.get("kind") == "spell" and reference.get("key") in _table():
            return dict(_table()[reference["key"]])
    return None
