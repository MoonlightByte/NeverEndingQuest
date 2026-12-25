# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
# This software is subject to the terms of the Fair Source License.

"""
NeverEndingQuest Core Engine - Module Builder
Copyright (c) 2024 MoonlightByte
Licensed under Fair Source License 1.0

This software is free for non-commercial and educational use.
Commercial competing use is prohibited for 2 years from release.
See LICENSE file for full terms.
"""

#!/usr/bin/env python3
"""
Master Module Builder
Orchestrates the generation of a complete 5th edition module by calling generators in the proper sequence.
"""

import json
import os
import re
import shutil
import sys
import time
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from typing import Callable, Dict, List, Any, Optional
from dataclasses import dataclass
from datetime import datetime

# Add parent directories to Python path for imports when run directly
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

# Import all generators - handle both direct execution and module import
try:
    # Try relative imports first (when imported as module)
    from .module_generator import ModuleGenerator, get_location_prefix, registered_location_prefixes
    from .plot_generator import PlotGenerator
    from .location_generator import LocationGenerator
    from .area_generator import AreaGenerator, AreaConfig
except ImportError:
    # Fall back to absolute imports (when run directly)
    from core.generators.module_generator import ModuleGenerator, get_location_prefix, registered_location_prefixes
    from core.generators.plot_generator import PlotGenerator
    from core.generators.location_generator import LocationGenerator
    from core.generators.area_generator import AreaGenerator, AreaConfig

from utils.module_context import ModuleContext
from utils.enhanced_logger import debug, info, warning, error, set_script_name, file_only
from utils.npc_reconciler import NpcReconciler
from utils.file_operations import safe_write_json
from utils.path_transaction_lock import path_transaction_lock
from utils.capture.multi_model_capture import capture_and_fanout, register_callsite
from core.ai.module_creation_contract import (
    GAME_MODULE_POLICY,
    MODULE_ADVENTURE_TYPES,
    MODULE_SPEC_FIELDS,
    ModuleCreationBusyError,
    ModuleCreationCancelledError,
    ModuleCreationContractError,
    ModuleCreationFailedError,
    ModuleCreationPolicy,
    ModuleCreationRecoveryRequiredError,
    ModuleCreationSpec,
    extract_typed_module_overrides,
    get_module_creation_policy,
)
register_callsite("T028", "core/generators/module_builder.py", 919)
register_callsite("T029", "core/generators/module_builder.py", 1217)
register_callsite("T030", "core/generators/module_builder.py", 1906)
register_callsite("T104", "core/generators/module_builder.py", 2160)

# Set script name for logging
set_script_name("module_builder")


_AUTH_ERROR_TYPE_NAMES = {"AuthenticationError", "PermissionDeniedError"}
_STORY_FIRST_MODEL_FALLBACK_FAILURES = frozenset(
    {
        "empty_response",
        "duplicate_json_key",
        "malformed_json",
        "schema",
        "semantic",
        "capacity",
        "provider",
        "timeout",
    }
)
STORY_FIRST_MODEL_FALLBACK_MESSAGE = (
    "The selected model could not complete the advanced story-first format after "
    "3 attempts. This is a model-format limitation, so NeverEndingQuest is "
    "adjusting to a compatible generation process and will continue creating "
    "your adventure."
)
_STORY_FIRST_PROVIDER_FALLBACK_MESSAGE = (
    "The selected model provider does not support the advanced story-first "
    "format. NeverEndingQuest is adjusting to a compatible generation process "
    "and will continue creating your adventure."
)


# #2011: attempts per call at the builder's own sites; build_attempt_bound
# reads them with the generators' (never restating a number).
T030_ATTEMPTS = 3
AREA_PLOT_ATTEMPTS = 2
T028_ATTEMPTS = 2
T029_ATTEMPTS = 1
T104_ATTEMPTS = 1
# Why an in-game build ended early (in memory and the debug log only; "bar"
# is reserved for the turn bar).
BUILD_END_REASONS = ("content", "contract", "ceiling", "connection", "bar")
_STORY_FIRST_SINGLE_STAGES = (
    "outline", "area_binding", "plot_derivation", "npc_repair", "candidate_hardening",
)


def build_attempt_bound(arm, num_areas, locations_per_area, creatures=0):
    """#2011: the most model calls an in-game build may make: every planned
    call times the attempts its site allows, plus the advisory reserve, so
    T104 and T123 are sent even when every other attempt was used. ``arm`` is
    "legacy", "story_first" or "fallback" (the legacy build after story-first:
    T030 and the reserve are already counted)."""
    import config
    from core.generators import area_generator, location_generator
    from core.generators import module_declaration, module_generator
    from core.generators import module_stitcher, plot_generator
    from core.generators.story_first.settings import STAGE_POLICIES
    from utils import npc_reconciler
    from utils.capture.live_provider_call import _REQUIRED_RESERVE

    locations = location_generator.T026_ATTEMPTS + location_generator.T026_SCHEMA_FALLBACK_ATTEMPTS + (
        locations_per_area
        * len(location_generator.t025_repair_fields())
        * location_generator.T025_ATTEMPTS
    )
    common = (
        _REQUIRED_RESERVE
        + T030_ATTEMPTS
        + module_stitcher.T032_ATTEMPTS
        + module_stitcher.T033_ATTEMPTS
        + module_declaration.T123_ATTEMPTS
        + 1  # The optional creator casting check, shared across both arms.
    )
    if arm == "story_first":
        return (
            common
            + sum(STAGE_POLICIES[name].max_attempts for name in _STORY_FIRST_SINGLE_STAGES)
            + num_areas * locations
            + creatures * STAGE_POLICIES["creature_compile"].max_attempts
        )
    plot = AREA_PLOT_ATTEMPTS * (
        len(plot_generator.T036_FIELDS) * plot_generator.T036_ATTEMPTS
        + plot_generator.T037_ATTEMPTS
    )
    legacy = (
        common
        + len(module_generator.T031_FIELDS) * module_generator.T031_ATTEMPTS
        + T028_ATTEMPTS
        + npc_reconciler.T088_ATTEMPTS
        + (T104_ATTEMPTS if getattr(config, "ENABLE_NPC_COHERENCE_REPAIR", True) else 0)
        + num_areas * (
            area_generator.T022_ATTEMPTS
            + area_generator.T023_ATTEMPTS
            + locations
            + T029_ATTEMPTS
            + plot
        )
    )
    if arm == "fallback":
        return legacy - T030_ATTEMPTS - _REQUIRED_RESERVE - 1
    return legacy


def _bound_build_scope():
    """#2011: the in-game build's own provider scope, when one is bound."""
    from utils.capture.live_provider_call import BuildProviderScope, get_live_provider_scope

    scope = get_live_provider_scope()
    return scope if isinstance(scope, BuildProviderScope) else None


def _build_end_cause(exc):
    """#2011: the cause a failed build carries out: BuildCeilingReached when
    its scope ended at its bound (story-first wraps a stage's failure), else
    the failure itself."""
    from utils.capture.live_provider_call import _build_ceiling_error

    scope = _bound_build_scope()
    if scope is not None and scope.end_reason == "ceiling":
        return _build_ceiling_error(scope)
    return exc


def _add_creature_bound(creatures):
    """#2011: the story-first creature stage's calls join the build's bound
    once the pipeline knows how many creatures it compiles."""
    scope = _bound_build_scope()
    if scope is not None:
        from core.generators.story_first.settings import STAGE_POLICIES

        scope.add_bound(creatures * STAGE_POLICIES["creature_compile"].max_attempts)


def _raise_if_build_stopped():
    """Raise BuildConnectionStopped when this armed build gave up (#1981 PR C);
    BuildCeilingReached when its scope ended at its bound (#2011);
    LiveProviderSuperseded when an in-game build's turn was superseded (#2014)."""
    from utils.capture.live_provider_call import (
        raise_if_build_ceiling,
        raise_if_build_superseded,
    )
    from utils.openai_usage_tracker import build_connection_state
    from utils.provider_errors import BuildConnectionStopped

    state = build_connection_state()
    if state is not None and state.stopped_class is not None:
        raise BuildConnectionStopped(state.stopped_class, state.provider)
    raise_if_build_ceiling()
    raise_if_build_superseded()


def _publication_step(prepare_candidate, builder_holder):
    """The one publication step every entry path runs on its hidden candidate,
    before the commit rename (utils/module_publish.publish_module_atomic).

    Order matters: ids are normalized first (the caller's prepare_candidate,
    i.e. the stitcher, when one is supplied), then the module declaration is
    written. The stitcher re-prefix is positional and rewrites only the files
    it knows, so a declaration written before it would keep stale ids. The
    returned value is prepare_candidate's registry bytes, unchanged (None when
    there is no prepare_candidate, as before: no registry write).

    A content check (T033) that gives no answer costs no finished adventure:
    it is published without a registry entry (``builder_holder["check_later"]``),
    so its way stays shut until the start of the game has asked again.
    """
    def step(candidate_path, final_name):
        # #1981 PR C: no module is published after a connection give-up in
        # this build, whatever its fallbacks produced; checked before the
        # publication calls and again after them (T032, T033 and the
        # "integration deferred" path run inside prepare_candidate).
        _raise_if_build_stopped()
        registry_bytes = None
        builder_holder["check_later"] = False
        builder = builder_holder.get("builder")
        casting = getattr(builder, "creator_casting", None)
        boss_occurrence = getattr(builder, "_boss_occurrence", None)
        location_declarations = getattr(builder, "_location_declarations", {})
        normalization = []
        if prepare_candidate is not None:
            from core.generators.module_stitcher import CHECK_PENDING, ModuleStitcher, _ModuleCheckUnavailable
            from utils.openai_usage_tracker import provisional_module_request

            try:
                with provisional_module_request():
                    if ((casting is not None or boss_occurrence is not None or location_declarations) and getattr(prepare_candidate, "__func__", None)
                            is ModuleStitcher.build_publication_registry_bytes):
                        registry_bytes = prepare_candidate(candidate_path, final_name, normalization=normalization)
                    else:
                        normalization = None
                        registry_bytes = prepare_candidate(candidate_path, final_name)
            except _ModuleCheckUnavailable as exc:
                warning(f"MODULE_CREATION: {final_name} is installed but not joined: {exc}; the next start asks again",
                        category="module_creation")
                builder_holder["check_later"] = True
                (Path(candidate_path) / CHECK_PENDING).touch()
        _raise_if_build_stopped()
        if boss_occurrence is not None:
            builder._boss_normalization = normalization
        if location_declarations:
            builder._location_declaration_normalization = normalization
        if builder is not None and builder.emit_module_declaration():
            from core.generators.module_declaration import load_declared_world, reach_check
            from core.generators.quest_writer import publish_quests

            # The deeds that plan_quests found, by the final ids; the checks below see them.
            publish_quests(builder, candidate_path, final_name, normalization)

            verdict = None
            if casting is not None:
                kwargs = {"revalidate_boss": builder._set_boss_declaration} if boss_occurrence is not None else {}
                if location_declarations:
                    kwargs["revalidate_locations"] = builder._set_location_declarations
                verdict = casting.emit(candidate_path, final_name, normalization, **kwargs)
            if verdict is None:
                # The optional variant never replaced the ordinary declaration.
                # Use normal recovery if the ordinary declaration is also refused.
                verdict = load_declared_world(candidate_path, final_name)
                verdict.update(reach_check(candidate_path, final_name))
            else:
                verdict.update(reach_check(candidate_path, final_name, bounded=True))
                from core.nql.apply import _check_stop as check_engine_stop

                check_engine_stop()
                _raise_if_build_stopped()
            builder.record_engine_verdict(verdict)
            if boss_occurrence is not None:
                builder._warn_published_boss_floor()
        if builder is not None:
            builder.report_undeclared_repeats(candidate_path)

        from core.validation.module_hazards import read_hazards

        _, hazard_diagnostics = read_hazards(Path(candidate_path))
        for diagnostic in hazard_diagnostics:
            warning(f"MODULE_DECLARATION: {final_name}: {diagnostic}; hazard unavailable",
                    category="module_creation")
        if normalization:
            # Last: the steps above compare the texts with what the model wrote.
            prepare_candidate.__self__.rename_ids_in_texts(candidate_path, normalization)
        from core.generators.area_levels import write_area_levels

        write_area_levels(candidate_path, final_name)  # everything else is finished, and stays as it is
        return registry_bytes

    return step


def _run_managed_module_build(
    *,
    requested_name,
    story_first_candidate,
    compatible_candidate,
    prepare_registry_fn,
    use_story_first,
    progress_callback,
    on_fallback=None,
):
    """Build a module into a hidden temp workspace and atomically publish it.

    Runs story-first once, then safely dials down to the compatible generator on
    a bounded set of model-format exhaustion errors. Each attempt gets a FRESH
    reserved temp workspace; an ordinary build failure removes its workspace
    best-effort and NEVER touches ``modules/<name>``. A hard process crash can
    leave only a hidden workspace, which keeps its name reserved (the next
    build of that name gets a value suffix). A failed build is a failed action,
    not a broken or corrupted game (fail-forward). Local durability,
    authentication, cancellation, and interruption failures deliberately
    bypass this fallback.

    module_refresh_lock is held only to reserve the name and to publish, not
    while the attempt generates (issue #708), so Save, Load and travel do not
    wait for a build's model calls.
    """
    from utils.module_publish import (
        discard_reservation,
        publish_reserved,
        reserve_build_workspace,
    )
    from utils.module_refresh_lock import module_refresh_lock

    def run(candidate):
        # Reserve: short, and before anything is spent, so a lock that stays
        # busy still refuses, as before.
        with module_refresh_lock() as acquired:
            if not acquired:
                raise ModuleCreationBusyError(
                    "Module creation is busy; no game state was changed. "
                    "Please retry shortly."
                )
            reservation = reserve_build_workspace(
                requested_name, modules_dir="modules"
            )
            # #2052 J3c: an in-game build's record names each attempt's
            # workspace (still under module refresh; fail-forward).
            from utils import build_record

            in_game_build = build_record.current_in_game_build_id()
            if in_game_build:
                build_record.note_workspace(in_game_build, reservation.build_id)
        try:
            # Generate without the lock, into the private workspace.
            candidate(reservation.candidate_path, reservation.module_name)
            # Publish: the registry preparation, the occupancy guard, the
            # rename and the registry write stay serialized. The build is
            # already paid for, so a busy lock is waited for, never refused.
            with _build_refresh_wait(_progress_wait_reporter(progress_callback)):
                return publish_reserved(
                    reservation,
                    prepare_registry_fn=prepare_registry_fn,
                    stop_check=_publish_stop_check(),
                )
        except BaseException:
            discard_reservation(reservation)
            raise

    def _build_and_publish():
        if not use_story_first:
            return run(compatible_candidate)

        fallback_message = None
        try:
            return run(story_first_candidate)
        except BaseException as exc:
            from core.generators.story_first.pipeline import StoryFirstPipelineError
            from core.generators.story_first.settings import (
                StoryFirstProviderUnsupportedError,
            )

            if isinstance(exc, StoryFirstProviderUnsupportedError):
                fallback_message = _STORY_FIRST_PROVIDER_FALLBACK_MESSAGE
            elif isinstance(exc, StoryFirstPipelineError) and (
                exc.failure_class in _STORY_FIRST_MODEL_FALLBACK_FAILURES
            ):
                fallback_message = STORY_FIRST_MODEL_FALLBACK_MESSAGE
            else:
                raise

        warning(
            "Story-first generation reached a bounded model limitation; "
            "continuing with the compatible generator.",
            category="module_generation",
        )
        if progress_callback:
            progress_callback(
                {
                    "stage": 6,
                    "total_stages": 9,
                    "stage_name": "Adjusting generator",
                    "percentage": 66,
                    "message": fallback_message,
                }
            )
        if on_fallback is not None:
            on_fallback()
        return run(compatible_candidate)

    # SHARED orchestration boundary. Every build entry point (in-game, toolkit,
    # headless, interactive) funnels through here, and run() takes
    # module_refresh_lock itself around the reserve and the publish (the
    # publish helpers only ASSERT ownership). Reentrant: a caller that still
    # holds the lock nests safely, but then generates under it.
    return _build_and_publish()


def _publish_stop_check():
    """#204: the build's own stop hook, read once here (the build's thread):
    the toolkit's Cancel (web_interface and module_builder_web set it to
    raise on Cancel). The in-game job clears it and a headless build sets
    none, so for them there is nothing to call (None)."""
    from core.nql.apply import engine_stop_check

    return engine_stop_check.get()


_BUILD_REFRESH_WAIT_LINE = (
    "Waiting for other game work to finish before continuing your module "
    "(%d seconds)."
)


def _build_refresh_wait(on_wait=None):
    """Hold module refresh inside a build that has already spent model calls.

    Waits instead of refusing (issue #708): a Save, a departure or another
    build's publish can hold the lock for a while, and dropping a paid build
    for that would waste it. ``on_wait(line)`` passes the waiting line to the
    build's progress callback; that callback raising (an operator cancel)
    ends the wait.
    """
    from functools import partial

    from core.managers.status_manager import status_manager
    from utils.capture.live_provider_call import get_module_build_wait_scope
    from utils.module_refresh_lock import wait_for_module_refresh
    from utils.openai_usage_tracker import get_module_build_usage_context

    status_emit = None
    if get_module_build_usage_context() is not None and get_module_build_wait_scope() is None:
        # #2015: a detached build's wait line, withheld across a restart handoff.
        status_emit = partial(status_manager.update_status, toolkit_wait=True)

    return wait_for_module_refresh(
        lambda seconds: _BUILD_REFRESH_WAIT_LINE % seconds,
        on_wait=on_wait,
        scope_lookup=get_module_build_wait_scope,
        status_emit=status_emit,
    )


def _progress_wait_reporter(progress_callback):
    """``on_wait`` for a build's web-shaped progress callback."""
    if not progress_callback:
        return None

    def on_wait(line):
        progress_callback(
            {
                "stage": 8,
                "total_stages": 9,
                "stage_name": "Waiting",
                "percentage": 88,
                "message": line,
            }
        )

    return on_wait


def _is_auth_error(exc):
    """True when a provider call failed over credentials rather than transport.

    Credential failures never succeed on retry, so they are reported straight
    away with an actionable message instead of being retried or collapsed into
    a generic failure (issue #132).
    """
    original = getattr(exc, "original_error", None) or exc
    if type(original).__name__ in _AUTH_ERROR_TYPE_NAMES:
        return True
    status = getattr(original, "status_code", None)
    if status in (401, 403):
        return True
    text = str(original).lower()
    return any(
        marker in text
        for marker in (
            "invalid_api_key",
            "incorrect api key",
            "invalid api key",
            "no api key",
            "missing api key",
            "unauthorized",
        )
    )


def _project_locations_into_context(context, area_id: str, locations) -> None:
    """Mirror accepted classic locations into the internal module context."""
    for location in locations or []:
        if not isinstance(location, dict):
            continue
        location_id = location.get("locationId")
        location_name = location.get("name")
        if not location_id or not location_name:
            continue

        context.add_location(location_id, location_name, area_id)
        connections = []
        for value in list(location.get("connectivity", []) or []) + list(
            location.get("areaConnectivityId", []) or []
        ):
            if isinstance(value, str) and value and value not in connections:
                connections.append(value)
        context.locations[location_id]["connections"] = connections

        for npc in location.get("npcs", []) or []:
            if not isinstance(npc, dict) or not npc.get("name"):
                continue
            canonical_name = context.add_npc(
                npc["name"],
                area_id,
                location_id,
                description=npc.get("description", ""),
            )
            if canonical_name not in context.locations[location_id]["npcs"]:
                context.locations[location_id]["npcs"].append(canonical_name)


def _useful_string(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be useful text")
    return value.strip()


# D-COST-5 F2: the one definition of T028's fields. The validator and the
# strict request schema both read these, so they cannot drift.
# #1478: the opening conditions ride on T028 but never fail its contract; a
# missing or empty value is read as absent (_opening_conditions).
# #1982: T028 writes only the plot's text. Code numbers the plot points and
# side quests, links them and keeps their typed completion
# (ModuleBuilder._numbered_plot), so T028 gets the ids and returns text by id.
_T028_OPENING_FIELDS = ("openingWeather", "openingPoliticalClimate")
_T028_ROOT_FIELDS = ("plotTitle", "mainObjective", "plotPoints") + _T028_OPENING_FIELDS
_T028_PLOT_POINT_FIELDS = ("id", "title", "description")


def _t028_schema(point_ids: List[str]) -> Dict[str, Any]:
    """T028's reply schema: the plot's text, by the given plot point ids."""
    def obj(fields, props):
        assert tuple(props) == fields
        return {"type": "object", "properties": props,
                "required": list(fields), "additionalProperties": False}

    text = {"type": "string"}
    plot_point = obj(_T028_PLOT_POINT_FIELDS, {
        "id": {"type": "string", "enum": list(point_ids)}, "title": text, "description": text,
    })
    return obj(_T028_ROOT_FIELDS, {
        "plotTitle": text, "mainObjective": text,
        "plotPoints": {"type": "array", "items": plot_point},
        "openingWeather": text, "openingPoliticalClimate": text,
    })


def _validate_t028_text(value: Any, point_ids: List[str]) -> Dict[str, Any]:
    """Validate T028's text before it is merged onto the numbered plot: every
    given plot point id once, in the given order, with useful text."""
    root_fields = set(_T028_ROOT_FIELDS) - set(_T028_OPENING_FIELDS)
    if not isinstance(value, dict) or not (
        root_fields <= set(value) <= set(_T028_ROOT_FIELDS)
    ):
        raise ValueError("T028 requires plotTitle, mainObjective and plotPoints")
    _useful_string(value["plotTitle"], "plotTitle")
    _useful_string(value["mainObjective"], "mainObjective")
    plot_points = value["plotPoints"]
    if not isinstance(plot_points, list):
        raise ValueError("T028 plotPoints must be an array")
    actual = [pp.get("id") if isinstance(pp, dict) else None for pp in plot_points]
    if actual != list(point_ids):
        missing = [ident for ident in point_ids if ident not in actual]
        raise ValueError(
            "T028 must return every given plot point id once, in the given order "
            f"({', '.join(point_ids)}); missing: {', '.join(missing) or 'none'}"
        )
    for pp in plot_points:
        if set(pp) != set(_T028_PLOT_POINT_FIELDS):
            raise ValueError(f"T028 {pp['id']} must have exactly id, title and description")
        _useful_string(pp["title"], f"{pp['id']}.title")
        _useful_string(pp["description"], f"{pp['id']}.description")
    return value


def _opening_conditions(value: Any) -> Optional[Dict[str, str]]:
    """T028's opening weather and political climate when both are useful text;
    otherwise None (never raises), and the first run asks T093 (#1478)."""
    if not isinstance(value, dict):
        return None
    weather = value.get("openingWeather")
    climate = value.get("openingPoliticalClimate")
    if not all(isinstance(item, str) and item.strip() for item in (weather, climate)):
        return None
    return {"weather": weather.strip(), "politicalClimate": climate.strip()}


def _validate_plot_hook_updates(value, area_data, valid_plot_ids):
    """Validate T029's exact location and plot references before merging.

    The plot points and side quests a location's hooks use come back typed in
    referencedIds and are checked against the ids the rules engine declares
    for this module (utils/quest_record.declare); the hook text is never
    scanned for ids (keyword program GEN-5)."""
    if not isinstance(value, dict) or set(value) != {"plotHookUpdates"}:
        raise ValueError("T029 requires exactly plotHookUpdates")
    updates = value["plotHookUpdates"]
    if not isinstance(updates, list):
        raise ValueError("T029 plotHookUpdates must be an array")
    valid_locations = {
        location.get("locationId")
        for location in area_data.get("locations", [])
        if isinstance(location, dict) and location.get("locationId")
    }
    seen = set()
    for update in updates:
        if not isinstance(update, dict) or set(update) != {
            "locationId", "plotHooks", "referencedIds"
        }:
            raise ValueError(
                "T029 update requires exactly locationId, plotHooks and referencedIds"
            )
        location_id = update["locationId"]
        if location_id not in valid_locations or location_id in seen:
            raise ValueError("T029 update has an unknown or duplicate locationId")
        seen.add(location_id)
        hooks = update["plotHooks"]
        if not isinstance(hooks, list) or not hooks or not all(
            isinstance(hook, str) and hook.strip() for hook in hooks
        ):
            raise ValueError("T029 plotHooks must contain useful strings")
        referenced = update["referencedIds"]
        if not isinstance(referenced, list) or not all(
            isinstance(ident, str) for ident in referenced
        ):
            raise ValueError("T029 referencedIds must be an array of IDs")
        unknown = set(referenced) - set(valid_plot_ids)
        if unknown:
            raise ValueError(f"T029 references unknown plot IDs: {sorted(unknown)}")
    return updates


@dataclass
class BuilderConfig:
    """Configuration for the module building process"""
    module_name: str = ""
    num_areas: int = 3
    locations_per_area: int = 15
    output_directory: str = "./modules"
    verbose: bool = True

class ModuleBuilder:
    """Orchestrates the complete module generation process"""
    
    def __init__(self, config: BuilderConfig):
        self.config = config
        self.module_data = {}
        self.areas_data = {}
        self.locations_data = {}
        self.plots_data = {}
        # The unified module plot (T028) once built. Cross-area connection
        # finalization reads its plot-ordered area sequence so the physical
        # route matches the story, instead of alphabetical area-ID order.
        self.unified_plot = None
        # T028's opening weather and political climate (#1478), set only when
        # both are useful text; the party tracker falls back to "Clear" / "".
        self.opening_conditions = None
        self.context = ModuleContext()
        self.progress_callback = None  # For progress reporting
        self.per_area_locations = None  # For custom locations per area
        # Location ID prefixes already given to this build's areas, so a later
        # area never repeats an earlier one's prefix (#612).
        self._assigned_location_prefixes = set()
        # T104's validated identity decisions (Step 7.5), held by position so
        # they survive publication id normalization; the module declaration
        # is written from them after the stitcher re-prefix.
        self.npc_identity_decisions = []
        # The main antagonist's one place, (areaId, locationId), chosen once by
        # Step 2.5 (D-MECH-30). Builder state only: never saved.
        self.antagonist_place = None
        self.quest_plan = None  # quest_writer.plan_quests' answer, until publication writes it
        self._boss_occurrence = None
        self._boss_finale = None
        self._location_declarations = {}
        self._location_declaration_normalization = ()
        # The (scope, status sink) this build's advisory calls (T104, T123)
        # bind, set by the build's entry (#204); unset, the builder owns its
        # scope and logs its status (_provider_binding).
        self.provider_binding = None
        # How create_party_tracker chose the start: "entry" (the story's typed
        # entry ids) or "first-location" (the first location of the first area).
        self.party_start_source = None
        
        # Initialize generators
        self.module_gen = ModuleGenerator()
        self.plot_gen = PlotGenerator()
        self.location_gen = LocationGenerator()
        self.area_gen = AreaGenerator()
        
        # Directory ownership belongs to the atomic publisher (production) or
        # to the explicit low-level caller. Construction must never create a
        # discoverable public module path as a side effect.
    
    def log(self, message: str):
        """Log messages if verbose mode is enabled"""
        if self.config.verbose:
            timestamp = datetime.now().strftime("%H:%M:%S")
            print(f"DEBUG: [Module Generator] [{timestamp}] {message}")

    def _provider_binding(self):
        """The (scope, status sink) for this build's advisory calls (#204): the
        entry's, else a scope this build owns -- never a player's turn, its
        Load or its status line -- with its status in the build log."""
        if self.provider_binding is None:
            from utils.capture.live_provider_call import LiveTurnScope

            self.provider_binding = (LiveTurnScope(), self.log)
        return self.provider_binding
    
    def _atomic_save_json(self, relative_filename: str, data: Dict[str, Any]) -> bool:
        """Atomic JSON write to self.config.output_directory/<relative_filename>.

        Argument order is intentionally (filename, data) to mirror the legacy
        save_json(data, filename) signature swap and minimize per-callsite
        cognitive load when migrating callers. The underlying
        utils.file_operations.safe_write_json takes (filepath, data).
        """
        filepath = os.path.join(self.config.output_directory, relative_filename)
        result = safe_write_json(filepath, data)
        if not result:
            raise OSError(f"Could not save generated module file: {relative_filename}")
        self.log(f"Saved: {relative_filename}")
        return True

    def record_engine_verdict(self, verdict) -> None:
        """Record the build-time engine load's verdict (load_declared_world) as
        validation_report.json's `engine` object, in the candidate before the
        commit rename. A record, never a gate: a failure here is logged and the
        module publishes."""
        from utils.file_operations import safe_read_json

        try:
            path = os.path.join(self.config.output_directory, "validation_report.json")
            report = safe_read_json(path)
            if not isinstance(report, dict) or not isinstance(verdict, dict):
                return
            report["engine"] = verdict
            # No .bak beside it: the candidate is published as it stands.
            if not safe_write_json(path, report, create_backup=False):
                raise OSError("could not save validation_report.json")
        except Exception as exc:
            warning(f"MODULE_DECLARATION: engine verdict not recorded ({exc})", category="module_creation")

    # Classifications whose occurrences are one being (owner ruling Q3).
    ONE_BEING = ("same_mobile_person", "deliberate_attitude_change")

    def report_undeclared_repeats(self, module_path) -> None:
        """#2150 (D-MECH-34), report only: after the module declaration, one
        build log line per exact NPC name written at two or more places that
        no declared being joins (each such place is its own person in play).
        Changes nothing and never raises."""
        try:
            from utils import roster_conversion

            path = os.fspath(module_path)
            module = os.path.basename(path.rstrip(os.sep))
            game = roster_conversion.Game(path, [module], paths={module: path}, tracker={})
            for name, held, loose in roster_conversion.undeclared_repeats(game, module):
                self.log(f"NPC repeats: '{name}' is written at {len(held)} places ({', '.join(held)}); "
                         f"not joined by a declared being: {', '.join(loose)}")
        except Exception as exc:
            self.log(f"NPC repeats: report skipped ({exc})")

    def _published_boss_seed(self, declaration):
        """Prove the selected occurrence survived normalization and declaration."""
        from core.generators.combat_finale import STORY_FIRST_ROSTERS, surviving_choice
        from utils import roster_conversion

        occurrence = getattr(self, "_boss_occurrence", None)
        normalization = getattr(self, "_boss_normalization", ())
        if occurrence is None or normalization is None:
            return None, ()
        area_id, location_id = occurrence["areaId"], occurrence["locationId"]
        for mapping in normalization:
            area_id = mapping.get(area_id, area_id)
            location_id = mapping.get(location_id, location_id)
        out = self.config.output_directory
        module = self.config.module_name
        try:
            game = roster_conversion.Game(out, [module], paths={module: out}, tracker={},
                                          declarations={module: declaration})
            actual_area, location = game.masters[module][location_id]
            mapped = dict(occurrence, areaId=area_id, locationId=location_id)
            if actual_area != area_id or not surviving_choice(mapped, area_id, location, STORY_FIRST_ROSTERS):
                return None, ()
            entry = location[occurrence["roster"]][occurrence["index"]]
            seeds = [seed for seed in roster_conversion.seeds(game, []) if seed.loc == location_id]
        except (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError):
            return None, ()
        expected = f"occ:{module}/{location_id}/{occurrence['suffix']}"
        kind = "person" if occurrence["roster"] == "npcs" else "creatures"
        boss = next((seed for seed in seeds if seed.id == expected and seed.entry is entry and seed.kind == kind), None)
        return boss, seeds

    def _set_boss_declaration(self, declaration):
        boss, _ = self._published_boss_seed(declaration)
        declaration.pop("bossEncounters", None)
        declaration.pop("bossPersonCR", None)
        if boss is not None:
            marker = {"locationId": boss.loc, "occupant": boss.id.rsplit("/", 1)[-1]}
            declaration["bossEncounters"] = [marker]
            rating = self._boss_occurrence["targetCR"]
            if boss.kind == "person" and rating is not None:
                declaration["bossPersonCR"] = dict(marker, challengeRating=rating)

    def _warn_published_boss_floor(self):
        from core.combat.invocation import InvocationSupersededError
        from utils.capture.live_provider_call import LiveProviderSuperseded
        from utils.file_operations import safe_read_json
        from utils.provider_errors import BuildCeilingReached, BuildConnectionStopped
        from utils.transient_filesystem import ReadOnlySaveStop

        try:
            declaration = safe_read_json(os.path.join(self.config.output_directory, "module_declaration.json"))
            if isinstance(declaration, dict) and declaration.get("bossEncounters"):
                boss, seeds = self._published_boss_seed(declaration)
                if boss is not None:
                    self._warn_boss_floor(boss, seeds)
        except (LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop,
                ModuleCreationCancelledError, BuildCeilingReached, BuildConnectionStopped):
            raise
        except Exception as exc:
            self.log(f"Boss budget authoring diagnostic skipped ({type(exc).__name__})")

    def _warn_boss_floor(self, boss, seeds):
        from core.combat import boss_budget
        from utils.file_operations import safe_read_json
        from utils.module_path_manager import ModulePathManager
        from utils.roster_conversion import slug

        def document(path):
            data = safe_read_json(os.fspath(path)) if os.path.isfile(path) else None
            return data if isinstance(data, dict) else {}

        out = Path(self.config.output_directory)
        tracker = document(out / "party_tracker.json")
        if not tracker.get("partyMembers"):
            tracker = document("party_tracker.json")
        people = tracker.get("partyMembers")
        companions = tracker.get("partyNPCs", [])
        module = tracker.get("module")
        people = (people + [row.get("name") if isinstance(row, dict) else None for row in companions]
                  if isinstance(people, list) and isinstance(companions, list) else [])
        levels = []
        seen = set()
        for name in people:
            if not isinstance(name, str) or not name or not isinstance(module, str) or not module:
                levels.append(None)
                continue
            if module.replace(" ", "_") == boss.module:
                path = str(out / "characters" / (slug(name) + ".json"))
            else:
                path = ModulePathManager(module).get_character_path(name)
            if path not in seen:
                seen.add(path)
                levels.append(document(path).get("level"))
        cap = boss_budget.high_budget(levels) if levels else None
        floor = 0
        for seed in seeds:
            if seed.kind == "creatures":
                path = out / "monsters" / (seed.monster_key() + ".json")
                count = seed.range[0] if seed.range else None
            elif seed.id == boss.id or seed.attitude == "hostile":
                path = out / "characters" / (slug(seed.name) + ".json")
                count = 1
            else:
                continue
            xp = boss_budget.creature_xp(document(path))
            if xp is None or count is None:
                floor = None
                break
            floor += xp * count
        reason = ("unpriced" if cap is None or floor is None
                  else "floor_over_budget" if floor > cap else None)
        if reason:
            boss_budget.log_record(
                "BOSS_BUDGET_AUTHORING", module=boss.module, locationId=boss.loc, bossOccupantId=boss.id,
                referenceLevels=levels, tier="high", capXp=cap, floorXp=floor,
                floorExcessXp=max(floor - cap, 0) if cap is not None and floor is not None else None,
                reason=reason,
            )

    def _set_location_declarations(self, declaration, *, write_declaration=False):
        from core.generators.module_generator import publish_location_declarations

        if write_declaration:
            # A rollback ends typed publication for this candidate, including a later
            # call to emit the base declaration after its plain fallback.
            write_declaration = not getattr(self, "_typed_loot_publication_attempted", False)
            self._typed_loot_publication_attempted = True
        return publish_location_declarations(
            self.config.output_directory, self.config.module_name, declaration,
            self._location_declarations, self._location_declaration_normalization,
            write_declaration=write_declaration,
        )

    def declared_facts(self, out) -> Dict[str, Any]:
        """What the build knows of the module in ``out`` for its declaration, by the ids of
        its files: the beings T104 typed as one figure, the start and the gateways. No call."""
        from utils.file_operations import safe_read_json
        from utils.roster_conversion import slug

        areas = {}
        for path in sorted(Path(out, "areas").glob("*.json")):
            if path.name.endswith("_BU.json"):
                continue
            area = safe_read_json(os.fspath(path))
            if isinstance(area, dict) and isinstance(area.get("areaId"), str):
                areas[area["areaId"]] = area
        location_ids = {
            loc.get("locationId")
            for area in areas.values()
            for loc in area.get("locations") or []
            if isinstance(loc, dict) and loc.get("locationId")
        }
        context = safe_read_json(os.path.join(out, "module_context.json")) or {}
        people = list((context.get("npcs") or {}).values())

        beings = []
        for decision in self.npc_identity_decisions:
            if decision.get("classification") not in self.ONE_BEING:
                continue
            resolved = []
            for occ in decision["occurrences"]:
                locations = (areas.get(occ["areaId"]) or {}).get("locations") or []
                if occ["locationIndex"] >= len(locations):
                    break
                location = locations[occ["locationIndex"]]
                named = [n for n in location.get("npcs") or []
                         if isinstance(n, dict) and (n.get("name") or "").strip() == occ["name"]]
                if len(named) != 1:
                    break
                resolved.append(dict(occ, locationId=location.get("locationId")))
            primary = [o for o in resolved
                       if o["occurrenceId"] == decision.get("primaryOccurrenceId")]
            if len(resolved) != len(decision["occurrences"]) or len(primary) != 1:
                self.log("Module declaration: identity decision not resolved "
                         "after normalization; its NPCs derive as before")
                continue
            name = primary[0]["name"]
            entries = [p for p in people if isinstance(p, dict) and (
                p.get("name") == name or name in (p.get("aliases") or []))]
            aliases, seen = [], {slug(name)}
            for alias in (entries[0].get("aliases") or []) if len(entries) == 1 else []:
                if isinstance(alias, str) and alias.strip() and slug(alias) not in seen:
                    seen.add(slug(alias))
                    aliases.append(alias.strip())
            beings.append({
                "name": name,
                "home": primary[0]["locationId"],
                "appearances": [o["locationId"] for o in resolved],
                "aliases": aliases,
                "identity": decision["classification"],
            })

        start = None
        tracker = safe_read_json(os.path.join(out, "party_tracker.json")) or {}
        conditions = tracker.get("worldConditions") or {}
        area_id, location_id = conditions.get("currentAreaId"), conditions.get("currentLocationId")
        area_locations = {loc.get("locationId")
                          for loc in (areas.get(area_id) or {}).get("locations") or []}
        if self.party_start_source and location_id in area_locations:
            start = {"areaId": area_id, "locationId": location_id,
                     "source": self.party_start_source}
        else:
            self.log("Module declaration: party start not resolved; none declared")

        gateways = []
        for area in areas.values():
            for loc in area.get("locations") or []:
                for target in loc.get("areaConnectivityId") or []:
                    if loc.get("locationId") in location_ids and target in location_ids:
                        gateways.append({"from": loc["locationId"], "to": target})
                    else:
                        self.log(f"Module declaration: gateway {loc.get('locationId')} -> "
                                 f"{target} names an unknown location; left out")
        return {
            "format": "neq-module-declaration",
            "version": 1,
            "module": self.config.module_name,
            "beings": beings,
            "start": start,
            "gateways": gateways,
        }

    def emit_module_declaration(self) -> bool:
        """Write module_declaration.json: the typed facts the build already holds
        and the roster world would otherwise rebuild from the area files.

        Runs on the candidate AFTER publication id normalization: the stitcher
        re-prefix rewrites only the files it knows, by position, so anything
        written before it would keep the old ids. Every id is a bare
        module-relative id ("G04", never "loc:<Module>/G04"), so a later
        re-prefix that rewrites the module's ids by exact value rewrites these.
        Declares one entry per being T104 typed as one figure across areas, the
        party start with how it was chosen, the location-level cross-area
        links, and each link's time (`routes`, one T123 call; left out when the
        call fails). Nothing is read from prose by code. An entry that does not resolve
        against the written files is left out and logged; the module then
        derives it as before. Never raises, except a stop (the build's turn
        superseded, or the save gone read-only), which ends the build before
        publication (#204): on any other failure no file is written and the
        module derives as before.
        """
        from core.combat.invocation import InvocationSupersededError
        from utils.capture.live_provider_call import LiveProviderSuperseded
        from utils.transient_filesystem import ReadOnlySaveStop

        try:
            out = self.config.output_directory
            declaration = self.declared_facts(out)
            # N5: each link's time, typed by one T123 call over the final ids;
            # none (the travel time table) when the call fails.
            from core.generators.module_declaration import type_routes
            routes = type_routes(out, self.config.module_name, self._provider_binding())
            if routes:
                declaration["routes"] = routes
            # #2052 J3c (owner D-MODGEN-JOB-6, option A): an in-game build
            # stamps its build id into the candidate's declaration, before the
            # publish rename, so a live module either carries it or does not
            # exist. Every reader picks its own keys and ignores this one.
            from utils.build_record import current_in_game_build_id

            stamp = current_in_game_build_id()
            if stamp:
                declaration["buildId"] = stamp
            self._set_boss_declaration(declaration)
            if self._set_location_declarations(declaration, write_declaration=True):
                return True
            return self._atomic_save_json("module_declaration.json", declaration)
        except (LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop):
            # A stop ends the build before publication (#204).
            raise
        except Exception as exc:
            self.log(f"Module declaration not written (non-fatal; the module derives "
                     f"as before): {exc}")
            return False

    def create_context_header(self, party_members: List[str]) -> str:
        """Create a context header to prepend to all generator prompts"""
        header = """
CRITICAL CONTEXT INFORMATION:
===========================
"""
        if party_members:
            header += f"""PARTY MEMBERS (Heroes who will PLAY this adventure): {', '.join(party_members)}
- These are the PLAYER CHARACTERS, not NPCs
- Do NOT create NPCs with these names
- They are the protagonists traveling TO your locations

"""
        header += """LOCATION CONTEXT:
- The party is CURRENTLY elsewhere (not in your module)
- Create a NEW location they will TRAVEL TO
- This should be a completely different place from their current location
- Give it a unique name and identity

MODULE INDEPENDENCE RULES:
1. This module represents a NEW DESTINATION
2. Party members listed above are PLAYERS, not NPCs
3. Create all-new locations, not variations of existing ones
4. Never reuse character names from the party as NPCs
===========================

"""
        return header
    
    def build_module(self, initial_concept: str):
        """Build a complete module from an initial concept"""
        from core.ai.api_client import ProviderCallError

        self.log("Starting module build process...")
        self.log(f"Initial concept: {initial_concept}")
        
        try:
            # Report progress if callback available
            if self.progress_callback:
                self.progress_callback('initializing', 'Getting party members...')
            
            # Get existing characters for context
            existing_characters = self.get_party_members()
            self.context_header = self.create_context_header(existing_characters)
            
            # Report progress
            if self.progress_callback:
                self.progress_callback('base_structure', 'Creating directory structure...')
            
            # Create required directory structure first
            self.create_module_directories()
            
            # Initialize context
            self.context.module_name = self.config.module_name.replace("_", " ")
            self.context.module_id = self.config.module_name
            
            # Step 1: Generate module overview with context
            self.log("Step 1: Generating module overview...")
            if self.progress_callback:
                self.progress_callback('base_structure', 'Generating module overview from AI...')
            
            # Add number of areas to the concept so AI generates the right amount
            contextualized_concept = self.context_header + initial_concept
            contextualized_concept += f"\n\nIMPORTANT: Generate exactly {self.config.num_areas} regions in the worldMap array."
            
            self.module_data = self.module_gen.generate_module(contextualized_concept, context=self.context)
        except ProviderCallError:
            raise ModuleCreationFailedError("Module creation failed") from None
        except Exception as e:
            self.log(f"ERROR in build_module: {e}")
            import traceback
            self.log(f"Traceback: {traceback.format_exc()}")
            raise
        
        # Extract NPCs and factions from module data
        self._extract_module_entities()
        
        # Step 2: Generate areas from the world map
        self.log("Step 2: Generating areas...")
        self.generate_areas()
        
        # Step 2.5 (#2150): name the antagonist in the last area's last stub so
        # T026 writes him there; Step 4.7 stays the backstop.
        self.log("Step 2.5: Naming the antagonist in the last stub...")
        self._name_antagonist_in_last_stub()

        # Step 3: Generate locations for each area
        self.log("Step 3: Generating locations for each area...")
        self.generate_locations()
        
        # Step 4: Generate plots for each area
        self.log("Step 4: Generating plots for each area...")
        self.generate_plots()

        # Step 4.5: Unify plots into module_plot.json
        self.log("Step 4.5: Creating unified module plot...")
        self.unify_plots()

        # Step 4.55: Create cross-area connections in PLOT order (must run after
        # unify_plots so the physical route matches the story, not alphabetical
        # area-ID order). Location-ID prefixing already happened during generation.
        self.log("Step 4.55: Finalizing cross-area connections in plot order...")
        self.finalize_locations_and_connections()

        # Step 4.56: REPORT-ONLY route-agreement check (Item B). Confirms the
        # physical cross-area links agree with the plot route at code-owned
        # gateway endpoints (+ parallel-array/reciprocity/coverage). Never gates
        # the build yet; escalation to fail-loud is deferred until it runs clean
        # on real linear/hub/branch/revisit/dial-down builds.
        try:
            from core.generators.story_first.validators import (
                validate_plot_route_agreement,
            )
            route_findings = validate_plot_route_agreement(
                self.areas_data, self.unified_plot or {}
            )
            if route_findings:
                self.log(
                    f"Step 4.56: Route-agreement check: {len(route_findings)} "
                    "finding(s) (report-only, non-gating):"
                )
                for finding in route_findings:
                    self.log(f"  - {finding}")
            else:
                self.log(
                    "Step 4.56: Route-agreement check: OK "
                    "(physical route matches plot)"
                )
        except Exception as route_exc:
            self.log(f"Step 4.56: Route-agreement check skipped (non-fatal): {route_exc}")

        # Step 4.57: REPORT-ONLY NPC cross-area coherence advisory (Item E,
        # deterministic part). Surfaces same-name NPCs recurring across areas and
        # DIVERGENT attitudes among their appearances. Never gates -- role lives
        # in prose and is not code-decidable; the agentic reconciliation pass
        # (deferred, see issue) owns the semantic decision.
        try:
            from core.generators.story_first.validators import (
                npc_cross_area_coherence_findings,
            )
            npc_findings = npc_cross_area_coherence_findings(self.areas_data)
            if npc_findings:
                self.log(
                    f"Step 4.57: NPC coherence advisory: {len(npc_findings)} "
                    "finding(s) (report-only, non-gating):"
                )
                for finding in npc_findings:
                    self.log(f"  - {finding}")
            else:
                self.log(
                    "Step 4.57: NPC coherence advisory: OK "
                    "(no cross-area same-name NPC divergence)"
                )
        except Exception as npc_exc:
            self.log(f"Step 4.57: NPC coherence advisory skipped (non-fatal): {npc_exc}")

        # Step 4.6: Update area plot hooks to reference unified plot
        self.log("Step 4.6: Updating area plot hooks...")
        self.update_area_plot_hooks()
        
        # Step 4.7: Inject the antagonist into the climactic location
        self.log("Step 4.7: Mandating antagonist placement...")
        self._inject_antagonist_into_climactic_location()
        
        # Step 5: Generate initial party tracker, starting at the story's
        # typed opening place when it resolves (#1478)
        self.log("Step 5: Creating party tracker...")
        self.create_party_tracker(*self._typed_plot_entry())
        
        # Step 6: Create module summary
        self.log("Step 6: Creating module summary...")
        # B6: the summary is a cosmetic human-readable doc and reads many nested
        # fields (module_data/areas_data). A KeyError here -- after all areas, plots
        # and the party tracker are already generated and saved -- would propagate to
        # the cleanup wrapper and DELETE the finished module over a non-critical file.
        # Never let summary generation abort the build.
        try:
            self.create_module_summary()
        except Exception as e:
            warning(f"Module summary generation failed (non-fatal): {e}",
                    category="module_generation")
        
        # Steps 6.5-7 share one context transaction. This publishes the
        # builder's in-memory context before T088, reloads T088's committed
        # result, and prevents the later validation save from restoring the
        # stale pre-reconciliation object.
        self._reconcile_and_validate_context()
        
        # Step 8: Create _BU.json backup files for reset functionality
        self.log("Step 8: Creating _BU.json backup files...")
        self.create_bu_backups()
        
        self.log("Module generation complete!")
        self.log(f"Output saved to: {self.config.output_directory}")

    def _build_story_first_module(self, initial_concept: str, seed, provider: str):
        """Build the dev-flagged path without invoking legacy content stages."""
        from core.generators.story_first.contracts import mutable_copy
        from core.generators.story_first.compatibility import (
            context_npc_name,
            expected_context_projection,
            project_overview,
        )
        from core.generators.story_first.execution import production_completion_gateway
        from core.generators.story_first.pipeline import StoryFirstPipeline
        from core.generators.story_first.settings import (
            GOLD_PRIOR_BLOCKLIST,
            gold_model_config,
        )
        from core.generators.story_first.compilers import safe_filename, the_height

        stage_names = (
            "outline",
            "area_binding",
            "plot_derivation",
            "npc_repair",
            "candidate_hardening",
            "creature_compile",
        )
        # Resolve provider support before creating any candidate content. In
        # particular, the not-yet-supported LM Studio path must be side-effect free.
        stage_model_configs = {
            stage: gold_model_config(provider, stage) for stage in stage_names
        }

        self.log("Starting story-first module build process...")
        if self.progress_callback:
            self.progress_callback("initializing", "Preparing story-first workspace...")
        self.context_header = self.create_context_header(
            list(seed.campaign_context.get("partyNames", ()))
        )
        if self._is_resumable_story_first_workspace():
            self.log("Resuming the exact retained story-first workspace...")
        else:
            self.create_module_directories()
        self.context.module_name = self.config.module_name.replace("_", " ")
        self.context.module_id = self.config.module_name

        schema_names = {
            "map": "map_schema.json",
            "plot": "plot_schema.json",
            "location": "loca_schema.json",
            "locationfile": "locationfile_schema.json",
            "monster": "mon_schema.json",
        }
        schemas = {}
        for key, filename in schema_names.items():
            with open(os.path.join("schemas", filename), encoding="utf-8") as handle:
                schemas[key] = json.load(handle)
        pipeline = StoryFirstPipeline(
            candidate_dir=Path(self.config.output_directory),
            provider=provider,
            stage_model_configs=stage_model_configs,
            schemas=schemas,
            blocklist=GOLD_PRIOR_BLOCKLIST,
            gateway=production_completion_gateway,
            before_creatures=_add_creature_bound,
        )

        if self.progress_callback:
            self.progress_callback(
                "base_structure", "Authoring accepted story outline..."
            )
        accepted_outline = pipeline.accept_outline(seed)
        if self.progress_callback:
            self.progress_callback(
                "base_structure", "Projecting compatible module overview..."
            )
        self.module_data = mutable_copy(project_overview(accepted_outline.value, seed))

        if self.progress_callback:
            self.progress_callback(
                "areas", "Compiling accepted story into game files..."
            )
        result = pipeline.run(seed)
        areas = mutable_copy(result.areas)
        maps = mutable_copy(result.maps)
        plot = mutable_copy(result.plot)
        monsters = mutable_copy(result.monsters)
        self._boss_occurrence = mutable_copy(result.finale_choice)
        self._location_declarations = mutable_copy(result.location_declarations)
        if len(areas) != len(maps):
            raise ValueError("story-first area/map cardinality mismatch")

        self.areas_data = {area["areaId"]: area for area in areas}
        self.locations_data = {
            area["areaId"]: {"locations": area["locations"]} for area in areas
        }
        location_to_area = {}
        for area, area_map in zip(areas, maps):
            area_id = area["areaId"]
            if not self._atomic_save_json(f"areas/{area_id}.json", area):
                raise OSError(f"Could not save story-first area {area_id}")
            if not self._atomic_save_json(f"map_{area_id}.json", area_map):
                raise OSError(f"Could not save story-first map {area_id}")
            self.context.add_area(area_id, area["areaName"], area.get("areaType", ""))
            for location in area["locations"]:
                location_id = location["locationId"]
                location_to_area[location_id] = area_id
                self.context.add_location(location_id, location["name"], area_id)
                self.context.locations[location_id]["connections"] = list(
                    location.get("connectivity", [])
                ) + list(location.get("areaConnectivityId", []))
                for npc in location.get("npcs", []):
                    self.context.add_npc(
                        npc["name"],
                        area_id,
                        location_id,
                        description=npc.get("description", ""),
                    )
                    canonical_name = context_npc_name(self.context, npc["name"])
                    if (
                        canonical_name
                        not in self.context.locations[location_id]["npcs"]
                    ):
                        self.context.locations[location_id]["npcs"].append(
                            canonical_name
                        )

        if not self._atomic_save_json("module_plot.json", plot):
            raise OSError("Could not save the story-first module plot")
        self.plots_data = {
            area_id: {
                "plotTitle": plot["plotTitle"],
                "mainObjective": plot["mainObjective"],
                "plotPoints": [],
            }
            for area_id in self.areas_data
        }
        for point in plot["plotPoints"]:
            area_id = location_to_area[point["location"]]
            self.plots_data[area_id]["plotPoints"].append(point)
            self.context.add_plot_point(point["id"], area_id, point["location"])

        for monster in monsters:
            if not self._atomic_save_json(
                f"monsters/{safe_filename(monster['name'])}.json", monster
            ):
                raise OSError(f"Could not save story-first monster {monster['name']}")

        entry = mutable_copy(result.entry)
        # The outline's opening conditions, as T028's on the classic path (#1481).
        self.opening_conditions = _opening_conditions(mutable_copy(result.outline))
        self.create_party_tracker(
            start_area_id=entry["entryAreaId"],
            start_location_id=entry["entryLocationId"],
        )
        # Once the rooms stand, no late step ends the build without an adventure (#2577).
        try:
            self.create_module_summary(
                story_first_data={
                    "outline": mutable_copy(result.outline),
                    "plot": plot,
                    "areas": areas,
                    "monsters": monsters,
                    "entry": entry,
                }
            )
        except Exception as exc:
            warning(f"Module summary generation failed (non-fatal): {exc}",
                    category="module_generation")
        expected_context = expected_context_projection(
            module_name=self.config.module_name.replace("_", " "),
            module_id=self.config.module_name,
            areas=areas,
            plot=plot,
        )
        height = the_height(result.outline["beats"])
        lair = {f"PP{index:03d}" for index, beat in enumerate(result.outline["beats"], 1) if beat["id"] == height}
        self._reconcile_and_validate_context(
            expected_context=expected_context,
            villain=(result.outline["opposition"]["name"],
                     next((point["location"] for point in plot["plotPoints"] if point["id"] in lair), None)),
        )
        self.create_bu_backups()
        try:
            pipeline.cleanup_workspace()
        except (OSError, ValueError) as exc:
            warning(f"Story-first work folder was not cleared (non-fatal): {exc}",
                    category="module_generation")
        self.log("Story-first module generation complete!")
        self.log(f"Output saved to: {self.config.output_directory}")
    
    def _name_antagonist_in_last_stub(self):
        """#2150 (D-MECH-27, D-MECH-30): before T026, choose the antagonist's one
        place, the last stub of the last area in build order, record it as
        ``antagonist_place``, and put his typed name into that stub, with his
        role from Step 1's typed fields (D-MECH-31, ``_antagonist_role``). T026
        then writes him there (location contract item 3): where he is and what
        makes him act are the model's. Step 4.7 adds a row
        only at this place, and only if T026 left him out."""
        main_plot = (self.module_data or {}).get("mainPlot")
        antagonist_name = main_plot.get("antagonistName") if isinstance(main_plot, dict) else None
        if not isinstance(antagonist_name, str) or not antagonist_name.strip():
            return
        if not self.areas_data:
            return
        last_area_id = list(self.areas_data)[-1]
        stubs = self.areas_data[last_area_id].get("locations")
        if not isinstance(stubs, list) or not stubs or not isinstance(stubs[-1], dict):
            return
        self.antagonist_place = (last_area_id, stubs[-1].get("locationId"))
        npcs = stubs[-1].setdefault("npcs", [])
        if not isinstance(npcs, list):
            return
        if any(isinstance(npc, dict) and npc.get("name") == antagonist_name for npc in npcs):
            return
        npcs.append(self._antagonist_role({"name": antagonist_name}))
        self.log(f"  - Antagonist '{antagonist_name}' named in stub "
                 f"{last_area_id}:{stubs[-1].get('locationId')}")

    def _antagonist_role(self, entry):
        """#2150 (D-MECH-31): the villain's role, from Step 1's typed fields
        only: the npc disposition "hostile", and mainPlot.antagonist (Step 1's
        own line about him, byte for byte) as the description when it is a
        non-empty string. No prose is written here."""
        entry["disposition"] = "hostile"
        main_plot = (self.module_data or {}).get("mainPlot")
        antagonist = main_plot.get("antagonist") if isinstance(main_plot, dict) else None
        if isinstance(antagonist, str) and antagonist.strip():
            entry["description"] = antagonist
        return entry

    def _antagonist_fallback(self, places):
        """#2150 (D-MECH-32 fix): Step 4.7's rule, the one copy that Step 4.7
        and the T037 occupant check both call. ``places`` is (area id,
        location) pairs in build order. Returns (name, holders, target): name
        is mainPlot.antagonistName, or None when there is none; holders are
        the "area:location" places whose npcs hold that exact name; target is
        the location at the recorded place (``antagonist_place``, area id and
        location id), given only when Step 4.7 adds his row there: a name, no
        holder, a recorded place, and that place among ``places``."""
        main_plot = (self.module_data or {}).get("mainPlot")
        name = main_plot.get("antagonistName") if isinstance(main_plot, dict) else None
        if not name:
            return None, [], None
        holders = [f"{area_id}:{location.get('locationId')}" for area_id, location in places
                   if isinstance(location, dict)
                   and any(isinstance(npc, dict) and npc.get("name") == name for npc in location.get("npcs") or [])]
        target = None
        if not holders and self.antagonist_place:
            target = next((location for area_id, location in places
                           if isinstance(location, dict)
                           and (area_id, location.get("locationId")) == tuple(self.antagonist_place)), None)
        return name, holders, target

    def _inject_antagonist_into_climactic_location(self):
        """#2150 (D-MECH-30): the main antagonist has one place, chosen once by
        Step 2.5. When any location holds him by exact name, nothing is added
        and the places are logged. Only when T026 left him out is the one-line
        row added, at Step 2.5's place. The plot does not choose the place.
        """
        self.log("Injecting main antagonist into climactic location...")

        # 1-2. The worker's typed name, and every place that already holds him,
        # in build order (_antagonist_fallback: the one rule the T037 check reads too)
        from utils.file_operations import safe_read_json
        places, area_docs = [], {}
        for area_id in self.areas_data:
            area = safe_read_json(os.path.join(self.config.output_directory, "areas", f"{area_id}.json")) or {}
            area_docs[area_id] = area
            places += [(area_id, location) for location in area.get("locations") or []]
        antagonist_name, holders, climactic_location = self._antagonist_fallback(places)
        if not antagonist_name:
            self.log("  - WARNING: No antagonist name found in module data. Skipping injection.")
            return
        if holders:
            chosen = ":".join(str(part) for part in self.antagonist_place) if self.antagonist_place else None
            if chosen and chosen not in holders:
                # Counted in live builds (review-2150-creator r1): T026 wrote him, but not at his place.
                self.log(f"  - WARNING: Antagonist '{antagonist_name}' is not at the place chosen for him "
                         f"({chosen}); present in {', '.join(holders)}. Nothing added.")
            else:
                self.log(f"  - INFO: Antagonist '{antagonist_name}' already present in {', '.join(holders)}.")
            return

        # 3. T026 left him out: Step 2.5's place
        if not self.antagonist_place:
            self.log("  - WARNING: No place was chosen for the antagonist. Skipping injection.")
            return
        climactic_area_id, climactic_location_id = self.antagonist_place
        area_file_path = os.path.join(self.config.output_directory, "areas", f"{climactic_area_id}.json")
        area_data = area_docs.get(climactic_area_id)
        if not area_data:
            self.log(f"  - WARNING: Could not read area file {area_file_path}.")
            return
        if climactic_location is None:
            self.log(f"  - WARNING: Location {climactic_area_id}:{climactic_location_id} not found.")
            return

        # 4. Create and inject the antagonist NPC
        antagonist_npc_entry = self._antagonist_role({
            "name": antagonist_name,
            "description": f"The main antagonist of the story, {antagonist_name}.",
            "attitude": "hostile"
        })
        
        from core.generators.combat_finale import LEGACY_ROSTERS, capture_choice, surviving_choice

        fallback_choice = surviving_choice(
            getattr(self, "_boss_finale", None), climactic_area_id, climactic_location, LEGACY_ROSTERS
        )
        climactic_location.setdefault("npcs", []).append(antagonist_npc_entry)
        
        # 5. Save the updated area file (check the atomic-write result -- issue #128:
        #    do not report SUCCESS if the write failed and the antagonist was not persisted)
        if not safe_write_json(area_file_path, area_data):
            self.log(f"  - ERROR: Failed to persist antagonist injection for {climactic_area_id}:{climactic_location_id}.")
            return
        if fallback_choice is not None and fallback_choice["roster"] == "step47":
            self._boss_occurrence = capture_choice(
                climactic_area_id, climactic_location,
                {"roster": "npcs", "index": len(climactic_location["npcs"]) - 1,
                 "targetCR": fallback_choice["targetCR"]},
                LEGACY_ROSTERS,
            )
        self.log(f"  - SUCCESS: Mandated placement of '{antagonist_name}' in {climactic_area_id}:{climactic_location_id}.")

    def generate_areas(self):
        """Generate detailed area files from the module world map"""
        world_map = self.module_data.get("worldMap", [])
        
        self.log(f"Starting area generation for {self.config.num_areas} areas")
        self.log(f"Default locations per area: {self.config.locations_per_area}")
        if self.per_area_locations:
            self.log(f"Custom per_area_locations provided: {self.per_area_locations}")
        else:
            self.log(f"No custom per_area_locations - using defaults")
        
        for i, region in enumerate(world_map[:self.config.num_areas]):
            # B6: guard against AI-omitted keys in a world_map region. Any missing
            # key here would raise KeyError, propagate to ai_driven_module_creation()'s
            # cleanup wrapper, and DELETE the entire build. The worker already uses
            # this region.get() pattern (module_generator.py:719). Deterministic
            # fallbacks let generation proceed; the stitcher schema gate still flags
            # genuinely broken areas.
            region_name = region.get("regionName") or f"Area {i+1}"
            area_id = region.get("mapId") or f"AREA{i+1:02d}"
            danger_level = region.get("dangerLevel", "Medium")
            recommended_level = region.get("recommendedLevel", 1)

            # The worker's region carries the model-authored area type
            area_type = region["areaType"]
            
            # Use custom per-area locations if provided, otherwise use default
            if self.per_area_locations and i < len(self.per_area_locations):
                num_locations_for_area = self.per_area_locations[i]
                self.log(f"Using custom locations for area {i+1}: {num_locations_for_area}")
            else:
                num_locations_for_area = self.config.locations_per_area
            
            config = AreaConfig(
                area_type=area_type,
                size="medium" if i == 0 else ["small", "medium", "large"][i % 3],
                complexity="moderate",
                danger_level=danger_level,
                recommended_level=recommended_level,
                num_locations=num_locations_for_area,
                climate=region["climate"],
                terrain=region["terrain"],
            )

            # Add area to context
            self.context.add_area(area_id, region_name, area_type)
            
            # Determine the unique prefix for this area's locations
            prefix = self.get_location_prefix(i)
            
            # Generate area using AreaGenerator
            area_data = self.area_gen.generate_area(
                region_name,
                area_id,
                self.module_data,
                config,
                prefix=prefix
            )
            
            self.areas_data[area_id] = area_data
            self._atomic_save_json(f"areas/{area_id}.json", area_data)

            # Save the map separately
            if "map" in area_data:
                self._atomic_save_json(f"map_{area_id}.json", area_data["map"])
            
            # Context will be updated when locations are generated
            self.context.add_area(area_id, region_name, area_data.get("areaType", area_type))

            self.log(f"Generated area: {region_name} ({area_id})")
    
    def get_party_members(self):
        """The people of the party, as they were when the build started."""
        from utils.build_inputs import build_party_names

        character_names = build_party_names()
        if not character_names:
            self.log("No existing characters detected - module will use generic references")
        return character_names

    def create_module_directories(self):
        """Initialize only the exact output directory assigned by the caller.

        Name allocation and collision handling belong to the atomic publisher
        before this low-level writer runs. This method never redirects output
        to a sibling path and never writes through pre-existing content.
        """
        output_path = self.config.output_directory
        if os.path.lexists(output_path):
            if os.path.islink(output_path) or not os.path.isdir(output_path):
                raise FileExistsError(
                    f"Explicit module output is not an owned directory: {output_path}"
                )
            try:
                existing_entries = os.listdir(output_path)
            except OSError as exc:
                raise FileExistsError(
                    f"Explicit module output cannot be inspected: {output_path}"
                ) from exc
            if existing_entries:
                raise FileExistsError(
                    f"Explicit module output is not empty: {output_path}"
                )
        else:
            os.makedirs(output_path, exist_ok=False)

        required_dirs = ["characters", "monsters", "encounters", "areas"]

        # Add media directories for module-specific assets
        media_dirs = ["media", "media/monsters", "media/npcs", "media/environment"]

        all_dirs = required_dirs + media_dirs

        for dir_name in all_dirs:
            dir_path = os.path.join(self.config.output_directory, dir_name)
            os.makedirs(dir_path, exist_ok=False)
            self.log(f"Created directory: {dir_name}/")
        
        # Create empty .gitkeep files to preserve directory structure
        for dir_name in all_dirs:
            gitkeep_path = os.path.join(self.config.output_directory, dir_name, ".gitkeep")
            if not os.path.exists(gitkeep_path):
                with open(gitkeep_path, 'w') as f:
                    f.write("# Keep this directory in git\n")

    def _is_resumable_story_first_workspace(self) -> bool:
        """Validate the narrow pre-file-emission tree retained by the pipeline."""
        output = Path(self.config.output_directory)
        if not output.is_dir() or output.is_symlink():
            return False
        entries = {entry.name for entry in output.iterdir()}
        if not entries:
            return False
        expected = {
            ".story_first",
            "areas",
            "characters",
            "encounters",
            "media",
            "monsters",
        }
        if entries != expected:
            raise FileExistsError(
                "Retained story-first workspace contains unexpected entries"
            )
        required_directories = (
            ".story_first",
            "areas",
            "characters",
            "encounters",
            "media",
            "media/environment",
            "media/monsters",
            "media/npcs",
            "monsters",
        )
        for relative in required_directories:
            path = output / relative
            if not path.is_dir() or path.is_symlink():
                raise FileExistsError(
                    "Retained story-first workspace directory is unsafe"
                )
        state = output / ".story_first/pipeline_state.json"
        if not state.is_file() or state.is_symlink():
            raise FileExistsError(
                "Retained story-first workspace has no safe pipeline state"
            )
        allowed_entries = {
            "areas": {".gitkeep"},
            "characters": {".gitkeep"},
            "encounters": {".gitkeep"},
            "media": {".gitkeep", "environment", "monsters", "npcs"},
            "media/environment": {".gitkeep"},
            "media/monsters": {".gitkeep"},
            "media/npcs": {".gitkeep"},
            "monsters": {".gitkeep"},
        }
        for relative, allowed in allowed_entries.items():
            directory = output / relative
            unexpected = [
                item.name for item in directory.iterdir() if item.name not in allowed
            ]
            if unexpected:
                raise FileExistsError(
                    "Retained story-first workspace contains emitted game files"
                )
        return True
    
    def generate_area_map(self, area_id: str) -> Dict[str, Any]:
        """Generate a map layout for an area"""
        # For now, create a simple grid map
        # This would be enhanced with the actual map generator
        return {
            "mapId": area_id,
            "mapName": f"Map of {area_id}",
            "totalRooms": self.config.locations_per_area,
            "layout": self.create_simple_layout(self.config.locations_per_area)
        }
    
    def create_simple_layout(self, num_rooms: int) -> List[List[str]]:
        """Create a simple grid layout for demonstration"""
        # This is a placeholder - real implementation would create
        # a proper dungeon layout
        grid_size = int((num_rooms ** 0.5) + 1)
        layout = []
        room_count = 1
        
        for y in range(grid_size):
            row = []
            for x in range(grid_size):
                if room_count <= num_rooms and (x + y) % 2 == 0:
                    row.append(f"R{room_count:02d}")
                    room_count += 1
                else:
                    row.append("   ")
            layout.append(row)
        
        return layout
    
    def generate_locations(self):
        """Generate detailed locations for each area"""
        from core.generators.combat_finale import LEGACY_ROSTERS

        self._boss_occurrence = None
        self._boss_finale = None
        self._location_declarations = {}
        # Get existing character names to avoid conflicts
        existing_characters = self.get_party_members()
        self.log(f"Avoiding character name conflicts with: {', '.join(existing_characters)}")
        
        for area_id, area_data in self.areas_data.items():
            self.log(f"Generating locations for area {area_id}...")
            
            # Get the plot data for this area
            plot_data = self.plots_data.get(area_id, {})
            
            # Generate locations using the LocationGenerator with context.
            finale_area, finale_id = self.antagonist_place or (None, None)
            finale_options = ({"finale_location_id": finale_id, "finale_rosters": LEGACY_ROSTERS}
                              if area_id == finale_area else {})
            location_data = self.location_gen.generate_locations(
                area_data,
                plot_data,
                self.module_data,
                context=self.context,
                excluded_names=existing_characters,
                context_header=self.context_header,
                **finale_options,
            )
            if area_id == finale_area:
                self._boss_finale = location_data.pop("finale_choice", None)
                if self._boss_finale is not None and self._boss_finale["roster"] == "npcs":
                    self._boss_occurrence = self._boss_finale
            
            packets = location_data.pop("location_declarations", None)
            if packets:
                self._location_declarations[area_id] = packets
            # Store locations data
            self.locations_data[area_id] = location_data

            # Classic generation registered NPC appearances but not their
            # containing locations. Mirror the accepted area data into context
            # exactly as the story-first path does.
            _project_locations_into_context(
                self.context, area_id, location_data.get("locations", [])
            )
            
            # Add locations to area data and save complete area file
            area_data["locations"] = location_data["locations"]
            self._atomic_save_json(f"areas/{area_id}.json", area_data)

            self.log(f"Generated {len(location_data['locations'])} locations for {area_id}")
    
    def _drop_unplaced_occupants(self, area_id, plot_data, places):
        """#2150 (D-MECH-32): every completion.resolved item must name an
        occupant id of its place, among all the module's places (the ids
        roster_conversion.occupant_ids gives, which the validator checks and
        the engine seeds). An item that does not is counted, logged with the
        area id and dropped; a block left with no place and no occupant is
        dropped by the #2158 rule, and that entry stays the DM's. The villain's
        recorded place also counts the row Step 4.7 will add there when T026
        left him out everywhere (_antagonist_fallback). No call."""
        from utils.roster_conversion import occupant_ids
        from core.generators.plot_generator import _keep_typed_completions
        occupants = {}
        for _, location in places:
            if isinstance(location, dict) and location.get("locationId"):
                occupants.setdefault(location["locationId"], set()).update(occupant_ids(location))
        # Step 4.7 adds the villain's row at his recorded place after this step
        # exactly when _antagonist_fallback (the same rule) gives a target:
        # that row's id counts as present there.
        name, _, target = self._antagonist_fallback(places)
        if target is not None:
            npcs = target.get("npcs") if isinstance(target.get("npcs"), list) else []
            occupants.setdefault(target.get("locationId"), set()).update(
                occupant_ids({**target, "npcs": npcs + [{"name": name}]}))
        dropped = []
        for point in plot_data.get("plotPoints") or []:
            if not isinstance(point, dict):
                continue
            for record in [point] + [quest for quest in point.get("sideQuests") or [] if isinstance(quest, dict)]:
                block = record.get("completion")
                if not isinstance(block, dict) or not isinstance(block.get("resolved"), list):
                    continue
                kept = []
                for item in block["resolved"]:
                    item_ok = isinstance(item, dict) and item.get("occupant") in occupants.get(item.get("locationId"), ())
                    if item_ok:
                        kept.append(item)
                    else:
                        item = item if isinstance(item, dict) else {}
                        dropped.append(f"{record.get('id', '?')} {item.get('locationId')} {item.get('occupant')}")
                if len(kept) != len(block["resolved"]):
                    if kept:
                        block["resolved"] = kept
                    else:
                        del block["resolved"]
        if not dropped:
            return
        emptied = _keep_typed_completions(plot_data)
        self.log(f"T037: {len(dropped)} occupant(s) not at their place; dropped for {area_id}: "
                 + "; ".join(dropped)
                 + (f"; completion left with no place or occupant, dropped: {', '.join(emptied)}" if emptied else ""))

    def generate_plots(self):
        """Generate plot files for each area"""
        # T037 is area-scoped, but legitimate side-quest links may cross
        # areas. Give generation and validation the same complete ID set.
        module_location_data = {
            "locations": [
                location
                for generated_area in self.locations_data.values()
                for location in (generated_area or {}).get("locations", [])
            ]
        }
        valid_location_ids = sorted(
            {
                str(location.get("locationId") or "").strip()
                for location in module_location_data["locations"]
                if str(location.get("locationId") or "").strip()
            }
        )
        from core.generators.plot_generator import part_of_story

        names = [area["areaName"] for area in self.areas_data.values()]

        for here, area_id in enumerate(self.areas_data):
            self.log(f"Generating plot for area {area_id}...")
            
            area_data = self.areas_data[area_id]
            location_data = self.locations_data[area_id]
            part = part_of_story(names, here, [
                (self.areas_data[done]["areaName"], plot.get("plotPoints") or [])
                for done, plot in self.plots_data.items()])
            
            # Create area-specific context for plot generation
            area_specific_context = f"""
PLOT GENERATION FOR SPECIFIC AREA:
===================================
AREA NAME: {area_data['areaName']}
AREA TYPE: {area_data.get('areaType', 'unknown')}
AREA DESCRIPTION: {area_data.get('areaDescription', '')}
TERRAIN: {area_data.get('terrain', 'unknown')}

IMPORTANT: This plot must be specific to the {area_data['areaName']} area.
The plot title should reference this specific area, not other locations.
Every plotPoints[].location and sideQuests[].involvedLocations value MUST
be one of these exact location IDs: {', '.join(valid_location_ids)}.
The area ID {area_id} is not a location ID and must never be used in those fields.
===================================

{self.context_header}"""

            errors = []
            plot_data = None
            for attempt in range(AREA_PLOT_ATTEMPTS):
                # D-COST-5: the retry is a targeted repair of the previous
                # plot from its validation errors, with typed location IDs.
                repair = (
                    {"previous": plot_data, "errors": errors}
                    if errors and plot_data else None
                )
                try:
                    plot_data = self.plot_gen.generate_plot(
                        self.module_data,
                        area_data,
                        location_data,
                        f"Create a plot specifically for {area_data['areaName']}, a {area_data.get('areaType', 'region')} area",
                        context=self.context,
                        context_header=area_specific_context,
                        valid_location_ids=valid_location_ids,
                        repair=repair,
                        part=part,
                    )
                except ValueError as exc:
                    # An unparseable reply leaves nothing to repair.
                    plot_data = None
                    errors = [str(exc)]
                    self.log(f"Plot generation failed for {area_id} (attempt {attempt + 1}/2): {exc}")
                    continue

                # MP-C2: reject dangling references before they reach disk.
                # One bounded semantic retry repairs ordinary model slips;
                # repeated invalid output still propagates to the existing
                # fail-closed candidate cleanup wrapper.
                errors = self.plot_gen.validate_plot(
                    plot_data, module_location_data
                )
                if not errors:
                    break
                self.log(
                    f"Plot validation failed for {area_id} "
                    f"(attempt {attempt + 1}/2): {'; '.join(errors)}"
                )

            if plot_data is None:
                raise ValueError(f"Plot generation failed for {area_id}: {'; '.join(errors)}")

            if errors:
                # Last resort before discarding a fully generated module:
                # repair dangling references, then re-validate. Only a clean
                # re-validation is accepted (issue #133).
                repairs = self.plot_gen.repair_plot_locations(
                    plot_data, module_location_data
                )
                if repairs:
                    errors = self.plot_gen.validate_plot(
                        plot_data, module_location_data
                    )
                    if not errors:
                        self.log(
                            f"Plot for {area_id} repaired rather than discarded: "
                            + "; ".join(repairs)
                        )

            if errors:
                raise ValueError(
                    f"Plot validation failed for {area_id}: {'; '.join(errors)}"
                )

            self._drop_unplaced_occupants(area_id, plot_data, [
                (place_area, location)
                for place_area, generated_area in self.locations_data.items()
                for location in (generated_area or {}).get("locations", [])])
            self.plots_data[area_id] = plot_data
            # Individual plot files removed - using centralized module_plot.json instead

            # Update context with plot points
            for plot_point in plot_data.get("plotPoints", []):
                self.context.add_plot_point(
                    plot_point["id"],
                    area_id,
                    plot_point.get("location")
                )

            self.log(f"Generated plot for {area_id}")
    
    def _numbered_plot(self) -> Dict[str, Any]:
        """The module's plot from the areas' T037 plots, by code (#1982).

        Areas in build order (``plots_data``), each area's plot points in its
        own order: points are numbered PP001, PP002, ... and side quests SQ001,
        SQ002, ... across the module. Each point's nextPoints are its area's own
        ids, remapped; a point with none, in every area but the last, leads to
        the next area's first point (else the area's last point does). A typed
        ``completion`` is kept as written: it names only place and occupant
        ids, which publication rewrites with every other place reference.
        ``location`` and ``involvedLocations`` are area ids: the area that
        holds the named place, else the plot's own area. Status "not started",
        plotImpact "". The text is T037's until T028's is merged by id."""
        import copy

        area_of = {}
        for area_id, location_data in (self.locations_data or {}).items():
            for loc in (location_data or {}).get("locations") or []:
                if isinstance(loc, dict) and isinstance(loc.get("locationId"), str):
                    area_of.setdefault(loc["locationId"], area_id)

        def areas_for(places, own):
            found = []
            for place in places if isinstance(places, list) else []:
                area = area_of.get(place)
                if area and area not in found:
                    found.append(area)
            return found or [own]

        plot = {
            "plotTitle": self.module_data.get('moduleName', 'Adventure Module'),
            "mainObjective": f"Complete the challenges across {len(self.areas_data)} interconnected areas",
            "plotPoints": [],
            "activeQuests": [],
            "completedQuests": [],
            "failedQuests": [],
            "worldEvents": [],
            "dmNotes": []
        }
        by_area = []
        pp_count = sq_count = 0
        for area_id, plot_data in self.plots_data.items():
            local, points = {}, []
            for pp in (plot_data or {}).get("plotPoints") or []:
                if not isinstance(pp, dict):
                    continue
                pp_count += 1
                new_pp = {
                    "id": f"PP{pp_count:03d}",
                    "title": pp.get("title") or f"Plot Point {pp_count}",
                    "description": pp.get("description", ""),
                    "location": areas_for([pp.get("location")], area_id)[0],
                    "nextPoints": [],
                    "status": "not started",
                    "plotImpact": "",
                    "sideQuests": []
                }
                if isinstance(pp.get("completion"), dict):
                    new_pp["completion"] = copy.deepcopy(pp["completion"])
                if isinstance(pp.get("id"), str):
                    local.setdefault(pp["id"], new_pp["id"])
                for sq in pp.get("sideQuests") or []:
                    if not isinstance(sq, dict):
                        continue
                    sq_count += 1
                    new_sq = {
                        "id": f"SQ{sq_count:03d}",
                        "title": sq.get("title") or f"Side Quest {sq_count}",
                        "description": sq.get("description", ""),
                        "involvedLocations": areas_for(sq.get("involvedLocations"), area_id),
                        "status": "not started",
                        "plotImpact": ""
                    }
                    if isinstance(sq.get("completion"), dict):
                        new_sq["completion"] = copy.deepcopy(sq["completion"])
                    new_pp["sideQuests"].append(new_sq)
                points.append((pp, new_pp))
            for pp, new_pp in points:
                for nxt in pp.get("nextPoints") or []:
                    target = local.get(nxt)
                    if target is None or target == new_pp["id"]:
                        self.log(f"  - WARNING: {area_id} plot point {pp.get('id')} names next point "
                                 f"{nxt}, which is not another point of its area; left out")
                    elif target not in new_pp["nextPoints"]:
                        new_pp["nextPoints"].append(target)
            if points:
                by_area.append([new_pp for _, new_pp in points])
        for index, points in enumerate(by_area[:-1]):
            first_next = by_area[index + 1][0]["id"]
            ends = [pp for pp in points if not pp["nextPoints"]] or [points[-1]]
            for pp in ends:
                pp["nextPoints"].append(first_next)
        plot["plotPoints"] = [pp for points in by_area for pp in points]
        return plot

    def unify_plots(self):
        """The module's plot (module_plot.json). Code builds it from the
        areas' plots (_numbered_plot, #1982), and T028 writes its text: the
        title, the objective and each point's title and description by id,
        with the opening conditions. Without valid text, the numbered plot is
        saved with T037's text."""
        if not self.plots_data:
            self.log("Warning: No plots to unify")
            return

        from core.ai import api_client
        import config

        unified_plot = self._numbered_plot()
        point_ids = [pp["id"] for pp in unified_plot["plotPoints"]]
        if not point_ids:
            self.log("Warning: the area plots have no plot points; no text to write")
            self._create_fallback_unified_plot()
            return
        area_summaries = []
        for area_id, plot_data in self.plots_data.items():
            area_data = self.areas_data[area_id]
            area_summaries.append({
                "area_id": area_id,
                "area_name": area_data["areaName"],
                "area_type": area_data.get("areaType", "unknown"),
                "recommended_level": area_data.get("recommendedLevel", 1),
                "plot_title": plot_data.get("plotTitle", ""),
                "main_objective": plot_data.get("mainObjective", ""),
            })
        plot_points = [
            {"id": pp["id"], "area_name": (self.areas_data.get(pp["location"]) or {}).get("areaName", ""),
             "title": pp["title"], "description": pp["description"]}
            for pp in unified_plot["plotPoints"]
        ]

        prompt = f"""You are an expert 5th edition module designer. Write the text of this module's plot. Its plot points, their order and their links are already set; you write only the words.

MODULE CONTEXT:
- Module Name: {self.module_data.get('moduleName', 'Unknown')}
- Module Description: {self.module_data.get('moduleDescription', '')}
- Total Areas: {len(self.areas_data)}

AREAS:
{json.dumps(area_summaries, indent=2)}

PLOT POINTS, IN ORDER:
{json.dumps(plot_points, indent=2)}

WRITE:
1. plotTitle: one title for the whole module
2. mainObjective: the goal that ties all areas together
3. plotPoints: for every plot point above, in the same order and with the same id, a title and a description; a description may mention the travel from one area to the next where the story crosses it
4. openingWeather and openingPoliticalClimate: the weather and the political mood where PP001 opens, each in one short phrase

RETURN FORMAT:
{{
    "plotTitle": "Title for the entire module",
    "mainObjective": "Goal that spans all areas",
    "plotPoints": [
        {{"id": "PP001", "title": "Plot point title", "description": "Plot point description"}}
    ],
    "openingWeather": "The weather where PP001 opens, in one short phrase",
    "openingPoliticalClimate": "The political mood where PP001 opens, in one short phrase"
}}"""

        try:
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

            # D-COST-5: typed plot point ids under a schema pinned to the
            # contract; LM Studio keeps json_object with the ids in the prompt.
            t028_extra = {k: v for k, v in main_cfg.items() if k != "model"}
            t028_format = {"type": "json_object"}
            t028_schema = _t028_schema(point_ids)
            if MODEL_PROVIDER in ("openai", "legacy", "claude"):
                t028_format = {"type": "json_schema", "json_schema": {
                    "name": "t028_unified_plot", "strict": True, "schema": t028_schema}}
            elif MODEL_PROVIDER == "gemini":
                from model_config import convert_to_gemini_schema
                t028_extra["response_schema"] = convert_to_gemini_schema(
                    t028_schema, preserve_required=True, preserve_constraints=True)

            last_error = None
            last_reply = None
            text = None
            for attempt in range(T028_ATTEMPTS):
                attempt_prompt = prompt
                if last_error is not None:
                    # A targeted repair: the previous reply and its contract
                    # error, not the identical prompt again.
                    attempt_prompt += (
                        "\n\nREPAIR: your previous response failed validation.\n"
                        f"ERROR: {last_error}\nPREVIOUS RESPONSE:\n{last_reply}\n"
                        "Return the complete JSON again, changing only what the error names."
                    )
                response = capture_and_fanout("T028", api_client.create_completion,
                    _request_provider=MODEL_PROVIDER,
                    messages=[
                        {"role": "system", "content": "You are an expert 5th edition module designer specializing in creating coherent, engaging adventure narratives."},
                        {"role": "user", "content": attempt_prompt}
                    ],
                    model=main_cfg["model"],
                    temperature=0.7,
                    response_format=t028_format,
                    **t028_extra)
                last_reply = response.choices[0].message.content
                try:
                    text = _validate_t028_text(json.loads(last_reply), point_ids)
                    break
                except (json.JSONDecodeError, TypeError, ValueError) as exc:
                    last_error = exc
                    text = None
                    self.log(
                        f"T028 response failed contract (attempt {attempt + 1}/2): {exc}"
                    )
            if text is None:
                raise ValueError(f"T028 validation exhausted: {last_error}")

            # The opening conditions belong to the party tracker, not the
            # plot (#1478).
            self.opening_conditions = _opening_conditions(text)
            unified_plot["plotTitle"] = text["plotTitle"].strip()
            unified_plot["mainObjective"] = text["mainObjective"].strip()
            for pp, written in zip(unified_plot["plotPoints"], text["plotPoints"]):
                pp["title"] = written["title"].strip()
                pp["description"] = written["description"].strip()

            self._atomic_save_json("module_plot.json", unified_plot)
            # Retain the plot-ordered structure for cross-area connection finalization.
            self.unified_plot = unified_plot

            self.log(f"Created unified module plot with {len(unified_plot.get('plotPoints', []))} plot points")

        except Exception:
            # Fallback: the numbered plot with T037's text. Any cross-area gap
            # is healed deterministically at finalization (extract_plot_route),
            # so a module is always produced.
            self._create_fallback_unified_plot()

    def _create_fallback_unified_plot(self):
        """The numbered plot (#1982: completion kept) with the areas' own text,
        when T028 gives no valid text."""
        unified_plot = self._numbered_plot()

        # issue #128: surface (non-destructively) any cross-area location refs the
        # unified plot can't resolve against the module's real location IDs.
        self._warn_unified_plot_invalid_locations(unified_plot)

        self._atomic_save_json("module_plot.json", unified_plot)
        self.unified_plot = unified_plot
        self.log(f"Created fallback unified plot with {len(unified_plot['plotPoints'])} plot points")

    def _warn_unified_plot_invalid_locations(self, unified_plot):
        """Warn when the unified plot violates its area-ID reference contract."""
        valid_ids = set(self.areas_data)
        if not valid_ids:
            return
        for pp in unified_plot.get("plotPoints", []):
            loc = pp.get("location")
            if loc and loc not in valid_ids:
                self.log(f"  - WARNING: plot point {pp.get('id')} references unknown area '{loc}'")
            for sq in pp.get("sideQuests", []):
                for sloc in sq.get("involvedLocations", []):
                    if sloc and sloc not in valid_ids:
                        self.log(f"  - WARNING: side quest {sq.get('id')} references unknown area '{sloc}'")

    def update_area_plot_hooks(self):
        """Update area plot hooks to reference unified plot using atomic updates with safety guards"""
        # Load the unified plot we just created
        unified_plot_path = os.path.join(self.config.output_directory, "module_plot.json")
        try:
            with open(unified_plot_path, 'r', encoding='utf-8') as f:
                unified_plot = json.load(f)
        except Exception as e:
            self.log(f"Warning: Could not load unified plot for hook updates: {e}")
            return
        
        from core.ai import api_client
        import config

        # Update each area's plot hooks
        for area_id in self.areas_data:
            self._update_single_area_plot_hooks(area_id, unified_plot)

    def _update_single_area_plot_hooks(self, area_id, unified_plot):
        """Atomically update plot hooks for a single area with deep merge and safety guards"""
        from utils.file_operations import safe_read_json

        area_file_path = os.path.join(self.config.output_directory, "areas", f"{area_id}.json")
        
        # STEP 1: Create backup before any changes
        backup_path = f"{area_file_path}.backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        try:
            shutil.copy2(area_file_path, backup_path)
            self.log(f"Created backup: {backup_path}")
        except Exception as e:
            self.log(f"Warning: Could not create backup for {area_id}: {e}")
        
        # STEP 2: Load original area data with validation
        try:
            original_area_data = safe_read_json(area_file_path)
            if not original_area_data or not isinstance(original_area_data, dict):
                self.log(f"Error: Invalid area data for {area_id}")
                return
        except Exception as e:
            self.log(f"Error: Could not load area {area_id}: {e}")
            return
        
        # STEP 3: Create in-memory backup
        import copy
        area_backup = copy.deepcopy(original_area_data)
        
        # STEP 4: Extract relevant plot points for this area
        relevant_plot_points = []
        relevant_side_quests = []

        # MED-5 (#127): T029's typed referencedIds must be quests the rules
        # engine declares for this module (D-KW-8: the engine's own reading of
        # the plot, not a copy of it).
        from utils import quest_record

        valid_plot_ids = set(
            quest_record.declare(self.config.module_name, unified_plot, []).keys()
        )

        for pp in unified_plot.get("plotPoints", []):
            if pp.get("location") == area_id:
                relevant_plot_points.append({
                    "id": pp["id"],
                    "title": pp["title"],
                    "description": pp["description"]
                })
                
                for sq in pp.get("sideQuests", []):
                    if area_id in sq.get("involvedLocations", []):
                        relevant_side_quests.append({
                            "id": sq["id"],
                            "title": sq["title"],
                            "description": sq["description"]
                        })
        
        if not relevant_plot_points:
            self.log(f"No plot points found for area {area_id}, skipping hook updates")
            return
        
        # STEP 5: Generate updated plot hooks using AI
        try:
            updated_hooks = self._generate_enhanced_plot_hooks(
                area_id,
                original_area_data,
                relevant_plot_points,
                relevant_side_quests,
                valid_plot_ids,
            )
            
            if not updated_hooks:
                self.log(f"No plot hook updates generated for {area_id}")
                return
                
        except Exception as e:
            self.log(f"Error generating plot hooks for {area_id}: {e}")
            return
        
        # STEP 6: Deep merge updates with original data (ATOMIC OPERATION)
        try:
            updated_area_data = self._deep_merge_area_updates(area_backup, updated_hooks)
            
            # STEP 7: Validate critical fields preserved
            if not self._validate_area_integrity(area_backup, updated_area_data, area_id):
                self.log(f"Error: Area integrity check failed for {area_id}, rolling back")
                return
            
            # STEP 8: Atomic write with safety guards (check result -- issue #128:
            #         do not log success if the write failed)
            if not safe_write_json(area_file_path, updated_area_data):
                self.log(f"Error: Failed to persist plot hooks for {area_id}")
                return
            self.log(f"Successfully updated plot hooks for {area_id}")
            
            # STEP 9: Cleanup old backups (keep only 3 most recent)
            self._cleanup_area_backups(area_file_path)
            
        except Exception as e:
            self.log(f"Error during atomic update for {area_id}: {e}")
            # Restore from backup on failure
            try:
                shutil.copy2(backup_path, area_file_path)
                self.log(f"Restored {area_id} from backup due to update failure")
            except:
                self.log(f"Critical error: Could not restore {area_id} from backup")
    
    def _generate_enhanced_plot_hooks(
        self, area_id, area_data, plot_points, side_quests, valid_plot_ids
    ):
        """Generate enhanced plot hooks that reference specific plot points and side quests"""
        from core.ai import api_client
        import config
        
        existing_hooks = [
            {"locationId": location["locationId"], "plotHooks": location.get("plotHooks", [])}
            for location in area_data.get("locations", [])
        ]
        
        prompt = f"""You are adding plot hooks for a 5th edition area to reference specific unified plot points.

AREA: {area_data.get('areaName', area_id)} ({area_id})
AREA DESCRIPTION: {area_data.get('areaDescription', '')}

EXISTING PLOT HOOKS BY LOCATION:
{json.dumps(existing_hooks, indent=2)}

RELEVANT PLOT POINTS FOR THIS AREA:
{json.dumps(plot_points, indent=2)}

RELEVANT SIDE QUESTS FOR THIS AREA:
{json.dumps(side_quests, indent=2)}

TASK: Add new plot hooks that point to the unified plot points and side quests.

REQUIREMENTS:
1. Every existing hook stays. Return only new hooks.
2. Name the plot points and side quests a hook leads to by their titles in the hook text
3. List the IDs of the plot points and side quests each location's new hooks lead to in "referencedIds" (an empty list when none)
4. Maintain the narrative tone and area atmosphere
5. Make hooks actionable for DMs
6. Only add plot hooks - do NOT change other area data

RETURN FORMAT:
Return a JSON object with this structure:
{{
  "plotHookUpdates": [
    {{
      "locationId": "R01",
      "plotHooks": [
        "New hook that leads to a named plot point or side quest...",
        "Another new hook tied to the unified plot..."
      ],
      "referencedIds": ["PP001", "SQ001"]
    }}
  ]
}}

IMPORTANT: 
- Include only locations that have useful new hooks. If there are none, return {{"plotHookUpdates": []}}.
- Put plot point and side quest IDs only in "referencedIds", never in the hook text
- Preserve the existing hook style and tone
- Make hooks more specific and actionable"""

        try:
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

            response = capture_and_fanout("T029", api_client.create_completion,
                _request_provider=MODEL_PROVIDER,
                messages=[
                    {"role": "system", "content": "You are an expert 5th edition module designer specializing in creating actionable plot hooks that reference specific plot elements."},
                    {"role": "user", "content": prompt}
                ],
                model=main_cfg["model"],
                temperature=0.6,
                response_format={"type": "json_object"},
                **{k: v for k, v in main_cfg.items() if k != "model"})

            result = json.loads(response.choices[0].message.content)
            return _validate_plot_hook_updates(
                result, area_data, valid_plot_ids
            )
            
        except Exception:
            return []
    
    def _deep_merge_area_updates(self, original_data, hook_updates):
        """Deep merge plot hook updates into area data, preserving all other data"""
        import copy
        result = copy.deepcopy(original_data)

        # Create a lookup for location updates
        location_updates = {}
        for update in hook_updates:
            location_id = update.get("locationId")
            if location_id and "plotHooks" in update:
                location_updates[location_id] = update["plotHooks"]

        # Update only the plot hooks in matching locations
        for location in result.get("locations", []):
            location_id = location.get("locationId")
            if location_id in location_updates:
                location["plotHooks"] = location.get("plotHooks", []) + location_updates[location_id]

        return result
    
    def _validate_area_integrity(self, original_data, updated_data, area_id):
        """Validate that critical area fields are preserved during update"""
        critical_fields = ["areaId", "areaName", "areaType", "locations", "map"]
        
        for field in critical_fields:
            if field in original_data and field not in updated_data:
                self.log(f"Critical field '{field}' missing in updated {area_id}")
                return False
            
            # Validate locations array structure
            if field == "locations":
                orig_locations = original_data.get("locations", [])
                updated_locations = updated_data.get("locations", [])
                
                if len(orig_locations) != len(updated_locations):
                    self.log(f"Location count mismatch in {area_id}")
                    return False
                
                # Check that each location preserves critical fields
                for orig_loc, updated_loc in zip(orig_locations, updated_locations):
                    location_critical = ["locationId", "name", "type", "description", "npcs", "monsters"]
                    for loc_field in location_critical:
                        if loc_field in orig_loc and loc_field not in updated_loc:
                            self.log(f"Critical location field '{loc_field}' missing in {area_id}")
                            return False
        
        return True
    
    def _cleanup_area_backups(self, area_file_path):
        """Clean up old area backups, keeping only the 3 most recent"""
        try:
            import glob
            backup_pattern = f"{area_file_path}.backup_*"
            backups = glob.glob(backup_pattern)
            
            if len(backups) > 3:
                # Sort by modification time, keep newest 3
                backups.sort(key=os.path.getmtime, reverse=True)
                for old_backup in backups[3:]:
                    os.remove(old_backup)
                    
        except Exception as e:
            self.log(f"Warning: Could not cleanup old backups: {e}")
    
    def _typed_plot_entry(self):
        """The story's opening place from typed plot data (#1478): T028's PP001
        area and that area's first plot location. (None, None) unless both
        resolve to exactly one area and location, which keeps first-location."""
        plot_points = (self.unified_plot or {}).get("plotPoints")
        if not isinstance(plot_points, list) or not plot_points:
            return None, None
        first = plot_points[0]
        area_id = first.get("location") if isinstance(first, dict) else None
        if not isinstance(area_id, str) or area_id not in self.areas_data:
            return None, None
        area_points = (self.plots_data.get(area_id) or {}).get("plotPoints")
        if not isinstance(area_points, list) or not area_points:
            return None, None
        opening = area_points[0]
        location_id = opening.get("location") if isinstance(opening, dict) else None
        locations = (self.locations_data.get(area_id) or {}).get("locations") or []
        matches = [
            location for location in locations
            if isinstance(location, dict) and location.get("locationId") == location_id
        ]
        if not isinstance(location_id, str) or len(matches) != 1:
            return None, None
        return area_id, location_id

    def create_party_tracker(self, start_area_id=None, start_location_id=None):
        """Create the initial party tracker file"""
        explicit_start = start_area_id is not None or start_location_id is not None
        if explicit_start:
            if not (
                isinstance(start_area_id, str)
                and start_area_id
                and isinstance(start_location_id, str)
                and start_location_id
            ):
                raise ValueError("explicit party start requires both accepted IDs")
            first_area_id = start_area_id
            first_area = self.areas_data.get(first_area_id)
            if (
                not isinstance(first_area, dict)
                or first_area.get("areaId") != first_area_id
            ):
                raise ValueError("explicit party start area is missing or ambiguous")
            first_locations_data = self.locations_data.get(first_area_id, {})
            locations_list = first_locations_data.get("locations", [])
            matches = [
                location
                for location in locations_list
                if isinstance(location, dict)
                and location.get("locationId") == start_location_id
            ]
            if len(matches) != 1:
                raise ValueError(
                    "explicit party start location is missing or ambiguous"
                )
            first_location = matches[0]
            self.party_start_source = "entry"
        else:
            # Use the first area as the starting location
            self.party_start_source = "first-location"
            first_area_id = list(self.areas_data.keys())[0]
            first_area = self.areas_data[first_area_id]

            # Get the first location from the locations data
            first_locations_data = self.locations_data.get(first_area_id, {})
            locations_list = first_locations_data.get("locations", [])

            if not locations_list:
                # Fallback to a default location
                first_location = {"name": "Starting Location", "locationId": "R01"}
            else:
                first_location = locations_list[0]

        opening = self.opening_conditions or {"weather": "Clear", "politicalClimate": ""}
        party_tracker = {
            "module": self.config.module_name.replace("_", " "),
            "partyMembers": [],  # Will be populated when players join
            "partyNPCs": [],
            "worldConditions": {
                "year": 1492,  # Standard Forgotten Realms year
                "month": "Firstmonth",  # Generic fantasy January equivalent
                "day": 1,
                "time": "08:00:00",
                "weather": opening["weather"],
                "season": "Winter",
                "dayNightCycle": "Day",
                "moonPhase": "New Moon",
                "currentLocation": first_location["name"],
                "currentLocationId": first_location["locationId"],
                "currentArea": first_area["areaName"],
                "currentAreaId": first_area["areaId"],
                "majorEventsUnderway": [],
                "politicalClimate": opening["politicalClimate"],
                "activeEncounter": "",
                "activeCombatEncounter": "",
                "weatherConditions": "",
                "lastCompletedEncounter": "",
            },
        }

        if explicit_start:
            import jsonschema

            with open("schemas/party_schema.json", encoding="utf-8") as handle:
                jsonschema.validate(party_tracker, json.load(handle))
        saved = self._atomic_save_json("party_tracker.json", party_tracker)
        if explicit_start and not saved:
            raise OSError("Could not save story-first party tracker")
        self.log("Created party tracker")
    
    def create_module_summary(self, story_first_data=None):
        """Create a human-readable module summary"""
        if story_first_data is not None:
            from core.generators.story_first.compatibility import (
                atomic_write_ascii,
                build_story_first_summary,
            )

            summary = build_story_first_summary(**story_first_data)
            summary_path = Path(self.config.output_directory) / "MODULE_SUMMARY.md"
            atomic_write_ascii(summary_path, summary)
            self.log("Created module summary")
            return

        summary = f"""# {self.module_data['moduleName']} - Module Summary

## Overview
{self.module_data['moduleDescription']}

## Module Conflicts
"""
        # Add module conflicts if they exist
        if "moduleConflicts" in self.module_data:
            for conflict in self.module_data["moduleConflicts"]:
                summary += f"- **{conflict['conflictName']}** ({conflict['scope']}): {conflict['description']}\n"

        summary += f"""

## Main Plot
**Objective**: {self.module_data['mainPlot']['mainObjective']}
**Antagonist**: {self.module_data['mainPlot']['antagonist']}

## Areas
"""

        for area_id, area_data in self.areas_data.items():
            plot_data = self.plots_data.get(area_id, {})
            summary += f"""
### {area_data['areaName']} ({area_id})
- **Description**: {area_data['areaDescription']}
- **Danger Level**: {area_data['dangerLevel']}
- **Recommended Level**: {area_data['recommendedLevel']}
- **Locations**: {len(area_data['locations'])}
- **Plot**: {plot_data.get('plotTitle', 'TBD')}
- **Objective**: {plot_data.get('mainObjective', 'TBD')}
"""

        summary += f"""
## Module Structure
- **Total Areas**: {len(self.areas_data)}
- **Total Locations**: {sum(len(area['locations']) for area in self.areas_data.values())}

## Getting Started
1. Players start in {list(self.areas_data.values())[0]['areaName']}
2. Initial quest hook: {self.plots_data[list(self.areas_data.keys())[0]].get('plotPoints', [{}])[0].get('description', 'TBD')}

Generated on: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
"""

        summary_path = os.path.join(self.config.output_directory, "MODULE_SUMMARY.md")
        with open(summary_path, "w") as f:
            f.write(summary)

        self.log("Created module summary")
    
    def _extract_module_entities(self):
        """Extract NPCs and other entities from module data"""
        # Extract NPCs from plot stages
        for stage in self.module_data.get("mainPlot", {}).get("plotStages", []):
            for npc_name in stage.get("keyNPCs", []):
                self.context.add_npc(npc_name)
                self.context.add_reference("npc", npc_name, "module:plotStages")
        
        # Note: Faction NPCs removed - location-generated NPCs are sufficient

    def _reconcile_and_validate_context(self, expected_context=None, villain=("", None)):
        """Publish, reconcile, reload, and validate one coherent context. ``villain``: story-first's, (name, place)."""
        context_path = os.path.join(
            self.config.output_directory,
            "module_context.json",
        )
        reconciler = NpcReconciler(self.config.module_name)
        # ModuleBuilder can use an absolute/custom output directory. Keep the
        # reconciler on that exact directory rather than reconstructing it from
        # the process working directory.
        reconciler.path_manager.module_dir = self.config.output_directory
        reconciler.context_path = context_path

        # Lock order is module_refresh -> context. The build no longer holds
        # module_refresh while it generates (issue #708), so each locked step
        # takes it here, waiting rather than dropping a paid build. T088 runs
        # in the reconciler's standalone mode, which holds both locks only to
        # snapshot and to commit, never while the model works.
        on_wait = self._refresh_wait_reporter()

        def refresh_lock():
            return _build_refresh_wait(on_wait)

        if expected_context is not None:
            from core.generators.story_first.compatibility import (
                validate_reconciled_context,
            )

            with refresh_lock():
                with path_transaction_lock(context_path):
                    recovery = reconciler._recover_pending_transaction()
                    if recovery:
                        self.log(
                            "Step 6.5: Recovered interrupted NPC reconciliation "
                            f"({recovery})."
                        )
                        self.context = ModuleContext.load(context_path)
                    elif not safe_write_json(context_path, self.context.to_dict()):
                        raise OSError(
                            "Could not publish module context before NPC reconciliation"
                        )

            self.log("Step 6.5: Reconciling NPC names for consistency...")
            people = {npc["name"] for npc in self.context.npcs.values()}
            from utils.openai_usage_tracker import provisional_module_request

            # The adventure is finished: when T088 gets no answer, every name stays as it was written.
            with provisional_module_request():
                reconciled = reconciler.reconcile_all_areas(refresh_lock=refresh_lock)
            with refresh_lock():
                with path_transaction_lock(context_path):
                    if reconciled:
                        self.context = ModuleContext.load(context_path)
                        self.npc_identity_decisions = self._people_made_one(people, *villain)
                    else:
                        warning("NPC identity reconciliation did not commit (non-fatal): "
                                "every name stays as it was written", category="module_generation")
                        self._undo_half_written_names(reconciler._transaction_path(), context_path)
                    self.log("Step 7: Validating module consistency...")
                    self.validate_module()
                    try:
                        validate_reconciled_context(
                            expected_context,
                            self.context.to_dict(),
                        )
                    except ValueError as exc:
                        warning(f"Module context differs from the finished files (non-fatal): {exc}; "
                                "it is made anew from them", category="module_generation")
                        self.context = self._context_of_finished_files()
                        self.validate_module()
            return

        # Lock order MUST be module_refresh -> context, matching the story-first
        # branch above. The reconciler's locked reconcile_all_areas() refuses a
        # caller that holds the context lock without refresh (a refresh->context
        # inversion, npc_reconciler.py:731-738), so each step here takes refresh
        # first, then context, and reconcile_all_areas() is called holding
        # neither: it takes them itself in the same order.
        with refresh_lock():
            with path_transaction_lock(context_path):
                # Resolve a prior interrupted T088 before considering the builder's
                # in-memory snapshot. Overwriting a staged target first would turn
                # recoverable before/after state into an unsafe third state.
                recovery = reconciler._recover_pending_transaction()
                if recovery:
                    self.log(
                        "Step 6.5: Recovered interrupted NPC reconciliation "
                        f"({recovery})."
                    )
                    self.context = ModuleContext.load(context_path)
                else:
                    # Item C: publish a context rebuilt from the FINAL on-disk
                    # artifacts (areas/*.json + module_plot.json) so the
                    # reconciled/validated context matches the real areas, area
                    # names, location membership, and plot ownership instead of
                    # the possibly-stale in-memory generation snapshot. NPC
                    # identity/aliases are carried from the in-memory context and
                    # owned by the T088 reconcile that immediately follows; the
                    # post-reconcile ModuleContext.load below restores the merged
                    # result (reconciler aliases included).
                    self.context = ModuleContext.from_artifacts(
                        self.config.output_directory, base_context=self.context
                    )
                    if not safe_write_json(context_path, self.context.to_dict()):
                        raise OSError(
                            "Could not publish module context before NPC reconciliation"
                        )

        self.log("Step 6.5: Reconciling NPC names for consistency...")
        if not reconciler.reconcile_all_areas(refresh_lock=refresh_lock):
            raise OSError("NPC identity reconciliation did not commit")

        with refresh_lock():
            with path_transaction_lock(context_path):
                # T088 owns a separate ModuleContext instance. Refresh the builder
                # before validation so Step 7 cannot overwrite its identity merge.
                self.context = ModuleContext.load(context_path)
                self.log("Step 7: Validating module consistency...")
                self.validate_module()

        # Issue #160 (enabled at the reviewed tip, classic-only): agentic NPC cross-area coherence
        # correction. Runs AFTER the T088 locks release so the T104 model call never
        # holds the global refresh/context locks. Best-effort + fail-closed: any
        # failure leaves the reconciled module intact and NEVER aborts the build
        # (heal-forward -- a module is always produced).
        self._apply_npc_coherence(context_path)

    def _undo_half_written_names(self, marker, context_path):
        """T088 did not commit. It takes back its own writes; where it could not, it leaves its marker, and the
        accepted areas and the context are written once more. A write that fails here is a fault of the disk."""
        if os.path.exists(marker):
            for area_id, area in self.areas_data.items():
                self._atomic_save_json(f"areas/{area_id}.json", area)
            os.remove(marker)
        if not safe_write_json(context_path, self.context.to_dict()):
            raise OSError("Could not write the module context")

    def _people_made_one(self, before, villain, lair):
        """Whom T088 took for one person, held as T104's decisions are (story-first has no T104), so that the
        declaration keeps them once. ``before``: the names until then. Their home is the first of their places;
        the villain's is the climax, as T101 has it."""
        where = {
            location["locationId"]: (area_id, index)
            for area_id, area in self.locations_data.items()
            for index, location in enumerate(area["locations"])
        }
        decisions = []
        for person in self.context.npcs.values():
            names = {person["name"], *person.get("aliases", [])}
            places = [row["location"] for row in person["appears_in"] if row["location"] in where]
            if len(names & before) < 2 or len(places) < 2:
                continue
            leads = villain.strip().casefold() in {name.strip().casefold() for name in names}
            decisions.append({
                "classification": "same_mobile_person",
                "primaryOccurrenceId": lair if leads and lair in places else places[0],
                "occurrences": [
                    {"occurrenceId": place, "areaId": where[place][0], "locationIndex": where[place][1],
                     "name": person["name"].strip()}
                    for place in places
                ],
            })
        return decisions

    def _context_of_finished_files(self):
        """The context anew from the files that the game plays with. A name that T088 has merged into another
        one stays an alias of it."""
        from utils.file_operations import safe_read_json

        out, known = self.config.output_directory, self.context
        context = ModuleContext.from_artifacts(out, base_context=known)
        context.npcs = {}
        for area_id in list(context.areas):
            for room in safe_read_json(os.path.join(out, "areas", f"{area_id}.json"))["locations"]:
                own = context.locations[room["locationId"]]
                own["connections"] = [*room.get("connectivity", []), *room.get("areaConnectivityId", [])]
                for npc in room.get("npcs", []):
                    name = context.add_npc(npc["name"], area_id, room["locationId"], description=npc.get("description", ""))
                    if name not in own["npcs"]:
                        own["npcs"].append(name)
        by_name = {npc["name"].casefold(): npc for npc in context.npcs.values()}
        for npc in known.npcs.values():
            labels = [npc["name"], *npc.get("aliases", [])]
            kept = next((by_name[label.casefold()] for label in labels if label.casefold() in by_name), None)
            if kept is not None:
                kept["aliases"] = sorted({*kept["aliases"], *(label for label in labels if label.casefold() not in by_name)})
        context.references = {
            key: value for key, value in context.references.items()
            if not key.startswith("npc:") or key[4:].casefold() in by_name
        }
        return context

    def _refresh_wait_reporter(self):
        """``on_wait`` for this builder's own (status, message) progress callback."""
        callback = self.progress_callback
        if not callback:
            return None
        return lambda line: callback("finalizing", line)

    def _apply_npc_coherence(self, context_path):
        """Issue #160: reconcile same-name NPCs recurring across areas via one
        bounded T104 model call (agentic decision) + code-validated fail-closed
        apply. Enabled by the tip configuration and classic-only. On any problem
        it logs and leaves the module unchanged; only a stop (the build's turn
        superseded, or the save gone read-only) ends the build (#204).
        """
        import config
        from core.combat.invocation import InvocationSupersededError
        from utils.capture.live_provider_call import LiveProviderSuperseded
        from utils.transient_filesystem import ReadOnlySaveStop
        # Older local config.py files may predate this flag. The reviewed tip
        # default is enabled, so a missing setting must inherit True rather than
        # silently disabling T104 for upgraded installations.
        if not getattr(config, "ENABLE_NPC_COHERENCE_REPAIR", True):
            return
        try:
            import glob
            from core.generators import npc_coherence as nc
            from model_config import resolve_callsite_config
            from utils.build_inputs import build_provider
            from utils.file_operations import safe_read_json
            from core.ai import api_client

            out = self.config.output_directory
            staged = {}
            for path in sorted(glob.glob(os.path.join(out, "areas", "*.json"))):
                if path.endswith("_BU.json"):
                    continue
                area = safe_read_json(path)
                if isinstance(area, dict) and area.get("areaId"):
                    staged[area["areaId"]] = area
            plot = safe_read_json(os.path.join(out, "module_plot.json")) or {}
            # Existing "known names" mechanism: party members are passed so the AI
            # never reuses them; reuse that exclusion set here too.
            party_names = self.get_party_members()

            packet = nc.build_coherence_packet(staged, plot, party_names)
            if packet is None:
                self.log("Step 7.5: NPC coherence -- no cross-area same-name identities; no call")
                return

            # Production and capture resolve the same explicit T104 binding.
            provider = build_provider()
            cfg = resolve_callsite_config("T104", provider)

            send_packet = {k: v for k, v in packet.items() if k != "_occurrence_index"}
            prompt = nc.build_coherence_prompt(send_packet)
            n_groups = len(packet["groups"])
            self.log(f"Step 7.5: NPC coherence -- reconciling {n_groups} cross-area identity group(s)")

            # Provider-appropriate structured output: OpenAI strict json_schema and
            # Gemini response_schema force the exact contract; local models (lmstudio)
            # get prompt-enforced json_object (validated + retried by the code below).
            schema = nc.coherence_response_schema()
            extra = {k: v for k, v in cfg.items() if k != "model"}
            if provider in ("openai", "legacy", "claude"):
                response_format = {"type": "json_schema", "json_schema": {
                    "name": "t104_npc_coherence", "strict": True, "schema": schema}}
            elif provider == "gemini":
                from model_config import convert_to_gemini_schema
                extra["response_schema"] = convert_to_gemini_schema(
                    schema, preserve_required=True, preserve_constraints=True)
                response_format = {"type": "json_object"}
            else:
                response_format = {"type": "json_object"}

            # #204: one advisory call through the live transport -- a reaped
            # provider child under the transport deadline, on the build's
            # binding -- in place of a worker thread abandoned at 120 s. A
            # failure lands on the same fail-closed skip path (the module is
            # published unchanged post-T088); a stop ends the build.
            scope, status = self._provider_binding()
            response = capture_and_fanout(
                "T104", api_client.create_completion,
                _live_selected="advisory",
                _detached_scope=scope,
                _detached_status=status,
                _request_provider=provider,
                messages=[
                    {"role": "system", "content": "You are an expert 5e module editor. "
                     "Return only the requested strict JSON object."},
                    {"role": "user", "content": prompt},
                ],
                model=cfg["model"],
                temperature=0.2,
                response_format=response_format,
                **extra)

            content = response.choices[0].message.content.strip()
            if content.startswith("```"):
                content = content.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
            parsed = json.loads(content)

            ok, errors = nc.validate_coherence_response(parsed, packet)
            if not ok:
                self.log(f"Step 7.5: NPC coherence response failed validation "
                         f"{errors[:3]}; leaving NPCs unchanged")
                return
            # D-MECH-30: the antagonist's row at his one place is never popped
            # as an accidental duplicate.
            name = (self.module_data or {}).get("mainPlot", {}).get("antagonistName")
            protected = (name, *self.antagonist_place) if name and self.antagonist_place else None
            patched, apply_errors = nc.apply_coherence_patch(parsed, staged, packet, party_names,
                                                             protected=protected)
            if apply_errors:
                self.log(f"Step 7.5: NPC coherence apply blocked {apply_errors[:3]}; "
                         "leaving NPCs unchanged")
                return

            # Full valid patch built in memory -> write every changed area, then
            # resync the context from the patched artifacts.
            for aid, area in patched.items():
                self._atomic_save_json(f"areas/{aid}.json", area)
            self.context = ModuleContext.from_artifacts(out, base_context=self.context)
            safe_write_json(context_path, self.context.to_dict())
            self.npc_identity_decisions = self._identity_positions(parsed, packet, patched)
            self.log(f"Step 7.5: NPC coherence applied to {n_groups} group(s)")
        except (LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop):
            raise
        except Exception as exc:
            self.log(f"Step 7.5: NPC coherence skipped (non-fatal): {exc}")

    @staticmethod
    def _identity_positions(response, packet, areas):
        """T104's validated decisions with each occurrence held as (areaId,
        location index, exact NPC name) in the written areas. The stitcher
        re-prefix keeps area ids and location order, so these still resolve
        after normalization. A decision with an occurrence that cannot be
        placed is left out (its NPCs derive as before)."""
        index = packet.get("_occurrence_index") or {}
        decisions = []
        for dec in response.get("decisions") or []:
            occurrences = []
            for repair in dec.get("repairs") or []:
                occ = index.get(repair.get("occurrenceId"))
                positions = []
                if occ is not None:
                    locations = (areas.get(occ["area_id"]) or {}).get("locations") or []
                    positions = [i for i, loc in enumerate(locations)
                                 if loc.get("locationId") == occ["location_id"]]
                if len(positions) != 1:
                    occurrences = []
                    break
                occurrences.append({
                    "occurrenceId": repair["occurrenceId"],
                    "areaId": occ["area_id"],
                    "locationIndex": positions[0],
                    "name": (occ["npc"].get("name") or "").strip(),
                })
            if occurrences:
                decisions.append({
                    "classification": dec.get("classification"),
                    "primaryOccurrenceId": dec.get("primaryOccurrenceId"),
                    "occurrences": occurrences,
                })
        return decisions

    def validate_module(self):
        """Validate module consistency and save results"""
        issues = self.context.validate_all()
        
        if issues:
            self.log(f"Found {len(issues)} validation issues:")
            for issue in issues:
                self.log(f"  - {issue}")
        else:
            self.log("All validation checks passed!")
        
        # Save context and validation report. The caller holds the same T088
        # path lock, and atomic replacement prevents a torn context document.
        context_path = os.path.join(
            self.config.output_directory,
            "module_context.json",
        )
        if not safe_write_json(context_path, self.context.to_dict()):
            raise OSError("Could not save validated module context")
        
        # Create validation report
        report = {
            "validation_date": datetime.now().isoformat(),
            "issues": issues,
            "context_summary": {
                "areas": len(self.context.areas),
                "npcs": len(self.context.npcs),
                "locations": len(self.context.locations),
                "plot_points": len(self.context.plot_scopes)
            }
        }
        self._atomic_save_json("validation_report.json", report)

    def create_bu_backups(self):
        """Create _BU.json backup files for all generated module files"""
        import glob
        from utils.module_lifecycle import copy_file_verified
        
        # Get all JSON files in the module directory (excluding subdirectories first)
        module_files = []
        
        # Get files in root module directory
        root_files = glob.glob(os.path.join(self.config.output_directory, "*.json"))
        module_files.extend(root_files)
        
        # Get files in areas subdirectory
        areas_files = glob.glob(os.path.join(self.config.output_directory, "areas", "*.json"))
        module_files.extend(areas_files)
        
        # Get files in monsters subdirectory
        monsters_files = glob.glob(os.path.join(self.config.output_directory, "monsters", "*.json"))
        module_files.extend(monsters_files)
        
        # Get files in encounters subdirectory
        encounters_files = glob.glob(os.path.join(self.config.output_directory, "encounters", "*.json"))
        module_files.extend(encounters_files)
        
        # Create _BU.json backups for each file
        backup_count = 0
        for json_file in module_files:
            # Skip if it's already a backup file or a character file
            if json_file.endswith("_BU.json") or "/characters/" in json_file:
                continue
                
            # Create backup filename
            backup_file = json_file.replace(".json", "_BU.json")
            
            # #143: a reset baseline that did not land fails the build.
            copy_file_verified(json_file, backup_file)
            backup_count += 1
            self.log(f"  Created backup: {os.path.relpath(backup_file, self.config.output_directory)}")
        
        self.log(f"Created {backup_count} _BU.json backup files for reset functionality")
    
    def get_location_prefix(self, area_index: int) -> str:
        """Get a prefix for location IDs not used by a registered module or an earlier area of this build"""
        used_prefixes = registered_location_prefixes() | self._assigned_location_prefixes
        prefix = get_location_prefix(area_index, used_prefixes, self.config.module_name, self.log)
        self._assigned_location_prefixes.add(prefix)
        return prefix
    
    
    def _create_bidirectional_connection(self, area_files: Dict[str, Any], from_area: str, to_area: str) -> bool:
        """Create a reciprocal cross-area connection between two areas.

        Returns True if a new link was created, False if skipped (missing area,
        no locations, missing IDs, or the link already exists -- idempotent).
        The connection is always written to BOTH endpoints so no one-way
        cross-area edge can ship.
        """
        if from_area not in area_files or to_area not in area_files:
            return False
        if from_area == to_area:
            return False

        # Get exit locations (prefer last locations for progression)
        from_locations = area_files[from_area].get("locations", [])
        to_locations = area_files[to_area].get("locations", [])

        if not from_locations or not to_locations:
            return False

        # Select exit points (use last location in from_area and first in to_area)
        exit_loc = from_locations[-1]
        entrance_loc = to_locations[0]

        # Validate that both locations have locationId
        if "locationId" not in exit_loc or "locationId" not in entrance_loc:
            print(f"DEBUG: [Module Generator] Warning: Missing locationId in connection between {from_area} and {to_area}")
            return False

        exit_loc.setdefault("areaConnectivity", [])
        exit_loc.setdefault("areaConnectivityId", [])
        entrance_loc.setdefault("areaConnectivity", [])
        entrance_loc.setdefault("areaConnectivityId", [])

        # Idempotent: if this exact reciprocal pair already exists, do nothing.
        if (entrance_loc["locationId"] in exit_loc["areaConnectivityId"]
                and exit_loc["locationId"] in entrance_loc["areaConnectivityId"]):
            return False

        # Get the final, refined names of the areas
        from_area_name = area_files[from_area].get("areaName")
        to_area_name = area_files[to_area].get("areaName")

        # from_area exit -> to_area entrance
        if entrance_loc["locationId"] not in exit_loc["areaConnectivityId"]:
            exit_loc["areaConnectivity"].append(to_area_name)
            exit_loc["areaConnectivityId"].append(entrance_loc["locationId"])
        # to_area entrance -> from_area exit (reciprocal)
        if exit_loc["locationId"] not in entrance_loc["areaConnectivityId"]:
            entrance_loc["areaConnectivity"].append(from_area_name)
            entrance_loc["areaConnectivityId"].append(exit_loc["locationId"])

        print(f"DEBUG: [Module Generator] Connected {from_area} location {exit_loc['locationId']} to {to_area} location {entrance_loc['locationId']}")
        return True

    def _validate_cross_area_graph(self, edges) -> List[str]:
        """Structural invariants for the rebuilt classic cross-area graph (159-C).

        Checked in memory BEFORE any write. Returns a list of violation strings
        (empty == valid). Mirrors the report-only detector's structural checks so
        the finalizer never publishes a graph the detector would flag.
        """
        issues: List[str] = []
        loc_to_area: Dict[str, str] = {}
        first_loc: Dict[str, str] = {}
        last_loc: Dict[str, str] = {}
        area_name: Dict[str, Any] = {}
        for aid, area in self.areas_data.items():
            area_name[aid] = area.get("areaName")
            ids = [L.get("locationId") for L in area.get("locations", []) if L.get("locationId")]
            for lid in ids:
                loc_to_area[lid] = aid
            if ids:
                first_loc[aid] = ids[0]
                last_loc[aid] = ids[-1]

        # per-location parallel-array integrity + reciprocity
        for aid, area in self.areas_data.items():
            for L in area.get("locations", []):
                lid = L.get("locationId")
                names = L.get("areaConnectivity") or []
                tgts = L.get("areaConnectivityId") or []
                if len(names) != len(tgts):
                    issues.append(f"{aid}:{lid} parallel arrays unequal ({len(names)} vs {len(tgts)})")
                if len(set(tgts)) != len(tgts):
                    issues.append(f"{aid}:{lid} duplicate areaConnectivityId {tgts}")
                for i, tgt in enumerate(tgts):
                    ta = loc_to_area.get(tgt)
                    if ta is None:
                        issues.append(f"{aid}:{lid} target {tgt} resolves to no location")
                        continue
                    if ta == aid:
                        issues.append(f"{aid}:{lid} links to its own area ({tgt})")
                    if i < len(names) and names[i] != area_name.get(ta):
                        issues.append(f"{aid}:{lid} name[{i}]={names[i]!r} != target area {ta} name")
                    back = next((x for x in self.areas_data[ta].get("locations", [])
                                 if x.get("locationId") == tgt), None)
                    if back is None or lid not in (back.get("areaConnectivityId") or []):
                        issues.append(f"{aid}:{lid} -> {tgt} not reciprocated")

        # every expected edge realized as a reciprocal code-owned gateway; no extras
        phys = {}
        for aid, area in self.areas_data.items():
            for L in area.get("locations", []):
                lid = L.get("locationId")
                for tgt in (L.get("areaConnectivityId") or []):
                    ta = loc_to_area.get(tgt)
                    if ta and ta != aid:
                        phys.setdefault(frozenset((aid, ta)), set()).add((lid, tgt))
        expected_pairs = {frozenset((a, b)) for a, b in edges}
        for a, b in edges:
            pair = frozenset((a, b))
            g1 = (last_loc.get(a), first_loc.get(b))
            g2 = (last_loc.get(b), first_loc.get(a))
            links = phys.get(pair, set())
            ok = any(g[0] and g[1] and g in links and (g[1], g[0]) in links for g in (g1, g2))
            if not ok:
                issues.append(f"expected gateway {a}<->{b} not realized reciprocally ({sorted(links)})")
        for pair in phys:
            if pair not in expected_pairs:
                issues.append(f"spurious cross-area link {tuple(sorted(pair))} not in plot edge set")
        return issues

    def finalize_locations_and_connections(self):
        """159-C: the classic finalizer is the SOLE author of cross-area links.

        Must run AFTER all locations are generated AND after the plot is unified
        (T028). Clears model-authored areaConnectivity/areaConnectivityId on every
        staged location, rebuilds the complete reciprocal gateway set from the
        shared nextPoints-aware plot-route extractor, validates the full graph in
        memory, and only then writes. A plot-referenced area left unreachable is a
        HARD DEFECT that aborts the candidate (fail-loud). No cross-file atomicity
        is claimed: validation is in-memory-first so a failure aborts before any
        write, and the managed-candidate lifecycle discards a partially-written
        candidate on crash; the finalizer is idempotent on rerun.
        """
        from core.generators.plot_route import extract_plot_route
        route = extract_plot_route(self.areas_data, self.unified_plot or {})
        edges = route["edges"]

        # A plot-referenced area unreachable via nextPoints is HEALED (not aborted):
        # the extractor added the minimal plot-order adjacency connection so every
        # area is reachable and a module is always produced.
        if route["healed_edges"]:
            self.log(
                f"Healed {len(route['healed_edges'])} cross-area gap(s) so every "
                f"plot-referenced area is reachable: {route['healed_edges']}"
            )

        if not edges and len(self.areas_data) > 1 and route["source"] == "none":
            # Degenerate: multi-area module with < 2 plot-referenced areas.
            # Preserve the historical alphabetical chain so plotless legacy builds
            # do not regress (this is NOT the plot-referenced reachability path).
            sorted_ids = sorted(self.areas_data)
            edges = list(zip(sorted_ids, sorted_ids[1:]))
            self.log(f"Finalizing {len(edges)} cross-area link(s) in alphabetical "
                     "fallback (no plot-referenced cross-area edges)")
        elif edges:
            self.log(f"Finalizing {len(edges)} cross-area link(s) from {route['source']}")

        # 1. CLEAR model-authored cross-area arrays on every staged location
        #    (finalize is the sole author). Intra-area 'connectivity' is untouched.
        for area in self.areas_data.values():
            for loc in area.get("locations", []):
                loc["areaConnectivity"] = []
                loc["areaConnectivityId"] = []

        # 2. REBUILD the reciprocal gateway set from the edges.
        for from_area_id, to_area_id in edges:
            if from_area_id in self.areas_data and to_area_id in self.areas_data:
                self._create_bidirectional_connection(
                    {from_area_id: self.areas_data[from_area_id],
                     to_area_id: self.areas_data[to_area_id]},
                    from_area_id, to_area_id)

        # 3. VALIDATE the full staged graph in memory BEFORE any write.
        issues = self._validate_cross_area_graph(edges)
        if issues:
            raise ValueError(
                "T028 cross-area finalization failed invariants: "
                + "; ".join(issues[:8])
            )

        # 4. Write every area (all were cleared, so a stale model link can never
        #    survive on an untouched area).
        for area_id in self.areas_data:
            self._atomic_save_json(f"areas/{area_id}.json", self.areas_data[area_id])
        self.log(f"Saved {len(self.areas_data)} area file(s) after cross-area finalization")

def main():
    """Interactive module builder"""
    print("5th Edition Module Builder")
    print("=" * 50)
    
    # Get module configuration
    module_name = input("Module name: ").strip()
    if not module_name:
        module_name = "New_Module"
    
    module_name = module_name.replace(" ", "_")
    
    num_areas = input("Number of areas to generate (default 3): ").strip()
    num_areas = int(num_areas) if num_areas else 3
    
    locations_per_area = input("Locations per area (default 15): ").strip()
    locations_per_area = int(locations_per_area) if locations_per_area else 15
    
    # Get initial concept
    print("\nDescribe your module concept:")
    concept = input("> ").strip()
    if not concept:
        concept = "A classic fantasy adventure with dungeons, monsters, and ancient mysteries"
    
    try:
        success, generated_name = ai_driven_module_creation(
            {
                "concept": concept,
                "module_name": module_name,
                "num_areas": num_areas,
                "locations_per_area": locations_per_area,
            },
            policy="toolkit",
        )
    except ModuleCreationCancelledError:
        print("\nModule generation cancelled; no partial module was published.")
        return
    except ModuleCreationFailedError as build_error:
        print(f"\nModule generation failed: {build_error}")
        print("No partial module was published.")
        return
    if not success or not generated_name:
        print("\nModule generation failed; no partial module was published.")
        return

    print(f"\nModule '{generated_name}' has been generated!")
    print(f"Output directory: ./modules/{generated_name}")
    print("\nYou can now:")
    print("1. Review the MODULE_SUMMARY.md file")
    print("2. Edit any generated files as needed")
    print("3. Start your adventure with main.py")

_MODULE_PARAM_FIELDS = set(MODULE_SPEC_FIELDS)
_MODULE_ADVENTURE_TYPES = set(MODULE_ADVENTURE_TYPES)


def _validate_parsed_module_params(
    parsed: Any,
    policy: Any = GAME_MODULE_POLICY,
) -> Dict[str, Any]:
    """Enforce the exact T030 six-field contract for the selected policy."""

    return ModuleCreationSpec.from_mapping(parsed, policy).to_dict()


def _module_spec_json_schema(policy: ModuleCreationPolicy) -> Dict[str, Any]:
    """Return the provider-neutral strict schema for one T030 policy."""

    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "module_name": {
                "type": "string",
                "minLength": 1,
                "pattern": r"^[A-Za-z0-9]+(?:_[A-Za-z0-9]+)*$",
            },
            "num_areas": {
                "type": "integer",
                "minimum": policy.min_areas,
                "maximum": policy.max_areas,
            },
            "locations_per_area": {
                "type": "integer",
                "minimum": policy.min_locations_per_area,
                "maximum": policy.max_locations_per_area,
            },
            "level_range": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "min": {"type": "integer", "minimum": 1, "maximum": 20},
                    "max": {"type": "integer", "minimum": 1, "maximum": 20},
                },
                "required": ["min", "max"],
            },
            "adventure_type": {
                "type": "string",
                "enum": sorted(MODULE_ADVENTURE_TYPES),
            },
            "plot_themes": {"type": "string", "minLength": 1},
        },
        "required": sorted(MODULE_SPEC_FIELDS),
    }


def _module_spec_gemini_schema(policy: ModuleCreationPolicy) -> Dict[str, Any]:
    """Return Gemini's schema dialect without weakening T030 bounds."""

    return {
        "type": "OBJECT",
        "properties": {
            "module_name": {"type": "STRING"},
            "num_areas": {
                "type": "INTEGER",
                "minimum": policy.min_areas,
                "maximum": policy.max_areas,
            },
            "locations_per_area": {
                "type": "INTEGER",
                "minimum": policy.min_locations_per_area,
                "maximum": policy.max_locations_per_area,
            },
            "level_range": {
                "type": "OBJECT",
                "properties": {
                    "min": {"type": "INTEGER", "minimum": 1, "maximum": 20},
                    "max": {"type": "INTEGER", "minimum": 1, "maximum": 20},
                },
                "required": ["min", "max"],
            },
            "adventure_type": {
                "type": "STRING",
                "enum": sorted(MODULE_ADVENTURE_TYPES),
            },
            "plot_themes": {"type": "STRING"},
        },
        "required": sorted(MODULE_SPEC_FIELDS),
    }


def parse_narrative_to_module_params(
    narrative: str,
    policy: Any = GAME_MODULE_POLICY,
) -> Dict[str, Any]:
    """Use AI to parse a narrative description into module parameters

    Args:
        narrative: The rich narrative description of the new module

    Returns:
        Dict containing parsed module parameters
    """
    from core.ai import api_client
    import config

    resolved_policy = get_module_creation_policy(policy)
    # A narrative that names no level is for the party as it is.
    from utils.build_inputs import build_levels
    levels = build_levels()

    parsing_prompt = """You are a module configuration parser for the world's most popular 5th edition tabletop role-playing game. Extract adventure module parameters from a narrative description.

Look for these elements in the narrative text:
1. Module name - any title, location name, or adventure theme that could serve as the module title
   - Examples: "Shadows of...", "The Lost...", "Curse of...", or prominent location names
   - Convert to title case with underscores: "The_Lost_Temple", "Shadows_of_Darkwood"
   
2. Number of areas - count distinct locations, regions, or major zones described
   - Look for phrases like: "three regions", "explore the castle, the forest, and the caves" (=3)
   - Each major location mentioned is typically one area
   - If unclear, default to 3
   - The allowed range for this request is %d-%d
   
3. Adventure type - identify the primary environment or mix of environments:
   - "dungeon" = underground, caves, crypts, dungeons
   - "wilderness" = forests, mountains, outdoor exploration  
   - "urban" = cities, towns, political intrigue
   - "nautical" = sea-based, islands, ships
   - "mixed" = combination of above (use this if multiple types)
   
4. Character level range - extract from phrases like:
   - Direct: "for level 4-6 characters", "levels 3 to 5"
   - Indirect: "novice adventurers" (1-3), "seasoned heroes" (5-8), "legendary champions" (15+)
   - If vague or missing, default to %d-%d
   
5. Plot themes - extract the main objectives, goals, or story elements:
   - Look for action words: "stop", "rescue", "discover", "defeat", "recover"
   - Keep it concise: "defeat the lich, save the kingdom"
   - Focus on 1-3 main goals, not full descriptions

Return this exact JSON structure:
{
  "module_name": "The_Module_Name_Here",
  "num_areas": 3,
  "locations_per_area": 6,
  "level_range": {"min": %d, "max": %d},
  "adventure_type": "mixed",
  "plot_themes": "defeat evil, rescue prisoners, discover artifact"
}

CRITICAL RULES:
- When the narrative states a value with its label (for example "Module Name: Shadow_Pass_Mystery" or "Level Range: 5-7"), return exactly that value for that field
- module_name MUST use underscores, not spaces
- num_areas MUST be a number (not a string)
- num_areas MUST be %d-%d
- locations_per_area MUST be %d-%d (default 6 when allowed)
- level_range MUST have both "min" and "max" as numbers
- adventure_type MUST be lowercase: "dungeon", "wilderness", "urban", "nautical", or "mixed"
- plot_themes must be useful non-empty text; name the main goals (usually 1-3), separated by commas

Return ONLY the JSON object, no explanations or additional text.""" % (
        resolved_policy.min_areas,
        resolved_policy.max_areas,
        *levels,
        *levels,
        resolved_policy.min_areas,
        resolved_policy.max_areas,
        resolved_policy.min_locations_per_area,
        resolved_policy.max_locations_per_area,
    )

    max_retries = T030_ATTEMPTS
    current_prompt = parsing_prompt

    # Select model config per provider (before retry loop)
    # #2018: the provider this build started on (live outside a build)
    from utils.build_inputs import build_provider
    MODEL_PROVIDER = build_provider()

    if MODEL_PROVIDER in ("openai", "claude"):
        summ_config = config.DM_SUMM_GPT54MINI_NONE
    elif MODEL_PROVIDER == "gemini":
        summ_config = config.DM_SUMM_GEMINI_FLASH_LOW
    elif MODEL_PROVIDER == "lmstudio":
        summ_config = config.DM_SUMM_LMSTUDIO
    else:  # legacy
        summ_config = config.DM_SUMM_LEGACY

    # T030 is constrained at the provider when supported, then checked again by
    # ModuleCreationSpec.  The deterministic check remains authoritative.
    json_schema = _module_spec_json_schema(resolved_policy)
    _extra = {k: v for k, v in summ_config.items() if k != "model"}
    if MODEL_PROVIDER == "gemini":
        _extra["response_schema"] = _module_spec_gemini_schema(resolved_policy)
    elif MODEL_PROVIDER in {"openai", "legacy", "claude"}:
        _extra["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": "module_creation_spec",
                "strict": True,
                "schema": json_schema,
            },
        }

    last_error = None
    for attempt in range(max_retries):
        try:
            response = capture_and_fanout(
                "T030",
                api_client.create_completion,
                _request_provider=MODEL_PROVIDER,
                messages=[
                    {"role": "system", "content": current_prompt},
                    {
                        "role": "user",
                        "content": f"Parse this module narrative:\n\n{narrative}",
                    },
                ],
                model=summ_config["model"],
                temperature=0.3,
                **_extra,
            )

            result = response.choices[0].message.content.strip()
            # Clean up potential code blocks
            if "```json" in result:
                result = result.split("```json")[1].split("```")[0].strip()
            elif "```" in result:
                result = result.split("```")[1].split("```")[0].strip()

            parsed = _validate_parsed_module_params(json.loads(result), resolved_policy)

            file_only(
                f"AI_PROCESSING: AI parsed narrative into: {json.dumps(parsed, indent=2)}",
                category="module_creation",
            )
            return parsed

        except (json.JSONDecodeError, ValueError) as e:
            last_error = e
            if attempt < max_retries - 1:
                print(
                    f"DEBUG: [Module Generator] Parse attempt {attempt + 1} failed: {e}"
                )
                # Update prompt with error feedback for next attempt
                current_prompt = (
                    parsing_prompt
                    + f"\n\nPREVIOUS ERROR: {e}\nPlease ensure all fields are present with correct types."
                )
                continue
            else:
                print(
                    f"DEBUG: [Module Generator] ERROR: Failed to parse after {max_retries} attempts: {e}"
                )

        except api_client.ProviderCallError as e:
            # ProviderCallError subclasses RuntimeError, so it used to miss the
            # retry branch above and abort the build on the first blip
            # (issue #132).
            last_error = e
            from utils.provider_errors import gateway_play_refusal, gateway_request_too_large, hosted_gateway_error

            if gateway_request_too_large(e) or (hosted_gateway_error(e) and gateway_play_refusal(e) is not None):
                raise ModuleCreationFailedError("Module creation failed") from None
            if _is_auth_error(e):
                raise ModuleCreationFailedError(
                    "The AI provider rejected the request: the API key is "
                    "missing or invalid. Add a valid key in Settings, then "
                    "try again."
                ) from None
            if api_client.is_wall_cut(e):
                # #1981 S3 O1: a wall cut is not sent again (one long try is the limit).
                break
            if attempt < max_retries - 1:
                backoff = 2**attempt
                time.sleep(backoff)
                continue

        except Exception as e:
            last_error = e
            print(
                f"DEBUG: [Module Generator] ERROR: Unexpected error parsing narrative: {e}"
            )
            break

    if isinstance(last_error, api_client.ProviderCallError):
        # Do not blame the specification when the provider never answered.
        raise ModuleCreationFailedError("Module creation failed") from None

    raise ModuleCreationContractError(
        f"T030 could not produce a valid module specification after {max_retries} attempts"
    ) from last_error


def _resolve_module_creation_spec(
    narrative: str,
    params: Dict[str, Any],
    policy: Any,
) -> ModuleCreationSpec:
    """Resolve typed toolkit values and T030 inference into one specification."""

    resolved_policy = get_module_creation_policy(policy)
    explicit = {}

    typed_fields = MODULE_SPEC_FIELDS.intersection(params)
    if typed_fields and resolved_policy.name != "toolkit":
        raise ModuleCreationContractError(
            "typed module overrides are available only to the toolkit policy"
        )
    if resolved_policy.name == "toolkit":
        # Explicit toolkit controls are authoritative, including falsey invalid
        # values, because extraction uses `is not None` rather than `or`.
        explicit.update(extract_typed_module_overrides(params, resolved_policy))

    if set(explicit) == MODULE_SPEC_FIELDS:
        return ModuleCreationSpec.from_mapping(explicit, resolved_policy)

    inferred = parse_narrative_to_module_params(narrative, resolved_policy)
    resolved = dict(inferred)
    resolved.update(explicit)
    return ModuleCreationSpec.from_mapping(resolved, resolved_policy)


def _ai_driven_module_creation_impl(
    params: Dict[str, Any],
    progress_callback=None,
    *,
    policy: Any = "game",
    prepare_candidate: Optional[Callable[[Path, str], Any]] = None,
    result_details: Optional[Dict[str, Any]] = None,
) -> tuple[bool, Optional[str]]:
    """Build and atomically publish one validated module from hidden workspace.

    Args:
        params: Narrative plus optional snake-case typed toolkit values.
        progress_callback: Optional callback function for progress updates
        policy: ``game`` for the DM action or ``toolkit`` for manual builds.
        result_details: Optional metadata filled after the final publish rename.

    Returns:
        tuple[bool, Optional[str]]: (success_status, module_name)
        The returned name is the atomic publisher's exact allocated final name.
        A successful return means the complete module directory is already live.
    """
    module_name = None
    try:
        if not isinstance(params, dict):
            raise ModuleCreationContractError(
                "module creation parameters must be an object"
            )
        resolved_policy = get_module_creation_policy(policy)
        # #204: the scope this build's advisory calls (T104, T123) bind, by
        # entry. An in-game build binds the live scope its action runs under,
        # read once here, so a Load that replaces the turn stops the build
        # instead of moving its later calls onto the next turn. Any other build
        # owns its scope (ModuleBuilder._provider_binding). #2011: the live
        # scope read here is the build's own scope (ai_driven_module_creation).
        provider_binding = None
        if resolved_policy.name == "game":
            from utils.capture.live_provider_call import get_live_provider_scope

            live_scope = get_live_provider_scope()
            if live_scope is not None:
                provider_binding = (live_scope, None)

        # Report progress if callback provided
        if progress_callback:
            progress_callback(
                {
                    "stage": 0,
                    "total_stages": 9,
                    "stage_name": "Initializing",
                    "percentage": 0,
                    "message": "Starting module creation...",
                }
            )
        # Check if we have a narrative to parse
        narrative = params.get("narrative") or params.get("concept")
        if not narrative:
            raise ModuleCreationFailedError(
                "A module concept or narrative is required."
            )

        # Typed toolkit values come before inference; a complete typed set
        # skips T030. Only T030 reads the narrative (D-KW-7).
        if progress_callback:
            progress_callback(
                {
                    "stage": 1,
                    "total_stages": 9,
                    "stage_name": "Parsing narrative",
                    "percentage": 11,
                    "message": "Analyzing narrative to extract module parameters...",
                }
            )
        spec = _resolve_module_creation_spec(narrative, params, resolved_policy)
        # #2018: the arm and the provider this build started on
        from utils.build_inputs import build_provider, build_story_first

        use_story_first = build_story_first()
        story_first_provider = None
        if use_story_first:
            story_first_provider = build_provider()
        module_name = spec.module_name
        num_areas = spec.num_areas
        locations_per_area = spec.locations_per_area
        build_scope = _bound_build_scope()
        if build_scope is not None:
            # #2011: the build's bound, now that the spec gives its size.
            build_scope.set_bound(build_attempt_bound(
                "story_first" if use_story_first else "legacy",
                num_areas, locations_per_area,
            ))
        level_range = spec.level_range
        adventure_type = spec.adventure_type
        plot_themes = spec.plot_themes
        per_area_locations = params.get("per_area_locations")
        if per_area_locations is not None:
            if resolved_policy.name != "toolkit":
                raise ModuleCreationContractError(
                    "per_area_locations is available only to the toolkit policy"
                )
            if (
                not isinstance(per_area_locations, list)
                or len(per_area_locations) != num_areas
                or any(
                    type(value) is not int
                    or not (
                        resolved_policy.min_locations_per_area
                        <= value
                        <= resolved_policy.max_locations_per_area
                    )
                    for value in per_area_locations
                )
            ):
                raise ModuleCreationContractError(
                    "per_area_locations must contain one valid integer per area"
                )

        # The story-first path gives every area the same number of places: numbers
        # per area are a wish, and it takes their average (half goes up).
        story_locations = locations_per_area
        if per_area_locations:
            story_locations = (2 * sum(per_area_locations) + num_areas) // (2 * num_areas)
            if use_story_first and len(set(per_area_locations)) > 1:
                info(
                    f"Story-first: {story_locations} places in every area, for the wished {per_area_locations}",
                    category="module_creation",
                )

        # Enhance the concept with AI-provided context
        enhanced_concept = f"{narrative}"
        if adventure_type:
            enhanced_concept += f" This is primarily a {adventure_type} adventure."
        if level_range:
            enhanced_concept += f" Designed for characters level {level_range.get('min', 3)} to {level_range.get('max', 5)}."
        if plot_themes:
            enhanced_concept += f" Key themes include: {plot_themes}."

        debug(
            f"MODULE_CREATION: AI-driven module creation starting for '{module_name}'",
            category="module_creation",
        )

        # The builder of the candidate being published, for the publication
        # step's module declaration (set per attempt by build_candidate).
        builder_holder: Dict[str, Any] = {}
        casting_scheduled = False

        def build_candidate(
            candidate_path: Path,
            final_name: str,
            *,
            story_first_path: bool,
        ) -> Dict[str, Any]:
            nonlocal casting_scheduled
            if progress_callback:
                progress_callback(
                    {
                        "stage": 2,
                        "total_stages": 9,
                        "stage_name": "Configuring builder",
                        "percentage": 22,
                        "message": f"Setting up module: {final_name}...",
                    }
                )

            config = BuilderConfig(
                module_name=final_name,
                num_areas=num_areas,
                locations_per_area=locations_per_area,
                output_directory=os.fspath(candidate_path),
                verbose=True,
            )
            if progress_callback:
                progress_callback(
                    {
                        "stage": 3,
                        "total_stages": 9,
                        "stage_name": "Creating builder",
                        "percentage": 33,
                        "message": "Initializing module builder...",
                    }
                )
            builder = ModuleBuilder(config)
            builder.provider_binding = provider_binding
            builder_holder["builder"] = builder
            if per_area_locations is not None:
                builder.per_area_locations = list(per_area_locations)

            if progress_callback:

                def wrapped_callback(status, message):
                    """Convert the low-level callback to the web progress shape."""
                    stage_map = {
                        "initializing": 4,
                        "base_structure": 5,
                        "areas": 5,
                        "plot": 6,
                        "npcs": 6,
                        "finalizing": 7,
                    }
                    stage = stage_map.get(status, 5)
                    progress_callback(
                        {
                            "stage": stage,
                            "total_stages": 9,
                            "stage_name": status.title(),
                            "percentage": int((stage / 9) * 100),
                            "message": message,
                        }
                    )

                builder.progress_callback = wrapped_callback

            if progress_callback:
                progress_callback(
                    {
                        "stage": 4,
                        "total_stages": 9,
                        "stage_name": "Building module",
                        "percentage": 44,
                        "message": "Starting module generation process...",
                    }
                )
            if story_first_path:
                from core.generators.story_first.contracts import StorySeed

                story_seed = StorySeed(
                    seed_id=final_name,
                    concept=narrative,
                    module_controls={
                        "numAreas": num_areas,
                        "locationsPerArea": story_locations,
                        "levelMin": level_range.get("min", 3),
                        "levelMax": level_range.get("max", 5),
                        "adventureType": adventure_type,
                        "plotThemes": plot_themes,
                    },
                    campaign_context={
                        "partyNames": builder.get_party_members(),
                    },
                )
                builder._build_story_first_module(
                    enhanced_concept,
                    story_seed,
                    story_first_provider,
                )
            else:
                builder.build_module(enhanced_concept)

            assigned_path = candidate_path.resolve(strict=False)
            actual_path = Path(builder.config.output_directory).resolve(strict=False)
            if builder.config.module_name != final_name or actual_path != assigned_path:
                raise RuntimeError(
                    "Low-level module builder escaped its assigned identity"
                )

            if progress_callback:
                progress_callback(
                    {
                        "stage": 7,
                        "total_stages": 9,
                        "stage_name": "Finalizing",
                        "percentage": 77,
                        "message": "Finalizing module data...",
                    }
                )

            plot_file_path = candidate_path / "module_plot.json"
            if not plot_file_path.exists():
                unified_plot = {
                    "plotTitle": builder.module_data.get(
                        "moduleName", final_name.replace("_", " ")
                    ),
                    "mainObjective": builder.module_data.get("mainPlot", {}).get(
                        "mainObjective", "Complete the adventure"
                    ),
                    "plotPoints": [],
                }
                plot_id_counter = 1
                for area_id, plot_data in builder.plots_data.items():
                    for source_point in plot_data.get("plotPoints", []):
                        plot_point = dict(source_point)
                        plot_point["id"] = f"PP{plot_id_counter:03d}"
                        plot_point["areaId"] = area_id
                        unified_plot["plotPoints"].append(plot_point)
                        plot_id_counter += 1
                if not safe_write_json(str(plot_file_path), unified_plot):
                    raise OSError("Could not create the unified module plot")
                info(
                    "SUCCESS: Created unified module_plot.json with "
                    f"{len(unified_plot['plotPoints'])} plot points",
                    category="module_creation",
                )
            from core.generators.module_generator import CreatorCasting

            builder.creator_casting = CreatorCasting()
            if not casting_scheduled:
                casting_scheduled = True
                builder.creator_casting.choose(candidate_path, builder._provider_binding(),
                                               builder.npc_identity_decisions)
            from core.generators.quest_writer import plan_quests

            builder.quest_plan = plan_quests(builder, candidate_path, progress_callback)
            return {"output_directory": os.fspath(candidate_path)}

        result = _run_managed_module_build(
            requested_name=module_name,
            story_first_candidate=lambda candidate_path, final_name: build_candidate(
                candidate_path,
                final_name,
                story_first_path=True,
            ),
            compatible_candidate=lambda candidate_path, final_name: build_candidate(
                candidate_path,
                final_name,
                story_first_path=False,
            ),
            prepare_registry_fn=_publication_step(prepare_candidate, builder_holder),
            use_story_first=use_story_first,
            progress_callback=progress_callback,
            on_fallback=lambda: (
                # #2011: the compatible generator's calls join the bound.
                build_scope.add_bound(
                    build_attempt_bound("fallback", num_areas, locations_per_area)
                )
                if build_scope is not None else None
            ),
        )
        module_name = result.module_name
        casting = builder_holder["builder"].creator_casting
        details = casting.published_details(result.workspace_path.parent / module_name)
        not_open_yet = None
        if prepare_candidate is None or builder_holder["check_later"]:
            # The registry has no entry for it: the start of the game checks and joins it.
            from utils.module_title import finished_line, not_open_yet_line

            not_open_yet = (not_open_yet_line if builder_holder["check_later"] else finished_line)(module_name)
        if result_details is not None:
            result_details["creatorMarks"] = details
            if not_open_yet:
                result_details["notOpenYet"] = not_open_yet
        info(f"Creator in-service marks for {module_name}: {details}", category="module_creation")
        info(
            f"SUCCESS: Module '{module_name}' created and published",
            category="module_creation",
        )

        if progress_callback:
            try:
                progress_callback(
                    {
                        "stage": 8,
                        "total_stages": 9,
                        "stage_name": "Published",
                        "percentage": 88,
                        "status": "running",
                        "terminal": False,
                        "message": not_open_yet or f"Module {module_name} published successfully.",
                    }
                )
            except Exception as late_stop:
                # #204: the module is already live (the rename landed). A
                # Cancel or stop raised now cannot undo that, and reporting a
                # failure would invite a retry that builds a duplicate.
                warning(
                    f"Module '{module_name}' is live; a stop after publication was "
                    f"not applied ({type(late_stop).__name__})",
                    category="module_creation",
                )

        return True, module_name

    except (
        ModuleCreationRecoveryRequiredError,
        ModuleCreationCancelledError,
        ModuleCreationBusyError,
    ):
        raise
    except Exception as e:
        from utils.provider_errors import BuildCeilingReached

        # The atomic publisher retires only its exact UUID-owned workspace.
        # No path-derived recursive cleanup is permitted here.
        cause = _build_end_cause(e)
        known = isinstance(e, (ModuleCreationContractError, ModuleCreationFailedError))
        message = _toolkit_stop_line() or (str(e) if known else "Module creation failed")
        raise ModuleCreationFailedError(message) from (
            cause if isinstance(cause, BuildCeilingReached) else None
        )


def _toolkit_stop_line():
    """#1995 F3: after a connection give-up in a build outside the game, the
    class line with the toolkit tail; None otherwise. An in-game build
    (createNewModule) builds its own line from the state."""
    from utils.openai_usage_tracker import build_connection_state

    state = build_connection_state()
    if state is None or state.stopped_class is None or state.in_game:
        return None
    from utils.provider_errors import connection_notice

    return connection_notice(state.stopped_class, state.provider, "toolkit_build")


_INITIAL_PROGRESS = {
    "stage": 0,
    "total_stages": 9,
    "stage_name": "Initializing",
    "percentage": 0,
}


def _toolkit_retry_hook(state, progress_callback):
    """#1995 F3: give a build outside the game a retry-notice hook, unless one
    is set (createNewModule's own). Returns the callback the build uses.

    The hook shows the retry sentence at the stage the build is in, with that
    stage's percentage (the last payload the entry's callback was given);
    with no callback (the interactive builder) it prints the sentence. It
    never raises: a broken page cannot stop a build.
    """
    if state.progress_notice is not None:
        return progress_callback
    if progress_callback is None:

        def print_notice(message, notice):
            try:
                print(message)
            except Exception:
                pass

        state.progress_notice = print_notice
        return None
    last = dict(_INITIAL_PROGRESS)

    def remembering(payload):
        if isinstance(payload, dict):
            for key in _INITIAL_PROGRESS:
                if key in payload:
                    last[key] = payload[key]
        return progress_callback(payload)

    def notice_hook(message, notice):
        try:
            progress_callback({**last, "message": message, "notice": notice})
        except Exception:
            pass

    state.progress_notice = notice_hook
    return remembering


@contextmanager
def _in_game_build_scope(policy, build_id, fence=None):
    """#2011: an in-game build (policy "game", under a live scope) runs on its
    own provider scope, bounded at the policy's largest module until its spec
    is known; any other build runs as before. ``fence``: one already claimed
    for this build (#2021); it binds the build with or without a live scope."""
    from utils.capture.live_provider_call import bind_build_scope, build_fence, get_live_provider_scope

    try:
        resolved = get_module_creation_policy(policy)
    except Exception:
        resolved = None  # the build reports a bad policy itself, as before
    parent = get_live_provider_scope()
    if resolved is None or resolved.name != "game" or (parent is None and fence is None):
        yield None
        return
    from utils.build_inputs import build_story_first

    # #2018: the scope's parent is the build's fence: the starting turn, the
    # game epoch at the start, and the quit stop flag.
    with build_fence(parent, fence) as fence, bind_build_scope(fence, build_id) as scope:
        scope.set_bound(build_attempt_bound(
            "story_first" if build_story_first() else "legacy",
            resolved.max_areas, resolved.max_locations_per_area,
        ))
        yield scope


def ai_driven_module_creation(
    params: Dict[str, Any],
    progress_callback=None,
    *,
    policy: Any = "game",
    prepare_candidate: Optional[Callable[[Path, str], Any]] = None,
    fence=None,
    inputs=None,
    result_details: Optional[Dict[str, Any]] = None,
) -> tuple[bool, Optional[str]]:
    """Run a module build inside exactly one nested-safe usage scope.

    ``fence`` and ``inputs`` (#2021): a fence the caller already claimed and
    inputs it already took; None (the default) takes both here, as before.

    The in-game action owns a wider scope that continues through publication,
    so this wrapper must not record a premature terminal event when a context is
    already active.  Direct toolkit callers receive their own build-only scope
    and a sanitized ``generated`` or ``failed`` terminal outcome.
    """

    from utils.openai_usage_tracker import (
        get_module_build_usage_context,
        mark_module_build_outcome,
        module_build_usage_scope,
    )
    from utils.build_inputs import build_inputs

    owns_usage_scope = get_module_build_usage_context() is None
    with module_build_usage_scope() as context:
        # #1995 F3: every build entry stops after a connection give-up, as
        # createNewModule's does (same context there, already armed).
        context.connection.armed = True
        progress_callback = _toolkit_retry_hook(context.connection, progress_callback)
        try:
            # #2018: the build's inputs are taken here, before the arm is chosen
            with build_inputs(inputs), _in_game_build_scope(
                policy, context.build_id, fence
            ):
                result = _ai_driven_module_creation_impl(
                    params,
                    progress_callback=progress_callback,
                    policy=policy,
                    prepare_candidate=prepare_candidate,
                    **({"result_details": result_details} if result_details is not None else {}),
                )
        except Exception:
            if owns_usage_scope:
                mark_module_build_outcome("failed")
            raise

        if owns_usage_scope:
            mark_module_build_outcome("generated" if result[0] else "failed")
        return result


if __name__ == "__main__":
    main()
