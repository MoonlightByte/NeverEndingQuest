"""Phase 1d orchestration: capture a canonical episode at a location-close boundary.

Ties the pieces together per the blind-review resolutions:
  R3 presence  -> derive the visit's witness union by scanning the engine-authored
                  "Party NPCs:" stamps across the segment (covers combat turns too).
  R1 identity  -> resolve each present companion name -> identity UUID via
                  RelationshipStore.ensure_identity BEFORE extraction; skip any that
                  cannot resolve; FAIL LOUD (never commit a witness-less episode).
  R2 boundary  -> episodeId coordinate uses the close-time world clock (idempotent
                  within a visit, distinct across revisits; never a content hash).
  R4 hot-path  -> the sync core is offloaded by capture_*_async, registered before
                  submit as a lifecycle child, and remains discoverable through its
                  sidecar commit. Ordinary play does not wait; Reset fences/reaps it.

Everything is always on at the call site and degrades loudly when no owning lifecycle
scope exists; extraction failure never breaks the gameplay turn.
"""

from __future__ import annotations
from core.ai import history_markers as hm
from core.ai import rolling_turn_ids

import logging
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from core.npc.episode_extraction import extract_episode, flatten_scene
from core.combat.invocation import InvocationSupersededError
from utils.capture.live_provider_call import (
    LiveProviderSuperseded, _check_live_authority, _wait_for_live_authority, rolling_capture_io_lock,
)
from core.npc.episode_store import EpisodeStore, _file_version, is_rolling_episode, stable_episode_id
from core.npc.relationship_store import (
    RelationshipStore,
    game_day_ordinal,
    normalize_identity_seed,
    record_store_health,
)
from utils.capture.multi_model_capture import capture_and_fanout
from utils.encoding_utils import preserve_file_metadata, safe_json_load

_LOGGER = logging.getLogger(__name__)
_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="npc-episode")
_ROLLING_LOCK = threading.Lock()
_rolling_executor = None
_ROLLING_CHILDREN = {}
_ROLLING_WORK = {}
_CAPTURE_SECONDS = 120.0
# #2305, #2430: the total time an inline companion memory capture (the
# departure capture of a location transition, the capture at a fight's end)
# may take from its start, silent or streaming; past it play goes on without
# that memory. The value is the owner's to approve (proposed 20 s; the
# slowest of 90 answered calls in an archived OpenAI play took 7.8 s).
_INLINE_CAPTURE_TOTAL_SECONDS = 20.0
_PUBLISH_SECONDS = 0.5
_PUBLISH_POLL_SECONDS = 0.02

# Leaving-location id from a transition marker: "Location transition: X (A01) to Y (B02)"
_TRANSITION_FROM_ID = re.compile(r"Location transition:\s*.+?\(([A-Za-z]+\d+)\)\s+to\s")


def segment_witness_names(messages: Sequence[Mapping[str, Any]]) -> List[str]:
    """Union of companion names present across the segment, read ONLY from the
    engine-authored 'Party NPCs: ... Party stats:' field in DM notes (never prose)."""
    names: List[str] = []
    for message in messages:
        if not isinstance(message, Mapping) or message.get("role") != "user":
            continue
        content = message.get("content")
        # Only the engine's turn note carries the field; DM narration never counts.
        if not isinstance(content, str) or not content.startswith("Dungeon Master Note:"):
            continue
        # The engine's fields come before the player's words; only they are read.
        head = content.split(" Player: ", 1)[0]
        if "Party NPCs: " not in head:
            continue
        start = head.find("Party NPCs: ") + len("Party NPCs: ")
        end = head.find(" Party stats:", start)
        if end > start:
            roster = head[start:end]
        else:
            line_end = head.find("\n", start)
            roster = head[start:] if line_end < 0 else head[start:line_end]
        for part in roster.split(","):
            name = part.strip()
            paren = name.find(" (")
            if paren > 0:
                name = name[:paren].strip()
            if name and name not in names:
                names.append(name)
    return names


def resolve_present_companions(
    names: Sequence[str],
    party_tracker_data: Mapping[str, Any],
    *,
    path_manager: Any,
    rel_store: RelationshipStore,
    json_loader: Callable[[str], Any] = safe_json_load,
    preview: bool = False,
) -> List[Dict[str, str]]:
    """Resolve companion display names -> identity UUIDs (R1). Skip unresolved."""
    world = party_tracker_data.get("worldConditions", {})
    world = world if isinstance(world, Mapping) else {}
    module = str(party_tracker_data.get("module") or "")
    location_id = str(world.get("currentLocationId") or "")
    present: List[Dict[str, str]] = []
    seen_ids = set()
    for name in names:
        try:
            path = path_manager.get_character_path(name)
            sheet = json_loader(path)
            if not isinstance(sheet, dict):
                continue
            sheet_name = str(sheet.get("name") or name)
            npc_id = rel_store.ensure_identity(
                kind="npc",
                display_name=sheet_name,
                sheet_path=path,
                module=module,
                location_id=location_id,
                active=None,
                **({"preview": True} if preview else {}),
            )
            if npc_id and npc_id not in seen_ids:
                seen_ids.add(npc_id)
                present.append({"name": sheet_name, "id": npc_id})
                if preview:
                    present[-1]["sheet_path"] = str(path)
        except (LiveProviderSuperseded, InvocationSupersededError):
            raise
        except Exception as error:  # noqa: BLE001 - best-effort resolution
            record_store_health("episode_identity_failed", detail="%s: %s" % (name, error))
            continue
    return present


def _player_identity(player_name, party_tracker_data, path_manager, json_loader):
    if not player_name:
        return None
    try:
        path = path_manager.get_character_path(player_name)
        sheet = json_loader(path)
        name = (sheet.get("name") if isinstance(sheet, dict) else None) or player_name
        world = party_tracker_data.get("worldConditions", {})
        world = world if isinstance(world, Mapping) else {}
        return {
            "kind": "player", "display_name": str(name), "sheet_path": str(path),
            "module": str(party_tracker_data.get("module") or ""),
            "location_id": str(world.get("currentLocationId") or ""), "active": None,
        }
    except (LiveProviderSuperseded, InvocationSupersededError):
        raise
    except Exception as error:
        record_store_health("episode_player_identity_failed", detail=str(error))
        return None


def _resolve_player_id(player_name, party_tracker_data, path_manager, rel_store, json_loader):
    """Resolve the player's UUID for the NPC-to-player relationship."""
    identity = _player_identity(player_name, party_tracker_data, path_manager, json_loader)
    if identity is not None:
        try:
            return rel_store.ensure_identity(**identity)
        except (LiveProviderSuperseded, InvocationSupersededError):
            raise
        except Exception as error:
            record_store_health("episode_player_identity_failed", detail=str(error))



def location_close_position(
    conversation_history: Sequence[Mapping[str, Any]], transition_index: int
) -> int:
    """Ordinal of this location-close within the module = count of 'Location
    transition:' markers up to and including transition_index (R2).

    Position is stable and reconstructable IDENTICALLY from the live history and
    the archive (both preserve transition markers), and is distinct per visit, so
    the coordinate episodeId converges between live capture and module-leave
    consolidation -- never a content hash.
    """
    count = 0
    upper = min(transition_index + 1, len(conversation_history))
    for i in range(upper):
        message = conversation_history[i]
        if (
            isinstance(message, Mapping)
            and hm.is_marker(dict(message), hm.LOCATION_TRANSITION)
        ):
            count += 1
    return count


def boundary_turn_id_for_position(position: int) -> str:
    return "close-%d" % position


def _late_capture(scope):
    return scope is not None and getattr(scope, "capture_epoch", None) is not None


def _campaign_epoch():
    from core.managers.campaign_manager import _load_campaign_lifecycle_epoch

    return _load_campaign_lifecycle_epoch("modules/campaign.json")


def _check_capture_timeline(scope):
    _check_live_authority(scope)
    if _campaign_epoch() != scope.capture_campaign_epoch:
        raise LiveProviderSuperseded("Campaign timeline changed during rolling capture")


@contextmanager
def _capture_memory_access(scope, deadline):
    """Open live memory handles only while Reset is excluded."""
    while time.monotonic() < deadline:
        _check_live_authority(scope)
        with rolling_capture_io_lock() as acquired:
            if acquired:
                _check_capture_timeline(scope)
                yield True
                return
        scope.sealed.wait(min(_PUBLISH_POLL_SECONDS, max(0.0, deadline - time.monotonic())))
    _check_live_authority(scope)
    yield False


def _try_publish_capture(scope, paths, versions, staged, previous):
    """Make one nonblocking admission attempt after preparing both documents."""
    from utils.path_transaction_lock import path_transaction_lock
    from utils.transient_filesystem import raise_if_save_stopped

    with ExitStack() as locks:
        if not locks.enter_context(rolling_capture_io_lock()):
            return "busy"
        _check_capture_timeline(scope)
        # Try the campaign lock last so a busy memory store never enters the
        # foreground critical section. No attempt waits while holding a lock.
        for path, suffix in (
            (paths[0], ".episode-ledger.lock"),
            (paths[1], ".npc-agent.lock"),
            ("party_tracker.json", ".module-transition.lock"),
        ):
            if not locks.enter_context(path_transaction_lock(path, suffix=suffix, timeout_seconds=0)):
                return "busy"
        if tuple(_file_version(path) for path in paths) != versions:
            return "changed"
        if not scope.parent.lock.acquire(blocking=False):
            return "busy"
        try:
            raise_if_save_stopped()
            _check_capture_timeline(scope)
            os.replace(staged[0], paths[0])
            try:
                os.replace(staged[1], paths[1])
            except OSError:
                # No Save can snapshot the pair during this admission. Restore the
                # previous ledger if the second replacement was refused.
                if versions[0] is None:
                    paths[0].unlink()
                else:
                    os.replace(previous, paths[0])
                raise
            from core.npc.episodic_upgrade import retry_owed_episode_projection

            retry_owed_episode_projection()
        finally:
            scope.parent.lock.release()
    return "published"


def _sync_capture_directory(directory, beat_id):
    if os.name == "nt":
        return
    try:
        descriptor = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except OSError:
        record_store_health("episode_capture_sync_failed", detail=beat_id)


def _wait_for_capture_owner(scope):
    while not scope.capture_ready.wait(_PUBLISH_POLL_SECONDS):
        _check_live_authority(scope)
    _check_live_authority(scope)


def _publish_capture(scope, store, rel, prepare):
    _wait_for_capture_owner(scope)

    paths = store.path, rel.path
    # Reset backs up and replaces the whole live memory folder. Keep the
    # unpublished copies outside both that folder and the Save manifest.
    workspace = paths[0].parent.resolve().parent / ".runtime_locks"
    workspace.mkdir(exist_ok=True)
    deadline = time.monotonic() + _PUBLISH_SECONDS
    while time.monotonic() < deadline:
        _check_live_authority(scope)
        with tempfile.TemporaryDirectory(prefix="episode-stage-", dir=workspace) as work:
            root = Path(work)
            staged = root / "ledger.tmp", root / "relationships.tmp"
            previous = root / "previous.tmp"
            with _capture_memory_access(scope, deadline) as acquired:
                if not acquired:
                    break
                paths[0].parent.mkdir(parents=True, exist_ok=True)
                versions = tuple(_file_version(path) for path in paths)
                for path, version, target in zip(paths, versions, staged):
                    if version is not None:
                        shutil.copyfile(path, target)
                if versions[0] is not None:
                    shutil.copyfile(staged[0], previous)
                    preserve_file_metadata(paths[0], previous)
            staged_store = EpisodeStore(staged[0], schema_path=store.schema_path,
                                        retry_writes=False, private=True)
            staged_rel = RelationshipStore(staged[1], schema_path=rel.schema_path,
                                           retry_writes=False, private=True)
            if staged_store.read_only or staged_rel.read_only:
                return None
            episode_id = prepare(staged_store, staged_rel)
            from core.npc.pov_overlay import missing_pov_rows

            episode = staged_store.get_episode(episode_id) if episode_id else None
            if (not episode or staged_rel.write_failed or not staged[1].is_file()
                    or missing_pov_rows((episode,), staged_rel.snapshot()["episodes"])):
                record_store_health("episode_capture_preparation_failed", detail=scope.beat_id)
                return None
            with _capture_memory_access(scope, deadline) as acquired:
                if not acquired:
                    break
                if tuple(_file_version(path) for path in paths) != versions:
                    continue
                for path, version, target in zip(paths, versions, staged):
                    if version is not None:
                        preserve_file_metadata(path, target)
            while time.monotonic() < deadline:
                _check_live_authority(scope)
                disposition = _try_publish_capture(scope, paths, versions, staged, previous)
                if disposition == "published":
                    _sync_capture_directory(paths[0].parent, scope.beat_id)
                    return episode_id
                if disposition == "changed":
                    break
                scope.sealed.wait(min(_PUBLISH_POLL_SECONDS, max(0.0, deadline - time.monotonic())))
    _check_live_authority(scope)
    record_store_health("episode_capture_commit_timeout", detail=scope.beat_id)
    return None


def _rolling_witnesses(rel, result, present, module, location_id):
    """Resolve captured references against the sidecar about to be published."""
    witnesses = [
        {
            "kind": "npc", "display_name": witness["name"],
            "sheet_path": normalize_identity_seed(witness["sheet_path"]),
            "module": module, "location_id": location_id, "active": None,
        }
        for witness in present
    ]
    ids = {}
    for witness, identity in zip(present, witnesses):
        identity["id"] = ids[witness["id"]] = rel.ensure_identity(**identity, preview=True)
    result = dict(result)
    result["witness_ids"] = [ids.get(identity, identity) for identity in result["witness_ids"]]
    facts = []
    for fact in result["salient_facts"]:
        subject = fact.get("subject")
        if subject and subject.get("id") in ids:
            fact = dict(fact, subject=dict(subject, id=ids[subject["id"]]))
        facts.append(fact)
    result["salient_facts"] = facts
    return result, witnesses


def capture_location_episode(
    *,
    leaving_location_name: str,
    leaving_location_id: str,
    segment_messages: Sequence[Mapping[str, Any]],
    party_tracker_data: Mapping[str, Any],
    path_manager: Any,
    boundary_turn_id: str,
    player_name: str = "",
    provider: Optional[str] = None,
    derived_from: str = "location_summary",
    episode_store: Optional[EpisodeStore] = None,
    rel_store: Optional[RelationshipStore] = None,
    json_loader: Callable[[str], Any] = safe_json_load,
    advisory_scope: Any = None,
    authority_check: Optional[Callable[[], bool]] = None,
    covered_turns: Optional[Sequence[str]] = None,
    call_authority_check: Optional[Callable[[], bool]] = None,
) -> Optional[str]:
    """Synchronous, testable core. Returns the committed episodeId or None.
    Never mutates conversation history; never raises."""
    try:
        names = segment_witness_names(segment_messages)
        if is_rolling_episode(derived_from, boundary_turn_id):
            # The loop removes party fields from older notes. This frozen
            # roster is the engine's view of who is present at the squeeze.
            for row in party_tracker_data.get("partyNPCs") or ():
                name = row.get("name") if isinstance(row, Mapping) else None
                if isinstance(name, str) and (name := name.strip()) and name not in names:
                    names.append(name)
        if not names:
            return None  # no companions in this segment -> nothing to remember
        late = _late_capture(advisory_scope)
        memory_access = (_capture_memory_access(advisory_scope, time.monotonic() + _PUBLISH_SECONDS)
                         if late else nullcontext(True))
        with memory_access as acquired:
            if not acquired:
                return None
            store = episode_store or EpisodeStore()
            if store.read_only:
                return None  # loud latch already recorded at construction
            rel = rel_store or RelationshipStore()
            present = resolve_present_companions(
                names, party_tracker_data,
                path_manager=path_manager, rel_store=rel, json_loader=json_loader, preview=late,
            )
        if not present:
            record_store_health(
                "episode_no_witnesses",
                detail="present names unresolved: %s" % ", ".join(names[:5]),
            )
            return None
        scene = flatten_scene(segment_messages)
        if authority_check is not None:
            _wait_for_live_authority(advisory_scope, authority_check)
        result = extract_episode(
            scene, present, player_name=player_name, provider=provider,
            capture_fn=capture_and_fanout, advisory_scope=advisory_scope,
            # #2305: observed by the transport during this call only.
            **({"call_authority_check": call_authority_check}
               if call_authority_check is not None else {}),
        )
        if authority_check is not None:
            _wait_for_live_authority(advisory_scope, authority_check)
        if result is None:
            return None
        if not result.get("witness_ids"):
            record_store_health("episode_no_witnesses", detail="extraction produced no witnesses")
            return None
        world = party_tracker_data.get("worldConditions", {})
        world = world if isinstance(world, Mapping) else {}
        return _commit_and_overlay(
            store, rel, result,
            module=str(party_tracker_data.get("module") or ""),
            location_id=leaving_location_id or str(world.get("currentLocationId") or ""),
            location_name=leaving_location_name,
            world=world,
            boundary_turn_id=boundary_turn_id,
            derived_from=derived_from,
            player_name=player_name,
            party_tracker_data=party_tracker_data,
            path_manager=path_manager,
            json_loader=json_loader,
            advisory_scope=advisory_scope,
            present=present,
            turn_ids=rolling_turn_ids.turn_ids(segment_messages) if covered_turns is None else covered_turns,
        )
    except (LiveProviderSuperseded, InvocationSupersededError):
        raise
    except Exception as error:  # noqa: BLE001 - fail-open; capture never breaks a turn
        record_store_health("location_episode_capture_failed", detail=str(error))
        return None


def capture_departure_episode(turn_scope, **kwargs: Any):
    """#2305: the inline departure capture (T108) with a total limit.

    The transport ends a call only after a silence, so a reply that keeps
    streaming held the transition after the arrival was shown. Returns
    (episodeId or None, limit_reached). Under a live turn the call stays on
    the turn's own scope and the transport also observes this call's limit:
    past it the call ends as any superseded call does (what was streamed is
    recorded as spent, #1435) and nothing is stored. A Load, Reset or Exit of
    the turn still raises as before. Without a live turn nothing changes."""
    if turn_scope is None:
        return capture_location_episode(**kwargs), False
    deadline = time.monotonic() + _INLINE_CAPTURE_TOTAL_SECONDS
    limit_reached = threading.Event()

    def within_limit():
        if time.monotonic() < deadline:
            return True
        limit_reached.set()
        return False

    try:
        return capture_location_episode(**kwargs, call_authority_check=within_limit), False
    except LiveProviderSuperseded:
        if limit_reached.is_set() and not turn_scope.is_superseded():
            record_store_health(
                "departure_capture_total_limit", detail=str(kwargs.get("boundary_turn_id") or ""),
            )
            return None, True
        raise


def _commit_and_overlay(
    store: EpisodeStore,
    rel: RelationshipStore,
    result: Mapping[str, Any],
    *,
    module: str,
    location_id: str,
    location_name: str,
    world: Mapping[str, Any],
    boundary_turn_id: str,
    derived_from: str,
    player_name: str,
    party_tracker_data: Mapping[str, Any],
    path_manager: Any,
    json_loader: Callable[[str], Any],
    advisory_scope: Any = None,
    present: Sequence[Mapping[str, str]] = (),
    turn_ids: Sequence[str] = (),
) -> Optional[str]:
    """Commit one canonical episode then derive POV overlays + relationship baseline.
    Shared by location-close, module-consolidation, and combat capture. Fail-open:
    a POV/baseline failure never undoes the canonical write."""
    late = _late_capture(advisory_scope)

    def write_episode(target_store, target_rel):
        write_result = result
        receipt = None
        if late:
            _check_live_authority(advisory_scope)
            write_result, witnesses = _rolling_witnesses(target_rel, result, present, module, location_id)
            player = _player_identity(player_name, party_tracker_data, path_manager, json_loader)
            if player is not None:
                player["sheet_path"] = normalize_identity_seed(player["sheet_path"])
                player["id"] = target_rel.ensure_identity(**player, preview=True)
            receipt = {"turnIds": list(turn_ids), "witnesses": witnesses, "player": player}
        episode_id = target_store.commit_episode(
            module=module,
            location_id=location_id,
            location_name=location_name,
            game_day=game_day_ordinal(world),
            boundary_turn_id=boundary_turn_id,
            derived_from=derived_from,
            **({"rolling_metadata": receipt} if late else {}),
            **write_result,
        )
        if not episode_id:
            record_store_health("episode_commit_failed", path=str(store.path))
        elif late:
            episode = target_store.get_episode(episode_id)
            if not episode or not project_rolling_episode(target_rel, episode, receipt):
                return None
        else:
            _project_episode(
                target_store, target_rel, episode_id, world=world, player_name=player_name,
                party_tracker_data=party_tracker_data, path_manager=path_manager,
                json_loader=json_loader,
            )
        return episode_id

    if not late:
        episode_id = write_episode(store, rel)
        if episode_id and derived_from != "combat_telemetry":
            retry_owed_rolling_capture()
        return episode_id
    try:
        return _publish_capture(advisory_scope, store, rel, write_episode)
    except OSError:
        record_store_health("episode_capture_publish_failed", detail=advisory_scope.beat_id)
        return None


def _write_episode_projection(rel, episode, resolve_player, game_day, *, rows=None):
    from core.npc.pov_overlay import derive_pov_episodes

    pov_by_npc = derive_pov_episodes(episode) if rows is None else rows
    for npc_id, pov_rows in pov_by_npc.items():
        rel.upsert_pov_episodes(npc_id, pov_rows)
    player_id = resolve_player()
    if player_id:
        for npc_id in pov_by_npc:
            rel.reinforce_baseline_from_pov(npc_id, player_id, game_day=game_day)
    return not rel.write_failed


def project_rolling_episode(rel, episode, receipt, *, rows=None, legacy_player=None):
    """Project a rolling commit or replay the same steps into a repair sidecar."""
    def bind(identity):
        if identity is None:
            return None
        options = {key: value for key, value in identity.items() if key != "id"}
        resolved = rel.ensure_identity(**options, preserve_existing=True)
        if resolved != identity["id"]:
            raise ValueError("rolling episode identity no longer matches its sheet")
        return resolved

    for witness in receipt.get("witnesses", ()):
        bind(witness)
    return _write_episode_projection(
        rel, episode, lambda: bind(receipt.get("player")) if receipt else legacy_player,
        episode["gameDay"], rows=rows,
    )


def _project_episode(
    store: EpisodeStore,
    rel: RelationshipStore,
    episode_id: str,
    *,
    world: Mapping[str, Any],
    player_name: str,
    party_tracker_data: Mapping[str, Any],
    path_manager: Any,
    json_loader: Callable[[str], Any],
) -> bool:
    """Project saved facts for ordinary captures and #311 partial replay."""
    try:
        stored = store.get_episode(episode_id)
        if not stored:
            record_store_health("episode_projection_missing", detail=episode_id)
            return False
        return _write_episode_projection(
            rel, stored,
            lambda: _resolve_player_id(player_name, party_tracker_data, path_manager, rel, json_loader),
            game_day_ordinal(world),
        )
    except (LiveProviderSuperseded, InvocationSupersededError):
        raise
    except Exception as pov_error:  # noqa: BLE001 - canonical commit remains valid
        record_store_health("episode_projection_failed", detail=str(pov_error))
        return False


def combat_witness_names(
    encounter_data: Mapping[str, Any], party_tracker_data: Mapping[str, Any]
) -> List[str]:
    """Present companions in a fight, read from the AUTHORITATIVE combat roster
    (encounter_data['creatures'] type=='npc') -- stronger than the DM notes stamp,
    which combat turns may not carry. Never prose."""
    names: List[str] = []
    creatures = encounter_data.get("creatures", []) if isinstance(encounter_data, Mapping) else []
    for creature in creatures:
        if isinstance(creature, Mapping) and creature.get("type") == "npc":
            name = str(creature.get("name") or "").strip()
            if name and name not in names:
                names.append(name)
    return names


def _norm_name(value: Any) -> str:
    return str(value or "").strip().casefold()


def _combat_near_death_facts(
    encounter_data: Mapping[str, Any], present: Sequence[Mapping[str, str]]
) -> List[Dict[str, Any]]:
    """R8, CODE-derived (never inferred from prose): for each resolved present
    companion, read the fight's low-water-mark HP (creature['combatMinHitPoints'],
    tracked from the authoritative character-sheet HP in sync_active_encounter) and,
    if it crossed <= max(1, 10% of maxHP), synthesize a near_death salient fact.
    Subject id is the resolved witness identity so recall/POV attribute it."""
    creatures_by_name: Dict[str, Mapping[str, Any]] = {}
    for creature in encounter_data.get("creatures", []) or []:
        if isinstance(creature, Mapping) and creature.get("type") == "npc":
            creatures_by_name[_norm_name(creature.get("name"))] = creature
    facts: List[Dict[str, Any]] = []
    for companion in present:
        creature = creatures_by_name.get(_norm_name(companion.get("name")))
        if not creature:
            continue
        low = creature.get("combatMinHitPoints")
        max_hp = creature.get("maxHitPoints")
        if not isinstance(low, (int, float)) or not isinstance(max_hp, (int, float)) or max_hp <= 0:
            continue
        if low <= max(1, 0.1 * max_hp):
            facts.append({
                "kind": "near_death",
                "subject": {"id": companion.get("id"), "label": companion.get("name")},
                "oneLine": "%s dropped to %d of %d HP" % (
                    companion.get("name"), int(low), int(max_hp)),
            })
    return facts


def capture_combat_episode(
    *,
    conversation_history: Sequence[Mapping[str, Any]],
    encounter_data: Mapping[str, Any],
    party_tracker_data: Mapping[str, Any],
    path_manager: Any = None,
    player_name: str = "",
    provider: Optional[str] = None,
    episode_store: Optional[EpisodeStore] = None,
    rel_store: Optional[RelationshipStore] = None,
    json_loader: Callable[[str], Any] = safe_json_load,
    advisory_scope: Any = None,
    call_authority_check: Optional[Callable[[], bool]] = None,
) -> Optional[str]:
    """W2: capture one combat episode from the raw combat transcript at combat exit,
    BEFORE the transcript is archived/cleared. Presence + near-death come from the
    authoritative encounter roster, not prose. Synchronous core; fail-open; never
    raises; never mutates the transcript."""
    try:
        if not isinstance(encounter_data, Mapping):
            return None
        names = combat_witness_names(encounter_data, party_tracker_data)
        if not names:
            return None  # no companions in the fight -> nothing to remember
        store = episode_store or EpisodeStore()
        if store.read_only:
            return None
        rel = rel_store or RelationshipStore()
        if path_manager is None:
            from utils.module_path_manager import ModulePathManager
            module_name = str(party_tracker_data.get("module") or "").replace(" ", "_")
            path_manager = ModulePathManager(module_name) if module_name else ModulePathManager()
        present = resolve_present_companions(
            names, party_tracker_data,
            path_manager=path_manager, rel_store=rel, json_loader=json_loader,
        )
        if not present:
            record_store_health(
                "episode_no_witnesses",
                detail="combat present unresolved: %s" % ", ".join(names[:5]),
            )
            return None
        scene = flatten_scene([
            m for m in conversation_history
            if isinstance(m, Mapping) and m.get("role") != "system"
        ])
        result = extract_episode(
            scene, present, player_name=player_name, provider=provider,
            capture_fn=capture_and_fanout, advisory_scope=advisory_scope,
            # #2430: observed by the transport during this call only.
            **({"call_authority_check": call_authority_check}
               if call_authority_check is not None else {}),
        )
        if result is None:
            return None
        result = dict(result)
        # Presence is authoritative from the roster: every resolved combat companion
        # is a witness even if extraction under-listed them.
        witness_ids = set(result.get("witness_ids") or [])
        witness_ids |= {c["id"] for c in present if c.get("id")}
        result["witness_ids"] = list(witness_ids)
        # R8: append code-derived near-death facts (never from prose).
        near_death = _combat_near_death_facts(encounter_data, present)
        if near_death:
            result["salient_facts"] = list(result.get("salient_facts") or []) + near_death
        if not result.get("witness_ids"):
            record_store_health("episode_no_witnesses", detail="combat extraction produced no witnesses")
            return None
        world = party_tracker_data.get("worldConditions", {})
        world = world if isinstance(world, Mapping) else {}
        encounter_id = str(encounter_data.get("encounterId") or "").replace("/", "_")
        if not encounter_id:
            return None
        return _commit_and_overlay(
            store, rel, result,
            module=str(party_tracker_data.get("module") or ""),
            location_id=str(world.get("currentLocationId") or ""),
            location_name=str(world.get("currentLocation") or "Unknown location"),
            world=world,
            boundary_turn_id="combat-%s" % encounter_id,
            derived_from="combat_telemetry",
            player_name=player_name,
            party_tracker_data=party_tracker_data,
            path_manager=path_manager,
            json_loader=json_loader,
        )
    except (LiveProviderSuperseded, InvocationSupersededError):
        # #2430: a Load, Reset or Exit (or the inline limit) reaches the caller.
        raise
    except Exception as error:  # noqa: BLE001 - fail-open; capture never breaks combat exit
        _LOGGER.debug("combat episode capture failed: %r", error)
        return None


def capture_fight_episode(turn_scope, **kwargs: Any):
    """#2430: the capture at a fight's end (T108), inline under the live turn
    with the inline-capture total limit.

    In the background it ran as an advisory child of the turn, which the
    turn's close seals, so a fight whose turn ended first lost its memory
    with no record. Returns (episodeId or None, limit_reached). Under a live
    turn the call runs on the turn's own scope and the transport also
    observes this call's limit: past it the call ends as any superseded call
    does, nothing is stored and a fight_capture_total_limit record names the
    encounter. A Load, Reset or Exit of the turn still raises. Without a live
    turn the background capture is unchanged."""
    if turn_scope is None:
        capture_combat_episode_async(**kwargs)
        return None, False
    deadline = time.monotonic() + _INLINE_CAPTURE_TOTAL_SECONDS
    limit_reached = threading.Event()

    def within_limit():
        if time.monotonic() < deadline:
            return True
        limit_reached.set()
        return False

    try:
        return capture_combat_episode(**kwargs, call_authority_check=within_limit), False
    except LiveProviderSuperseded:
        if limit_reached.is_set() and not turn_scope.is_superseded():
            encounter = kwargs.get("encounter_data")
            record_store_health(
                "fight_capture_total_limit",
                detail=str(encounter.get("encounterId") or "") if isinstance(encounter, Mapping) else "",
            )
            return None, True
        raise


def _submit_episode_capture(worker, beat_id: str, kwargs: Mapping[str, Any]):
    """Register ordinary capture with its existing turn completion fence."""
    from utils.capture.live_provider_call import (
        get_active_welcome_scope,
        get_live_turn_scope,
        open_advisory_scopes,
    )

    parent = get_live_turn_scope() or get_active_welcome_scope()
    children = open_advisory_scopes(parent, beat_id, 1, completion_required=True)
    if not children:
        record_store_health("episode_capture_missing_lifecycle_authority", detail=beat_id)
    scope = children[0] if children else None

    def run():
        try:
            worker(**kwargs, advisory_scope=scope)
        finally:
            if scope is not None:
                scope.finish()

    try:
        _EXECUTOR.submit(run)
    except BaseException as error:
        if scope is not None:
            scope.finish()
        if not isinstance(error, Exception):
            raise
        _LOGGER.debug("episode capture could not be scheduled: %r", error)


@dataclass
class _RollingWork:
    source: Any
    attempt: Any
    arguments: dict
    turns: tuple

    def owed(self):
        return self.source.capture_completed


def _new_rolling_scope(parent, beat_id, *, source_saved):
    from utils.capture.live_provider_call import open_advisory_scopes

    if parent is None:
        return None
    campaign_epoch = _campaign_epoch()
    scopes = open_advisory_scopes(
        parent, beat_id, 1, completion_required=True,
        capture_deadline=float("inf"), source_saved=source_saved,
    )
    if scopes:
        scopes[0].capture_campaign_epoch = campaign_epoch
        return scopes[0]
    return None


def _run_rolling_work(work, scope):
    from core.ai.incremental_compression import _available_rolling_slot

    status = "attempted_unavailable"
    try:
        scope.capture_deadline = time.monotonic() + _CAPTURE_SECONDS
        _check_capture_timeline(scope)
        kwargs = dict(work.arguments)
        prefix, floor = kwargs["boundary_turn_id"].rsplit(".", 1)
        if rolling_turn_ids.has_recovered_turns(work.turns):
            _wait_for_capture_owner(scope)
            status = "coverage_unknown"
            record_store_health("rolling_capture_gap_unverified_coverage", warning_fields={
                "reason": "recovered_turn_ids", "visit": prefix,
                "count": 1, "turn_count": len(work.turns),
            })
            return
        visit = (scope.capture_epoch, kwargs["party_tracker_data"]["module"],
                 kwargs["leaving_location_id"], prefix)
        with _capture_memory_access(scope, time.monotonic() + _PUBLISH_SECONDS) as acquired:
            if not acquired:
                return
            try:
                slot = _available_rolling_slot(visit, int(floor), work.turns)
            except (OSError, ValueError, TypeError, KeyError, RecursionError):
                record_store_health("episode_capture_slot_unavailable", detail=scope.beat_id)
                return
        if slot is None:
            status = "committed"  # A prior publication already covers this source.
        else:
            kwargs["boundary_turn_id"] = "%s.%d" % (prefix, slot)
            scope.beat_id = "T108-location-" + kwargs["boundary_turn_id"]
            if capture_location_episode(**kwargs, advisory_scope=scope, covered_turns=work.turns):
                status = "committed"
    except (LiveProviderSuperseded, InvocationSupersededError):
        if scope.capture_expired():
            record_store_health("episode_capture_deadline", detail=scope.beat_id)
        else:
            status = "superseded"
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        record_store_health("episode_capture_slot_unavailable", detail=scope.beat_id)
    finally:
        with _ROLLING_LOCK:
            scope.capture_status = status
            scope.finish()
            _ROLLING_CHILDREN.pop(id(scope), None)
            if status in ("committed", "coverage_unknown"):
                _ROLLING_WORK.pop(id(work.source), None)
        if status == "attempted_unavailable":
            record_store_health("episode_capture_attempted_unavailable", detail=scope.beat_id)
        if status == "committed" and not scope.is_superseded():
            retry_owed_rolling_capture()


def _submit_rolling_locked(work):
    from utils.capture.live_provider_call import game_epoch

    global _rolling_executor

    scope = work.attempt
    if scope.capture_epoch != game_epoch() or scope.sealed.is_set():
        scope.capture_status = "superseded"
        scope.finish()
        return
    try:
        if _rolling_executor is None:
            _rolling_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="npc-episode-roll")
        _ROLLING_CHILDREN[id(scope)] = scope
        _rolling_executor.submit(_run_rolling_work, work, scope)
    except Exception:
        _ROLLING_CHILDREN.pop(id(scope), None)
        scope.capture_status = "not_started"
        scope.finish()
        record_store_health("episode_capture_attempted_unavailable", detail=scope.beat_id)


def retry_unscheduled_rolling_capture(scope):
    """One resubmission before owner close if the executor refused admission."""
    with _ROLLING_LOCK:
        work = _ROLLING_WORK.get(id(scope))
        if work is not None and work.attempt is scope and scope.capture_status == "not_started":
            scope.capture_status = None
            scope.quiescent.clear()
            _submit_rolling_locked(work)


def _approved_rolling_scope(beat_id, epoch, campaign_epoch):
    from utils.capture.live_provider_call import AdvisoryProviderScope, LiveTurnScope

    scope = AdvisoryProviderScope(
        LiveTurnScope(purpose="accepted_control", controls_open=False),
        beat_id, completion_required=True, capture_epoch=epoch,
        capture_deadline=float("inf"), capture_campaign_epoch=campaign_epoch,
    )
    scope.capture_completed = True
    scope.capture_ready.set()
    return scope


def retry_owed_rolling_capture():
    """Start one accepted debt at a natural boundary, with a fresh advisory budget."""
    from utils.capture.live_provider_call import game_epoch

    with _ROLLING_LOCK:
        if not _ROLLING_WORK:
            return
    epoch = game_epoch()
    try:
        campaign_epoch = _campaign_epoch()
    except (OSError, ValueError, RecursionError):
        return
    with _ROLLING_LOCK:
        for key, work in tuple(_ROLLING_WORK.items()):
            source = work.source
            if source.capture_campaign_epoch != campaign_epoch or (source.sealed.is_set() and not work.owed()):
                _ROLLING_WORK.pop(key, None)
            elif work.owed() and work.attempt.quiescent.is_set():
                work.attempt = _approved_rolling_scope(
                    source.beat_id, epoch, source.capture_campaign_epoch,
                )
                # One retry per trigger. Rotate an unavailable cut behind its peers.
                _ROLLING_WORK[key] = _ROLLING_WORK.pop(key)
                _submit_rolling_locked(work)
                break


def rolling_save_candidates():
    """Freeze accepted cuts with saved source and no completed publication."""
    if not _ROLLING_WORK:
        return ()
    try:
        epoch = _campaign_epoch()
    except (OSError, ValueError, RecursionError):
        return ()
    with _ROLLING_LOCK:
        return tuple(work for work in _ROLLING_WORK.values()
                     if work.source.capture_campaign_epoch == epoch and work.turns and (
                         work.owed() or (work.source.source_saved and work.source.parent.accepted
                                         and not work.source.sealed.is_set())
                     ))


def wait_for_rolling_save():
    """Give squeezed, unfinished work one shared opportunity outside Save locks."""
    from utils.capture.live_provider_call import game_epoch, get_live_provider_scope

    pending = rolling_save_candidates()
    if not pending:
        return
    epoch = game_epoch()
    try:
        history = safe_json_load(rolling_turn_ids.HISTORY_PATH, quiet=True)
        raw = set(rolling_turn_ids.turn_ids(history or ()))
    except (OSError, ValueError, TypeError, RecursionError):
        return
    deadline = time.monotonic() + _PUBLISH_SECONDS
    authority = get_live_provider_scope()
    for work in pending:
        # A queued Save can execute on the owning game thread before close.
        # The worker cannot receive permission to commit until that Save returns.
        if not work.owed() or raw.issuperset(work.turns):
            continue
        attempt = work.attempt
        while not attempt.quiescent.is_set():
            if epoch != game_epoch():
                return
            if authority is not None:
                _check_live_authority(authority)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            attempt.quiescent.wait(min(remaining, _PUBLISH_POLL_SECONDS))


def record_rolling_save_gaps(save_root, save_id, raw_turns, candidates):
    """Report only squeezed cuts missing from the published snapshot."""
    from core.npc.episode_store import DEFAULT_LEDGER_PATH, read_rolling_projection, rolling_receipt

    raw_turns = raw_turns or frozenset()
    squeezed = [work for work in candidates if not raw_turns.issuperset(work.turns)]
    if not squeezed:
        return
    episodes = read_rolling_projection(Path(save_root) / DEFAULT_LEDGER_PATH)
    covered = [(episode["module"], episode["locationId"], episode["boundaryTurnId"].rsplit(".", 1)[0],
                frozenset(rolling_receipt(episode).get("turnIds", ()))) for episode in episodes or ()]
    for work in squeezed:
        args = work.arguments
        visit = args["boundary_turn_id"].rsplit(".", 1)[0]
        location = args["party_tracker_data"]["module"], args["leaving_location_id"], visit
        if any(location == (module, place, prefix) and turns.issuperset(work.turns)
               for module, place, prefix, turns in covered):
            continue
        reason = "capture_unavailable" if work.attempt.quiescent.is_set() else "capture_pending"
        if not work.owed():
            reason = "owner_unclosed"
        record_store_health("rolling_capture_gap_at_save", warning_fields={
            "save_id": save_id, "visit": visit, "count": 1, "turn_count": len(work.turns),
            "reason": reason,
        })


def capture_combat_episode_async(**kwargs: Any) -> None:
    """Register then offload combat extraction against one stable snapshot."""
    encounter = kwargs.get("encounter_data")
    encounter_id = encounter.get("encounterId") if isinstance(encounter, Mapping) else ""
    _submit_episode_capture(
        capture_combat_episode,
        "T108-combat-%s" % (encounter_id or "unknown"),
        kwargs,
    )


def _retire_rolling_locked(before_epoch, *, preserve_owed=False):
    children = [child for child in _ROLLING_CHILDREN.values()
                if before_epoch is None or child.capture_epoch < before_epoch]
    for key, work in tuple(_ROLLING_WORK.items()):
        if (before_epoch is None or work.source.capture_epoch < before_epoch) and (
            not preserve_owed or not work.owed()
        ):
            _ROLLING_WORK.pop(key, None)
    for child in children:
        child.seal()
    return children


def detach_rolling_captures(before_epoch):
    """Drop old work on Load without waiting on a worker or a file lock."""
    if _ROLLING_LOCK.acquire(blocking=False):
        try:
            _retire_rolling_locked(before_epoch)
        finally:
            _ROLLING_LOCK.release()
    # The epoch already fences old scopes. If the queue was busy, its next
    # retry sees the changed campaign epoch and drops the retired records.


def reap_capture_workers(*, before_epoch=None, timeout_seconds=None):
    """Seal previous captures and drain their live file access before Reset."""
    global _rolling_executor

    deadline = None if timeout_seconds is None else time.monotonic() + timeout_seconds
    if deadline is None:
        _ROLLING_LOCK.acquire()
    elif not _ROLLING_LOCK.acquire(timeout=timeout_seconds):
        return False
    try:
        children = _retire_rolling_locked(before_epoch, preserve_owed=before_epoch is not None)
    finally:
        _ROLLING_LOCK.release()
    for child in children:
        remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
        if not child.quiescent.wait(remaining):
            return False
    remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
    if remaining is None:
        _ROLLING_LOCK.acquire()
    elif not _ROLLING_LOCK.acquire(timeout=remaining):
        return False
    try:
        executor = None
        if not _ROLLING_CHILDREN:
            executor, _rolling_executor = _rolling_executor, None
    finally:
        _ROLLING_LOCK.release()
    if executor is not None:
        executor.shutdown(wait=deadline is None)
    return True


def leaving_location_id_from_marker(transition_content: str) -> str:
    match = _TRANSITION_FROM_ID.search(transition_content or "")
    return match.group(1) if match else ""


def consolidate_module_episodes(
    conversation_history: Sequence[Mapping[str, Any]],
    party_tracker_data: Mapping[str, Any],
    *,
    path_manager: Any,
    module_visit: int,
    player_name: str = "",
    provider: Optional[str] = None,
    episode_store: Optional[EpisodeStore] = None,
    rel_store: Optional[RelationshipStore] = None,
    advisory_scope: Any = None,
    authority_check: Optional[Callable[[], bool]] = None,
) -> Optional[str]:
    """Module-leave consolidation (R10): capture the FINAL location.

    Live per-location capture already covers every location the party LEFT (each
    got a transition-out from full-fidelity raw turns). The final location -- where
    the module ends without a transition-out -- is the one live capture structurally
    misses; its raw turns are still present at module completion. This captures it
    idempotently using the committed module visit and fail-open. Older locations in
    the archive are already compressed summaries and already have their episodes, so
    they are intentionally not re-derived here. Runs AFTER the T038 summary commits.
    """
    try:
        if authority_check is not None:
            _wait_for_live_authority(advisory_scope, authority_check)
        last_marker = -1
        for i, message in enumerate(conversation_history):
            if (
                isinstance(message, Mapping)
                and hm.is_marker(dict(message), hm.LOCATION_TRANSITION)
            ):
                last_marker = i
        final_segment = [
            m
            for m in conversation_history[last_marker + 1 :]
            if isinstance(m, Mapping) and m.get("role") != "system"
        ]
        if not final_segment:
            return None
        world = party_tracker_data.get("worldConditions", {})
        world = world if isinstance(world, Mapping) else {}
        if isinstance(module_visit, bool) or not isinstance(module_visit, int) or module_visit < 1:
            raise ValueError("Module-final memory requires a positive committed visit")
        boundary = "module-visit-%d" % module_visit
        store = episode_store or EpisodeStore()
        if store.read_only:
            return None  # the existing latch reports the integrity failure
        rel = rel_store or RelationshipStore()
        episode_id = stable_episode_id(
            str(party_tracker_data.get("module") or ""),
            str(world.get("currentLocationId") or ""), boundary,
        )
        if store.get_episode(episode_id):
            if authority_check is not None:
                _wait_for_live_authority(advisory_scope, authority_check)
            _project_episode(
                store, rel, episode_id, world=world, player_name=player_name,
                party_tracker_data=party_tracker_data, path_manager=path_manager,
                json_loader=safe_json_load,
            )
            return episode_id
        return capture_location_episode(
            leaving_location_name=str(world.get("currentLocation") or "Unknown location"),
            leaving_location_id=str(world.get("currentLocationId") or ""),
            segment_messages=final_segment,
            party_tracker_data=party_tracker_data,
            path_manager=path_manager,
            boundary_turn_id=boundary,
            player_name=player_name,
            provider=provider,
            derived_from="module_consolidation",
            episode_store=store,
            rel_store=rel,
            advisory_scope=advisory_scope,
            authority_check=authority_check,
        )
    except (LiveProviderSuperseded, InvocationSupersededError):
        raise
    except Exception as error:  # noqa: BLE001 - fail-open; never break module completion
        record_store_health("module_episode_consolidation_failed", detail=str(error))
        return None


def capture_location_episode_async(*, source_saved=True, **kwargs: Any):
    """Offload location extraction, with late authority only for rolling capture."""
    from utils.capture.live_provider_call import get_live_provider_scope

    boundary = kwargs.get("boundary_turn_id")
    beat_id = "T108-location-%s" % (boundary or "unknown")
    if not is_rolling_episode(kwargs.get("derived_from", "location_summary"), boundary):
        return _submit_episode_capture(capture_location_episode, beat_id, kwargs)

    rows = kwargs["party_tracker_data"].get("partyNPCs") or ()
    if not (any(isinstance(row, Mapping) and str(row.get("name") or "").strip() for row in rows)
            or segment_witness_names(kwargs["segment_messages"])):
        return None
    source = _new_rolling_scope(get_live_provider_scope(), beat_id, source_saved=source_saved)
    if source is None:
        return None
    work = _RollingWork(source, source, kwargs, rolling_turn_ids.turn_ids(kwargs["segment_messages"]))
    with _ROLLING_LOCK:
        _ROLLING_WORK[id(source)] = work
        _submit_rolling_locked(work)
    return source
