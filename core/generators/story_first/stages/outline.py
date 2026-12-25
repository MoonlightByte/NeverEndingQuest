# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0

"""Creative story-outline stage for the gold story-first path."""

from __future__ import annotations

import copy
import json

from utils.xp import normalize_authored_cr
from typing import Any, Iterable, Mapping, Tuple

from ..compilers import drop_spare_beats, foes_without_a_brief, set_strength, settle_foes, side_story_count, threads_off_the_last_step
from ..contracts import AcceptedOutline, StageEvidence, StorySeed, outline_schema
from ..execution import (
    CompletionGateway,
    SemanticCorrectionError,
    StageExecutionError,
    execute_structured_stage,
)
from ..settings import STAGE_POLICIES, StagePolicy
from ..validators import semantic_outline_checks


TASK_ID = "T098"
SCHEMA_NAME = "story_first_outline"


def side_thread_count(controls: Mapping[str, Any]) -> int:
    """Three side quests, four from three areas on; fewer where there are few places."""
    areas = controls["numAreas"]
    return min(3 if areas < 3 else 4, max(1, areas * controls["locationsPerArea"] // 2))


def prompts(
    seed: StorySeed,
    blocklist: Iterable[str],
) -> Tuple[str, str]:
    avoid = ", ".join(blocklist)
    system = f"""You are the lead adventure designer for a persistent fantasy role-playing game.
Author the high-level story before maps and runtime files. Preserve the player's concept and
mandatory facts. You control the story shape, opposition, revelations, consequences, side
threads, and crescendo; do not force a stock act count, boss fight, or dungeon template.
Every beat must use a declared areaRoleId, name only real prerequisite beat IDs, and remain
reachable. The first beat is the entry beat and must have no prerequisites. Set
optionalTerminal true only for an intentional side branch that may end without unlocking a
later beat; otherwise set it false. Give every side thread one anchorBeatId naming the real
accepted beat where that thread becomes available; choose it for story coherence, not merely
by array position. Creature briefs may describe standard creatures or
original creatures when they serve the specific story. Do not classify creature provenance;
every referenced creature is authored later during the creature-build stage. Include each
creature the locations may use as a singular reference identity, never a quantity; do not add
creatures merely to populate locations. Create only story-essential creature identities and
consider the requested location count. Reuse a coherent creature across appropriate scenes
instead of inventing a new monster for each location. A mixed ten-location module ordinarily
needs a sparse roster unless the concept makes distinct creatures central; a creature-focused
seed may legitimately need more. Choose each targetCR by
considering levelMin, levelMax, likely party composition, and the creature's narrative role
together. A climactic creature may be stronger only when the module clearly provides
telegraphing, avoidance, negotiation, environmental leverage, allies, or scaling instructions.
Do not assume every named threat is a solo boss, and do not use a hardcoded party-size formula.
Give every canonical significant actor a distinct full name; ordinary titles, family names,
unnamed roles, and deliberate aliases are not new canonical identities. The frozen runtime
monster format cannot represent swim speed, tremorsense, or vibration sensing. Water themes
remain welcome, but no creature's declared story role may mechanically depend on operating
submerged or locating targets through those unsupported senses; redesign such a role while
preserving its story purpose. Set requiresSubmergedMovement and requiresUnsupportedSense true
only when the creature's role still depends on that; a true flag returns the brief for
redesign. Give every beat a sceneScale: area_mass for a scene spanning a city, district,
village, army, evacuation, or mass battle; site for a scene that fills one building, camp,
square, bridge, gate, or similar place; confined for a private meeting or a scene with a single
captive, patient, prisoner, or witness; unclassified when none of these fits. Set
openingWeather and openingPoliticalClimate to the weather and the political mood where the
entry beat opens, each in one short phrase. Use ASCII
canonical text. Avoid
these overused priors unless the seed explicitly contains them:
{avoid}. Return only JSON matching the response contract."""
    seed_value = seed.to_prompt_value()
    user = (
        "IMMUTABLE PLAYER SEED:\n"
        + json.dumps(seed.without_the_party(), indent=2)
        + (
            f"\nUse exactly {seed_value['moduleControls']['numAreas']} abstract area roles. "
            "Choose the number of beats the specific story needs."
            f"\nWrite {side_thread_count(seed_value['moduleControls'])} side threads. Each is a small "
            "story of its own: somebody or something that no beat is about, and something at stake that "
            "is not the main task again. Everything that a thread needs is in the area of its "
            "anchorBeatId, and it can be finished there. Anchor them at different beats, never more than "
            "two at the same one. The hook is what the player reads: whom it troubles and what is asked for."
            "\nEvery area has one foe: a creature of creatureBriefs that stands in the way of something the "
            "party wants there. It can be fought, and there is always another way past it too. guards says in "
            "one sentence what it keeps from the party, and why. beatId is the beat of that area where the "
            "party meets it, never the entry beat, or empty when the area has no other beat."
        )
    )
    return system, user


def run(
    *,
    seed: StorySeed,
    blocklist: Iterable[str],
    provider: str,
    model: str,
    model_options: Mapping[str, Any],
    gateway: CompletionGateway,
    policy: StagePolicy = STAGE_POLICIES["outline"],
) -> AcceptedOutline:
    """Return an accepted immutable outline; this function performs no writes."""
    blocked_terms = tuple(blocklist)
    system_prompt, user_prompt = prompts(seed, blocked_terms)
    schema = outline_schema()
    wanted = side_thread_count(seed.module_controls)
    level = seed.module_controls["levelMin"]
    party = {name.strip().casefold() for name in seed.campaign_context.get("partyNames", ())}
    short = []  # the first good outline that lacks side threads or the brief of a foe or takes a hero's name, and its metrics

    def gate(value):
        metrics = semantic_outline_checks(value, seed.to_prompt_value())
        for brief in value["creatureBriefs"]:
            brief["targetCR"] = normalize_authored_cr(brief["targetCR"])
        unknown = foes_without_a_brief(value)
        settle_foes(value, level)
        if drop_spare_beats(value, wanted):
            metrics = semantic_outline_checks(value, seed.to_prompt_value())
        threads_off_the_last_step(value)
        set_strength(value, level, max(1, len(party)))
        written = side_story_count(value)
        named = [name for name in (value["opposition"]["name"], *(brief["name"] for brief in value["creatureBriefs"]))
                 if name.strip().casefold() in party]
        issues = []
        if named:
            issues.append({
                "invariant": "party_name",
                "offending": json.dumps(named),
                "expectation": "this is a member of the party; give the one in the story another name",
            })
        if written < wanted:
            issues.append({
                "invariant": "side_thread_count",
                "offending": f"{written} side threads",
                "expectation": f"write {wanted} side threads",
            })
        if unknown:
            issues.append({
                "invariant": "area_foe_creature",
                "offending": json.dumps(unknown),
                "expectation": "give each of these foes a creature brief of the same name",
            })
        # Asked for once more, and never a reason to lose the outline.
        if issues and not short:
            short.append((copy.deepcopy(value), metrics))
            raise SemanticCorrectionError(issues)
        return metrics

    try:
        result = execute_structured_stage(
            stage="outline",
            task_id=TASK_ID,
            schema_name=SCHEMA_NAME,
            provider=provider,
            model=model,
            model_options=model_options,
            temperature=policy.temperature,
            schema=schema,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_attempts=policy.max_attempts,
            semantic_gate=gate,
            gateway=gateway,
        )
    except StageExecutionError as exc:
        if not short:
            raise
        value, metrics = short[0]
        return AcceptedOutline(
            value=value,
            evidence=StageEvidence(
                stage="outline",
                attempts=exc.evidence.attempts,
                result="accepted",
                failure_classes=exc.evidence.failure_classes,
            ),
            metrics=metrics,
        )
    return AcceptedOutline(
        value=result.value, evidence=result.evidence, metrics=result.metrics
    )
