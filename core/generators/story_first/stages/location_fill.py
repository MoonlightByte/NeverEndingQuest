# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0

"""Narrow story-first adapter around the T026 location generator."""

from __future__ import annotations

import copy
import json
import re
import unicodedata
from math import isqrt, sqrt
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Set, Tuple

import jsonschema

from core.combat.boss_budget import high_budget
from core.generators.combat_finale import STORY_FIRST_ROSTERS, surviving_choice
from utils.enhanced_logger import warning
from utils.status_words import name_without_status_words, status_word_refusal
from utils.xp import get_xp_for_cr

from ..contracts import (
    AcceptedAreas,
    AcceptedOutline,
    AcceptedPlot,
    CompiledWorld,
    StageEvidence,
    StorySeed,
    mutable_copy,
)
from ..compilers import (
    foe_places,
    normalize_ascii_typography,
    place_treasure,
    project_side_threads_to_locations,
)
from ..validators import (
    TRUSTED_LOCATION_FIELDS,
    validate_side_thread_location_projection,
    validate_story_first_location_result,
)
from .plot_derivation import trusted_mappings


TASK_ID = "T026"


# Latin letters whose names do not say which plain letter they are.
_LATIN = str.maketrans({"\u0131": "i", "\u00f0": "d", "\u00d0": "D", "\u00fe": "th", "\u00de": "Th"})


def _plain(value: Any) -> Any:
    """The value with every text in ASCII: an accent goes, its letter stays. A text that would lose a letter stays
    as it was written, for `issues` to name (#2577)."""
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    if not isinstance(value, str) or value.isascii():
        return value
    out = []
    for char in unicodedata.normalize("NFKD", normalize_ascii_typography(value)[0].translate(_LATIN)):
        letter = None if char.isascii() else re.match(r"LATIN (SMALL|CAPITAL) (?:LETTER|LIGATURE) ([A-Z]{1,2})\b", unicodedata.name(char, ""))
        if letter:
            out.append(letter[2].lower() if letter[1] == "SMALL" else letter[2].capitalize())
        elif char.isascii() or char.casefold().isascii():
            out.append(char if char.isascii() else char.casefold())
        elif char.isalnum():
            return value
        elif not unicodedata.combining(char):
            out.append("/" if char == "\u2044" else " ")  # the stroke of a fraction; any other sign
    text = "".join(out)
    return text if text.strip() else value


def _not_plain(value: Any, path: str = "") -> Iterable[Tuple[str, str]]:
    """(path, text) of each text that is not ASCII."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _not_plain(item, f"{path}.{key}" if path else str(key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _not_plain(item, f"{path}[{index}]")
    elif isinstance(value, str) and not value.isascii():
        yield path, value


class RoomRules:
    """What this creator asks of a room beyond T026's own form (#2577). It had been checked only when T026 was done, and
    one slip cost the whole adventure. Now T026 is told `issues` with the one repair that it has anyway; what the game
    knows by itself is put right without a word (`settle`), and what is still wrong at the end is left out (`drop`).

    foes: {locationId: the creature that must be there}. level: the party's at the start, for the numbers of the
    creatures: a hero who did nearly everything in an adventure for levels 1 to 3 was still of level 1 at its end."""

    def __init__(self, outline: Mapping[str, Any], seed: Mapping[str, Any], level: Optional[int] = None, foes: Optional[Mapping[str, str]] = None):
        self.briefed = [brief["name"].strip() for brief in outline["creatureBriefs"]]
        self.foes = dict(foes or {})
        self.xp = {brief["name"].strip().casefold(): get_xp_for_cr(brief["targetCR"]) for brief in outline["creatureBriefs"] if "targetCR" in brief}
        heroes = max(1, len(seed.get("campaignContext", {}).get("partyNames", ())))
        self.budget = high_budget([level] * heroes)
        # Two for each person of the party: more is no fight that anybody wants to play, however weak they are.
        self.crowd = 2 * heroes
        # The most of one kind alone, by the budget and the crowd; what T026 is told, and what `settle` keeps to.
        self.most = {name: max(1, min(self.crowd, isqrt(self.budget // self.xp[name.casefold()])) if self.budget and self.xp.get(name.casefold()) else self.crowd)
                     for name in self.briefed}
        self.party = {_plain(str(name)).strip().casefold() for name in seed.get("campaignContext", {}).get("partyNames", ())}

    @staticmethod
    def _rows(location: Mapping[str, Any], field: str) -> List[Tuple[int, Dict[str, Any]]]:
        rows = location.get(field)
        return [(index, row) for index, row in enumerate(rows if isinstance(rows, list) else [])
                if isinstance(row, dict) and isinstance(row.get("name"), str)]

    def _stranger(self, row: Mapping[str, Any]) -> bool:
        return row["name"].strip().casefold() not in {name.casefold() for name in self.briefed}

    def _of_the_party(self, row: Mapping[str, Any]) -> bool:
        return row["name"].strip().casefold() in self.party

    def _missing_foe(self, location: Mapping[str, Any]) -> Optional[str]:
        """The foe of this room when neither its creatures nor its people name it."""
        foe = self.foes.get(location.get("locationId"))
        here = {row["name"].strip().casefold() for field in ("monsters", "npcs") for _, row in self._rows(location, field)}
        return foe if foe and foe.casefold() not in here else None

    def _within_the_budget(self, location: Dict[str, Any]) -> None:
        """No more creatures at one place than two for each person of the party, and than its High budget allows
        (SRD 5.2.1, p. 202) by the challenge ratings of the outline. Two together are as hard as four times one of them:
        each fights until the first is down. One of each kind stays, whatever it costs: the story put it there."""
        most_of = {name.casefold(): number for name, number in self.most.items()}
        rows, before = [], []
        for _, row in self._rows(location, "monsters"):
            number, name = row.get("quantity"), row["name"].strip().casefold()
            if name in most_of and isinstance(number, dict) and all(type(number.get(key)) is int for key in ("min", "max")):
                rows.append((number, self.xp.get(name) or 0))
                before.append(dict(number))
                number["max"] = min(number["max"], most_of[name])
        if not rows:
            return
        while any(number["max"] > 1 for number, _ in rows) and (
                sum(number["max"] for number, _ in rows) > self.crowd
                or self.budget and sum(number["max"] * sqrt(xp) for number, xp in rows) ** 2 > self.budget + 1e-6):
            most, _ = max((pair for pair in rows if pair[0]["max"] > 1), key=lambda pair: pair[0]["max"] * pair[1])
            most["max"] -= 1
        for number, _ in rows:
            number["min"] = min(number["min"], number["max"])
        if before != [number for number, _ in rows]:
            warning(f"T026: {location.get('locationId')} has fewer creatures, for {self.crowd} at most and a budget of {self.budget} XP: "
                    f"{before} -> {[number for number, _ in rows]}", category="module_generation")

    def issues(self, location: Mapping[str, Any]) -> List[Tuple[str, str]]:
        """[(path in the room, what is wrong)]"""
        known = "use only these names: " + ", ".join(self.briefed) if self.briefed else "creatureBriefs is empty, so monsters must be []"
        found = {path: "use ASCII letters only, not %r" % text for path, text in _not_plain(location)}
        found.update(("monsters[%d].name" % index, "%r is not in creatureBriefs; %s" % (row["name"], known))
                     for index, row in self._rows(location, "monsters") if self._stranger(row))
        found.update(("npcs[%d].name" % index, "%r is a member of the party; give this person another name" % row["name"])
                     for index, row in self._rows(location, "npcs") if self._of_the_party(row))
        foe = self._missing_foe(location)
        if foe:
            found["monsters"] = "%r is the foe of this place; list it here" % foe
        return list(found.items())

    def settle(self, locations: List[Dict[str, Any]], stubs: Iterable[Mapping[str, Any]]) -> None:
        """Nothing that T026 made up is lost by this."""
        for location, stub in zip(locations, stubs):
            location.update({key: _plain(value) for key, value in location.items()})
            location.update({field: copy.deepcopy(stub[field]) for field in TRUSTED_LOCATION_FIELDS if field in stub})
            for _, row in self._rows(location, "npcs"):
                if status_word_refusal(row["name"]):
                    row["name"] = name_without_status_words(row["name"]) or row["name"]
            self._within_the_budget(location)

    def drop(self, locations: List[Dict[str, Any]]) -> Set[str]:
        """The ids of the rooms that lost somebody. A place that T026 left without its foe twice gets it here."""
        poorer = set()
        for location in locations:
            for field, wrong in (("monsters", self._stranger),
                                 ("npcs", lambda row: self._of_the_party(row) or bool(status_word_refusal(row["name"])))):
                gone = {index for index, row in self._rows(location, field) if wrong(row)}
                if gone:
                    names = [row["name"] for index, row in self._rows(location, field) if index in gone]
                    warning(f"T026: {location['locationId']} goes on without these {field}: {names}", category="module_generation")
                    location[field] = [row for index, row in enumerate(location[field]) if index not in gone]
                    poorer.add(location["locationId"])
            foe = self._missing_foe(location)
            # Where somebody else is to be fought, the place has its foe; the choice of the last fight stays as it is.
            fight = location.get("monsters") or any(row.get("disposition") == "hostile" for _, row in self._rows(location, "npcs"))
            if foe and not fight:
                warning(f"T026: {location['locationId']} gets its foe from the outline: {foe}", category="module_generation")
                location["monsters"] = [{"name": foe, "quantity": {"min": 1, "max": 1}}]
        return poorer


def _foe_words(foes: Mapping[str, Mapping[str, Any]], area: Mapping[str, Any], finale_id: Optional[str], most_of: Mapping[str, int] = {}, crowd: int = 0) -> str:
    """What T026 is told of the foe of this area, as a sentence and not as one more field."""
    here = [location["locationId"] for location in area["locations"]]
    mine = [place for place in here if place in foes]
    if not mine:
        return ""
    foe, most = foes[mine[0]], max(len(here) // 3, len({*mine, finale_id} & set(here)))
    numbers = ", ".join(f"{name} {number}" for name, number in most_of.items())
    return (
        f"THE FOE OF THIS AREA: {foe['creature']} is met at {mine[0]}; list it in monsters there. "
        f"{foe['guards'].strip().rstrip('.')}. The dmInstructions of that location say how the foe can be fought and "
        f"how the party gets past it without a fight. At most {most} of the {len(here)} locations of this area have monsters."
        + (f" Never more than {crowd} creatures in one place, and of one kind never more than: {numbers}." if numbers else "") + "\n\n"
    )


def context_header(
    outline: AcceptedOutline,
    area: Mapping[str, Any],
    beat_to_plot: Mapping[str, str],
    beat_locations: Mapping[str, str],
    foes: Mapping[str, Mapping[str, Any]] = {},
    finale_id: Optional[str] = None,
    most_of: Mapping[str, int] = {},
    crowd: int = 0,
) -> str:
    """Return the authoritative accepted-story slice prepended to T026.

    A side thread goes only to the area of its host: told to every area, each one
    put its people and things into its own places (#2577)."""
    here = {location["locationId"] for location in area["locations"]}
    assigned = {
        beat for location in area["locations"] for beat in location.get("beatIds", [])
    }
    beats = [
        beat
        for beat in outline.value["beats"]
        if beat["areaRoleId"] == area["areaId"] or beat["id"] in assigned
    ]
    story_slice = {
        "storyPromise": outline.value["storyPromise"],
        "truthLog": mutable_copy(outline.value["truthLog"]),
        "opposition": mutable_copy(outline.value["opposition"]),
        "area": {
            key: mutable_copy(value)
            for key, value in next(
                item
                for item in outline.value["areas"]
                if item["roleId"] == area["areaId"]
            ).items()
            if key != "foe"  # told in words, with its place
        },
        "beats": mutable_copy(beats),
        "plotPointIdsByBeat": {beat["id"]: beat_to_plot[beat["id"]] for beat in beats},
        "sideThreads": [
            mutable_copy(thread)
            for thread in outline.value["sideThreads"]
            if beat_locations[thread["anchorBeatId"]] in here
        ],
        "creatureBriefs": mutable_copy(outline.value["creatureBriefs"]),
    }
    return (
        "ACCEPTED STORY OUTLINE SLICE - authoritative creative context. Preserve every "
        "trusted stub field. areaConnectivityId values are destination LOCATION IDs. "
        "For a new module, encounters and adventureSummary must be empty and "
        "explorationState must be unvisited; put possible future scenes in "
        "dmInstructions and other authored guidance. CREATURE ALLOWLIST: entries "
        "in monsters may use ONLY the exact singular names listed in "
        "creatureBriefs below. If creatureBriefs is empty, monsters must be []. "
        "Do not invent SRD, common, plural, or filler monster entries; express "
        "other hazards through traps, features, or descriptive guidance. Do not "
        "reuse any canonical significant actor's given name for a newly introduced "
        "NPC unless the identity is intentionally the same and represented once. "
        "Ordinary titles, family names, unnamed roles, and deliberate aliases may "
        "still be used when they remain clear. When a side thread's playable hook "
        "depends on a named person at its canonical host, place that person in the "
        "host location's existing NPC roster and supporting prose. When the hook "
        "does not depend on a named person, do not invent one merely to satisfy this "
        "instruction. For every locked door with a key, passphrase, riddle answer, "
        "cycle tag, or ritual phrase, write keyname as an explicit literal using "
        "exactly one of these forms: Key: <literal>, Passphrase: <literal>, Answer: "
        "<literal>, Cycle tag: <literal>, or Ritual phrase: <literal>. Put that "
        "exact literal in public location content at the same location or a location "
        "reachable no later from the module entry. Do not use placeholders such as "
        "correct, matching, current, or active. Public output must never repeat "
        "private Bxxx beat or Sxxx side-thread IDs from the accepted slice; use a "
        "supplied PPxxx runtime ID only when an ID is necessary, and do not invent "
        "PPxxx or SQxxx IDs. Canonical SQxxx hooks are installed by code.\n"
        + json.dumps(story_slice, indent=2, ensure_ascii=True)
        + "\n\n"
        + _foe_words(foes, area, finale_id, most_of, crowd)
    )


def run(
    *,
    seed: StorySeed,
    outline: AcceptedOutline,
    world: CompiledWorld,
    plot: AcceptedPlot,
    provider: str,
    loca_schema: Mapping[str, Any],
    locationfile_schema: Mapping[str, Any],
    generate_batch: Optional[Callable[..., Dict[str, Any]]] = None,
) -> AcceptedAreas:
    """Fill each trusted area stub through T026, which is told this creator's own rules for a room."""
    # #2018: compared with the provider the build started on
    from utils.build_inputs import build_provider as get_provider

    if get_provider() != provider:
        raise ValueError("T026 provider snapshot differs from active provider")
    if generate_batch is None:
        from core.generators.location_generator import LocationGenerator

        generate_batch = LocationGenerator().generate_location_batch

    seed_value = seed.to_prompt_value()
    outline_value = mutable_copy(outline.value)
    plot_value = mutable_copy(plot.value)
    beat_to_plot, thread_to_quest = trusted_mappings(outline)
    module = {
        "moduleName": outline.value["moduleTitle"],
        "moduleDescription": outline.value["conceptSummary"],
        "worldSettings": {
            "era": seed.module_controls.get("era", "fantasy"),
            "magicPrevalence": seed.module_controls.get(
                "magicPrevalence", "setting appropriate"
            ),
        },
    }
    generated_areas = []
    location_declarations = {}
    evidence = []
    metrics = []
    finale_id = world.beat_locations[next(beat["id"] for beat in outline.value["beats"] if beat["isCrescendo"])]
    finale_choice = None
    foes = foe_places(outline_value, world.areas, world.beat_locations)
    for frozen_area in world.areas:
        if get_provider() != provider:
            raise ValueError("T026 provider snapshot changed during location fill")
        area = mutable_copy(frozen_area)
        finale_options = ({"finale_location_id": finale_id}
                          if any(loc["locationId"] == finale_id for loc in area["locations"]) else {})
        rules = RoomRules(outline_value, seed_value, seed_value["moduleControls"]["levelMin"], {place: foe["creature"] for place, foe in foes.items()})
        result = generate_batch(
            area_data=area,
            plot_data=plot_value,
            module_data=module,
            location_stubs=copy.deepcopy(area["locations"]),
            excluded_names=list(seed.campaign_context.get("partyNames", ())),
            context_header=context_header(
                outline, frozen_area, beat_to_plot, world.beat_locations, foes, finale_id, rules.most, rules.crowd
            ),
            room_rules=rules,
            **finale_options,
        )
        choice = result.pop("finale_choice", None)
        packets = result.pop("location_declarations", None)
        if packets:
            location_declarations[area["areaId"]], _ = normalize_ascii_typography(packets)
        result, typography_replacements = normalize_ascii_typography(result)
        jsonschema.validate(result, mutable_copy(loca_schema))
        area_metrics = validate_story_first_location_result(
            result, area, outline_value, seed_value
        )
        wrapper = copy.deepcopy(area)
        wrapper["locations"] = copy.deepcopy(result["locations"])
        jsonschema.validate(wrapper, mutable_copy(locationfile_schema))
        generated_areas.append(wrapper)
        if finale_options:
            finale = next(loc for loc in wrapper["locations"] if loc["locationId"] == finale_id)
            finale_choice = surviving_choice(choice, area["areaId"], finale, STORY_FIRST_ROSTERS)
        evidence.append(
            StageEvidence(
                stage=f"location_fill:{area['areaId']}",
                attempts=1,
                result="accepted",
            )
        )
        metrics.append(
            {
                "areaId": area["areaId"],
                **area_metrics,
                "deterministicAsciiTypographyReplacements": typography_replacements,
            }
        )
    generated_areas = project_side_threads_to_locations(
        generated_areas,
        outline_value,
        mutable_copy(world.beat_locations),
        thread_to_quest,
    )
    generated_areas = place_treasure(
        generated_areas, world.beat_locations[outline.value["beats"][0]["id"]]
    )
    for area in generated_areas:
        jsonschema.validate({"locations": area["locations"]}, mutable_copy(loca_schema))
        jsonschema.validate(area, mutable_copy(locationfile_schema))
    projection_metrics = validate_side_thread_location_projection(
        generated_areas,
        plot_value,
        outline_value,
        mutable_copy(world.beat_locations),
        thread_to_quest,
    )
    return AcceptedAreas(
        areas=tuple(generated_areas),
        evidence=tuple(evidence),
        metrics={
            "areaCount": len(generated_areas),
            "locationCount": sum(item["locationCount"] for item in metrics),
            **projection_metrics,
            "areas": metrics,
        },
        finale_choice=finale_choice,
        location_declarations=location_declarations,
    )
