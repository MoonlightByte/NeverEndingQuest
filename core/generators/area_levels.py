# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0

"""The level written on each area of a new adventure: the one a hero can have there (#2577).

The model numbers the areas 1, 2, 3, whatever they pay, and the game called a place too hard for a hero who could
not yet be of that level. This is the last step of a build: the rooms, foes, checks and rewards are finished, and
nothing here changes them. What the game pays by the level of an area goes on by the model's number, which is kept
in the declaration (PAY_LEVELS)."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from core.leveling.tables import xp_threshold
from core.nql import event_xp, quest_xp
from core.nql.event_xp import PAY_LEVELS, PUZZLE_CR
from utils import quest_record
from utils.enhanced_logger import info, warning
from utils.roster_conversion import DECLARATION
from utils.xp import get_xp_for_cr


def _pay(root, module, area_of, declaration):
    """{areaId: the XP of its foes, puzzles and side quests} for one hero. A deed that has two names pays once."""
    paid = dict.fromkeys(area_of.values(), 0)
    for seed in event_xp._subjects(root, module, groups=True).values():
        if seed.kind == "creatures":
            friend, number = seed.entry.get("disposition") in ("friendly", "indifferent"), seed.range[0]
        else:
            friend, number = seed.attitude != "hostile", 1
        if not friend:
            paid[area_of[seed.loc]] += event_xp._price(seed, root) * number
    for puzzle in declaration.get("puzzles") or []:
        if not puzzle.get(quest_xp.LINK):
            paid[area_of[puzzle["locationId"]]] += get_xp_for_cr(PUZZLE_CR[puzzle["xpTier"]])
    rows = quest_record.entries(quest_record.authored_plot(root, module))
    place = {ident: record["location"] for ident, parent, record in rows if parent is None}
    home = {ident: place[parent] for ident, parent, record in rows if parent is not None and not record.get(quest_xp.LINK)}
    for ident, price in quest_xp._prices(root, module, set(home)):
        paid[area_of.get(home[ident], home[ident])] += price
    return paid


def _levels(order, paid, first, last):
    """{areaId: level}: each area by what those before it pay, never outside the levels the adventure is made for."""
    levels, level, xp = {}, first, xp_threshold(first)
    for area in order:
        while level < last and xp >= xp_threshold(level + 1):
            level += 1
        levels[area] = level
        xp += paid[area]
    return levels


def write_area_levels(folder, module, identity_decisions=(), normalization=(), location_declarations=None):
    """Put the levels into the finished files of ``module`` in ``folder``. {areaId: level}, or {} when all stays as it is."""
    from core.generators.module_generator import _write_typed_loot
    from utils.transient_filesystem import ReadOnlySaveStop

    folder = Path(folder)
    try:
        try:
            files = {path: json.loads(path.read_bytes()) for path in sorted((folder / "areas").glob("*.json"))}
        except (OSError, ValueError, RecursionError):
            # The ordinary area pass cannot run. Keep its early exit, but
            # record the copy failure even when no slot can be read safely.
            if location_declarations is not None:
                path = folder / "validation_report.json"
                report = json.loads(path.read_bytes()) if path.exists() else {}
                report["doorAdvisories"] = [dict(code="roomCopyMismatch")]
                _write_typed_loot({path: report}, folder, None)
            raise
        # Both makers reach this pass even if no declaration was published.
        try:
            from core.generators.module_generator import trap_hazards

            notes = list(trap_hazards(folder, files.values()))
        except Exception:
            notes = [dict(code="detectorFailed", detector="trap_hazards")]
        try:
            from core.generators.module_generator import unlinked_appearances

            repeats = list(unlinked_appearances(folder, module, identity_decisions, normalization))
        except Exception:
            repeats = [dict(code="detectorFailed", detector="unlinked_appearances")]
        try:
            from core.generators.module_generator import puzzle_losses

            losses = list(puzzle_losses(folder, location_declarations, normalization))
        except Exception:
            losses = [dict(code="detectorFailed", detector="puzzle_losses")]
        try:
            from core.generators.module_generator import publish_search_finds

            publish_search_finds(folder, module, location_declarations, normalization)
        except ReadOnlySaveStop:
            raise
        except Exception as exc:
            warning(f"MODULE_DECLARATION: optional finds unavailable ({type(exc).__name__})", category="module_creation")
        issues = {}
        if location_declarations is not None:
            try:
                from core.generators.module_generator import publish_door_pairs

                publish_door_pairs(folder, module, issues)
            except ReadOnlySaveStop:
                raise
            except Exception:
                pass  # Unbound slots are reported below even when no answer was available.
        try:
            from core.generators.module_generator import item_discovery

            missing = list(item_discovery(folder))
        except Exception:
            missing = [dict(code="detectorFailed", detector="item_discovery")]
        try:
            from core.generators.module_generator import uncovered_doors

            doors = list(uncovered_doors(folder))
            for door in doors:
                issue = issues.get((door.get("locationId"), door.get("doorIndex")))
                if issue:
                    for reason in issue if isinstance(issue, tuple) else (issue,):
                        if reason not in door["reasons"]:
                            door["reasons"].append(reason)
        except Exception:
            doors = [dict(code="detectorFailed", detector="uncovered_doors")]
        if notes or repeats or losses or missing or doors:
            try:
                path = folder / "validation_report.json"
                report = json.loads(path.read_bytes()) if path.exists() else {}
                if notes:
                    report["trapAdvisories"] = notes
                if repeats:
                    report["npcAdvisories"] = repeats
                if losses:
                    report["puzzleAdvisories"] = losses
                if doors:
                    report["doorAdvisories"] = doors
                if missing:
                    report["itemDiscoveryAdvisories"] = missing
                _write_typed_loot({path: report}, folder, None)
            except ReadOnlySaveStop:
                raise
            except Exception as exc:
                warning(f"AREA LEVELS: advisory report unavailable ({type(exc).__name__})", category="module_creation")

        declaration = json.loads((folder / DECLARATION).read_bytes())
        made_for = {area["areaId"]: area["recommendedLevel"] for area in files.values()}
        if not all(type(level) is int and 1 <= level <= 20 for level in made_for.values()):
            return {}
        area_of = {room["locationId"]: area["areaId"] for area in files.values() for room in area["locations"]}
        with TemporaryDirectory(prefix="neq-levels-") as root:
            shutil.copytree(folder, Path(root) / "modules" / module)
            (Path(root) / "party_tracker.json").write_text("{}", encoding="utf-8")  # the readers of the game want one
            paid = _pay(root, module, area_of, declaration)
            points = quest_record.authored_plot(root, module)["plotPoints"]
        order = dict.fromkeys([*(area_of.get(point["location"], point["location"]) for point in points), *made_for])
        levels = _levels(order, paid, min(made_for.values()), max(made_for.values()))
        if levels == made_for:
            return {}
        changes = {path: dict(area, recommendedLevel=levels[area["areaId"]]) for path, area in files.items()}
        changes[folder / DECLARATION] = {**declaration, PAY_LEVELS: made_for}
        _write_typed_loot(changes, folder, folder / DECLARATION)
        info(f"AREA LEVELS: {module}: {made_for} -> {levels}, by {paid} XP", category="module_creation")
        return levels
    except ReadOnlySaveStop:
        raise
    except Exception as exc:  # a finished adventure is worth more than its labels
        warning(f"AREA LEVELS: those of {module} stay as they were written ({type(exc).__name__}: {exc})", category="module_creation")
        return {}
