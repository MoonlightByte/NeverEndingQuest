# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
# This software is subject to the terms of the Fair Source License.

# ============================================================================
# CONVERSATION_UTILS.PY - AI CONTEXT MANAGEMENT LAYER
# ============================================================================
# 
# ARCHITECTURE ROLE: AI Integration Layer - Context and History Management
# 
# This module manages AI conversation context, history compression, and
# memory optimization to maintain coherent long-term game sessions while
# respecting AI model token limitations.
# 
# KEY RESPONSIBILITIES:
# - Conversation history management and persistence
# - Intelligent context trimming and compression
# - Game state synchronization with AI context
# - Memory optimization for long-running sessions
# - Context rebuilding after session interruptions
# - Character data formatting for AI consumption
# 
# CONTEXT MANAGEMENT STRATEGY:
# - Rolling conversation window with intelligent pruning
# - Key game state preservation across context reductions
# - Selective history compression based on importance
# - Real-time context size monitoring and optimization
# 
# INFORMATION ARCHITECTURE DESIGN:
# - SYSTEM MESSAGES: Static character reference data (stats, abilities, spells)
# - DM NOTES: Dynamic, frequently-changing data (HP, spell slots, status)
# - SEPARATION PRINCIPLE: Prevents AI confusion from conflicting data versions
# - SINGLE SOURCE OF TRUTH: DM Note is authoritative for current character state
# 
# DATA SEPARATION STRATEGY:
# System Messages (Static Reference):
#   - Ability scores, skills, proficiencies
#   - Class features, racial traits, equipment lists
#   - Spellcasting ability/DC/bonus, known spells
#   - Personality traits, background information
# 
# DM Notes (Dynamic Current State):
#   - Current/max hit points
#   - Current/max spell slots
#   - Active conditions and temporary effects
#   - Real-time combat status
# 
# COMPRESSION TECHNIQUES:
# - Adventure summary generation for long-term memory
# - Character state snapshots for quick context rebuilding
# - Important event highlighting and preservation
# - Redundant information removal while preserving continuity
# 
# ARCHITECTURAL INTEGRATION:
# - Core dependency for dm_wrapper.py AI interactions
# - Integrates with main.py for session management
# - Uses file_operations.py for conversation persistence
# - Supports cumulative_summary.py for long-term memory
# 
# AI CONTEXT OPTIMIZATION:
# - Token-aware context management
# - Model-specific optimization strategies
# - Intelligent prompt construction with relevant history
# - Context freshness tracking and stale data removal
# - Conflict prevention through data source separation
# 
# DESIGN PATTERNS:
# - Memento Pattern: Conversation state snapshots
# - Strategy Pattern: Different compression strategies
# - Observer Pattern: Context size change notifications
# - Single Source of Truth: Dynamic data authority separation
# 
# This module ensures AI maintains coherent understanding of ongoing
# adventures while optimizing performance and token usage, and prevents
# confusion through clear separation of static vs dynamic character data.
# ============================================================================

import json
from core.ai import history_markers as hm
import os
import re
from utils.module_path_manager import ModulePathManager
from utils.return_points import module_key
from utils.encoding_utils import safe_json_load, sanitize_dict, sanitize_text
from core.managers.current_location import current_location_data
from utils.character_sheet_contract import normalize_for_runtime
from utils.plot_formatting import format_plot_for_ai
from utils.enhanced_logger import debug, info, warning, error, set_script_name
from utils.transient_filesystem import raise_if_save_stopped
from core.ai.atlas_builder import cached_atlas_for_module, format_atlas_for_conversation
from core.nql.stats import movement as read_movement
from core.combat.down_scene import (
    DOWN_RULES_MARKER,
    PRESENT_MARKERS,
    from_sheets as down_scene_rules_from_sheets,
    present_down_text,
)


def _effects_runtime_view(character_data, *, movement=None):
    try:
        from core.effects.effective import effective_sheet
        return effective_sheet(character_data, movement=movement)
    except Exception:
        pass
    return character_data


def _effect_note(sheet, stat, stored=False, prefix=""):
    """#1520 item 1: the live effects already counted in a shown value, or ""."""
    try:
        from core.effects.effective import effect_note
        return effect_note(sheet, stat, stored=stored, prefix=prefix)
    except Exception:
        return ""



def _signed(value):
    """'+4' / '-1' for an engine-written bonus; 'N/A' when the sheet has none."""
    return f"{value:+d}" if type(value) is int else "N/A"


def _skills_text(sheet):
    """The sheet's skills for the DM: engine bonuses from a dict, names only from a legacy list."""
    skills = sheet.get('skills')
    if isinstance(skills, dict) and skills:
        return ', '.join(f"{skill} {_signed(bonus)}" if type(bonus) is int else str(skill)
                         for skill, bonus in skills.items())
    if isinstance(skills, list) and skills:
        return 'proficient: ' + ', '.join(str(skill) for skill in skills)
    return 'none'


def _expertise_text(sheet):
    expertise = sheet.get('expertise')
    if isinstance(expertise, list) and expertise:
        return ' | EXPERTISE: ' + ', '.join(str(skill) for skill in expertise)
    return ''


def _saves_text(sheet):
    """Saving throws for the DM: the engine's totals when stored, proficient abilities otherwise."""
    totals = sheet.get('savingThrowBonuses')
    proficient = sheet.get('savingThrows') if isinstance(sheet.get('savingThrows'), list) else []
    if isinstance(totals, dict) and totals:
        return ', '.join(f"{ability.capitalize()} {_signed(total)}" for ability, total in totals.items()) + (
            f" (proficient: {', '.join(str(a) for a in proficient)})" if proficient else "")
    return ', '.join(str(a) for a in proficient) if proficient else 'none'


def _roll_modes_text(sheet):
    """The engine's roll modes from conditions; the roll prompt applies them, this only forewarns the DM."""
    modes = sheet.get('rollModes')
    if isinstance(modes, dict) and modes:
        return ' | ROLL MODES (the engine applies these at the roll prompt; never pass them as mode): ' + '; '.join(f"{what}: {mode}" for what, mode in modes.items())
    return ''


def _level_ups_text(sheet):
    """Engine-written: the level-ups the XP has earned (the DM offers levelUp; no arithmetic here)."""
    pending = sheet.get('levelUpsPending')
    if type(pending) is int and pending > 0:
        return f" | LEVEL-UP EARNED ({pending}; offer levelUp)"
    return ''


def _concentration_text(sheet):
    """Code-written: the spell the character concentrates on (the engine saves on damage and ends it everywhere)."""
    record = sheet.get('concentration')
    if isinstance(record, dict) and record.get('name'):
        targets = ', '.join(record.get('targets') or []) or 'self'
        until = f"; until {record['expiration']}" if record.get('expiration') else ''
        return (f" | CONCENTRATING ON: {record['name']} (targets {targets}{until}; one spell at a time, a new one ends it; "
                f"the engine rolls the Constitution save when damage lands and reports it under CHECK RESULTS; never roll it)")
    return ''


def _exhaustion_text(sheet):
    level = sheet.get('exhaustion')
    if type(level) is int and level > 0:
        return f' | EXHAUSTION: level {level} (-{2 * level} on d20 rolls; a long rest removes one level)'
    return ''


def _speed_text(movement):
    if movement.exhaustion:
        return (f"{movement.speed} ft NOW (base {movement.base}, exhaustion level {movement.exhaustion} "
                f"costs {movement.exhaustion_cost})")
    return str(movement.speed)


def _charges_tag(item):
    """"[charges C of M]" for an equipment row with an integer charges object,
    plus how it recharges: the row's typed rate, or its catalog type's rule
    (H2b; a catalog row carries no rate). A catalog charged item whose count
    the engine has not set yet says so; a destroyed unit (quantity 0) says so."""
    if not isinstance(item, dict):
        return ""
    charges = item.get("charges")
    rule = None
    try:
        from core.nql import genesis
        rule = genesis.charge_rule(item)
    except Exception:
        rule = None
    if not isinstance(charges, dict) or type(charges.get("current")) is not int or type(charges.get("max")) is not int:
        if rule is not None and rule.source == "pack" and item.get("quantity") != 0:
            return "[charged; the engine sets its count at first use]"
        return ""
    if item.get("quantity") == 0:
        return "[destroyed; its charges are gone]"
    rate = item.get("rechargeRate")
    rate_text = f", recharges {rate}" if isinstance(rate, str) and rate and rate != "never" else ""
    if not rate_text and rule is not None and rule.source == "pack" and rule.recharges and rule.rate:
        rate_text = f", recharges {rule.rate}"
    return f"[charges {charges['current']} of {charges['max']}{rate_text}]"


def _format_temporary_effects(character_data):
    values = []
    for effect in character_data.get("temporaryEffects", []) or []:
        if not isinstance(effect, dict) or not effect.get("name"):
            continue
        duration = effect.get("duration")
        if effect.get("roundsRemaining") is not None:
            duration = f"{effect['roundsRemaining']} rounds remaining"
        elif effect.get("expiration"):
            duration = f"until {effect['expiration']}"
        values.append(
            f"{effect['name']} ({duration})" if duration else str(effect["name"])
        )
    return ", ".join(values) if values else "none"

# Set script name for logging
set_script_name("conversation_utils")

# ============================================================================
# CAMPAIGN SUMMARY INJECTION
# ============================================================================

def inject_campaign_summaries(new_history, current_module=None):
    """Inject campaign summaries as system messages into conversation history
    
    Args:
        new_history: The conversation history list to append summaries to
        current_module: The current module name to exclude from summaries
    """
    try:
        summaries_dir = "modules/campaign_summaries"
        if os.path.exists(summaries_dir):
            summary_files = [f for f in os.listdir(summaries_dir) if '_summary_' in f and f.endswith('.json')]
            
            # Load all summaries with their completion dates for proper chronological sorting
            summaries_with_dates = []
            for summary_file in summary_files:
                try:
                    summary_path = os.path.join(summaries_dir, summary_file)
                    summary_data = safe_json_load(summary_path)
                    if summary_data and "completionDate" in summary_data:
                        summaries_with_dates.append((summary_data["completionDate"], summary_file, summary_data))
                except Exception as e:
                    debug(f"WARNING: Could not load completion date from {summary_file}", exception=e, category="campaign_context")
            
            # Sort by completion date (chronological order)
            summaries_with_dates.sort(key=lambda x: x[0])
            
            if summaries_with_dates:
                for completion_date, summary_file, summary_data in summaries_with_dates:
                    try:
                        if summary_data and "summary" in summary_data:
                            module_name = summary_data.get("moduleName", "Unknown Module")
                            sequence = summary_data.get("sequenceNumber", 1)
                            
                            # Skip the current module's summaries
                            # Normalize module names for comparison (handle underscore vs space differences)
                            normalized_module_name = module_name.replace('_', ' ')
                            normalized_current = current_module.replace('_', ' ') if current_module else None
                            
                            if normalized_current and normalized_module_name == normalized_current:
                                debug(f"INFO: Skipping summary for current module {module_name}", category="campaign_context")
                                continue
                            
                            # Create the full content for this single chronicle
                            chronicle_content = (
                                f"=== CAMPAIGN CONTEXT ===\n\n"
                                f"--- {module_name} (Chronicle {sequence:03d}) ---\n"
                                f"{summary_data['summary']}"
                            )
                            
                            # Append it as a new, separate system message
                            new_history.append({"role": "system", "content": chronicle_content})
                            
                            debug(f"SUCCESS: Injected chronicle for {module_name} (completed {completion_date}) as a separate system message", category="campaign_context")
                    except Exception as e:
                        debug(f"FAILURE: Could not inject summary {summary_file}", exception=e, category="campaign_context")
            else:
                debug(f"INFO: No campaign summary files found in {summaries_dir}", category="campaign_context")
    except Exception as e:
        debug(f"FAILURE: Error injecting campaign summaries", exception=e, category="campaign_context")

def compress_json_data(data):
    """Compress JSON data by removing unnecessary whitespace."""
    return json.dumps(data, separators=(',', ':'))

def load_json_data(file_path):
    try:
        data = safe_json_load(file_path)
        if data is not None:
            return compress_json_data(data)
        else:
            print(f"{file_path} not found. Returning None.")
            return None
    except json.JSONDecodeError:
        print(f"{file_path} has an invalid JSON format. Returning None.")
        return None


_CANONICAL_COMPANION_CONTEXT_PREFIX = "=== ACTIVE COMPANION CANONICAL CONTEXT ==="

# Closed-world grounding contract (R9). Governs BOTH the passive `memories` rows and
# any `recalled` rows below: a companion may state as remembered ONLY what appears
# here, so the DM cannot fabricate shared history from nothing or from a player's
# unverified claim.
_MEMORY_GROUNDING_CONTRACT = (
    "MEMORY GROUNDING (authoritative): A companion may recall as memory ONLY the "
    "events listed in their 'memories'/'recalled' entries below; 'what' is the shared "
    "fact and 'youRecall' is that companion's own remembered detail. If the player "
    "references a past event that is NOT listed for that companion, the companion does "
    "not clearly recall it -- react with genuine in-character uncertainty (\"remind me "
    "when that was?\"), never invent or confirm a shared past. A player's assertion "
    "about the past is UNVERIFIED unless it matches an entry here; do not treat it as "
    "true. Never paste these lines verbatim; voice them naturally."
)


def _latest_player_input(conversation_history):
    from core.npc.voice_context import _raw_player_text

    for message in reversed(conversation_history):
        if isinstance(message, dict) and message.get("role") == "user":
            value = _raw_player_text(message)
            if value:
                return value
    return ""


def _companion_memory_rows(npc_id, episode_store, relationship_store,
                           current_location_id=None, current_module=None):
    """Top pinned/salient episodic memories for one NPC, rendered against the shared
    canonical episode (headline is the factual authority; personalLine is the NPC's
    own colouring). Cheap reads only, fail-open. This is Phase 3 default injection --
    the memories that proactively colour the DM's per-turn context.

    When `current_location_id` is set, memories at the party's CURRENT location are
    boosted above other (equally pinned) memories -- returning to a place surfaces
    what happened there -- while pinned peaks from elsewhere still surface (a boost,
    not a filter). Ties break toward the finer-grained episode. A memory is at the
    current location only when its module key and location id match the current
    ones; an empty current module or location id matches nothing."""
    if not npc_id or episode_store is None or relationship_store is None:
        return []
    try:
        pov = relationship_store.get_pov_episodes(npc_id)
    except Exception:
        return []
    try:
        from core.npc.episode_store import episode_grain_rank
        episodes_index = episode_store.snapshot().get("episodes", {})
    except Exception:
        return []
    current_module_key = module_key(current_module)
    enriched = []
    for row in pov:
        canonical = episodes_index.get(row.get("episodeId"))
        if not canonical:
            continue
        here = (
            bool(current_module_key)
            and bool(current_location_id)
            and module_key(canonical.get("module")) == current_module_key
            and canonical.get("locationId") == current_location_id
        )
        enriched.append((row, canonical, here, episode_grain_rank(canonical)))
    enriched.sort(
        key=lambda t: (
            bool(t[0].get("pinned")),
            t[2],                               # at current location
            t[0].get("salienceScore", 0.0),
            -t[3],                              # finer grain wins ties
        ),
        reverse=True,
    )
    selected = [
        item
        for item in enriched
        if item[0].get("pinned")
        or item[2]
        or item[0].get("salienceScore", 0.0) > 0
    ]
    rows = []
    for row, canonical, _here, _grain in selected:
        rows.append(
            {
                "where": canonical.get("locationName", ""),
                "what": canonical.get("headline", ""),
                "youRecall": row.get("personalLine", ""),
                "feeling": row.get("povTag", ""),
            }
        )
    return rows


def _recalled_rows_for_npc(npc_id, episodes):
    """Render targeted-recall episodes for one NPC (their own fact line as youRecall)."""
    rows = []
    for episode in episodes:
        you = ""
        for fact in episode.get("salientFacts", []) or []:
            subject = fact.get("subject") if isinstance(fact, dict) else None
            if isinstance(subject, dict) and subject.get("id") == npc_id:
                you = fact.get("oneLine", "")
                break
        rows.append(
            {
                "where": episode.get("locationName", ""),
                "what": episode.get("headline", ""),
                "youRecall": you,
            }
        )
    return rows


def _canonical_context_row(packet, episode_store=None, relationship_store=None,
                           recalled_episodes=None, current_location_id=None,
                           current_module=None):
    """Project one canonical packet without vectors or private working memory."""
    npc = packet["npc"]
    context = packet["context"]
    evidence = []
    for record in packet["relationship"].get("recentEvents", []):
        evidence.append(
            {
                "actor": record.get("actor", ""),
                "target": record.get("target", ""),
                "eventType": record.get("eventType"),
                "magnitude": record.get("magnitude"),
                "witnessed": bool(record.get("witnessed")),
                "summary": record.get("summary", ""),
            }
        )
    row = {
        "npc": {
            "id": npc["id"],
            "name": npc["name"],
            "role": npc["role"],
        },
        "profile": npc["profile"],
        "relationshipEvidence": evidence,
        "currentGoals": context.get("currentGoals", []),
    }
    memories = _companion_memory_rows(
        npc["id"], episode_store, relationship_store,
        current_location_id=current_location_id,
        current_module=current_module,
    )
    if memories:
        row["memories"] = memories
    if recalled_episodes:
        recalled = _recalled_rows_for_npc(npc["id"], recalled_episodes)
        if recalled:
            row["recalled"] = recalled
    return row


def _build_canonical_companion_context_message(
    party_tracker_data,
    conversation_history,
    *,
    relationship_store,
    path_manager,
    json_loader,
    prepared_recall_by_npc=None,
    retry_matching_fallback=True,
):
    from core.npc.voice_context import build_ooc_packets_for_turn

    members = party_tracker_data.get("partyMembers", [])
    first_member = members[0] if isinstance(members, list) and members else ""
    player_name = (
        str(first_member.get("name") or "").strip()
        if isinstance(first_member, dict)
        else str(first_member or "").strip()
    )
    if not player_name:
        return None
    packets = build_ooc_packets_for_turn(
        party_tracker_data=party_tracker_data,
        player_name=player_name,
        raw_input=_latest_player_input(conversation_history),
        location_data=None,
        conversation_prefix=conversation_history,
        path_manager=path_manager,
        json_loader=json_loader,
        relationship_store=relationship_store,
        retry_matching_fallback=retry_matching_fallback,
    )
    episode_store = None
    try:
        from core.npc.episode_store import EpisodeStore

        candidate_store = EpisodeStore()
        episode_store = None if candidate_store.read_only else candidate_store
    except Exception:
        episode_store = None
    try:
        current_location_id = str(
            (party_tracker_data.get("worldConditions") or {}).get("currentLocationId") or ""
        ) or None
    except Exception:
        current_location_id = None
    current_module = party_tracker_data.get("module")
    if prepared_recall_by_npc is None:
        recalled_by_npc = {}
    else:
        recalled_by_npc = dict(prepared_recall_by_npc)
    rows = []
    for packet in packets:
        candidate_rows = rows + [
            _canonical_context_row(
                packet,
                episode_store=episode_store,
                relationship_store=relationship_store,
                recalled_episodes=recalled_by_npc.get(packet.get("npc", {}).get("id")),
                current_location_id=current_location_id,
                current_module=current_module,
            )
        ]
        rows = candidate_rows
    if not rows:
        return None
    any_memories = any(("memories" in r or "recalled" in r) for r in rows)
    contract = (_MEMORY_GROUNDING_CONTRACT + "\n") if any_memories else ""
    content = (
        _CANONICAL_COMPANION_CONTEXT_PREFIX
        + "\n"
        + contract
        + json.dumps(rows, ensure_ascii=True, separators=(",", ":"))
        + "\n==="
    )
    return {"role": "system", "content": content}


def build_companion_memory_message(
    party_tracker_data,
    conversation_history,
    *,
    relationship_store=None,
    path_manager=None,
    json_loader=safe_json_load,
    prepared_recall_by_npc=None,
    retry_matching_fallback=True,
):
    """Select active context from the sole canonical relationship store."""
    try:
        from core.npc.relationship_store import RelationshipStore

        store = relationship_store or RelationshipStore()
        if not store.path.exists() or store.read_only:
            warning(
                "Canonical companion memory is unavailable; omitting memory context "
                "until lifecycle repair completes",
                category="memory",
            )
            return None
        module_name = str(party_tracker_data.get("module") or "").replace(" ", "_")
        manager = path_manager or ModulePathManager(module_name)
        return _build_canonical_companion_context_message(
            party_tracker_data,
            conversation_history,
            relationship_store=store,
            path_manager=manager,
            json_loader=json_loader,
            prepared_recall_by_npc=prepared_recall_by_npc,
            retry_matching_fallback=retry_matching_fallback,
        )
    except Exception as exc:
        warning(
            f"Failed to inject canonical companion context (non-fatal): {exc}",
            category="memory",
        )
        return None

def _loot_for_view(location, party_tracker_data):
    """P3a: (the location with its shipped rows bridged (#2394,
    item_catalog.bridged_location), its lootItems as the DM sees them with the
    remaining count or None when it has none, whether they all resolved
    (#2394)); read with the turn's (or the welcome's) control-scope wait."""
    from core.managers.item_acquisition import loot_view_status
    from utils.capture.live_provider_call import (
        _interruptible_wait, get_active_welcome_scope, get_live_provider_scope,
    )

    def wait():
        _interruptible_wait(0.25, get_live_provider_scope() or get_active_welcome_scope(),
                            "Reading the module's items...")

    from core.nql import item_catalog

    party = party_tracker_data if isinstance(party_tracker_data, dict) else {}
    location = item_catalog.bridged_location(location, party.get("module"), wait=wait)
    if not location.get("lootItems"):
        return location, None, True
    loot, complete = loot_view_status(location, party.get("module"), party, wait=wait)
    return location, loot, complete


# S8 R7: the kinds of context message the reply loop may keep stale
# (hm.CONTEXT_STALE_FIELD values).
_STALE_LOCATION = "location"
_STALE_ATLAS = "atlas"
_STALE_PRESENT = "present"
_STALE_PLOT = "plot"
_PLOT_MARKER = "=== ADVENTURE PLOT STATUS ==="


def _location_context_message(party_tracker_data, current_area_id, current_location_id, *, busy_raises=None):
    """The "Current Location:" system message for the party's place, or None
    when there is none to show. The current location comes from #448's one
    reader, sanitized as this history always read it, with lootItems resolved
    from the raw record. S8 R7: ``busy_raises`` bounds the engine read and
    raises that class when the transition fence stays busy."""
    current_location = None
    loot = None
    loot_complete = True
    if current_area_id and current_location_id:
        current_location = current_location_data(party_tracker_data, consumer="update_conversation_history")
        if current_location is not None:
            current_location, loot, loot_complete = _loot_for_view(current_location, party_tracker_data)
            from utils.completed_scenes import project
            current_location = project(party_tracker_data.get("module"), sanitize_dict(current_location))
    if not current_location:
        return None
    # Create a filtered copy for conversation history, omitting adventureSummary to reduce tokens.
    # C3: adjacency is told once, by the atlas; the connectivity fields are omitted here.
    location_for_conversation = {k: v for k, v in current_location.items()
                                 if k not in ('adventureSummary', 'connectivity', 'areaConnectivity', 'areaConnectivityId', 'lootItems')}
    if loot is not None:
        location_for_conversation["lootItems"] = loot
        if not loot_complete:
            # #2394 C: the authored lootItems did not all resolve.
            location_for_conversation["lootItemsIncomplete"] = True
    # The engine's record of what became of each group here replaces the
    # per-fight encounter entries (the adventure summary keeps the story).
    # Absent only while the engine or its document is unavailable.
    try:
        from core.nql import occupants as _occupants
        _record = _occupants.location_record(
            current_location_id, party_tracker_data.get("module", "") if party_tracker_data else "",
            busy_raises=busy_raises,
        )
    except Exception as _exc:  # the context is never the reason a turn stops
        if busy_raises is not None and isinstance(_exc, busy_raises):
            raise
        warning(f"[update_conversation_history] roster record unavailable: {_exc}",
                category="conversation_history")
        _record = None
    if _record is not None:
        # P4-f: who is here is the engine's view (`occupants`, with the
        # authored description joined by id); the authored lists stay in
        # the file, unread for state.
        for _authored_list in ("encounters", "monsters", "npcs"):
            location_for_conversation.pop(_authored_list, None)
        location_for_conversation.update(_record)
    return {
        "role": "system",
        "content": f"Current Location:\n{compress_json_data(location_for_conversation)}\n"
    }


def _is_location_message(message):
    return (isinstance(message, dict) and message.get("role") == "system"
            and str(message.get("content", "")).startswith("Current Location:"))


def _is_atlas_message(message):
    return (isinstance(message, dict) and message.get("role") == "system"
            and "COMPLETE MODULE WORLD ATLAS" in str(message.get("content", "")))


def _kept_location_message(conversation_history):
    """S8 R7: the newest location message of this history, kept and marked
    stale; with none, an empty one marked stale (rebuilt before any request)."""
    for message in reversed(conversation_history):
        if _is_location_message(message):
            kept = dict(message)
            kept[hm.CONTEXT_STALE_FIELD] = _STALE_LOCATION
            return kept
    return {"role": "system", "content": "Current Location:\n", hm.CONTEXT_STALE_FIELD: _STALE_LOCATION}


def _marked_atlas(messages):
    """S8 R7: the messages with each atlas message kept and marked stale."""
    return [dict(m, **{hm.CONTEXT_STALE_FIELD: _STALE_ATLAS}) if _is_atlas_message(m) else m
            for m in messages]


def _atlas_context_message(party_tracker_data, *, busy_raises=None):
    """The atlas system message for the party's module, or None."""
    module = party_tracker_data.get("module", "").replace(" ", "_") if party_tracker_data else None
    if not module:
        return None
    try:
        atlas = cached_atlas_for_module(module, busy_raises=busy_raises)
    except Exception as exc:
        if busy_raises is not None and isinstance(exc, busy_raises):
            raise
        warning(f"Could not build atlas for {module}: {exc}")
        return None
    return {"role": "system", "content": format_atlas_for_conversation(atlas)} if atlas else None


def _kept_plot_message(history):
    """S8 R7: the newest plot status block, marked stale (an empty marked one
    when there is none), for an update whose plot read stayed busy."""
    for message in reversed(history or []):
        if (isinstance(message, dict) and message.get("role") == "system"
                and _PLOT_MARKER in str(message.get("content", ""))):
            kept = dict(message)
            kept[hm.CONTEXT_STALE_FIELD] = _STALE_PLOT
            return kept
    return {"role": "system", "content": _PLOT_MARKER + "\n", hm.CONTEXT_STALE_FIELD: _STALE_PLOT}


def mark_quest_context(conversation_history):
    """The quest record has changed since these messages were built: the room and
    the plot status are marked stale, and refresh_stale_context rebuilds them
    before the next DM request."""
    for index, message in enumerate(conversation_history):
        if _is_location_message(message):
            kind = _STALE_LOCATION
        elif (isinstance(message, dict) and message.get("role") == "system"
                and _PLOT_MARKER in str(message.get("content", ""))):
            kind = _STALE_PLOT
        else:
            continue
        conversation_history[index] = dict(message, **{hm.CONTEXT_STALE_FIELD: kind})


def refresh_stale_context(conversation_history, *, busy_raises=None):
    """S8 R7: rebuild the context messages the reply loop kept stale.

    A message carrying hm.CONTEXT_STALE_FIELD was kept from an earlier turn
    because the engine stayed busy (update_conversation_history(bounded=True)),
    or the quest record has changed since (mark_quest_context).
    No DM request is sent with one: this rebuilds each kept kind from the
    engine and the party tracker now and puts it in place of the kept one.
    ``busy_raises`` bounds the engine reads and raises that class when the
    transition fence stays busy; the history is not changed then. True when
    something was rebuilt."""
    kinds = {message.get(hm.CONTEXT_STALE_FIELD) for message in conversation_history
             if isinstance(message, dict) and message.get(hm.CONTEXT_STALE_FIELD)}
    if not kinds:
        return False
    party_tracker_data = safe_json_load("party_tracker.json")
    world = (party_tracker_data or {}).get("worldConditions") or {}
    fresh = {}
    # Every read first: a busy read raises before the history changes.
    if _STALE_LOCATION in kinds:
        fresh[_STALE_LOCATION] = _location_context_message(
            party_tracker_data, world.get("currentAreaId"), world.get("currentLocationId"),
            busy_raises=busy_raises)
    if _STALE_ATLAS in kinds:
        fresh[_STALE_ATLAS] = _atlas_context_message(party_tracker_data, busy_raises=busy_raises)
    if _STALE_PRESENT in kinds:
        module = (party_tracker_data or {}).get("module", "").replace(" ", "_")
        text = present_down_text(party_tracker_data, ModulePathManager(module), busy_raises=busy_raises)
        fresh[_STALE_PRESENT] = {"role": "system", "content": text} if text else None
    if _STALE_PLOT in kinds:
        from utils import quest_record
        module = (party_tracker_data or {}).get("module", "").replace(" ", "_")
        plot = quest_record.module_plot(module, busy_raises=busy_raises)
        fresh[_STALE_PLOT] = {"role": "system", "content": format_plot_for_ai(plot)} if plot else None
    rebuilt, placed = [], set()
    for message in conversation_history:
        kind = message.get(hm.CONTEXT_STALE_FIELD) if isinstance(message, dict) else None
        if not kind:
            rebuilt.append(message)
            continue
        if kind not in placed and fresh.get(kind) is not None:
            rebuilt.append(fresh[kind])
        placed.add(kind)
    conversation_history[:] = rebuilt
    info("[refresh_stale_context] rebuilt the context kept stale: %s" % ", ".join(sorted(str(k) for k in kinds)),
         category="conversation_history")
    return True


def update_conversation_history(
    conversation_history,
    party_tracker_data,
    plot_data,
    module_data,
    *,
    prepared_recall_by_npc=None,
    retry_matching_fallback=True,
    bounded=False,
    plot_busy=False,
):
    # S8 R7: with ``bounded`` (the reply loop's update after each reply) the
    # engine reads for the atlas and the current location wait at most the
    # fail-fast bound. On a busy fence the previous message is kept, marked
    # stale (hm.CONTEXT_STALE_FIELD); no DM request is sent with it, as
    # refresh_stale_context rebuilds it first. ``plot_busy``: the caller's
    # bounded plot read (quest_record.module_plot) gave up, so the previous
    # plot status block is kept the same way.
    busy_raises = None
    if bounded:
        from core.managers.campaign_manager import TransitionFenceBusy
        busy_raises = TransitionFenceBusy
    busy_errors = (busy_raises,) if busy_raises is not None else ()
    # Read the actual system prompt to get the proper identifier
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "prompts", "system_prompt.txt"), "r", encoding="utf-8") as file:
        main_system_prompt_text = file.read().strip()
    
    # Use the first part of the actual system prompt as identifier
    main_prompt_start = main_system_prompt_text[:50]  # First 50 characters as identifier
    
    # Find and remove the primary system prompt (the one that starts with our identifier)
    primary_system_prompt = None
    for msg in conversation_history:
        if msg["role"] == "system" and msg["content"].startswith(main_prompt_start):
            primary_system_prompt = msg
            break
    
    if primary_system_prompt:
        conversation_history.remove(primary_system_prompt)

    # ============================================================================
    # MODULE TRANSITION DETECTION (BEFORE SYSTEM MESSAGE REMOVAL)
    # ============================================================================
    # Check if there's a recent unprocessed module transition marker
    # This indicates we just transitioned and need to load the destination module's archive
    current_module = party_tracker_data.get('module', 'Unknown') if party_tracker_data else 'Unknown'
    
    # Look for a recent module transition marker that hasn't been processed yet
    has_unprocessed_transition = False
    transition_from_module = None
    transition_to_module = None
    transition_tail = []
    
    # Check last few messages for an unprocessed transition marker
    for i in range(max(0, len(conversation_history) - 5), len(conversation_history)):
        if i < len(conversation_history):
            msg = conversation_history[i]
            if hm.is_marker(msg, hm.MODULE_TRANSITION):
                # Found a transition marker - parse it
                import re
                match = re.match(r"Module transition: (.+?) to (.+?)$", msg.get("content", ""))
                if match:
                    transition_from_module = match.group(1)
                    transition_to_module = match.group(2)
                    has_unprocessed_transition = True
                    # Archive switching replaces the source-module history,
                    # but messages produced after the marker belong to the
                    # newly published destination turn. Preserve that
                    # user/assistant tail (especially the seamless arrival)
                    # after selecting the destination archive.
                    transition_tail = [
                        later_msg
                        for later_msg in conversation_history[i + 1 :]
                        if later_msg.get("role") in {"user", "assistant"}
                        and not hm.is_marker(later_msg, *hm.MODULE_KINDS)
                    ]
                    print(f"DEBUG: [update_conversation_history] Found unprocessed transition: {transition_from_module} -> {transition_to_module}")
                    break
    
    print(f"DEBUG: [update_conversation_history] Party tracker module: {current_module}")
    print(f"DEBUG: [update_conversation_history] Has unprocessed transition: {has_unprocessed_transition}")

    # Remove any existing system messages for location, party tracker, plot, map, module data, world state, and campaign context
    # Also remove module transition markers as they're processed separately
    # ALWAYS remove ALL companion memories - they will be freshly injected from file to prevent stale data
    updated_history = []

    for msg in conversation_history:
        # Skip if it's a system message we want to remove
        if msg["role"] == "system" and any(key in msg["content"] for key in [
            "Current Location:",
            "No active location data available",
            "Here's the updated party tracker data:",
            "Here's the current plot data:",
            "=== ADVENTURE PLOT STATUS ===",
            "Here's the current map data:",
            "Here's the module data:",
            "WORLD STATE CONTEXT:",
            "=== CAMPAIGN CONTEXT ==="
        ]):
            continue

        # Skip module transition markers
        if hm.is_marker(msg, *hm.MODULE_KINDS):
            continue

        # ALWAYS remove companion memories - fresh canonical data is injected below.
        if msg["role"] == "system" and (
            "=== COMPANION MEMORIES (Compressed) ===" in msg.get("content", "")
            or _CANONICAL_COMPANION_CONTEXT_PREFIX in msg.get("content", "")
        ):
            debug("Removing existing companion memories (will be refreshed from file)", category="memory")
            continue

        # Keep all other messages
        updated_history.append(msg)

    # Create a new list starting with the primary system prompt
    new_history = [primary_system_prompt] if primary_system_prompt else []

    # Refresh exactly one companion context block immediately after the main prompt.
    # T105: canonical memory is the sole runtime representation.
    try:
        memory_message = build_companion_memory_message(
            party_tracker_data,
            conversation_history,
            prepared_recall_by_npc=prepared_recall_by_npc,
            retry_matching_fallback=retry_matching_fallback,
        )
        if memory_message is not None:
            new_history.append(memory_message)
            if _CANONICAL_COMPANION_CONTEXT_PREFIX in memory_message["content"]:
                debug("Injected selective canonical companion context", category="memory")
    except Exception as exc:
        warning(f"Failed to inject memories (non-fatal): {exc}", category="memory")

    debug(f"VALIDATION: Current module from party tracker: '{current_module}'", category="module_management")
    
    # Module transition detection and marker insertion now happens in action_handler.py
    # This section is preserved for any future module transition logic
    
    # ============================================================================
    # MODULE-SPECIFIC CONVERSATION HISTORY
    # ============================================================================
    # If we found an unprocessed module transition, handle it
    if has_unprocessed_transition and transition_to_module:
        debug(f"STATE_CHANGE: Processing module transition: {transition_from_module} -> {transition_to_module}", category="module_management")
        print(f"DEBUG: [Module Transition] Processing transition from {transition_from_module} to {transition_to_module}")
        print(f"DEBUG: [Party Tracker] Current module in party_tracker: {current_module}")
        
        # ALWAYS clear the conversation history first on module transition
        debug(f"STATE_CHANGE: Clearing conversation history for module transition", category="module_management")
        print(f"DEBUG: [Module Transition] Clearing conversation history")
        updated_history = []
        
        # THEN try to restore from archive if available
        # Use the transition destination module
        destination_module = transition_to_module
        print(f"DEBUG: [Module Transition] Loading conversation for destination module: {destination_module}")
        print(f"DEBUG: [Module Conversation] Loading conversation for destination module: {destination_module}")
        
        archive_dir = "modules/campaign_archives"
        
        # Find the most recent archive for the destination module
        if os.path.exists(archive_dir):
            archive_files = []
            pattern = re.compile(f"{destination_module}_conversation_(\\d{{3}})\\.json")
            
            for filename in os.listdir(archive_dir):
                match = pattern.match(filename)
                if match:
                    sequence_num = int(match.group(1))
                    archive_files.append((sequence_num, filename))
            
            if archive_files:
                # Sort by sequence number and get the most recent
                archive_files.sort(key=lambda x: x[0], reverse=True)
                most_recent_sequence, most_recent_file = archive_files[0]
                
                archive_path = os.path.join(archive_dir, most_recent_file)
                print(f"DEBUG: [Module Transition] Attempting to load archive: {most_recent_file}")
                print(f"DEBUG: [Module Conversation] Loading archive file: {most_recent_file}")
                archive_data = safe_json_load(archive_path)
                
                if archive_data and isinstance(archive_data, dict) and 'conversationHistory' in archive_data:
                    # Extract just the user/assistant messages
                    archived_messages = [
                        msg for msg in archive_data['conversationHistory'] 
                        if msg.get('role') in ['user', 'assistant']
                    ]
                    debug(f"STATE_CHANGE: Loaded {len(archived_messages)} messages from {most_recent_file} for {current_module}", category="module_management")
                    print(f"DEBUG: [Module Transition] Successfully loaded {len(archived_messages)} messages from {most_recent_file}")
                    print(f"DEBUG: [Module Conversation] Successfully loaded {len(archived_messages)} messages from archive")
                    # Replace updated_history with the archived messages
                    updated_history = archived_messages
                else:
                    debug(f"STATE_CHANGE: Starting fresh conversation for {current_module} (archive format issue)", category="module_management")
                    print(f"DEBUG: [Module Transition] Archive format issue with {most_recent_file} - starting fresh")
                    updated_history = []
            else:
                # No archive exists, start fresh
                debug(f"STATE_CHANGE: Starting fresh conversation for {current_module} (no archive found)", category="module_management")
                print(f"DEBUG: [Module Transition] No archive found for {current_module} - starting fresh")
                updated_history = []
        else:
            debug(f"STATE_CHANGE: Starting fresh conversation for {current_module} (archive directory not found)", category="module_management")
            print(f"DEBUG: [Module Transition] Archive directory not found - starting fresh")
            updated_history = []

        updated_history.extend(transition_tail)

    # Insert world state information
    try:
        from core.managers.campaign_manager import CampaignManager, format_campaign_hubs
        campaign_manager = CampaignManager()

        available_modules = campaign_manager.campaign_data.get('availableModules', [])

        # Get current module from actual party_tracker.json file
        current_module = 'Unknown'
        party_tracker_file = "party_tracker.json"
        try:
            if os.path.exists(party_tracker_file):
                party_data = safe_json_load(party_tracker_file)
                if party_data:
                    current_module = party_data.get('module', 'Unknown')
                    # #19: refresh party_tracker_data from disk so the area/location
                    # IDs read further below reflect any module-integration updates
                    # (module_stitcher rewrites location IDs during integration).
                    # Restores the protection lost when CampaignManager's constructor
                    # became side-effect-free (its party_tracker_data is now always
                    # None). Disk is the authoritative post-integration source; this
                    # only rebinds the local, not the caller's variable.
                    party_tracker_data = party_data
        except:
            # Fallback to parameter if file reading fails
            current_module = party_tracker_data.get('module', 'Unknown') if party_tracker_data else 'Unknown'
        
        # C3: other modules are listed once, under INSTALLED MODULE REFERENCES.
        world_state_parts = [f"Current module: {current_module}"]
        if available_modules and [m for m in available_modules if m != current_module]:
            world_state_parts.append("Other installed modules are listed under INSTALLED MODULE REFERENCES; "
                                     "to travel to one, use: 'I travel to [module name]' or similar explicit phrasing")
            
        hub_context = format_campaign_hubs(campaign_manager.campaign_data.get('hubs', {}))
        if hub_context:
            world_state_parts.append(hub_context)
            
        if world_state_parts:
            world_state_message = "WORLD STATE CONTEXT:\n" + "\n".join(world_state_parts)
            new_history.append({"role": "system", "content": world_state_message})
            
    except Exception as e:
        # Don't let world state errors break the conversation system
        pass
    
    # CAMPAIGN SUMMARY INJECTION: Add previous adventure context
    try:
        # Get the current module from party tracker
        current_module_name = party_tracker_data.get('module') if party_tracker_data else None
        inject_campaign_summaries(new_history, current_module_name)
    except Exception as e:
        debug(f"FAILURE: Error injecting campaign summaries", exception=e, category="campaign_context")
    
# Module transition detection now happens before system message removal above

    # Insert plot data with new formatting
    if plot_busy:
        new_history.append(_kept_plot_message(conversation_history))
        warning("[update_conversation_history] the plot read stayed busy; the previous plot status is kept, "
                "marked stale", category="conversation_history")
    elif plot_data:
        formatted_plot = format_plot_for_ai(plot_data)
        new_history.append({"role": "system", "content": formatted_plot})

    # Get the current area and location ID from the party tracker data
    current_area = party_tracker_data["worldConditions"]["currentArea"] if party_tracker_data else None
    current_area_id = party_tracker_data["worldConditions"]["currentAreaId"] if party_tracker_data else None
    current_location_id = party_tracker_data["worldConditions"]["currentLocationId"] if party_tracker_data else None

    # Insert atlas data BEFORE map data for navigation context
    # Always rebuild atlas fresh to ensure it reflects current area data
    atlas_exists = False
    
    # Check new_history for atlas and remove any existing ones
    atlas_indices_new = []
    for i, msg in enumerate(new_history):
        if msg.get("role") == "system" and "COMPLETE MODULE WORLD ATLAS" in msg.get("content", ""):
            atlas_indices_new.append(i)
    
    # Remove ALL existing atlas entries from new_history (we'll add a fresh one)
    if atlas_indices_new:
        debug(f"Found {len(atlas_indices_new)} existing atlas entries in new_history, removing all to rebuild fresh")
        # Remove from back to front to preserve indices
        for idx in reversed(atlas_indices_new):
            del new_history[idx]
    
    # Always rebuild the atlas with current data
    current_module_name = party_tracker_data.get("module", "").replace(" ", "_") if party_tracker_data else None
    if current_module_name:
        try:
            atlas = cached_atlas_for_module(current_module_name, busy_raises=busy_raises)
            if atlas:
                atlas_message = format_atlas_for_conversation(atlas)
                new_history.append({"role": "system", "content": atlas_message})
                debug(f"Inserted atlas with {atlas['statistics']['total_areas']} areas")
        except busy_errors:
            # S8 R7: the engine stayed busy past the bound. The previous atlas
            # stays where it is, marked stale (rebuilt before any request).
            updated_history[:] = _marked_atlas(updated_history)
            warning("Atlas engine read stayed busy; the previous atlas is kept, marked stale")
        except Exception as e:
            warning(f"Could not build atlas for {current_module_name}: {e}")

    # DEPRECATED: Individual map data now replaced by comprehensive world atlas above
    # The atlas provides complete module connectivity in a more readable format
    # if current_area_id:
    #     # Use current module from party tracker for consistent path resolution
    #     path_manager = ModulePathManager(current_module_name)
    #     map_file = path_manager.get_map_path(current_area_id)
    #     map_data = load_json_data(map_file)
    #     if map_data:
    #         map_message = "Here's the current map data:\n"
    #         map_message += f"{map_data}\n"
    #         new_history.append({"role": "system", "content": map_message})

    # The current location (_location_context_message, from #448's one reader).
    if current_area_id and current_location_id:
        try:
            location_message = _location_context_message(
                party_tracker_data, current_area_id, current_location_id, busy_raises=busy_raises)
        except busy_errors:
            # S8 R7: the engine stayed busy past the bound. The previous
            # location message is kept, marked stale; no DM request is sent
            # with it (refresh_stale_context rebuilds it first).
            location_message = _kept_location_message(conversation_history)
            warning("[update_conversation_history] the location record stayed busy; the previous "
                    "location message is kept, marked stale", category="conversation_history")
        if location_message is not None:
            new_history.append(location_message)

    # COMMENTED OUT: Party tracker JSON insertion - redundant information now included in DM Note
    # The DM Note now contains all necessary information in a more readable format:
    # - Date/time with season and contextual time (morning/evening)
    # - Current module name
    # - Current location with area name
    # - Party members and NPCs with roles
    # - Party stats (HP, XP, abilities, spell slots)
    #
    # if party_tracker_data:
    #     # Load calendar system prompt
    #     calendar_info = ""
    #     try:
    #         with open("prompts/calendar.txt", "r", encoding="utf-8") as f:
    #             calendar_info = f.read()
    #     except:
    #         debug("WARNING: Could not load calendar.txt prompt", category="conversation_management")
    #     
    #     party_tracker_message = "Here's the updated party tracker data:\n"
    #     party_tracker_message += f"Party Tracker Data: {compress_json_data(party_tracker_data)}\n"
    #     
    #     # Add calendar information if available
    #     if calendar_info:
    #         party_tracker_message += f"\n{calendar_info}\n"
    #     
    #     new_history.append({"role": "system", "content": party_tracker_message})

    # Add the rest of the conversation history
    debug(f"STATE_CHANGE: update_conversation_history preserving {len(updated_history)} messages", category="conversation_management")
    # Check for module transition messages
    module_transitions = [msg for msg in updated_history if hm.is_marker(msg, *hm.MODULE_KINDS)]
    if module_transitions:
        debug(f"VALIDATION: Found {len(module_transitions)} module transition messages in preserved history", category="module_management")
    else:
        debug("VALIDATION: No module transition messages found in preserved history", category="module_management")
    new_history.extend(updated_history)

    # Final cleanup: Remove any duplicate atlas messages that slipped through
    final_atlas_indices = []
    for i, msg in enumerate(new_history):
        if msg.get("role") == "system" and "COMPLETE MODULE WORLD ATLAS" in msg.get("content", ""):
            final_atlas_indices.append(i)
    
    if len(final_atlas_indices) > 1:
        debug(f"Final cleanup: Found {len(final_atlas_indices)} atlas copies, keeping only the first")
        # Remove all but the first, going backwards to preserve indices
        for idx in reversed(final_atlas_indices[1:]):
            del new_history[idx]
    
    # Generate lightweight chat history for debugging
    generate_chat_history(new_history)

    return new_history

def _single_line(value):
    """Whole text on one line (whitespace collapsed); no slice, no cap (D-242-D)."""
    if value is None or isinstance(value, (bool, list, dict)):
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def _feats_text(feats):
    """Every feat as 'name: description' (D-242-D); non-dict entries as text."""
    parts = []
    for feat in feats or []:
        if isinstance(feat, dict):
            name = _single_line(feat.get("name"))
            desc = _single_line(feat.get("description"))
            if feat.get("grantedSpells"):
                desc += " grantedSpells=" + json.dumps(feat["grantedSpells"], ensure_ascii=True)
            parts.append(f"{name}: {desc}" if desc else name)
        else:
            parts.append(_single_line(feat))
    return ", ".join(parts)


def _spells_text(sheet):
    """SPELLS: each level's spells; a levelled spell carries its repository
    key in brackets, the key a castingResource names (#1840)."""
    from core.nql.resources import keyed_spell_name

    return ', '.join([f"{level}: {', '.join(keyed_spell_name(spell) for spell in spells)}"
                      for level, spells in sheet.get('spellcasting', {}).get('spells', {}).items() if spells])


def _prepared_text(sheet):
    """The PREPARED line under SPELLS, with the same keys: a level-up writes its
    picks only to that list. A sheet that prepares nothing has no such line."""
    from core.nql.resources import keyed_spell_name

    prepared = (sheet.get('spellcasting') or {}).get('preparedSpells')
    if not isinstance(prepared, list) or not prepared:
        return ''
    return '\nPREPARED: ' + ', '.join(str(keyed_spell_name(spell)) for spell in prepared)


def _spell_guidance_message(sheet):
    """r2 13b: the SRD entries of the spells on a player's sheet (never the words).

    #2459: rendered as the saved conversation holds it (safe_json_dump folds
    the SRD text's em dash to " -- "), so a turn that rebuilds the block sends
    the same bytes as a turn that reads it back from the save."""
    try:
        from core.ai.srd_reference import sheet_spell_guidance

        return sanitize_text(sheet_spell_guidance(sheet.get("name"), sheet))
    except Exception as exc:  # noqa: BLE001 - guidance is enrichment; the turn goes on
        warning(f"SRD spell guidance unavailable: {exc}", category="conversation_management")
        return ""


def update_character_data(conversation_history, party_tracker_data, *, bounded=False):
    # S8 R7: with ``bounded`` (the reply loop's update after each reply) the
    # present persons' engine read waits at most the fail-fast bound; on a
    # busy fence the previous entry is kept, marked stale, and
    # refresh_stale_context rebuilds it before any DM request.
    busy_errors = ()
    busy_raises = None
    if bounded:
        from core.managers.campaign_manager import TransitionFenceBusy
        busy_raises = TransitionFenceBusy
        busy_errors = (TransitionFenceBusy,)
    updated_history = conversation_history.copy()

    # Remove old character data
    updated_history = [
        entry
        for entry in updated_history
        if not (
            entry["role"] == "system"
            and ("Here's the updated character data for" in entry["content"]
                 or "Here's the NPC data for" in entry["content"]
                 or DOWN_RULES_MARKER in entry["content"]
                 or entry["content"].startswith(PRESENT_MARKERS)
                 or entry["content"].startswith("SRD spell guidance for "))
        )
    ]

    if party_tracker_data:
        character_data = []
        # D-242 consumer 3: the sheets as loaded this turn, so the down-scene
        # rules entry is rendered from the same values the sheet entries show.
        loaded_sheets = []
        # Get current module from party tracker for consistent path resolution
        current_module = party_tracker_data.get("module", "").replace(" ", "_")
        path_manager = ModulePathManager(current_module)
        
        # Process player characters
        for member in party_tracker_data["partyMembers"]:
            # Normalize name for file access
            from updates.update_character_info import normalize_character_name
            normalized_member = normalize_character_name(member)
            name = member.lower()
            member_file = path_manager.get_character_path(normalized_member)
            try:
                with open(member_file, "r", encoding="utf-8") as file:
                    member_data = json.load(file)
                    
                    # Validate that member_data is a dictionary
                    if not isinstance(member_data, dict):
                        print(f"Warning: {member_file} contains corrupted data (not a dictionary). Skipping.")
                        continue

                    member_data, repaired_fields = normalize_for_runtime(member_data, character_type="player")
                    movement = read_movement(member_data)
                    member_data = _effects_runtime_view(member_data, movement=movement)
                    if repaired_fields:
                        debug(
                            f"REPAIR: Normalized player sheet for {member_data.get('name', member)}: {', '.join(repaired_fields)}",
                            category="conversation_management",
                        )
                    
                    # Format equipment list with quantities
                    equipment_list = []
                    from core.nql.item_use import held
                    from core.managers import search_here
                    for item in search_here.inventory(member_data)['equipment']:
                        if not held(item):
                            # spent-item1: a row spent to 0 is no longer carried.
                            continue
                        if isinstance(item, search_here.Discovery):
                            equipment_list.append(item['item_name'])
                            continue
                        item_description = f"{item['item_name']} ({item['item_type']})"
                        if item['quantity'] > 1:
                            item_description = f"{item_description} x{item['quantity']}"
                        if item.get('equipped') is True:
                            item_description = f"{item_description} [equipped]"
                        # Item charges: the engine-held count (the DM never
                        # invents one; the description's own number is flavor).
                        charges_tag = _charges_tag(item)
                        if charges_tag:
                            item_description = f"{item_description} {charges_tag}"
                        # D-242-D: the item's whole description (single line).
                        item_desc_text = _single_line(item.get('description'))
                        if item_desc_text:
                            item_description = f"{item_description}: {item_desc_text}"
                        equipment_list.append(item_description)
                    
                    equipment_str = ", ".join(equipment_list)

                    # Handle backgroundFeature which might be None or bool
                    bg_feature = member_data.get('backgroundFeature')
                    bg_feature_name = 'None'
                    if isinstance(bg_feature, dict) and 'name' in bg_feature:
                        bg_feature_name = bg_feature['name']
                    
                    
                    # Skill bonuses are the rules engine's (core/nql/stats): a dict
                    # carries the engine's numbers; a legacy list names the
                    # proficient skills without a number (no arithmetic here).
                    skills_display = _skills_text(member_data)
                    
                    # Format character data
                    formatted_data = f"""
CHAR: {member_data['name']}
TYPE: {member_data['character_type'].capitalize()} | LVL: {member_data['level']} | RACE: {member_data['race']} | CLASS: {member_data['class']} | ALIGN: {str(member_data['alignment']).upper()} | BG: {member_data['background']}
AC: {member_data['armorClass']}{_effect_note(member_data, 'armorClass')} | SPD: {_speed_text(movement)}{_effect_note(member_data, 'speed')}
STATUS: {member_data['status']} | CONDITION: {member_data['condition']} | AFFECTED: {', '.join(member_data['condition_affected'])}
STATS: STR {member_data['abilities']['strength']}, DEX {member_data['abilities']['dexterity']}, CON {member_data['abilities']['constitution']}, INT {member_data['abilities']['intelligence']}, WIS {member_data['abilities']['wisdom']}, CHA {member_data['abilities']['charisma']}
SAVES: {_saves_text(member_data)}
SKILLS: {skills_display}
PROF BONUS: +{member_data['proficiencyBonus']} | INIT: {_signed(member_data.get('initiative'))} (final total; proficiency, feats and expertise are already included in INIT, SKILLS, SAVES, SENSES and spell DC){_expertise_text(member_data)}{_exhaustion_text(member_data)}{_roll_modes_text(member_data)}
SENSES: {', '.join(f"{sense} {value}" for sense, value in member_data['senses'].items())}
LANGUAGES: {', '.join(member_data['languages'])}
PROF: {', '.join([f"{cat}: {', '.join(items)}" for cat, items in member_data['proficiencies'].items()])}
VULN: {', '.join(member_data['damageVulnerabilities'])}
RES: {', '.join(member_data['damageResistances'])}
IMM: {', '.join(member_data['damageImmunities'])}
COND IMM: {', '.join(member_data['conditionImmunities'])}
CLASS FEAT: {', '.join([f"{feature['name']}" for feature in member_data['classFeatures']])}
RACIAL: {', '.join([f"{trait['name']}" for trait in member_data['racialTraits']])}
BG FEAT: {bg_feature_name}
FEATS: {_feats_text(member_data.get('feats', []))}
TEMP FX: {_format_temporary_effects(member_data)}{_concentration_text(member_data)}
EQUIP: {equipment_str}
AMMO: {', '.join([f"{ammo['name']} x{ammo['quantity']}" for ammo in member_data.get('ammunition', [])])}
ATK: {', '.join([f"{atk['name']} ({atk['type']}, {atk['damageDice']} {atk['damageType']})" for atk in member_data['attacksAndSpellcasting']])}
SPELLCASTING: {member_data.get('spellcasting', {}).get('ability', 'N/A')} | DC: {member_data.get('spellcasting', {}).get('spellSaveDC', 'N/A')} | ATK: +{member_data.get('spellcasting', {}).get('spellAttackBonus', 'N/A')}
SPELLS: {_spells_text(member_data)}{_prepared_text(member_data)}
CURRENCY: {member_data['currency']['gold']}G, {member_data['currency']['silver']}S, {member_data['currency']['copper']}C
XP: {member_data['experience_points']}/{member_data.get('exp_required_for_next_level', 'N/A')}{_level_ups_text(member_data)}
TRAITS: {member_data['personality_traits']}
IDEALS: {member_data['ideals']}
BONDS: {member_data['bonds']}
FLAWS: {member_data['flaws']}
"""
                    character_message = f"Here's the updated character data for {name}:\n{formatted_data}\n"
                    character_data.append({"role": "system", "content": character_message})
                    # r2 13b: the SRD entries of this sheet's spells, beside the
                    # sheet and replaced with it each turn.
                    spell_guidance = _spell_guidance_message(member_data)
                    if spell_guidance:
                        character_data.append({"role": "system", "content": spell_guidance})
                    loaded_sheets.append(member_data)
            except FileNotFoundError:
                print(f"{member_file} not found. Skipping JSON data for {name}.")
            except json.JSONDecodeError:
                print(f"{member_file} has an invalid JSON format. Skipping JSON data for {name}.")
        
        # Process NPCs
        for npc in party_tracker_data.get("partyNPCs", []):
            npc_name = npc['name']
            npc_file = path_manager.get_character_path(npc_name)
            try:
                with open(npc_file, "r", encoding="utf-8") as file:
                    npc_data = json.load(file)
                    
                    # Validate that npc_data is a dictionary
                    if not isinstance(npc_data, dict):
                        print(f"Warning: {npc_file} contains corrupted data (not a dictionary). Skipping.")
                        continue

                    npc_data, repaired_fields = normalize_for_runtime(npc_data, character_type="npc")
                    movement = read_movement(npc_data)
                    npc_data = _effects_runtime_view(npc_data, movement=movement)
                    if repaired_fields:
                        debug(
                            f"REPAIR: Normalized NPC sheet for {npc_data.get('name', npc_name)}: {', '.join(repaired_fields)}",
                            category="conversation_management",
                        )
                    
                    # Format equipment list with quantities
                    equipment_list = []
                    from core.nql.item_use import held
                    for item in npc_data['equipment']:
                        if not held(item):
                            # spent-item1: a row spent to 0 is no longer carried.
                            continue
                        item_description = f"{item['item_name']} ({item['item_type']})"
                        # Check if quantity exists before accessing it
                        if item.get('quantity', 1) > 1:
                            item_description = f"{item_description} x{item['quantity']}"
                        if item.get('equipped') is True:
                            item_description = f"{item_description} [equipped]"
                        charges_tag = _charges_tag(item)
                        if charges_tag:
                            item_description = f"{item_description} {charges_tag}"
                        # D-242-D: the item's whole description (single line).
                        item_desc_text = _single_line(item.get('description'))
                        if item_desc_text:
                            item_description = f"{item_description}: {item_desc_text}"
                        equipment_list.append(item_description)
                    
                    equipment_str = ", ".join(equipment_list)
                    
                    # Handle backgroundFeature which might be None or bool
                    bg_feature = npc_data.get('backgroundFeature')
                    bg_feature_name = 'None'
                    if isinstance(bg_feature, dict) and 'name' in bg_feature:
                        bg_feature_name = bg_feature['name']

                    # Skill bonuses are the rules engine's (core/nql/stats).
                    npc_skills_display = _skills_text(npc_data)

                    # Format NPC data (using same schema as players)
                    formatted_data = f"""
NPC: {npc_data['name']}
ROLE: {npc['role']} | TYPE: {npc_data['character_type'].capitalize()} | LVL: {npc_data['level']} | RACE: {npc_data['race']} | CLASS: {npc_data['class']} | ALIGN: {str(npc_data['alignment']).upper()} | BG: {npc_data['background']}
AC: {npc_data['armorClass']}{_effect_note(npc_data, 'armorClass')} | SPD: {_speed_text(movement)}{_effect_note(npc_data, 'speed')}
STATUS: {npc_data['status']} | CONDITION: {npc_data['condition']} | AFFECTED: {', '.join(npc_data['condition_affected'])}
STATS: STR {npc_data['abilities']['strength']}, DEX {npc_data['abilities']['dexterity']}, CON {npc_data['abilities']['constitution']}, INT {npc_data['abilities']['intelligence']}, WIS {npc_data['abilities']['wisdom']}, CHA {npc_data['abilities']['charisma']}
SAVES: {_saves_text(npc_data)}
SKILLS: {npc_skills_display}
PROF BONUS: +{npc_data['proficiencyBonus']} | INIT: {_signed(npc_data.get('initiative'))} (final total; proficiency, feats and expertise are already included in INIT, SKILLS, SAVES, SENSES and spell DC){_roll_modes_text(npc_data)}{_expertise_text(npc_data)}{_exhaustion_text(npc_data)}
SENSES: {', '.join(f"{sense} {value}" for sense, value in npc_data['senses'].items())}
LANGUAGES: {', '.join(npc_data['languages'])}
PROF: {', '.join([f"{cat}: {', '.join(items)}" for cat, items in npc_data['proficiencies'].items()])}
VULN: {', '.join(npc_data['damageVulnerabilities'])}
RES: {', '.join(npc_data['damageResistances'])}
IMM: {', '.join(npc_data['damageImmunities'])}
COND IMM: {', '.join(npc_data['conditionImmunities'])}
CLASS FEAT: {', '.join([f"{feature['name']}" for feature in npc_data['classFeatures']])}
RACIAL: {', '.join([f"{trait['name']}" for trait in npc_data['racialTraits']])}
BG FEAT: {bg_feature_name}
FEATS: {_feats_text(npc_data.get('feats', []))}
TEMP FX: {_format_temporary_effects(npc_data)}{_concentration_text(npc_data)}
EQUIP: {equipment_str}
AMMO: {', '.join([f"{ammo['name']} x{ammo['quantity']}" for ammo in npc_data['ammunition']])}
ATK: {', '.join([f"{atk['name']} ({atk['type']}, {atk['damageDice']} {atk['damageType']})" for atk in npc_data['attacksAndSpellcasting']])}
SPELLCASTING: {npc_data.get('spellcasting', {}).get('ability', 'N/A')} | DC: {npc_data.get('spellcasting', {}).get('spellSaveDC', 'N/A')} | ATK: +{npc_data.get('spellcasting', {}).get('spellAttackBonus', 'N/A')}
SPELLS: {_spells_text(npc_data)}{_prepared_text(npc_data)}
CURRENCY: {npc_data['currency']['gold']}G, {npc_data['currency']['silver']}S, {npc_data['currency']['copper']}C
XP: {npc_data['experience_points']}/{npc_data.get('exp_required_for_next_level', 'N/A')}{_level_ups_text(npc_data)}
TRAITS: {npc_data['personality_traits']}
IDEALS: {npc_data['ideals']}
BONDS: {npc_data['bonds']}
FLAWS: {npc_data['flaws']}
"""
                    npc_message = f"Here's the NPC data for {npc_data['name']}:\n{formatted_data}\n"
                    character_data.append({"role": "system", "content": npc_message})
                    loaded_sheets.append(npc_data)
            except FileNotFoundError:
                print(f"{npc_file} not found. Skipping JSON data for NPC {npc['name']}.")
            except json.JSONDecodeError:
                print(f"{npc_file} has an invalid JSON format. Skipping JSON data for NPC {npc['name']}.")
        
        # D-242 consumer 3: one dedicated system entry, after the sheet
        # entries (so no sheet-compressor block regex can span it), carrying
        # the one rules string while any party member is down. It is refreshed
        # each turn through the removal list above and never accumulates.
        down_rules = down_scene_rules_from_sheets(loaded_sheets)
        if down_rules:
            character_data.append({"role": "system", "content": down_rules})
        # #1469: present people outside the party at 0 HP, refreshed the same way.
        try:
            present_down = present_down_text(party_tracker_data, path_manager, busy_raises=busy_raises)
        except busy_errors:
            # S8 R7: the engine stayed busy past the bound. The previous entry
            # is kept, marked stale (an empty one when there was none).
            present_down = None
            kept = [dict(m, **{hm.CONTEXT_STALE_FIELD: _STALE_PRESENT}) for m in conversation_history
                    if isinstance(m, dict) and m.get("role") == "system"
                    and str(m.get("content", "")).startswith(PRESENT_MARKERS)]
            character_data.extend(kept or [{"role": "system", "content": PRESENT_MARKERS[0],
                                            hm.CONTEXT_STALE_FIELD: _STALE_PRESENT}])
            warning("DOWN: the present persons' read stayed busy; the previous entry is kept, marked stale",
                    category="conversation_management")
        except Exception as exc:  # fail forward: the turn goes on without it
            debug(f"DOWN: present persons unavailable ({exc})", category="conversation_management")
            present_down = None
        if present_down:
            character_data.append({"role": "system", "content": present_down})

        # Insert character and NPC data after party tracker data
        party_tracker_index = next((i for i, msg in enumerate(updated_history) if msg["role"] == "system" and "Here's the updated party tracker data:" in msg["content"]), -1)
        if party_tracker_index != -1:
            for i, char_data in enumerate(character_data):
                updated_history.insert(party_tracker_index + 1 + i, char_data)
        else:
            updated_history.extend(character_data)

    return updated_history

def generate_chat_history(conversation_history):
    """Generate a lightweight chat history without system messages"""
    output_file = "modules/conversation_history/chat_history.json"
    # Outside the try below: a read-only save stop must not be logged away.
    raise_if_save_stopped()
    
    try:
        # Filter out system messages and keep only user and assistant messages
        chat_history = [msg for msg in conversation_history if msg["role"] != "system"]
        
        # Write the filtered chat history to the output file
        with open(output_file, "w", encoding="utf-8") as f:
            json.dump(chat_history, f, indent=2)
        
        # Print statistics
        system_count = len(conversation_history) - len(chat_history)
        total_count = len(conversation_history)
        user_count = sum(1 for msg in chat_history if msg["role"] == "user")
        assistant_count = sum(1 for msg in chat_history if msg["role"] == "assistant")
        
        info(f"SUCCESS: Lightweight chat history updated!", category="conversation_history")
        debug(f"System messages removed: {system_count}", category="conversation_history")
        debug(f"User messages: {user_count}", category="conversation_history")
        debug(f"Assistant messages: {assistant_count}", category="conversation_history")
        
    except Exception as e:
        error(f"FAILURE: Error generating chat history: {str(e)}", exception=e, category="conversation_history")
