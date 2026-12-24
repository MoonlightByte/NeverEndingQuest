# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0

"""Compile accepted original-creature briefs into frozen monster objects."""

from __future__ import annotations

import json

from utils.xp import normalize_authored_cr
from typing import Any, Dict, List, Mapping, Tuple

import jsonschema

from core.combat.attacks import on_hit_issue, schema_without_mechanics_only, typed_multiattack_issue

from ..compilers import safe_filename
from ..contracts import (
    AcceptedAreas,
    AcceptedCreatures,
    AcceptedOutline,
    StageEvidence,
    mutable_copy,
    strict_internal_contract,
)
from ..execution import (
    CompletionGateway,
    SemanticCorrectionError,
    StageExecutionError,
    execute_structured_stage,
)
from ..settings import STAGE_POLICIES, StagePolicy
from ..validators import require_ascii, semantic_creature_viability_checks


TASK_ID = "T103"
SCHEMA_NAME = "story_first_module_creature"
# MS-a: optional stat-block ability fields (schemas/mon_schema.json)
_OPTIONAL_ABILITY_FIELDS = ("kind", "description", "save", "rider", "recharge")
_MAX_APPEARANCE_CONTEXT_CHARS = 12_000
_MAX_CONTEXT_TEXT_CHARS = 800
_MAX_CONTEXT_LIST_ITEMS = 8
_AREA_CONTEXT_FIELDS = (
    "areaName",
    "areaType",
    "areaDescription",
    "terrain",
)
_LOCATION_CONTEXT_FIELDS = (
    "name",
    "type",
    "description",
    "dmInstructions",
    "accessibility",
    "plotHooks",
    "features",
    "traps",
    "npcs",
)
_OFFICIAL_SKILL_NAMES = frozenset(
    {
        "Acrobatics",
        "Animal Handling",
        "Arcana",
        "Athletics",
        "Deception",
        "History",
        "Insight",
        "Intimidation",
        "Investigation",
        "Medicine",
        "Nature",
        "Perception",
        "Performance",
        "Persuasion",
        "Religion",
        "Sleight of Hand",
        "Stealth",
        "Survival",
    }
)


def referenced_creatures(areas) -> List[str]:
    result = []
    seen = set()
    for area in areas:
        for location in area["locations"]:
            for monster in location.get("monsters", []):
                key = monster["name"].strip().casefold()
                if key not in seen:
                    seen.add(key)
                    result.append(monster["name"].strip())
    return result


def without_a_file_of_their_own(references) -> List[str]:
    """Names that give no file name, or the one of an earlier creature."""
    taken, result = {""}, []
    for name in references:
        if safe_filename(name) in taken:
            result.append(name)
        taken.add(safe_filename(name))
    return result


def _bounded_context_value(value: Any) -> Any:
    """Detach and bound accepted prose without changing its meaning or source."""
    if isinstance(value, str):
        if len(value) <= _MAX_CONTEXT_TEXT_CHARS:
            return value
        return value[:_MAX_CONTEXT_TEXT_CHARS].rstrip() + "... [truncated]"
    if isinstance(value, Mapping):
        return {str(key): _bounded_context_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [
            _bounded_context_value(item) for item in value[:_MAX_CONTEXT_LIST_ITEMS]
        ]
    return mutable_copy(value)


def appearance_context(areas, creature_name: str) -> Dict[str, Any]:
    """Return bounded accepted fiction only for this creature's appearances."""
    key = creature_name.strip().casefold()
    records = []
    for area in areas:
        area_context = {
            field: _bounded_context_value(area[field])
            for field in _AREA_CONTEXT_FIELDS
            if field in area
        }
        for location in area["locations"]:
            matches = [
                monster
                for monster in location.get("monsters", [])
                if monster["name"].strip().casefold() == key
            ]
            if not matches:
                continue
            records.append(
                {
                    "areaId": area["areaId"],
                    **area_context,
                    "locationId": location["locationId"],
                    **{
                        f"location{field[0].upper()}{field[1:]}": (
                            _bounded_context_value(location[field])
                        )
                        for field in _LOCATION_CONTEXT_FIELDS
                        if field in location
                    },
                    "dangerLevel": location["dangerLevel"],
                    "quantity": _bounded_context_value(matches[0]["quantity"]),
                }
            )

    selected = list(records)
    while selected:
        payload = {
            "locations": selected,
            "omittedAppearanceCount": len(records) - len(selected),
        }
        if (
            len(json.dumps(payload, indent=2, ensure_ascii=True))
            <= _MAX_APPEARANCE_CONTEXT_CHARS
        ):
            return payload
        selected.pop()
    return {"locations": [], "omittedAppearanceCount": len(records)}


def _response_contract(production_schema: Mapping[str, Any]) -> Dict[str, Any]:
    """Make provider-safe transport fields and optional guidance explicit."""
    # #1889: generators never author onHit; the contract stays as before it.
    contract = strict_internal_contract(schema_without_mechanics_only(mutable_copy(production_schema)))
    contract["properties"].pop("skills")
    contract["required"].remove("skills")
    # Typed Multiattack is optional in the production schema; the strict contract
    # requires every property, so it is nullable here and a null is dropped again
    # before production validation (MA-3).
    sequence = contract["properties"]["multiattackSequence"]
    contract["properties"]["multiattackSequence"] = {"anyOf": [sequence, {"type": "null"}]}
    contract["properties"]["skillBonuses"] = {
        "type": "array",
        "items": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "name": {"type": "string", "minLength": 1},
                "bonus": {"type": "integer"},
            },
            "required": ["name", "bonus"],
        },
    }
    contract["required"].append("skillBonuses")
    spellcasting = contract["properties"]["spellcasting"]
    contract["properties"]["spellcasting"] = {"anyOf": [spellcasting, {"type": "null"}]}
    # MS-a: the stat-block ability fields (kind, description, save, rider,
    # recharge) are optional in the production schema; the strict contract
    # makes every property required, so each one is nullable here and a null
    # is dropped again before production validation.
    for family in ("actions", "specialAbilities"):
        item_properties = contract["properties"][family]["items"]["properties"]
        for key in _OPTIONAL_ABILITY_FIELDS:
            if key in item_properties:
                item_properties[key] = {"anyOf": [item_properties[key], {"type": "null"}]}
    contract["properties"]["dmGuidance"] = {"type": "string"}
    contract["required"].append("dmGuidance")
    return contract


def _normalize_for_production(value: Mapping[str, Any]) -> Dict[str, Any]:
    normalized = mutable_copy(value)
    skill_entries = normalized.pop("skillBonuses")
    skills = {}
    skill_names = [entry["name"].strip() for entry in skill_entries]
    folded_names = [name.casefold() for name in skill_names]
    if any(not name for name in skill_names) or len(folded_names) != len(
        set(folded_names)
    ):
        raise SemanticCorrectionError(
            [
                {
                    "invariant": "unique_skill_names",
                    "offending": json.dumps(skill_names[:8], ensure_ascii=True),
                    "expectation": "skillBonuses names must be nonempty and unique",
                }
            ]
        )
    invalid_names = sorted(set(skill_names) - _OFFICIAL_SKILL_NAMES)
    if invalid_names:
        raise SemanticCorrectionError(
            [
                {
                    "invariant": "official_skill_names",
                    "offending": json.dumps(invalid_names[:8], ensure_ascii=True),
                    "expectation": "use exact official 5e skill names only",
                }
            ]
        )
    for entry, name in zip(skill_entries, skill_names):
        skills[name] = entry["bonus"]
    normalized["skills"] = skills
    normalized.pop("dmGuidance", None)
    if normalized.get("spellcasting") is None:
        normalized.pop("spellcasting", None)
    if normalized.get("multiattackSequence") is None:
        normalized.pop("multiattackSequence", None)
    for family in ("actions", "specialAbilities"):
        for entry in normalized.get(family) or []:
            if isinstance(entry, dict):
                for key in _OPTIONAL_ABILITY_FIELDS:
                    if key in entry and entry[key] is None:
                        del entry[key]
    return normalized


def _validate_creature(
    value: Mapping[str, Any],
    brief: Mapping[str, Any],
    production_schema: Mapping[str, Any],
) -> Tuple[Dict[str, Any], Dict[str, Any], str]:
    guidance = str(value["dmGuidance"]).strip()
    normalized = _normalize_for_production(value)
    return _validate_production_creature(normalized, brief, production_schema, guidance)


def _validate_production_creature(
    value: Mapping[str, Any],
    brief: Mapping[str, Any],
    production_schema: Mapping[str, Any],
    guidance: str,
) -> Tuple[Dict[str, Any], Dict[str, Any], str]:
    """Validate an already normalized frozen-schema creature artifact."""
    normalized = mutable_copy(value)
    guidance = str(guidance).strip()
    jsonschema.validate(normalized, mutable_copy(production_schema))
    require_ascii(normalized, "monster")
    require_ascii(guidance, "monster DM guidance")
    normalized["challengeRating"] = normalize_authored_cr(normalized["challengeRating"])
    if (
        normalized["name"] != brief["name"]
        or normalized["challengeRating"] != brief["targetCR"]
    ):
        raise ValueError("trusted creature identity/CR drift")
    if (
        normalized["hitPoints"] != normalized["maxHitPoints"]
        or normalized["condition"] != "Alive"
    ):
        raise ValueError("invalid new-creature state")
    viability_metrics = semantic_creature_viability_checks(normalized)
    if any(score < 1 or score > 30 for score in normalized["abilities"].values()):
        raise ValueError("creature ability score is outside 1-30")
    if normalized["legendaryActions"]:
        raise ValueError("frozen schema cannot express executable legendary actions")
    for family in ("actions", "specialAbilities"):
        actions = normalized[family]
        names = [action["name"].strip().casefold() for action in actions]
        if not all(names) or len(names) != len(set(names)):
            raise ValueError(f"{family} entries are missing or duplicated")
        for action in actions:
            if not action["damageDice"].strip() or not action["damageType"].strip():
                raise ValueError(f"hollow {family} entry")
    multiattack_issue = typed_multiattack_issue(normalized) or on_hit_issue(normalized)
    if multiattack_issue:
        raise ValueError(multiattack_issue)
    spellcasting = normalized.get("spellcasting")
    if spellcasting:
        spell_lists = spellcasting["spells"].values()
        if not any(spell_lists) or any(
            not spell.strip()
            for spells in spellcasting["spells"].values()
            for spell in spells
        ):
            raise ValueError("spellcasting must contain named spells")
    return (
        normalized,
        {
            "name": normalized["name"],
            "challengeRating": normalized["challengeRating"],
            "actionCount": len(normalized["actions"]),
            "specialAbilityCount": len(normalized["specialAbilities"]),
            "hasSpellcasting": bool(spellcasting),
            "hasDmGuidance": bool(guidance),
            **viability_metrics,
        },
        guidance,
    )


def run(
    *,
    outline: AcceptedOutline,
    areas: AcceptedAreas,
    production_schema: Mapping[str, Any],
    provider: str,
    model: str,
    model_options: Mapping[str, Any],
    gateway: CompletionGateway,
    policy: StagePolicy = STAGE_POLICIES["creature_compile"],
) -> AcceptedCreatures:
    """Compile only referenced accepted briefs; return no files or side effects.
    A creature whose sheet is refused, or has no file name of its own, is left without one."""
    outline_value = mutable_copy(outline.value)
    area_values = mutable_copy(areas.areas)
    briefs = {
        brief["name"].strip().casefold(): brief
        for brief in outline_value["creatureBriefs"]
    }
    references = referenced_creatures(area_values)
    missing = [name for name in references if name.casefold() not in briefs]
    if missing:
        raise ValueError(f"unbriefed creature references: {missing}")
    fileless = without_a_file_of_their_own(references)
    if not references:
        return AcceptedCreatures(
            monsters=(),
            guidance={},
            evidence=(
                StageEvidence(stage="creature_compile", attempts=0, result="skipped"),
            ),
            metrics={
                "referenced": (),
                "compiledCount": 0,
                "unusedBriefs": tuple(
                    brief["name"] for brief in outline_value["creatureBriefs"]
                ),
                "creatures": (),
                "originalCount": 0,
                "srdExactCount": 0,
                "sheetsMissing": (),
            },
        )
    contract = _response_contract(production_schema)
    compiled = []
    guidance_by_creature = {}
    evidence = []
    creature_metrics = []
    sheetless = []

    def leave_out(name, failed=None):
        sheetless.append(name)
        evidence.append(
            StageEvidence(
                stage=f"creature_compile:{safe_filename(name)}",
                attempts=failed.attempts if failed else 0,
                result="skipped",
                failure_classes=failed.failure_classes if failed else (),
            )
        )

    line_lost = False
    for name in references:
        if name in fileless or line_lost:
            leave_out(name)
            continue
        brief = briefs[name.casefold()]
        appearances = appearance_context(area_values, name)
        system = """Compile one accepted creature brief into the exact frozen monster
schema using SRD-compatible original mechanics. Preserve name and target CR exactly. Because
the frozen skills object uses dynamic keys that provider structured output cannot represent,
return skillBonuses as an array of unique {name, bonus} objects and do not return skills; the
adapter converts that transport field to the frozen skills object before validation. A new
creature has equal hitPoints/maxHitPoints, condition Alive, and at least one complete named
action. It must have speed above zero or a positive alternateSpeeds value: alternateSpeeds
gives its fly, swim, burrow and climb speeds in feet, 0 for each it lacks.
Actions and specialAbilities can represent only complete attack-shaped mechanics; emit a
complete executable entry or omit it. Never emit hollow prose. For a Multiattack, add one
action named "Multiattack" (attackBonus 0, damageDice "0d0", damageBonus 0, damageType "none",
a description of the attacks) and set multiattackSequence to the swings one Attack action
makes, in order: one {name, count} per component attack, each name one of its own complete
attack entries; combat plays exactly that list. Otherwise set multiattackSequence to null.
The frozen legendaryActions shape has no executable mechanics, so return an empty array. Set
spellcasting to null for a non-spellcaster; otherwise supply at least one named spell. Put
story flavor that cannot be represented mechanically into dmGuidance as a concise DM note;
never discard it or present an unsupported mechanic as executable. Use ASCII and return only
JSON."""
        user = (
            "STORY PROMISE:\n"
            + outline.value["storyPromise"]
            + "\nBRIEF:\n"
            + json.dumps(brief, indent=2)
            + "\nACCEPTED APPEARANCE CONTEXT:\n"
            + json.dumps(appearances, indent=2)
            + "\nFROZEN SCHEMA:\n"
            + json.dumps(schema_without_mechanics_only(mutable_copy(production_schema)), indent=2)
        )

        def gate(value, current_brief=brief):
            _, metrics, _ = _validate_creature(value, current_brief, production_schema)
            return metrics

        try:
            execution = execute_structured_stage(
                stage=f"creature_compile:{safe_filename(name)}",
                task_id=TASK_ID,
                schema_name=SCHEMA_NAME,
                provider=provider,
                model=model,
                model_options=model_options,
                temperature=policy.temperature,
                schema=contract,
                system_prompt=system,
                user_prompt=user,
                max_attempts=policy.max_attempts,
                semantic_gate=gate,
                gateway=gateway,
                correction_guidance=(
                    "Return legendaryActions as an empty array. A Multiattack action needs "
                    "multiattackSequence naming the creature's own attack entries; "
                    "otherwise set multiattackSequence to null. "
                    "Express only complete supported actions; preserve unrepresentable story "
                    "flavor as non-mechanical dmGuidance."
                ),
            )
        except StageExecutionError as exc:
            # The adventure is finished by now. The fight makes a missing sheet itself when it begins, as in
            # every classic adventure (combat_builder.load_or_create_monster) (#2577).
            leave_out(name, exc.evidence)
            line_lost = exc.evidence.failure_class == "line_lost"  # the others would only wait for the same
            continue
        normalized, metrics, guidance = _validate_creature(
            execution.value, brief, production_schema
        )
        compiled.append(normalized)
        if guidance:
            guidance_by_creature[normalized["name"]] = guidance
        evidence.append(execution.evidence)
        creature_metrics.append(
            {
                **metrics,
                "provenanceMode": "original",
                "compendiumKey": "",
                "compendiumSourceHash": None,
                "attempts": execution.evidence.attempts,
            }
        )
    referenced_keys = {name.casefold() for name in references}
    return AcceptedCreatures(
        monsters=tuple(compiled),
        guidance=guidance_by_creature,
        evidence=tuple(evidence),
        metrics={
            "referenced": tuple(references),
            "compiledCount": len(compiled),
            "unusedBriefs": tuple(
                brief["name"]
                for brief in outline_value["creatureBriefs"]
                if brief["name"].casefold() not in referenced_keys
            ),
            "creatures": creature_metrics,
            "originalCount": len(creature_metrics),
            "srdExactCount": 0,
            "sheetsMissing": tuple(sheetless),
        },
    )
