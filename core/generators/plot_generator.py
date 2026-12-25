# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
# This software is subject to the terms of the Fair Source License.

"""
NeverEndingQuest Community Tools - Plot Generator
Copyright (c) 2024 MoonlightByte
Licensed under Apache License 2.0

See LICENSE-APACHE file for full terms.
"""

#!/usr/bin/env python3
# ============================================================================
# PLOT_GENERATOR.PY - AI-DRIVEN NARRATIVE CONTENT CREATION
# ============================================================================
#
# ARCHITECTURE ROLE: Content Generation Layer - Narrative Content Creation
#
# This module provides AI-powered plot generation for creating comprehensive
# narrative content with detailed storylines, quest structures, and plot
# progression systems compliant with module schemas.
#
# KEY RESPONSIBILITIES:
# - AI-driven plot and narrative content generation
# - Schema-compliant plot structure creation and validation
# - Quest system integration with module architecture
# - Narrative continuity management across plot elements
# - Plot progression tracking and state management
# - Integration with module builder and content generation pipeline
#

"""
Plot Generator Script
Creates plot JSON files with detailed content based on schema requirements.
"""

import json
import os
from typing import Dict, List, Any, Optional
from dataclasses import dataclass, field
from core.ai import api_client
from core.generators.quest_writer import purpose
import config
import jsonschema
from utils.capture.multi_model_capture import capture_and_fanout, register_callsite
from model_config import convert_to_gemini_schema
import copy
register_callsite("T036", "core/generators/plot_generator.py", 404)
register_callsite("T037", "core/generators/plot_generator.py", 504)

# #2011: attempts per call at this site; build_attempt_bound reads them.
# T036 makes one call per plot field (generate_plot), T037 one per plot.
T036_ATTEMPTS = 2
T037_ATTEMPTS = 1
T036_FIELDS = ("plotTitle", "mainObjective")

# What T037 is told at the end of its request (#2577): that the places are finished, and which
# part of the one story this area is. Without that it invented what no place holds, and told
# the whole story again in every area.
PLACES = """
WHAT STANDS IN THE PLACES
The places of this area are finished. availableLocations tells what the party finds in each: who is there, what lies there and what there is to do. Make your plot points and side quests out of that. Do not invent a person, a creature, a thing or a danger of which these places know nothing.
"""


def _sentence(text):
    text = " ".join(str(text or "").split())
    return text if text.endswith((".", "!", "?", '"')) else text + "."


def part_of_story(names, here, written):
    """Which part of the story one area tells. ``names``: the areas' names in the order of the story; ``here``: the
    number of this one, from 0; ``written``: [(area name, its plot points)] of those before it. Nothing for an
    adventure with a single area."""
    if len(names) < 2:
        return ""
    me, last = names[here], here == len(names) - 1
    which = "the last one" if last else "the first one" if not here else f"number {here + 1} of {len(names)}"
    out = [f"\nONE STORY, TOLD ONCE\nThis adventure has {len(names)} areas, and the party goes through them in this order: "
           f"{', '.join(names)}. Together they tell one story. You write only what happens in {me}, {which}.\n"]
    if written:
        out.append(f"\nThis is written already. All of it has happened when the party comes to {me}:\n")
        for area, points in written:
            for point in points:
                titles = [" ".join(str(side.get("title") or "").split()) for side in point.get("sideQuests") or []]
                sides = f" Side quests there: {'; '.join(titles)}." if titles else ""
                out.append(f"- {area}: {_sentence(point.get('title'))} {_sentence(point.get('description'))}{sides}\n")
        out.append("Go on from there. What the party has found, won, learned or settled there is not found, won, "
                   "learned or settled again.\n")
    if last:
        out.append(f"\nHere the party reaches the main objective above. The climactic encounter of the whole adventure is "
                   f"here, and only your last plot point tells the end. Your plot points happen in the places of {me}, "
                   "which are listed under availableLocations; the last one may lead back to a place of an earlier area "
                   "if the story ends there.\n")
    else:
        out.append(f"\nThe main objective above is the goal of the whole adventure. It is reached only in {names[-1]}, so do "
                   "not let the party reach it here, and do not tell how the adventure ends. Whoever stands against the "
                   "party in the whole adventure is not beaten, driven off or won over here. Give this area a smaller goal "
                   "of its own, which the party does reach here; the climactic encounter here is about that goal. Your plot "
                   f"points happen in the places of {me}, which are listed under availableLocations. The last one gives the "
                   f"party its reason to go on to {names[here + 1]}, and its nextPoints stays empty.\n")
    out.append("\nThe player reads your texts. Tell only what is there and what happens: no word about parts of the "
               "adventure, about this request, or about what is not told again.\n")
    return "".join(out)


def what_stands_here(location):
    """What the party finds in a finished place, for T037."""
    found = {
        "text": location.get("description"),
        "instructions": location.get("dmInstructions"),
        "features": [f"{row.get('name')}: {row.get('description')}" for row in location.get("features") or []
                     if isinstance(row, dict)],
        "checks": [told for told in map(purpose, location.get("dcChecks") or []) if told],
        "loot": location.get("lootTable"),
    }
    return {key: value for key, value in found.items() if value}

# issue #128: pre-load + convert plot_schema for Gemini response_schema so flash
# models emit the plot structure JSON, not DM narration. Loaded once at import; if
# it fails, _PLOT_SCHEMA_GEMINI stays None and the Gemini branch raises rather than
# silently producing narration.
_PLOT_SCHEMA_GEMINI = None


def model_facing_plot_schema(schema: Dict[str, Any]) -> Dict[str, Any]:
    """A copy of plot_schema.json as the plot builders send it to a model
    (#2127): without the authored-only `prerequisites` field and with the
    `location` wording they always sent, so the request bytes stay as before
    the schema documented those fields."""
    schema = copy.deepcopy(schema)
    point = schema.get("properties", {}).get("plotPoints", {}).get("items", {}).get("properties", {})
    point.pop("prerequisites", None)
    side = point.get("sideQuests", {}).get("items", {}).get("properties", {})
    for authored_only in ("completedScenes", "publicLead", "xpTier", "rewardOccupant", "parts", "tells", "doneWhen"):
        point.pop(authored_only, None)
        side.pop(authored_only, None)
    if isinstance(point.get("location"), dict):
        point["location"]["description"] = "The locationId where this plot point takes place"
    return schema


try:
    _plot_schema_path = os.path.join(os.path.dirname(__file__), "..", "..", "schemas", "plot_schema.json")
    with open(_plot_schema_path, "r", encoding="utf-8") as _f:
        _PLOT_SCHEMA_GEMINI = convert_to_gemini_schema(model_facing_plot_schema(json.load(_f)))
except Exception:
    _PLOT_SCHEMA_GEMINI = None


def _parse_plot_text_field(content: Any, field_path: str) -> str:
    """Validate T036's title/objective text boundary."""
    if not isinstance(content, str):
        raise ValueError(f"{field_path} response content must be a string")
    value = content.strip()
    if value.startswith("```"):
        lines = value.splitlines()
        if len(lines) < 3 or lines[-1].strip() != "```":
            raise ValueError(f"{field_path} returned an incomplete code fence")
        value = "\n".join(lines[1:-1]).strip()
    if value.startswith('"'):
        value = json.loads(value)
    else:
        try:
            decoded = json.loads(value)
        except json.JSONDecodeError:
            decoded = value
        # JSON null is the typed absent value: refused below and asked again by
        # the T036 retry (keyword program GEN-16). Any other unquoted reply is
        # the text as written.
        value = None if decoded is None else value
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_path} must be a useful non-empty string")
    if value.lstrip().startswith(("{", "[")):
        raise ValueError(f"{field_path} must be text, not structured JSON")
    return value.strip()


@dataclass
class PlotPromptGuide:
    """Detailed prompts and examples for each plot field"""
    
    plotTitle: str = """
    The plot title should reflect the main theme or conflict of this specific area/module.
    It should complement but not duplicate the module name.
    
    Examples for an area within a larger module:
    - "The Curse of Ember Hollow" (for a haunted mining town)
    - "Secrets of the Sunken Temple" (for an underwater dungeon)
    - "The Baron's Betrayal" (for political intrigue)
    
    Format: Title case, 3-5 words
    Style: Evocative, specific to this adventure segment
    """
    
    mainObjective: str = """
    The primary goal for this specific area/module.
    This should be:
    - A concrete, achievable objective
    - Tied to the module's overall goal
    - Specific to this location/area
    
    Examples:
    - "Discover the source of the elemental disturbances in the mines"
    - "Retrieve the Amulet of Storms from the sunken temple"
    - "Expose Baron Aldric's conspiracy before the harvest festival"
    
    Format: Clear action verb + specific goal
    Length: One sentence, 10-20 words
    """
    
    plotPoints: str = """
    Plot points are the key story beats that drive the adventure forward.
    Each plot point represents a major decision point or revelation.
    
    Typically include 4-8 plot points that:
    - Build upon each other logically
    - Allow for player choice (branching paths)
    - Escalate tension toward climax
    - Include both combat and non-combat challenges
    
    Example plot point:
    {
        "id": "PP001",
        "title": "The Missing Miners",
        "description": "The party learns that several miners have vanished in the 
        lower levels. Investigation reveals strange elemental crystals growing in 
        the abandoned shafts. The foreman suspects sabotage but fears supernatural 
        causes.",
        "location": "R01",
        "nextPoints": ["PP002", "PP003"],
        "status": "not started",
        "plotImpact": "",
        "sideQuests": [
            {
                "id": "SQ001",
                "title": "The Miner's Daughter",
                "description": "Greta begs the party to find her missing father.",
                "involvedLocations": ["R07", "R12"],
                "status": "not started",
                "plotImpact": ""
            }
        ]
    }
    
    Key principles:
    - Each point should present a problem or revelation
    - Description should be 3-5 sentences
    - Include what players learn and what choices they face
    - Connect to specific locations (by locationId)
    - May include side quests that start at this plot point
    """
    
    plotPoints_id: str = """
    Plot point IDs should follow a consistent pattern.
    Format: "PP" + 3-digit number (e.g., "PP001", "PP002")
    
    Number them in rough chronological order, but remember:
    - Players might encounter them out of order
    - Some might be optional
    - Leave gaps for later additions (PP005, PP010, etc.)
    """
    
    plotPoints_title: str = """
    Plot point titles should be evocative and memorable.
    They serve as quick references for the DM.
    
    Examples:
    - "The Bloodstained Journal"
    - "Confrontation at the Bridge"
    - "The Foreman's Secret"
    - "Whispers in the Deep"
    
    Format: 2-4 words, capitalize major words
    Style: Dramatic but not spoiler-heavy
    """
    
    plotPoints_description: str = """
    Plot point descriptions provide the narrative meat.
    They should include:
    
    1. The situation/problem presented
    2. Key information players can discover
    3. NPCs involved (if any)
    4. Potential complications
    5. Hooks to next plot points
    
    Example:
    "The party discovers a bloodstained journal in the abandoned overseer's 
    office. Its pages detail strange visions and mentions of 'the burning 
    whispers' that drove miners mad. The final entry, dated three days ago, 
    speaks of a meeting with 'the Ember Speaker' in the lowest shaft. Several 
    pages have been torn out, and fresh boot prints lead toward the mine's 
    eastern tunnels."
    
    Length: 3-5 sentences
    Style: Present tense, atmospheric but clear
    Include: Concrete details players can act upon
    """
    
    plotPoints_location: str = """
    The location ID where this plot point occurs.
    Must match a locationId from the area's location file.
    
    Examples: "R01", "R14", "R22"
    
    Consider:
    - Some plot points might span multiple locations
    - Use the primary/starting location
    - Ensure the location makes sense for the event
    """
    
    plotPoints_nextPoints: str = """
    Array of plot point IDs that could follow this one.
    This creates the branching narrative structure.
    
    Typically 1-3 next points:
    - 1 next point: Linear progression
    - 2-3 next points: Player choice/branching
    - 0 next points: Conclusion or dead end
    
    Example: ["PP003", "PP004"] means players could go to either PP003 or PP004 next
    
    Design principles:
    - Major choices should lead to different paths
    - Some paths might converge later
    - Include both obvious and hidden connections
    """
    
    plotPoints_status: str = """
    The current status of this plot point.
    Must be one of: "not started", "in progress", "completed"
    
    For initial generation, typically use "not started"
    The game will update these as players progress.
    """
    
    plotPoints_plotImpact: str = """
    Description of how player actions affected this plot point.
    Initially empty (""), filled during gameplay.
    
    Examples of what might be added during play:
    - "Players chose to ally with the kobolds instead of fighting"
    - "The party failed to save the prisoner, changing NPC attitudes"
    - "Players discovered the secret passage, bypassing the trap"
    
    This helps track how the story diverged from expectations.
    """
    
    plotPoints_sideQuests: str = """
    Optional objectives that start at this plot point.
    Side quests should:
    - Provide character development opportunities
    - Offer unique rewards or information
    - Be truly optional (plot can progress without them)
    - Add flavor and depth to the world
    
    Each plot point can have 0-3 associated side quests.
    
    Example side quest:
    {
        "id": "SQ001",
        "title": "The Miner's Daughter",
        "description": "Greta, a young miner, begs the party to find her father 
        who disappeared near the crystal caverns. She offers her father's lucky 
        pickaxe as reward.",
        "involvedLocations": ["R07", "R12"],
        "status": "not started",
        "plotImpact": ""
    }
    """
    
    sideQuests_id: str = """
    Side quest IDs follow the pattern: "SQ" + 3-digit number
    Examples: "SQ001", "SQ002", "SQ003"
    
    Number them by:
    - Likely encounter order
    - Difficulty/level appropriateness
    - Thematic grouping
    """
    
    sideQuests_title: str = """
    Side quest titles should be personal and specific.
    They often reference NPCs or items.
    
    Examples:
    - "The Miner's Daughter"
    - "Crystals for the Alchemist"
    - "The Lost Shrine"
    - "Rat Problem in the Barracks"
    
    Format: 2-4 words
    Style: More personal/mundane than main plot titles
    """
    
    sideQuests_description: str = """
    Side quest descriptions provide hooks and motivation.
    Include:
    - Who gives the quest (if anyone)
    - What needs to be done
    - Why it matters (motivation)
    - What's offered as reward
    
    Example:
    "Old Henrik, the tavern keeper, complains about giant rats in his cellar. 
    They've been stealing his best ale and scaring away customers. He offers 
    free room and board for a week to anyone who clears them out. He mentions 
    the rats seem to come from a crack in the eastern wall."
    
    Length: 2-4 sentences
    Style: Conversational, include personality
    """
    
    sideQuests_involvedLocations: str = """
    Array of location IDs where this quest takes place.
    Can include multiple locations for multi-step quests.
    
    Examples:
    - ["R03"] - Single location quest
    - ["R03", "R08", "R15"] - Multi-location quest
    - ["R12", "R13"] - Quest spanning connected areas
    
    Ensure all referenced locations exist in the area.
    """
    
    sideQuests_status: str = """
    Quest status: "not started", "in progress", "completed"
    Initially "not started" for generation.
    
    Some quests might be:
    - Time-sensitive (fail if not done quickly)
    - Prerequisite-based (unlock after main plot progress)
    - Mutually exclusive (completing one fails another)
    """


_COMBINATORS = ("anyOf", "oneOf", "allOf")


def _constraint_only(branches: Any) -> bool:
    """True for combinator branches that only add constraints (such as
    ``{"required": ["visited"]}``) and declare no type of their own."""
    return isinstance(branches, list) and all(
        isinstance(branch, dict) and not ({"type", "$ref", "properties", "enum"} & set(branch))
        for branch in branches)


def _nullable_strict_schema(schema: Any) -> Any:
    """OpenAI strict subset of ``schema`` (D-COST-5 F1): every property is
    required, and a property the source schema leaves optional is nullable
    instead. The caller drops null keys, so saved plots keep today's format.

    #2158: the provider refuses a combinator branch that is not a full typed
    schema, so a constraint-only combinator (completion's "visited or
    resolved") is left out here and checked in code on the parsed reply
    (_keep_typed_completions). ``const`` is sent as the one-value ``enum``."""
    if isinstance(schema, list):
        return [_nullable_strict_schema(value) for value in schema]
    if not isinstance(schema, dict):
        return copy.deepcopy(schema)
    strict = {key: _nullable_strict_schema(value) for key, value in schema.items()
              if key not in {"$schema", "examples"}
              and not (key in _COMBINATORS and _constraint_only(value))}
    if "const" in strict:
        strict["enum"] = [strict.pop("const")]
    if strict.get("type") == "object" or "properties" in strict:
        source_required = set(schema.get("required", []))
        for name, prop in strict.get("properties", {}).items():
            if name not in source_required and isinstance(prop, dict) and "type" in prop:
                prop["type"] = [prop["type"], "null"]
        strict["additionalProperties"] = False
        strict["required"] = sorted(strict.get("properties", {}))
    return strict


def _drop_null_keys(value: Any) -> Any:
    """Remove keys whose value is null, at every level (D-COST-5 F1)."""
    if isinstance(value, dict):
        return {key: _drop_null_keys(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [_drop_null_keys(item) for item in value]
    return value


def _keep_typed_completions(structure: Dict[str, Any]) -> List[str]:
    """#2158: plot_schema.json's rule that a ``completion`` block names a
    place to visit or an occupant to resolve, checked on the parsed T037 reply
    (the strict form sent to OpenAI cannot carry it). A block with neither
    could never close, so it is dropped and its entry stays the DM's, as for
    an entry written without one. Returns the ids whose block was dropped;
    mutates ``structure`` in place."""
    dropped = []
    for point in structure.get("plotPoints") or []:
        if not isinstance(point, dict):
            continue
        records = [point] + [quest for quest in point.get("sideQuests") or [] if isinstance(quest, dict)]
        for record in records:
            block = record.get("completion")
            if isinstance(block, dict) and not block.get("visited") and not block.get("resolved"):
                del record["completion"]
                dropped.append(str(record.get("id", "?")))
    return dropped


class PlotGenerator:
    def __init__(self):
        self.prompt_guide = PlotPromptGuide()
        self.schema = self.load_schema()
    
    def load_schema(self) -> Dict[str, Any]:
        """Load the plot schema for validation"""
        with open("schemas/plot_schema.json", "r") as f:
            return json.load(f)
    
    def generate_field(self, field_path: str, schema_info: Dict[str, Any], 
                      context: Dict[str, Any]) -> Any:
        """Generate content for a specific field"""
        if schema_info.get("type") != "string":
            raise ValueError(f"T036 {field_path} requires a string field schema")
        field_name = field_path.split(".")[-1]
        guide_attr = field_name
        
        # Handle nested fields with underscores
        if "." in field_path:
            guide_attr = field_path.replace(".", "_")
        
        guide_text = getattr(self.prompt_guide, guide_attr, "")
        
        prompt = f"""Generate content for the '{field_path}' field of a 5e adventure plot.

Field Schema:
{json.dumps(schema_info, indent=2)}

Detailed Guidelines:
{guide_text}

Context:
{json.dumps(context.to_dict() if hasattr(context, 'to_dict') else context, indent=2)}

Return ONLY the value for this field in the correct format.
For strings, return just the string.
For arrays, return just the array.
For objects, return just the object.
Use only standard ASCII characters -- no smart quotes, no em-dashes, no Unicode symbols.
"""

        # #2018: the provider this build started on (live outside a build)
        from utils.build_inputs import build_provider
        MODEL_PROVIDER = build_provider()
        if MODEL_PROVIDER in ("openai", "claude"):
            main_cfg = config.DM_MAIN_GPT52_NONE
        elif MODEL_PROVIDER == "gemini":
            main_cfg = config.DM_MAIN_GEMINI_PRO_LOW
        elif MODEL_PROVIDER == "lmstudio":
            main_cfg = config.DM_MAIN_LMSTUDIO
        else:  # legacy
            main_cfg = config.DM_MAIN_LEGACY

        last_error = None
        for attempt in range(T036_ATTEMPTS):
            retry_prompt = prompt
            if last_error is not None:
                retry_prompt += (
                    "\nPREVIOUS RESPONSE ERROR: "
                    f"{last_error}\nReturn one useful plain-text string only."
                )
            response = capture_and_fanout("T036", api_client.create_completion,
                _request_provider=MODEL_PROVIDER,
                messages=[
                    {"role": "system", "content": "You are an expert 5e adventure designer. Return only the requested data in the exact format needed."},
                    {"role": "user", "content": retry_prompt}
                ],
                model=main_cfg["model"],
                temperature=0.7,
                response_format=None,
                **{k: v for k, v in main_cfg.items() if k != "model"})
            try:
                return _parse_plot_text_field(
                    response.choices[0].message.content, field_path
                )
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                last_error = exc
                print(
                    f"WARNING: T036 {field_path} failed validation "
                    f"(attempt {attempt + 1}/2): {exc}"
                )
        raise ValueError(
            f"T036 {field_path} failed validation after 2 attempts: {last_error}"
        )

    def plot_structure_schema(self, valid_location_ids: List[str]) -> Dict[str, Any]:
        """The T037 reply schema: plotPoints from plot_schema.json, with every
        location reference typed to the module's location IDs (D-COST-5)."""
        plot_points = model_facing_plot_schema(self.schema)["properties"]["plotPoints"]
        item = plot_points["items"]["properties"]
        item["location"]["enum"] = list(valid_location_ids)
        item["sideQuests"]["items"]["properties"]["involvedLocations"]["items"]["enum"] = list(valid_location_ids)
        return {"type": "object", "properties": {"plotPoints": plot_points}, "required": ["plotPoints"]}

    def generate_plot_structure(self, num_plot_points: int, 
                                context: Dict[str, Any],
                                context_header: str = "",
                                valid_location_ids: Optional[List[str]] = None,
                                repair: Optional[Dict[str, Any]] = None,
                                told: str = "") -> Dict[str, Any]:
        """Generate the complete plot structure.

        ``repair`` ({"previous": plot, "errors": [...]}) asks for a targeted
        correction of a plot that failed validation (D-COST-5). ``told``: the
        sentences that come last, before a repair (PLACES, part_of_story)."""
        
        # Generate a full plot structure in one go for better coherence
        prompt = f"""{context_header}Create a complete plot structure for a 5e adventure with {num_plot_points} main plot points.

Context:
{json.dumps(context.to_dict() if hasattr(context, 'to_dict') else context, indent=2)}

The plot should:
1. Connect logically to the module theme
2. Build tension toward a climactic encounter
3. Provide meaningful player choices
4. Include a mix of combat, exploration, and social challenges
5. Have clear connections between plot points
6. Include 1-3 side quests per plot point where appropriate

When a plot point or side quest is only done once a creature or person is gone from its place (defeated, surrendered, departed, joined the party, or died; talking someone into leaving counts as departed), name it in that entry's completion.resolved: its locationId and its id from that place's occupants. Do not name anyone the party only talks to, trades with or learns from.

Return a JSON object with this structure:
{{
    "plotPoints": [
        {{
            "id": "PP001",
            "title": "...",
            "description": "...",
            "location": "R##",
            "nextPoints": ["PP002", "PP003"],
            "status": "not started",
            "plotImpact": "",
            "sideQuests": [
                {{
                    "id": "SQ001",
                    "title": "...",
                    "description": "...",
                    "involvedLocations": ["R##"],
                    "status": "not started",
                    "plotImpact": ""
                }}
            ]
        }}
    ]
}}

IMPORTANT: Each plot point should have its sideQuests array (can be empty). Side quests are nested within plot points, not at the root level.
Use only standard ASCII characters -- no smart quotes, no em-dashes, no Unicode symbols.
{told}"""
        if repair:
            from utils.quest_record import entries
            previous = copy.deepcopy(repair["previous"])
            for _, _, entry in entries(previous):
                entry.pop("completedScenes", None)
                entry.pop("publicLead", None)
                entry.pop("parts", None)
                entry.pop("doneWhen", None)
                entry.pop("tells", None)
                entry.pop("xpTier", None)
                entry.pop("rewardOccupant", None)
            prompt += (
                "\nREPAIR: your previous plot failed validation. Previous plot:\n"
                + json.dumps({"plotPoints": previous.get("plotPoints", [])}, indent=2)
                + "\nVALIDATION ERRORS:\n- " + "\n- ".join(repair["errors"])
                + "\nReturn the complete plotPoints again, changing only what the errors name.\n"
            )

        # #2018: the provider this build started on (live outside a build)
        from utils.build_inputs import build_provider
        MODEL_PROVIDER = build_provider()
        if MODEL_PROVIDER in ("openai", "claude"):
            main_cfg = config.DM_MAIN_GPT52_NONE
        elif MODEL_PROVIDER == "gemini":
            main_cfg = config.DM_MAIN_GEMINI_PRO_LOW
        elif MODEL_PROVIDER == "lmstudio":
            main_cfg = config.DM_MAIN_LMSTUDIO
        else:  # legacy
            main_cfg = config.DM_MAIN_LEGACY

        # issue #128: attach converted plot schema for Gemini so flash models emit
        # the plot structure, not DM narration. DM_MAIN_* dicts are shared across
        # callsites, so attach per-call via extra_params (not the dict).
        extra_params = {k: v for k, v in main_cfg.items() if k != "model"}
        response_format = {"type": "json_object"}
        if valid_location_ids:
            # D-COST-5: the location IDs are typed, so a dangling reference
            # cannot be produced. LM Studio keeps json_object and the prompt list.
            typed = self.plot_structure_schema(valid_location_ids)
            if MODEL_PROVIDER in ("openai", "legacy", "claude"):
                response_format = {"type": "json_schema", "json_schema": {
                    "name": "t037_plot_structure", "strict": True,
                    "schema": _nullable_strict_schema(typed)}}
            elif MODEL_PROVIDER == "gemini":
                extra_params["response_schema"] = convert_to_gemini_schema(
                    typed, preserve_required=True, preserve_constraints=True)
        elif MODEL_PROVIDER == "gemini":
            if _PLOT_SCHEMA_GEMINI is None:
                raise RuntimeError(
                    "issue #128: Gemini plot schema is None (schemas/plot_schema.json "
                    "failed to load at import). Refusing to call Gemini without "
                    "response_schema -- it would silently produce DM narration."
                )
            extra_params["response_schema"] = _PLOT_SCHEMA_GEMINI

        # MP-H1: a malformed response fails with a clear ValueError, never an
        # uncaught JSONDecodeError. D-COST-5: one call; the caller's bounded
        # repair loop owns the retry (no nested identical-prompt retry).
        response = capture_and_fanout("T037", api_client.create_completion,
            _request_provider=MODEL_PROVIDER,
            messages=[
                {"role": "system", "content": "You are an expert 5e adventure designer."},
                {"role": "user", "content": prompt}
            ],
            model=main_cfg["model"],
            temperature=0.8,
            response_format=response_format,
            **extra_params)
        raw = response.choices[0].message.content
        try:
            structure = json.loads(raw)
        except (json.JSONDecodeError, TypeError) as e:
            print(f"WARNING: T037 plot structure returned invalid JSON: {e}. "
                  f"Raw (truncated): {str(raw)[:300]}")
            raise ValueError(f"Plot structure generation returned invalid JSON: {e}")
        if not isinstance(structure, dict):
            raise ValueError("Plot structure generation returned a non-object")
        # A generated reply cannot authorize public post-quest disclosures.
        # Even a malformed unsolicited field must not trigger a repair.
        from utils.quest_record import entries
        for _, _, entry in entries(structure):
            entry.pop("completedScenes", None)
            entry.pop("publicLead", None)
            entry.pop("parts", None)
            entry.pop("doneWhen", None)
            entry.pop("tells", None)
            entry.pop("xpTier", None)
            entry.pop("rewardOccupant", None)
        structure = _drop_null_keys(structure)
        self.dropped_completions = _keep_typed_completions(structure)
        return structure
    
    def generate_plot(self, module_data: Dict[str, Any], 
                     area_data: Dict[str, Any],
                     location_data: Dict[str, Any],
                     initial_concept: str = None,
                     context=None,
                     context_header: str = "",
                     valid_location_ids: Optional[List[str]] = None,
                     repair: Optional[Dict[str, Any]] = None,
                     part: str = "") -> Dict[str, Any]:
        """Generate a complete plot file for an area.

        With ``repair`` the previous plot's title and objective are kept and
        only the plot structure is corrected (D-COST-5). ``part``: which part
        of the story this area tells (part_of_story)."""
        
        # Build generation context from existing data
        generation_context = {
            "module": {
                "name": module_data.get("moduleName", ""),
                "description": module_data.get("moduleDescription", ""),
                "mainObjective": module_data.get("mainPlot", {}).get("mainObjective", ""),
                "antagonist": module_data.get("mainPlot", {}).get("antagonist", "")
            },
            "area": {
                "name": area_data.get("regionName", ""),
                "description": area_data.get("regionDescription", ""),
                "dangerLevel": area_data.get("dangerLevel", ""),
                "recommendedLevel": area_data.get("recommendedLevel", 1)
            },
            "availableLocations": [
                {
                    "locationId": loc.get("locationId"),
                    "name": loc.get("name"),
                    "type": loc.get("type"),
                    "description": loc.get("description", "")
                }
                for loc in location_data.get("locations", [])
            ],
            "concept": initial_concept or f"Adventure in {area_data.get('regionName', 'unknown area')}"
        }
        
        # Add validation requirements if context provided
        validation_prompt = ""
        if context and hasattr(context, 'get_validation_prompt'):
            validation_prompt = context.get_validation_prompt()
        
        plot_data = {}
        
        # Create local context dict for field generation
        field_context = {}
        if context and hasattr(context, 'to_dict'):
            field_context = context.to_dict()
        elif isinstance(context, dict):
            field_context = context
        
        # Generate title and objective first (a repair keeps the previous ones)
        previous = (repair or {}).get("previous") or {}
        if repair and previous.get("plotTitle") and previous.get("mainObjective"):
            plot_data["plotTitle"] = previous["plotTitle"]
            plot_data["mainObjective"] = previous["mainObjective"]
        else:
            for name in T036_FIELDS:
                plot_data[name] = self.generate_field(name,
                    self.schema["properties"][name], field_context)
        field_context["plotTitle"] = plot_data["plotTitle"]
        field_context["mainObjective"] = plot_data["mainObjective"]
        
        print(f"Generated plot title: {plot_data['plotTitle']}")
        print(f"Generated main objective: {plot_data['mainObjective']}")
        
        # issue #128: restore the area's real location IDs into the plot-structure
        # context. Regression from commit 0f718e7 (which deleted _slim_context_for_plot):
        # generate_plot_structure dumps `context` into its prompt, so without this the AI
        # had no valid locationIds and guessed plotPoints[].location / involvedLocations.
        # #2150 (D-MECH-32): each place's occupant ids, so completion.resolved
        # can name a real occupant (roster_conversion.occupant_ids, the ids
        # the validator checks and the engine seeds).
        from utils.roster_conversion import occupant_ids
        field_context["availableLocations"] = [
            {
                "locationId": loc.get("locationId"),
                "name": loc.get("name"),
                "type": loc.get("type"),
                "occupants": occupant_ids(loc),
                **what_stands_here(loc),
            }
            for loc in location_data.get("locations", [])
        ]

        # Generate complete plot structure
        num_plot_points = min(8, max(4, len(location_data.get("locations", [])) // 3))

        plot_structure = self.generate_plot_structure(
            num_plot_points, field_context, context_header,
            valid_location_ids=valid_location_ids, repair=repair,
            told=PLACES + part)
        
        plot_data["plotPoints"] = plot_structure["plotPoints"]
        if self.dropped_completions:
            print(f"T037: completion names no place or occupant; dropped for "
                  f"{area_data.get('areaId', '?')}: {', '.join(self.dropped_completions)}")
        
        # Ensure each plot point has proper structure
        for plot_point in plot_data["plotPoints"]:
            if "sideQuests" not in plot_point:
                plot_point["sideQuests"] = []
        
        return plot_data
    
    def validate_plot(self, plot_data: Dict[str, Any], 
                     location_data: Dict[str, Any]) -> List[str]:
        """Validate plot data against schema and logical consistency"""
        errors = []
        
        from utils.completed_scenes import clean_scenes
        clean_scenes(plot_data, [loc["locationId"] for loc in location_data.get("locations", [])])

        # Schema validation
        try:
            jsonschema.validate(plot_data, self.schema)
        except jsonschema.ValidationError as e:
            errors.append(f"Schema validation error: {e.message}")
            return errors  # Return early if schema invalid
        
        # Content validation
        available_locations = {loc["locationId"] for loc in location_data.get("locations", [])}

        # Check plot point locations exist
        for pp in plot_data.get("plotPoints", []):
            if pp["location"] not in available_locations:
                errors.append(f"Plot point {pp['id']} references non-existent location {pp['location']}")

            # Check side quest locations
            for sq in pp.get("sideQuests", []):
                for loc_id in sq.get("involvedLocations", []):
                    if loc_id not in available_locations:
                        errors.append(f"Side quest {sq['id']} references non-existent location {loc_id}")

        # Cross-reference nextPoints against the set of declared plot point IDs.
        # Schema only enforces that nextPoints items are strings (VAL-M5), so
        # a generated plot with nextPoints=["PP99"] -- where PP99 does not
        # exist in plotPoints -- would otherwise pass validation and produce
        # a dangling pointer at runtime. Defensive isinstance/"id in pp" guards
        # keep this pass from crashing on malformed entries that somehow slip
        # past schema validation (e.g. a future schema change relaxing it).
        plot_point_ids = {
            pp["id"]
            for pp in plot_data.get("plotPoints", [])
            if isinstance(pp, dict) and "id" in pp
        }
        for pp in plot_data.get("plotPoints", []):
            if not isinstance(pp, dict):
                continue
            for next_id in pp.get("nextPoints", []):
                if next_id not in plot_point_ids:
                    errors.append(
                        f"plotPoint {pp.get('id', '?')} references unknown nextPoint '{next_id}'"
                    )
        
        # Check for orphaned plot points (no incoming connections)
        all_next_points = set()
        for pp in plot_data.get("plotPoints", []):
            all_next_points.update(pp.get("nextPoints", []))
        
        first_point = plot_data.get("plotPoints", [{}])[0].get("id")
        for pp in plot_data.get("plotPoints", []):
            if pp["id"] != first_point and pp["id"] not in all_next_points:
                errors.append(f"Plot point {pp['id']} is orphaned (no incoming connections)")
        
        return errors

    def repair_plot_locations(self, plot_data: Dict[str, Any],
                              location_data: Dict[str, Any]) -> List[str]:
        """Repair dangling references in place instead of discarding the build.

        The model's habitual slip is writing the AREA id where a LOCATION id
        belongs, which used to throw away an otherwise complete module after
        every expensive generation step had already run (issue #133).

        Only reference integrity is repaired:
        - a plot point pointing at a non-existent location is reassigned across
          the area's real locations in order, which keeps a sense of
          progression rather than collapsing the plot into one room
        - side quest and nextPoints entries that resolve to nothing are dropped

        Structural problems (schema violations, orphaned plot points) are NOT
        repaired; those still fail validation, because inventing plot topology
        would be guesswork.

        Returns human-readable descriptions of what was changed, empty when
        nothing needed repair. Mutates plot_data in place.
        """
        locations = [
            loc["locationId"]
            for loc in location_data.get("locations", [])
            if isinstance(loc, dict) and "locationId" in loc
        ]
        if not locations:
            return []

        available = set(locations)
        plot_points = [
            pp for pp in plot_data.get("plotPoints", []) if isinstance(pp, dict)
        ]
        known_ids = {pp["id"] for pp in plot_points if "id" in pp}
        repairs = []

        for index, pp in enumerate(plot_points):
            if pp.get("location") not in available:
                original = pp.get("location")
                replacement = locations[index % len(locations)]
                pp["location"] = replacement
                repairs.append(
                    f"plot point {pp.get('id', '?')} location "
                    f"{original} -> {replacement}"
                )

            for sq in pp.get("sideQuests", []):
                if not isinstance(sq, dict):
                    continue
                involved = sq.get("involvedLocations")
                if not isinstance(involved, list):
                    continue
                kept = [loc for loc in involved if loc in available]
                if len(kept) != len(involved):
                    dropped = [loc for loc in involved if loc not in available]
                    sq["involvedLocations"] = kept
                    repairs.append(
                        f"side quest {sq.get('id', '?')} dropped unknown "
                        f"locations {', '.join(str(d) for d in dropped)}"
                    )

            next_points = pp.get("nextPoints")
            if isinstance(next_points, list):
                kept = [n for n in next_points if n in known_ids]
                if len(kept) != len(next_points):
                    dropped = [n for n in next_points if n not in known_ids]
                    pp["nextPoints"] = kept
                    repairs.append(
                        f"plot point {pp.get('id', '?')} dropped unknown "
                        f"nextPoints {', '.join(str(d) for d in dropped)}"
                    )

        return repairs

    def save_plot(self, plot_data: Dict[str, Any], filename: str = None):
        """Save plot data to file"""
        if filename is None:
            # Generate filename from plot title
            base_name = plot_data.get("plotTitle", "untitled").lower()
            base_name = base_name.replace(" ", "_")
            # Sanitize filename
            base_name = ''.join(c for c in base_name if c.isalnum() or c == '_')
            filename = f"plot_{base_name}.json"
        
        with open(filename, "w") as f:
            json.dump(plot_data, f, indent=2)
        
        print(f"Plot saved to {filename}")

def main():
    generator = PlotGenerator()
    
    print("Plot Generator")
    print("-" * 50)
    
    # For demonstration, create minimal mock data
    mock_module = {
        "moduleName": "Echoes of the Elemental Forge",
        "moduleDescription": "A group of adventurers must uncover the secrets of an ancient dwarven artifact to prevent catastrophic elemental chaos.",
        "mainPlot": {
            "mainObjective": "Prevent the Ember Enclave from misusing the Elemental Forge",
            "antagonist": "Rurik Emberstone, leader of the Ember Enclave"
        }
    }
    
    mock_area = {
        "regionName": "Old Mines of Ember Hollow",
        "regionDescription": "Long-abandoned dwarven mines now showing signs of elemental activity",
        "dangerLevel": "medium",
        "recommendedLevel": 3
    }
    
    mock_locations = {
        "locations": [
            {"locationId": "R01", "name": "Mine Entrance", "type": "entrance"},
            {"locationId": "R02", "name": "Overseer's Office", "type": "room"},
            {"locationId": "R03", "name": "Crystal Cavern", "type": "cavern"},
            {"locationId": "R04", "name": "Underground River", "type": "natural"},
            {"locationId": "R05", "name": "Forge Chamber", "type": "chamber"}
        ]
    }
    
    # Get concept from user or use default
    concept = input("Enter plot concept (or press Enter for default): ").strip()
    if not concept:
        concept = "Investigate elemental disturbances in the abandoned mines and discover their connection to the Elemental Forge"
    
    print(f"\nGenerating plot based on: {concept}")
    print("-" * 50)
    
    # Generate plot
    plot = generator.generate_plot(mock_module, mock_area, mock_locations, concept)
    
    # Validate
    errors = generator.validate_plot(plot, mock_locations)
    if errors:
        print("\nValidation errors:")
        for error in errors:
            print(f"  - {error}")
    else:
        print("\nValidation successful!")
        
        # Save
        generator.save_plot(plot)
        
        # Display summary
        print("\nPlot Summary:")
        print(f"Title: {plot['plotTitle']}")
        print(f"Objective: {plot['mainObjective']}")
        print(f"Plot Points: {len(plot.get('plotPoints', []))}")
        
        # Count side quests correctly
        total_side_quests = 0
        for pp in plot.get('plotPoints', []):
            total_side_quests += len(pp.get('sideQuests', []))
        print(f"Side Quests: {total_side_quests}")

if __name__ == "__main__":
    main()