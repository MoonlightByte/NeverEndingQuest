# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""A request-only reminder for a possible new attempt at a settled skill check."""

from dataclasses import dataclass

from core.ai import srd_reference, srd_spell_effect_rules
from core.effects import clock, features
from core.effects.model import normalize_modifier, validate_effect
from core.managers import checks_state, combat_state, effects_state, rest_manager
from core.managers.check_hazards import place_of
from core.nql import checks, stats
from utils.capture.live_provider_call import game_epoch
from utils.module_path_manager import character_sheet_path
from utils.state_transaction import _load_json_strict


def _here(party):
    place = place_of(party)
    if not place or party["worldConditions"].get("activeCombatEncounter") != "":
        return None
    members = party["partyMembers"]
    if (not isinstance(members, list) or len(members) != 1
            or not isinstance(members[0], str) or not members[0].strip()):
        return None
    world = party["worldConditions"]
    # The clock reader defaults absent date fields for startup. A hint needs the actual date.
    if (type(world.get("day")) is not int or type(world.get("year")) is not int
            or world.get("month") not in clock.MONTHS
            or not isinstance(world.get("time"), str) or not world["time"].strip()):
        return None
    try:
        day = clock.scalar_from_calendar(world) // clock.SECONDS_PER_DAY
    except clock.GameTimeError:
        return None
    visit = game_epoch(), day, rest_manager.REST_BOUNDARY, combat_state.FIGHT_BOUNDARY
    return visit, members[0], place


@dataclass(frozen=True)
class Miss:
    here: tuple
    stat: str


def advance(previous, party, roll, has_results):
    """Owned by one game loop. Never infer a miss from a save, a hidden
    roll, or the history. Return (memory for next input, usable this input)."""
    here = _here(party)
    if not here:
        return None, None
    if previous and previous.here != here:
        previous = None
    settled = roll.get("settlement")
    if settled is None:
        if has_results or roll.get("settled") or roll.get("pending"):
            return None, None
        return previous, previous
    _, hero, place = here
    entry, score = settled.entry, settled.score
    if (roll["kind"] != "check" or roll["settled"] is not True or not has_results
            or type(settled.result_number) is not int or settled.result_number < 1
            or score.ok is not True or score.success is not False
            or score.character != hero or entry["characterName"] != hero
            or type(score.dc) is not int or score.dc < 1 or type(entry["dc"]) is not int
            or entry["dc"] != score.dc or type(score.total) is not int or score.total >= score.dc
            or score.stat != entry["stat"] or score.stat not in checks.STATS
            or not score.stat.startswith("skill:") or score.added
            or ("askedFrom" in entry and entry["askedFrom"]["place"] != list(place))):
        return None, None
    miss = Miss(here, score.stat)
    # A retry consumes the reminder even if the second roll also missed.
    return (None if previous == miss else miss), None


def matching_update(miss, party, actions):
    """Select the unique change on the retry roller's sheet, or none.
    Called under the same optional boundary as the reminder itself."""
    from updates.update_character_info import fuzzy_match_character_name

    if (not isinstance(miss, Miss) or not miss.here or miss.here != _here(party)
            or miss.stat not in checks.STATS or not miss.stat.startswith("skill:")):
        return None
    _, hero, _ = miss.here
    updates, rolls = [], []
    for index, action in enumerate(actions):
        kind = action["action"]
        if kind not in ("updateCharacterInfo", "rollCheck"):
            continue
        params = action["parameters"]
        name = params.get("characterName")
        if not isinstance(name, str) or not name.strip():
            return None
        if fuzzy_match_character_name(name, party) != hero:
            continue
        if kind == "updateCharacterInfo":
            updates.append(index)
        elif checks.stat_id(params.get("stat")) == miss.stat:
            dc = params.get("dc")
            if (params.get("roller", "player") != "player" or "hazardId" in params
                    or dc is not None and (type(dc) is not int or dc <= 0)
                    or params.get("mode") not in (None, "normal") + checks.MODES):
                return None
            rolls.append(index)
    if len(updates) == len(rolls) == 1 and updates[0] < rolls[0]:
        return actions[updates[0]]
    return None


def _remaining(pool):
    count, limit = pool["current"], pool["max"]
    if type(count) is not int or type(limit) is not int or not 0 <= count <= limit:
        raise ValueError
    return count


def _available(sheet, key, level):
    """The sheet's own at-will list, prepared slots or an exact tracked grant."""
    casting = sheet["spellcasting"]
    sources = sheet.get("classFeatures", []) + sheet.get("feats", [])
    grants = [(source, grant) for source in sources if isinstance(source, dict)
              for grant in source.get("grantedSpells", []) if grant["spell"] == key]
    if grants:
        (source, grant), = grants
        resource = grant["resource"]
        if (not isinstance(resource, str) or not resource.strip() or source["name"] != resource
                or sum(isinstance(s, dict) and s.get("name") == resource for s in sources) != 1):
            return False
        if _remaining(source["usage"]):
            return True
    if level == 0:
        return not grants
    levels = {"level%d" % n: n for n in range(1, 10)}
    available = [levels[k] for k, pool in casting["spellSlots"].items() if _remaining(pool)]
    return any(n >= level for n in available)


def _can_help(sheet, stat):
    casting = sheet.get("spellcasting")
    if not casting or stats.concentration_blocked(sheet):
        return False
    # Check this caster's ability to start a new effect. An existing concentration
    # record can be replaced and does not by itself forbid the cast.
    effects = sheet["temporaryEffects"]
    if (not isinstance(effects, list) or any(validate_effect(effect) for effect in effects)
            or not isinstance(sheet["classFeatures"], list)
            or any(not isinstance(row, dict) or not row["name"].strip() for row in sheet["classFeatures"])
            or features.forbids_concentration(sheet)):
        return False
    known = casting.get("spells", {}).get("cantrips", [])
    prepared = casting.get("preparedSpells", [])
    if not isinstance(known, list) or not isinstance(prepared, list):
        return False
    index = srd_reference.load_srd_reference_index()
    rules = srd_spell_effect_rules.load_spell_effect_rules()["rules"]
    for listed in known + prepared:
        if not isinstance(listed, str) or not listed.strip():
            return False
        key = index.resolve_key(listed)
        rule = rules.get(key)
        if not rule or rule.get("choice") != "skill" or "chosenSkillDie" not in rule:
            continue
        spell = index.entries[key]
        level = spell["level"]
        if (type(level) is not int or not 0 <= level <= 9 or spell["name"] != rule["name"]
                or listed not in (known if level == 0 else prepared)):
            continue
        # Validate the optional fact against the same modifier form the engine scores.
        die = rule["chosenSkillDie"]
        if not isinstance(die, str) or not die.startswith("1d"):
            continue
        normalize_modifier({"stat": "abilityCheck.skill." + stat.split(":")[1], "die": die})
        if _available(sheet, key, level):
            return True
    return False


def note(miss, party):
    """Read fresh payment evidence once for both roles. Exceptions are handled
    by the caller's optional-note boundary, never by the roll or cast path."""
    if miss.here != _here(party) or not effects_state.campaign_effects_migrated():
        return None
    state = _load_json_strict(checks_state.CHECKS_STATE_PATH)
    if (type(state["schemaVersion"]) is not int or state["schemaVersion"] != 1
            or state["pending"] != [] or state["results"] != [] or state["delivered"] is not None
            or state.get("pendingRest") is not None):
        return None
    _, hero, _ = miss.here
    if not isinstance(party["partyNPCs"], list):
        return None
    names = [hero] + [row["name"] for row in party["partyNPCs"]]
    if not all(name.strip() for name in names) or len({name.casefold() for name in names}) != len(names):
        return None
    for name in names:
        sheet = _load_json_strict(character_sheet_path(name))
        gaps = []
        states = stats.state_names(sheet, gaps)
        if (sheet["name"] != name or type(sheet["hitPoints"]) is not int or sheet["hitPoints"] <= 0
                or sheet.get("status") != "alive" or not isinstance(sheet.get("condition_affected"), list)
                or not isinstance(sheet.get("condition"), str) or not sheet["condition"].strip()
                or gaps or "unconscious" in states):
            if name == hero:
                return None
            continue
        if _can_help(sheet, miss.stat):
            skill = miss.stat.split(":")[1].title()
            return (
                f"Engine note: The player's earlier {skill} check here failed and is settled. "
                "A party member has help available for a chosen skill. "
                "If the player asks to retry now with this help, record the cast, chosen skill and die in one "
                "private updateCharacterInfo whose characterName is the character who will roll, naming the caster "
                "in the change (this is not a bonus on rollCheck), then issue the player's "
                "rollCheck in the same reply without roller, bonus or updateTime. "
                "Invite the roll and give no outcome. The engine adds the die itself."
            )
    return None
