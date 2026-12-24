"""OOC packet assembly, accepted-boundary persistence, and private context."""

from __future__ import annotations

import copy
import json
import logging
import re
import threading
import time
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any, Callable, Dict, Iterable, Mapping, Optional

from core.managers.status_manager import InternalProgress
from core.npc.voice_packets import compose_out_of_combat_packet
from core.npc.voice_packets import compose_combat_packet
from core.npc.relationship_store import (
    RelationshipStore,
    StandingUnavailable,
    game_day_ordinal,
    normalize_identity_seed,
)
from core.npc.voice_contracts import (
    NEGATIVE_AFFINITY_EVENT_TYPES,
    RECENT_DO_CHARS,
    RECENT_SAY_CHARS,
    RECENT_SAY_DO_LIMIT,
    ThoughtContractError,
    validate_packet,
)
from core.npc.voice_service import (
    RECALL_STAGE_SECONDS,
    NpcVoiceBatch,
    NpcVoiceService,
)


_LOGGER = logging.getLogger(__name__)
_DEFAULT_SERVICE: Optional[NpcVoiceService] = None
_PRIVATE_BLOCK_PREFIX = "Private NPC intentions for the Dungeon Master only."


@dataclass(frozen=True)
class CombatVoiceStage:
    """One request-local combat batch and its exact actor-ID T096 view."""

    batch: NpcVoiceBatch
    intents: Mapping[str, Mapping[str, str]]


class CombatVoiceHandle:
    """One actor-isolated combat batch, collected once at the T096 seam."""

    def __init__(self, packet_rows=(), handle=None, *, completion_required=False):
        self._packet_rows = tuple(packet_rows)
        self._handle = handle
        self._completion_required = bool(completion_required)

    def collect(
        self,
        status_emit: Optional[Callable[[str], None]] = None,
    ) -> CombatVoiceStage:
        if self._handle is None:
            return _empty_combat_stage()
        try:
            batch = (
                self._handle.collect_to_completion(status_emit=status_emit)
                if self._completion_required
                else self._handle.collect()
            )
            self._handle.seal_and_cancel_pending()
            packets_by_npc_id = {
                packet["npc"]["id"]: packet
                for _actor_id, packet in self._packet_rows
            }
            batch = replace(
                batch,
                results=tuple(
                    replace(
                        result,
                        relationship_evidence_id=(
                            "cev|%s"
                            % packets_by_npc_id[result.npc_id]["beat"]["id"]
                            if packets_by_npc_id.get(result.npc_id, {})
                            .get("beat", {})
                            .get("relationshipEvidence")
                            is not None
                            else ""
                        ),
                    )
                    for result in batch.results
                ),
            )
            actor_by_npc_id = {
                packet["npc"]["id"]: actor_id
                for actor_id, packet in self._packet_rows
            }
            intents = {}
            for result in batch.results:
                actor_id = actor_by_npc_id.get(result.npc_id)
                if not actor_id:
                    continue
                entry = {"npcName": result.npc_name}
                if result.say:
                    entry["say"] = result.say
                if result.do:
                    entry["do"] = result.do
                if result.want:
                    entry["want"] = result.want
                entry["thought"] = result.thought
                intents[actor_id] = entry
            return CombatVoiceStage(
                batch=batch,
                intents=MappingProxyType(intents),
            )
        except Exception as exc:
            from utils.capture.live_provider_call import LiveProviderSuperseded

            if isinstance(exc, LiveProviderSuperseded):
                raise
            _LOGGER.warning(
                "T105 combat advisory degraded for this beat: %s",
                type(exc).__name__,
            )
            try:
                self._handle.seal_and_cancel_pending()
            except Exception:
                pass
            return _empty_combat_stage()


class PreparedOocVoiceHandle:
    """Request-local T112 -> T105 advisory chain with exact turn authority."""

    def __init__(
        self, packets, service, parent_scope, raw_input, relationship_store, recall=True,
        *, current_module=None, ways=None,
    ):
        self.batch_id = packets[0]["beat"]["id"] if packets else ""
        self._lock = threading.RLock()
        self._sealed = False
        self._voice_handle = None
        self._recall_scope = None
        self._recall_deadline = None
        self.recalled_by_npc: Dict[str, list[Dict[str, Any]]] = {}
        self.recall_disposition = "not_requested"
        self._service = service
        self._parent_scope = parent_scope
        self._relationship_store = relationship_store
        self._packets = tuple(copy.deepcopy(packet) for packet in packets)
        self._ways = {"ways": ways} if ways else {}
        recall_input = self._recall_candidates(self._packets) if recall else None
        if recall_input is None:
            self._voice_handle = service.dispatch_batch(
                self._packets,
                parent_scope=parent_scope,
                completion_required=True,
                **self._ways,
            )
            return
        from utils.capture.live_provider_call import open_advisory_scope

        recall_scope = open_advisory_scope(parent_scope, self.batch_id)
        if recall_scope is None:
            self.recall_disposition = "missing_authority"
            _LOGGER.warning("T112 recall skipped without live authority")
            self._service.telemetry.record_disposition(
                "recall", "missing_authority", batch_id=self.batch_id
            )
            self._voice_handle = service.dispatch_batch(
                self._packets,
                parent_scope=parent_scope,
                completion_required=True,
                **self._ways,
            )
            return
        self._recall_scope = recall_scope
        self._recall_deadline = time.monotonic() + RECALL_STAGE_SECONDS
        recall_thread = threading.Thread(
            target=self._run_recall,
            args=(raw_input, self._packets, *recall_input, current_module, recall_scope),
            name="npc-recall-%s" % self.batch_id,
            daemon=True,
        )
        try:
            recall_thread.start()
        except BaseException as exc:
            recall_scope.finish()
            self.recall_disposition = "degraded_this_beat"
            _LOGGER.warning("T112 recall thread failed to start: %s", type(exc).__name__)
            self._service.telemetry.record_disposition(
                "recall",
                "start_failure",
                batch_id=self.batch_id,
                reason=type(exc).__name__,
            )
            self._voice_handle = service.dispatch_batch(
                self._packets,
                parent_scope=parent_scope,
                completion_required=True,
                **self._ways,
            )

    def _recall_candidates(self, packets):
        try:
            from core.npc.episode_store import EpisodeStore

            store = EpisodeStore()
            episodes_by_npc = {
                packet["npc"]["id"]: store.episodes_for_witness(packet["npc"]["id"])
                for packet in packets
            }
            if not any(episodes_by_npc.values()):
                return None
            location_ids = {packet["scene"]["locationId"] for packet in packets}
            if len(location_ids) != 1:
                raise ValueError("OOC recall packets disagree on current location")
            return episodes_by_npc, location_ids.pop()
        except Exception as exc:
            self.recall_disposition = "degraded_this_beat"
            _LOGGER.warning("T112 recall candidates unavailable: %s", type(exc).__name__)
            self._service.telemetry.record_disposition(
                "recall",
                "candidate_read_failure",
                batch_id=self.batch_id,
                reason=type(exc).__name__,
            )
            return None

    def _run_recall(
        self, raw_input, packets, episodes_by_npc, current_location_id,
        current_module, scope
    ):
        try:
            from core.npc.episode_recall import select_recalled_episodes

            selected = select_recalled_episodes(
                raw_input,
                episodes_by_npc,
                current_location_id,
                current_module=current_module,
                advisory_scope=scope,
            )
            if selected is None:
                if scope.is_superseded():
                    self.recall_disposition = "stale_rejected"
                    self._service.telemetry.record_disposition(
                        "recall", "stale_rejected", batch_id=self.batch_id
                    )
                    return
                self.recall_disposition = "degraded_this_beat"
                _LOGGER.warning("T112 recall unavailable for this beat")
                self._service.telemetry.record_disposition(
                    "recall", "degraded_this_beat", batch_id=self.batch_id
                )
                with self._lock:
                    if not self._sealed and not scope.is_superseded():
                        self._voice_handle = self._service.dispatch_batch(
                            self._packets,
                            parent_scope=self._parent_scope,
                            completion_required=True,
                            **self._ways,
                        )
                return
            enriched = []
            for packet in packets:
                value = copy.deepcopy(packet)
                episodes = selected.get(value["npc"]["id"], [])
                if episodes:
                    value["context"]["recalledEpisodes"] = [
                        _voice_recall_row(value["npc"]["id"], episode)
                        for episode in episodes
                    ]
                try:
                    enriched.append(validate_packet(value))
                except Exception as exc:
                    npc_id = value["npc"]["id"]
                    selected.pop(npc_id, None)
                    _LOGGER.warning(
                        "T112 recall enrichment omitted for %s: %s",
                        npc_id,
                        type(exc).__name__,
                    )
                    self._service.telemetry.record_disposition(
                        "recall",
                        "enrichment_invalid",
                        batch_id=self.batch_id,
                        npc_id=npc_id,
                    )
                    enriched.append(copy.deepcopy(packet))
            with self._lock:
                if self._sealed or scope.is_superseded():
                    self.recall_disposition = "stale_rejected"
                    return
                self.recalled_by_npc = selected
                self.recall_disposition = "honest_no_match" if not selected else "available"
                self._service.telemetry.record_disposition(
                    "recall", self.recall_disposition, batch_id=self.batch_id
                )
                self._voice_handle = self._service.dispatch_batch(
                    enriched,
                    parent_scope=self._parent_scope,
                    completion_required=True,
                    **self._ways,
                )
        except Exception as exc:
            self.recall_disposition = "degraded_this_beat"
            _LOGGER.warning("T112 recall stage failed: %s", type(exc).__name__)
            self._service.telemetry.record_disposition(
                "recall", "degraded_this_beat", batch_id=self.batch_id
            )
            with self._lock:
                if not self._sealed and not scope.is_superseded():
                    try:
                        self._voice_handle = self._service.dispatch_batch(
                            self._packets,
                            parent_scope=self._parent_scope,
                            completion_required=True,
                            **self._ways,
                        )
                    except Exception as fallback_exc:
                        _LOGGER.warning(
                            "T105 OOC fallback dispatch failed: %s",
                            type(fallback_exc).__name__,
                        )
                        self._service.telemetry.record_disposition(
                            "batch",
                            "setup_failure",
                            batch_id=self.batch_id,
                            reason=type(fallback_exc).__name__,
                        )
        finally:
            scope.finish()

    def collect(self, status_emit: Optional[Callable[[str], None]] = None):
        recall_scope = self._recall_scope
        started = time.monotonic()
        last_elapsed = None
        while recall_scope is not None and not recall_scope.quiescent.wait(1.0):
            if self._parent_scope is not None and self._parent_scope.is_superseded():
                from utils.capture.live_provider_call import LiveProviderSuperseded

                raise LiveProviderSuperseded("OOC recall authority superseded")
            if (
                self._recall_deadline is not None
                and time.monotonic() >= self._recall_deadline
            ):
                self._recall_total_limit(recall_scope)
                break
            elapsed = max(0, int(time.monotonic() - started))
            if elapsed != last_elapsed:
                emit = status_emit
                if emit is None:
                    try:
                        from utils.capture.live_provider_call import _emit_working

                        emit = _emit_working
                    except Exception:
                        emit = None
                if emit is not None:
                    try:
                        emit(InternalProgress(
                            "Listening to companion memories "
                            "(%d seconds elapsed)..." % elapsed
                        ))
                    except Exception:
                        pass
                last_elapsed = elapsed
        with self._lock:
            handle = self._voice_handle
        if handle is None:
            return NpcVoiceBatch(batch_id=self.batch_id, results=())
        if status_emit is None:
            try:
                from utils.capture.live_provider_call import _emit_working

                status_emit = _emit_working
            except Exception:
                status_emit = None
        return handle.collect_to_completion(status_emit=status_emit)

    def _recall_total_limit(self, recall_scope):
        """#2305: recall passed its total limit; voices go on without recall.

        The scope is sealed under the lock the recall thread dispatches under,
        so exactly one voice batch is dispatched and a late recall is dropped.
        Idempotent: a second collect() finds the handle and dispatches nothing."""
        with self._lock:
            recall_scope.seal()
            if self._voice_handle is not None or self._sealed:
                return
            self.recall_disposition = "degraded_this_beat"
            _LOGGER.warning("T112 recall reached its total limit; voices go on without recall")
            self._service.telemetry.record_disposition(
                "recall", "total_limit", batch_id=self.batch_id
            )
            self._voice_handle = self._service.dispatch_batch(
                self._packets,
                parent_scope=self._parent_scope,
                completion_required=True,
                **self._ways,
            )

    def seal_and_cancel_pending(self):
        with self._lock:
            self._sealed = True
            recall_scope = self._recall_scope
            handle = self._voice_handle
        if recall_scope is not None:
            recall_scope.seal()
        if handle is not None:
            handle.seal_and_cancel_pending()


def _voice_recall_row(npc_id: str, episode: Mapping[str, Any]) -> Dict[str, Any]:
    # Every fact about this companion, in the episode's order: a later vow must
    # not be dropped for an earlier discovery (#283).
    personal_lines = []
    for fact in episode.get("salientFacts", []) or []:
        subject = fact.get("subject") if isinstance(fact, Mapping) else None
        if isinstance(subject, Mapping) and subject.get("id") == npc_id:
            line = _string(fact.get("oneLine"))
            if line and line not in personal_lines:
                personal_lines.append(line)
    return {
        "episodeId": _string(episode.get("episodeId")),
        "headline": _string(episode.get("headline")),
        "personalLines": personal_lines,
    }


def _load_json(path: str) -> Optional[Dict[str, Any]]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def _string(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _canonical_player_display_name(
    player_name: str,
    *,
    path_manager: Any,
    json_loader: Callable[[str], Optional[Dict[str, Any]]],
) -> str:
    """Prefer the sheet's proper name only for the same value-level alias."""
    supplied = _string(player_name)
    if not supplied:
        return ""
    player_path = path_manager.get_character_path(supplied)
    sheet = json_loader(player_path)
    sheet_name = _string(sheet.get("name")) if isinstance(sheet, Mapping) else ""
    supplied_tokens = tuple(re.findall(r"[a-z0-9]+", supplied.casefold()))
    sheet_tokens = tuple(re.findall(r"[a-z0-9]+", sheet_name.casefold()))
    if supplied_tokens and supplied_tokens == sheet_tokens:
        return sheet_name
    return supplied


def _batch_id(conversation_prefix: Iterable[Any], raw_input: str) -> str:
    # Value-tuple identity, not a digest: the turn's position in the
    # conversation plus the complete player input itself.
    head = "beat|%d|" % len(list(conversation_prefix))
    return head + raw_input


def _raw_player_text(message: Any) -> str:
    """The player's own words on a history message (#449): the typed field,
    or an old turn's envelope; "" for an engine note, a marker or a summary."""
    from core.ai import history_markers

    return history_markers.player_input(message) or ""


def _source_turn_witnessed(user_content: Any, npc_name: str) -> bool:
    """Read presence only from the engine-authored party field in a DM note."""
    if not isinstance(user_content, str) or not user_content.startswith(
        "Dungeon Master Note:"
    ):
        return True
    # The engine's fields come before the player's words; only they are read.
    head = user_content.split(" Player: ", 1)[0]
    marker = "Party NPCs: "
    end_marker = " Party stats:"
    start = head.find(marker)
    end = head.find(end_marker, start + len(marker))
    if start < 0 or end < 0:
        return True
    roster_text = head[start + len(marker) : end]
    return "%s (" % npc_name in roster_text


def _accepted_evidence_summary(
    conversation_prefix: Iterable[Any], npc_name: str
) -> tuple[str, bool, str]:
    """Return the latest completed player/DM pair without sentiment parsing."""
    messages = list(conversation_prefix)
    for assistant_index in range(len(messages) - 1, -1, -1):
        assistant = messages[assistant_index]
        if not isinstance(assistant, dict) or assistant.get("role") != "assistant":
            continue
        assistant_content = assistant.get("content")
        if not isinstance(assistant_content, str):
            continue
        try:
            parsed = json.loads(assistant_content)
            narration = parsed.get("narration", "") if isinstance(parsed, dict) else ""
        except (TypeError, ValueError):
            narration = assistant_content
        narration = _string(narration)
        if not narration:
            continue
        for user_index in range(assistant_index - 1, -1, -1):
            user = messages[user_index]
            if not isinstance(user, dict) or user.get("role") != "user":
                continue
            user_content = user.get("content")
            player_text = _raw_player_text(user)
            if not player_text:
                continue
            summary = "Player: %s Result: %s" % (player_text, narration)
            return (
                summary,
                _source_turn_witnessed(user_content, npc_name),
                player_text,
            )
        return "", True, ""
    return "", True, ""


def _recent_scene_window(
    conversation_prefix: Iterable[Any], player_name: str
) -> list[Dict[str, str]]:
    """Return the complete accepted player/DM scene window."""
    rows = []
    for message in conversation_prefix:
        if not isinstance(message, Mapping):
            continue
        role = message.get("role")
        content = message.get("content")
        if role == "user":
            text = _raw_player_text(dict(message))
            if text:
                rows.append({"speaker": player_name, "kind": "player", "text": text})
        elif role == "assistant" and isinstance(content, str):
            try:
                parsed = json.loads(content)
                text = parsed.get("narration", "") if isinstance(parsed, Mapping) else ""
            except (TypeError, ValueError):
                text = content
            text = _string(text)
            if text:
                rows.append(
                    {"speaker": "Dungeon Master", "kind": "narration", "text": text}
                )
    return rows


def _visible_companion_acts(
    conversation_prefix: Iterable[Any], actor_names: Mapping[str, str]
) -> Dict[str, list[str]]:
    """Select accepted structured acts attributed by exact companion ID."""
    acts: Dict[str, list[str]] = {actor_id: [] for actor_id in actor_names}
    for message in reversed(list(conversation_prefix)):
        if not isinstance(message, Mapping) or message.get("role") != "assistant":
            continue
        try:
            parsed = json.loads(message.get("content", ""))
        except (TypeError, ValueError):
            continue
        for action in reversed(parsed.get("actions", []) if isinstance(parsed, Mapping) else []):
            if not isinstance(action, Mapping):
                continue
            params = action.get("parameters")
            params = params if isinstance(params, Mapping) else {}
            actor_id = _string(action.get("actorId") or params.get("actorId"))
            if actor_id not in acts:
                continue
            text = _string(
                action.get("description")
                or params.get("description")
                or action.get("action")
            )
            if text and text not in acts[actor_id]:
                acts[actor_id].append(text)
    return {actor_id: list(reversed(values)) for actor_id, values in acts.items() if values}


def _recent_own_say_do(working: Mapping[str, Any]) -> list[Dict[str, str]]:
    """Read the last accepted say/do beats in the focal NPC's current history."""
    history = working.get("advisoryHistory") or [working.get("advisory")]
    pairs = []
    for beat in reversed(history):
        if not isinstance(beat, Mapping):
            continue
        say = _string(beat.get("say"))[:RECENT_SAY_CHARS]
        do = _string(beat.get("do"))[:RECENT_DO_CHARS]
        if say or do:
            pairs.append({"say": say, "do": do})
            if len(pairs) == RECENT_SAY_DO_LIMIT:
                break
    return list(reversed(pairs))


def _enrich_ooc_packets(
    packets: Iterable[Mapping[str, Any]],
    *,
    conversation_prefix: Iterable[Any],
    player_name: str,
    relationship_store: RelationshipStore,
) -> tuple[Dict[str, Any], ...]:
    """Attach complete E1/E2/E4 records without inventing prose attribution."""
    packets = [copy.deepcopy(dict(packet)) for packet in packets]
    actor_names = {
        packet["npc"]["id"]: packet["npc"]["name"] for packet in packets
    }
    scene_window = _recent_scene_window(conversation_prefix, player_name)
    visible = _visible_companion_acts(conversation_prefix, actor_names)
    snapshot = relationship_store.snapshot()
    edges = snapshot.get("relationships", {})
    working = snapshot.get("working", {})
    result = []
    for packet in packets:
        focal_id = packet["npc"]["id"]
        recent = _recent_own_say_do(working.get(focal_id, {}))
        if recent:
            packet["context"]["recentOwnSayDo"] = recent
        if scene_window:
            packet["scene"]["recentSceneWindow"] = copy.deepcopy(scene_window)
        visible_rows = [
            {"npcId": actor_id, "npcName": actor_names[actor_id], "acts": acts}
            for actor_id, acts in visible.items()
            if actor_id != focal_id
        ]
        if visible_rows:
            packet["context"]["presentCompanionVisibleActs"] = visible_rows
        relationship_rows = []
        for other_id, other_name in actor_names.items():
            if other_id == focal_id:
                continue
            edge = edges.get("%s|%s" % (focal_id, other_id))
            if not isinstance(edge, Mapping):
                continue
            evidence = []
            for row in reversed(edge.get("evidence", [])):
                if not isinstance(row, Mapping) or row.get("eventType") is None:
                    continue
                magnitude = int(row.get("magnitude", 0) or 0)
                if row.get("eventType") in NEGATIVE_AFFINITY_EVENT_TYPES:
                    magnitude = -abs(magnitude)
                evidence.append(
                    {
                        "actor": _string(row.get("actor")),
                        "target": _string(row.get("target")),
                        "eventType": row.get("eventType"),
                        "magnitude": magnitude,
                        "witnessed": bool(row.get("witnessed")),
                        "summary": _string(row.get("summary")),
                    }
                )
            relationship_rows.append(
                {
                    "npcId": other_id,
                    "npcName": other_name,
                    "state": copy.deepcopy(edge.get("current", {})),
                    "evidence": list(reversed(evidence)),
                }
            )
        if relationship_rows:
            packet["context"]["companionRelationships"] = relationship_rows
        result.append(validate_packet(packet))
    return tuple(result)


def _accepted_legacy_combat_evidence_summary(
    conversation_prefix: Iterable[Any],
) -> str:
    """Return the latest accepted legacy T045 pair, never the current turn.

    A turn message names what it is by its game fields: an automatic
    initiative window is a COMBAT_CONTINUATION marker, a player's turn
    carries the player's words. A turn saved before those fields existed
    is read from its turn message as it always was.
    """
    from core.ai import history_markers

    messages = list(conversation_prefix)
    player_marker = "--- PLAYER ACTION ---"
    required_marker = "--- REQUIRED RESPONSE ---"
    for assistant_index in range(len(messages) - 1, -1, -1):
        assistant = messages[assistant_index]
        if not isinstance(assistant, Mapping) or assistant.get("role") != "assistant":
            continue
        assistant_content = assistant.get("content")
        if not isinstance(assistant_content, str):
            continue
        try:
            parsed = json.loads(assistant_content)
            narration = parsed.get("narration", "") if isinstance(parsed, Mapping) else ""
        except (TypeError, ValueError):
            narration = ""
        narration = _string(narration)
        if not narration:
            continue
        for user_index in range(assistant_index - 1, -1, -1):
            user = messages[user_index]
            if not isinstance(user, Mapping) or user.get("role") != "user":
                continue
            content = user.get("content")
            if not isinstance(content, str):
                break
            if history_markers.is_marker(dict(user), history_markers.COMBAT_CONTINUATION):
                break
            if history_markers.PLAYER_INPUT_FIELD in user:
                player_text = history_markers.player_input(dict(user))
                if not player_text:
                    break
                return "Player: %s Result: %s" % (player_text, narration)
            if player_marker not in content or required_marker not in content:
                break
            player_text = content.split(player_marker, 1)[1]
            player_text = player_text.split(required_marker, 1)[0].strip()
            if not player_text or player_text.startswith(
                "System combat continuation:"
            ):
                break
            return "Player: %s Result: %s" % (player_text, narration)
    return ""


def _packet_recent_events(records: Iterable[Mapping[str, Any]]) -> list[Dict[str, Any]]:
    result = []
    for record in records:
        event_type = record.get("eventType")
        if event_type is None:
            continue
        magnitude = int(record.get("magnitude", 0) or 0)
        if event_type in NEGATIVE_AFFINITY_EVENT_TYPES:
            magnitude = -magnitude
        result.append(
            {
                "actor": record.get("actor", ""),
                "target": record.get("target", ""),
                "eventType": event_type,
                "magnitude": magnitude,
                "witnessed": bool(record.get("witnessed")),
                "summary": record.get("summary", ""),
            }
        )
    return result


_UNAVAILABLE_STATUSES = frozenset({"dead", "defeated", "unconscious"})


def _is_eligible_sheet(sheet: Mapping[str, Any]) -> bool:
    """A companion speaks unless its typed status or condition says it cannot."""
    status = _string(sheet.get("status")).casefold()
    condition = _string(sheet.get("condition")).casefold()
    return status not in _UNAVAILABLE_STATUSES and condition != "unconscious"


def _sidecar_identity_inactive(
    store: RelationshipStore, npc_name: str, sheet_path: str
) -> bool:
    """Honor an exact persisted inactive identity even if a stale roster lists it."""
    normalized_path = normalize_identity_seed(sheet_path)
    matches = []
    for identity in store.snapshot().get("identities", {}).values():
        if not isinstance(identity, Mapping) or identity.get("kind") != "npc":
            continue
        names = {identity.get("displayName"), *identity.get("aliases", [])}
        if (
            normalize_identity_seed(identity.get("sheetPath", "")) == normalized_path
            or npc_name in names
        ):
            matches.append(identity)
    return len(matches) == 1 and matches[0].get("active") is False


def _canonical_packet_profile(
    sheet: Mapping[str, Any], stored: Optional[Mapping[str, Any]]
) -> Dict[str, Any]:
    profile = {
        "background": _string(sheet.get("background")),
        "personality": _string(
            sheet.get("personality_traits") or sheet.get("personality")
        ),
        "ideals": _string(sheet.get("ideals")),
        "bonds": _string(sheet.get("bonds")),
        "flaws": _string(sheet.get("flaws")),
    }
    if isinstance(stored, Mapping):
        for key in (
            "voice", "goals", "fears", "values", "preferences", "boundaries",
            "conflictStyle", "initiativeTendency", "riskTolerance",
            "protectionPriorities", "retreatRules", "arcSeeds",
        ):
            if key in stored:
                profile[key] = copy.deepcopy(stored[key])
    return profile


def _utilities(sheet: Mapping[str, Any]) -> list[str]:
    result = []
    skills = sheet.get("skills")
    if isinstance(skills, dict):
        result.extend(_string(name) for name in skills if _string(name))
    elif isinstance(skills, list):
        result.extend(_string(name) for name in skills if _string(name))
    languages = sheet.get("languages")
    if isinstance(languages, list):
        result.extend("Speaks %s" % _string(name) for name in languages if _string(name))
    return result


def _items(sheet: Mapping[str, Any]) -> list[str]:
    result = []
    equipment = sheet.get("equipment")
    if isinstance(equipment, list):
        for item in equipment:
            if isinstance(item, dict):
                name = _string(item.get("item_name") or item.get("name"))
                # #1729: carry the sheet's equipped state, as the DM's NPC
                # block does, so the voice can tell what is in hand.
                if name and item.get("equipped") is True:
                    name += " [equipped]"
            else:
                name = _string(item)
            if name:
                result.append(name)
    # #359: the typed ammunition stock follows the equipment names, one
    # "<name> x<quantity>" entry per row, so the voice knows its arrow count.
    ammunition = sheet.get("ammunition")
    if isinstance(ammunition, list):
        for row in ammunition:
            if not isinstance(row, dict):
                continue
            name = _string(row.get("name"))
            quantity = row.get("quantity")
            if name and type(quantity) is int:
                result.append("%s x%d" % (name, quantity))
    return result


def _combat_capabilities(sheet: Mapping[str, Any]) -> list[str]:
    """Render sheet mechanics without claiming that any are legal now."""
    result = []
    for field in (
        "attacksAndSpellcasting",
        "actions",
        "specialAbilities",
        "classFeatures",
        "spellcasting",
    ):
        value = sheet.get(field)
        if isinstance(value, Mapping):
            values = value.values()
        elif isinstance(value, list):
            values = value
        else:
            values = ()
        for entry in values:
            if isinstance(entry, Mapping):
                name = _string(
                    entry.get("name")
                    or entry.get("actionName")
                    or entry.get("spellName")
                )
                detail = _string(
                    entry.get("description")
                    or entry.get("damage")
                    or entry.get("effect")
                )
                rendered = ": ".join(value for value in (name, detail) if value)
            else:
                rendered = _string(entry)
            if rendered and rendered not in result:
                result.append(rendered)
    spells = _spells_ready(sheet)
    if spells:
        result.append(spells)
    return result


def _spells_ready(sheet: Mapping[str, Any]) -> str:
    """The companion's own spells and the slots left, as the sheet has them;
    empty for a sheet that lists no spell."""
    casting = sheet.get("spellcasting")
    if not isinstance(casting, Mapping):
        return ""
    from core.combat.listed_casts import ready_spells

    names = ready_spells(sheet)
    if not names:
        return ""
    slots = casting.get("spellSlots") if isinstance(casting.get("spellSlots"), Mapping) else {}
    left = [
        "level %d: %d of %d" % (level, int(row.get("current") or 0), int(row["max"]))
        for level in range(1, 10)
        for row in [slots.get("level%d" % level)]
        if isinstance(row, Mapping) and row.get("max")
    ]
    return "Spells ready, these and no others: %s. Slots left: %s." % (
        ", ".join(names), ", ".join(left) or "none"
    )


def _combat_fact_text(
    fact: Mapping[str, Any], names_by_id: Mapping[str, str]
) -> str:
    action = _string(fact.get("action")) or "an action"
    event_id = _string(fact.get("eventId"))
    # Display-only reference inside prompt text (never compared/gated): show
    # the complete event ID value itself.
    event_tag = event_id
    details = []
    for target in fact.get("targets", []) if isinstance(fact.get("targets"), list) else []:
        if not isinstance(target, Mapping):
            continue
        target_name = names_by_id.get(
            _string(target.get("targetId")), _string(target.get("targetId"))
        ) or "a combatant"
        delta = target.get("hpDelta")
        status = _string(target.get("statusAfter"))
        if type(delta) is int:
            details.append("%s HP %+d" % (target_name, delta))
        elif status:
            details.append("%s status %s" % (target_name, status))
    rendered = "%s%s" % (
        action,
        "; " + ", ".join(details) if details else "",
    )
    return "event %s: %s" % (event_tag, rendered) if event_tag else rendered


def _committed_combat_facts(encounter_data: Mapping[str, Any]) -> list[str]:
    creatures = encounter_data.get("creatures", [])
    names_by_id = {
        _string(creature.get("combatantId")): _string(creature.get("name"))
        for creature in creatures
        if isinstance(creature, Mapping)
    }
    activity = (encounter_data.get("combatState") or {}).get(
        "narrationActivity", {}
    )
    if not isinstance(activity, Mapping):
        return []
    rendered = []
    for actor_id in sorted(activity):
        row = activity.get(actor_id)
        if not isinstance(row, Mapping):
            continue
        actor_name = names_by_id.get(actor_id, actor_id)
        facts = row.get("recentFacts", [])
        if not isinstance(facts, list):
            continue
        for fact in facts:
            if isinstance(fact, Mapping):
                rendered.append(
                    "%s committed %s." % (
                        actor_name,
                        _combat_fact_text(fact, names_by_id),
                    )
                )
    return rendered


def _committed_player_evidence(
    encounter_data: Mapping[str, Any],
    *,
    player: Mapping[str, Any],
    player_id: str,
    npc: Mapping[str, Any],
    npc_id: str,
) -> Optional[Dict[str, Any]]:
    """Return only a previously committed player fact involving this NPC."""
    activity = (encounter_data.get("combatState") or {}).get(
        "narrationActivity", {}
    )
    row = activity.get(player.get("combatantId"), {}) if isinstance(activity, Mapping) else {}
    facts = row.get("recentFacts", []) if isinstance(row, Mapping) else []
    names_by_id = {
        _string(creature.get("combatantId")): _string(creature.get("name"))
        for creature in encounter_data.get("creatures", [])
        if isinstance(creature, Mapping)
    }
    for fact in reversed(facts if isinstance(facts, list) else []):
        if not isinstance(fact, Mapping):
            continue
        targets = fact.get("targets", [])
        if not any(
            isinstance(target, Mapping)
            and target.get("targetId") == npc.get("combatantId")
            for target in targets if isinstance(targets, list)
        ):
            continue
        return {
            "actorId": player_id,
            "actor": _string(player.get("name")),
            "targetId": npc_id,
            "target": _string(npc.get("name")),
            "summary": (
                "%s committed %s." % (
                    _string(player.get("name")),
                    _combat_fact_text(fact, names_by_id),
                )
            ),
            "witnessed": True,
        }
    return None


def _present_actor_names(
    tracker: Mapping[str, Any], player_name: str, npc_name: str
) -> list[str]:
    ordered = [player_name, npc_name]
    for roster_npc in tracker.get("partyNPCs", []):
        if isinstance(roster_npc, dict):
            ordered.append(_string(roster_npc.get("name")))
    result = []
    for name in ordered:
        if name and name not in result:
            result.append(name)
    return result


def build_ooc_packet_for_turn(
    *,
    party_tracker_data: Mapping[str, Any],
    player_name: str,
    raw_input: str,
    location_data: Optional[Mapping[str, Any]],
    conversation_prefix: Iterable[Any],
    path_manager: Any,
    json_loader: Callable[[str], Optional[Dict[str, Any]]] = _load_json,
    relationship_store: Optional[RelationshipStore] = None,
    retry_matching_fallback: bool = True,
    _selected_candidate: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Compose one eligible packet; raw player text is never prose-gated."""
    roster = party_tracker_data.get("partyNPCs", [])
    if not isinstance(roster, list):
        roster = []
    store = relationship_store or RelationshipStore()
    selected = None
    selected_sheet = None
    selected_path = None
    candidate_order = (
        [dict(_selected_candidate)]
        if isinstance(_selected_candidate, Mapping)
        else [dict(npc) for npc in roster if isinstance(npc, dict)]
    )
    for candidate in candidate_order:
        name = _string(candidate.get("name"))
        if not name:
            continue
        path = path_manager.get_character_path(name)
        sheet = json_loader(path)
        if not isinstance(sheet, dict) or not _is_eligible_sheet(sheet):
            continue
        sheet_name = _string(sheet.get("name")) or name
        if _sidecar_identity_inactive(store, sheet_name, path):
            continue
        selected = candidate
        selected_sheet = sheet
        selected_path = path
        break
    if selected is None or selected_sheet is None or selected_path is None:
        raise ValueError("no eligible active party NPC")

    npc_name = _string(selected_sheet.get("name")) or _string(selected.get("name"))
    role = _string(selected.get("role")) or "party companion"
    player_path = path_manager.get_character_path(player_name)
    world = party_tracker_data.get("worldConditions", {})
    if not isinstance(world, dict):
        world = {}
    location = location_data if isinstance(location_data, dict) else {}
    location_name = (
        _string(world.get("currentLocation"))
        or _string(location.get("name"))
        or "Unknown location"
    )
    location_id = _string(world.get("currentLocationId")) or "unknown"
    module = _string(party_tracker_data.get("module")) or "Unknown module"
    current_game_day = game_day_ordinal(world)
    npc_id = store.ensure_identity(
        kind="npc",
        display_name=npc_name,
        sheet_path=selected_path,
        module=module,
        location_id=location_id,
        active=None,
    )
    player_id = store.ensure_identity(
        kind="player",
        display_name=player_name,
        sheet_path=player_path,
        module=module,
        location_id=location_id,
    )
    store.migrate_legacy_identity(
        npc_id,
        player_id,
        game_day=current_game_day,
    )
    relationship_state = store.get_relationship(
        npc_id,
        player_id,
        game_day=current_game_day,
    )
    retrieved_evidence = store.retrieve_evidence(
        npc_id,
        player_id,
        present_actor_ids=(npc_id, player_id),
        entity_ids=(),
    )
    scene_id = "%s|%s" % (module, location_id)
    stored_working = store.get_working(npc_id, scene_id=scene_id)
    # Every companion receives the accepted player/DM pair; its own T105
    # classification returns a typed affinity event, or null when the beat
    # does not concern it. Code never picks the companion from the player's
    # words (#855, D-KW-7).
    accepted_summary, accepted_witnessed, _ = (
        _accepted_evidence_summary(conversation_prefix, npc_name)
    )
    beat_evidence = None
    if accepted_summary:
        beat_evidence = {
            "actorId": player_id,
            "actor": player_name,
            "targetId": npc_id,
            "target": npc_name,
            "summary": accepted_summary,
            "witnessed": accepted_witnessed,
        }

    from core.npc.profile_service import profile_for_packet_best_effort

    stored_profile = profile_for_packet_best_effort(
        store=store,
        npc_id=npc_id,
        npc_name=npc_name,
        sheet=selected_sheet,
        retry_matching_fallback=retry_matching_fallback,
    )
    profile = _canonical_packet_profile(selected_sheet, stored_profile)
    structured_goals = (
        list(profile.get("goals", [])) if isinstance(profile.get("goals"), list) else []
    )
    arc_seeds = (
        list(profile.get("arcSeeds", []))
        if isinstance(profile.get("arcSeeds"), list)
        else []
    )
    goals = list(dict.fromkeys(
        structured_goals
        + arc_seeds[:1]
        + [profile["bonds"], profile["ideals"], role]
    ))
    goals = [goal for goal in goals if goal]
    location_description = _string(location.get("description"))
    social_context = location_description or (
        "%s is present with the party at %s." % (npc_name, location_name)
    )
    from core.npc.actor_facts import actor_sheet_facts

    social_context += "\nOwner-labelled current sheet facts (unknown is not permission to invent):\n"
    social_context += actor_sheet_facts(npc_name, selected_sheet)
    try:
        player_sheet = json_loader(player_path)
    except (OSError, ValueError, TypeError):
        player_sheet = None
    social_context += "\n" + actor_sheet_facts(player_name, player_sheet)
    packet = compose_out_of_combat_packet(
        beat={
            "id": _batch_id(conversation_prefix, raw_input),
            # The summary is the player's own words this beat; name the
            # speaker so the voice reads "you" in it as the companion.
            "kind": "player",
            "speaker": player_name,
            "summary": raw_input,
            # Only the prior accepted player/DM pair is committed evidence.
            # The current declaration remains summary/context only.
            "relationshipEvidence": beat_evidence,
        },
        npc={
            "id": npc_id,
            "name": npc_name,
            "role": role,
            "profile": profile,
        },
        relationship={
            "counterpartyId": player_id,
            "counterpartyName": player_name,
            "state": relationship_state["current"],
            "recentEvents": _packet_recent_events(retrieved_evidence),
        },
        scene={
            "module": module,
            "locationId": location_id,
            "location": location_name,
            "presentActors": _present_actor_names(
                party_tracker_data, player_name, npc_name
            ),
            "stakes": raw_input,
            "recentEvents": [],
        },
        working={
            "currentGoal": goals[0] if goals else "",
            "priorPrivateIntent": stored_working.get("currentPrivateIntent", ""),
            "openQuestion": stored_working.get("openQuestion", ""),
            "moodTags": stored_working.get("moodTags", []),
            "expiresAfterTurn": stored_working.get("expiresAfterTurn"),
        },
        utilities=_utilities(selected_sheet),
        items=_items(selected_sheet),
        social_context=social_context,
        current_goals=goals,
    )
    return packet


def build_ooc_packets_for_turn(
    *,
    party_tracker_data: Mapping[str, Any],
    player_name: str,
    raw_input: str,
    location_data: Optional[Mapping[str, Any]],
    conversation_prefix: Iterable[Any],
    path_manager: Any,
    json_loader: Callable[[str], Optional[Dict[str, Any]]] = _load_json,
    relationship_store: Optional[RelationshipStore] = None,
    packet_invalid_handler: Optional[Callable[[str, str], None]] = None,
    retry_matching_fallback: bool = True,
) -> tuple[Dict[str, Any], ...]:
    """Compose every eligible OOC packet, in roster order."""
    player_name = _canonical_player_display_name(
        player_name,
        path_manager=path_manager,
        json_loader=json_loader,
    )
    roster = party_tracker_data.get("partyNPCs", [])
    if not isinstance(roster, list):
        return ()
    prefix = list(conversation_prefix)
    store = relationship_store or RelationshipStore()
    packets_by_id: Dict[str, Dict[str, Any]] = {}
    ranked_inputs = []
    for candidate in roster:
        if not isinstance(candidate, Mapping):
            continue
        try:
            packet = build_ooc_packet_for_turn(
                party_tracker_data=party_tracker_data,
                player_name=player_name,
                raw_input=raw_input,
                location_data=location_data,
                conversation_prefix=prefix,
                path_manager=path_manager,
                json_loader=json_loader,
                relationship_store=store,
                retry_matching_fallback=retry_matching_fallback,
                _selected_candidate=candidate,
            )
        except ThoughtContractError as exc:
            npc_reference = _string(candidate.get("name")) or "unknown NPC"
            _LOGGER.warning("T105 OOC packet invalid for %s: %s", npc_reference, exc)
            if packet_invalid_handler is not None:
                try:
                    packet_invalid_handler(npc_reference, str(exc))
                except Exception:
                    pass
            continue
        except Exception:
            continue
        npc_id = packet["npc"]["id"]
        if npc_id in packets_by_id:
            continue
        packets_by_id[npc_id] = packet
        ranked_inputs.append(
            {
                "name": _string(candidate.get("name")) or packet["npc"]["name"],
                "role": candidate.get("role", ""),
                "npcId": npc_id,
            }
        )
    selected_packets = tuple(
        packets_by_id[candidate["npcId"]] for candidate in ranked_inputs
    )
    return _enrich_ooc_packets(
        selected_packets,
        conversation_prefix=prefix,
        player_name=player_name,
        relationship_store=store,
    )


def _combat_scene_id(module, location_id) -> str:
    """#1568: the one scene id a combat working row is written and read under.
    Combat is its own scene, so entering or leaving it still clears the
    other side's row."""
    return "%s|%s|combat" % (module, location_id)


def build_combat_packets_for_window(
    *,
    encounter_data: Mapping[str, Any],
    actor_ids: Iterable[str],
    character_paths: Mapping[str, str],
    context_sheets: Mapping[str, Mapping[str, Any]],
    party_tracker_data: Mapping[str, Any],
    location_info: Optional[Mapping[str, Any]],
    player_input: str,
    legacy_conversation_prefix: Optional[Iterable[Any]] = None,
    relationship_store: Optional[RelationshipStore] = None,
    packet_invalid_handler: Optional[Callable[[str, str, str], None]] = None,
) -> tuple[tuple[str, Dict[str, Any]], ...]:
    """Compose packets for exact pending-window party NPC combatant IDs only."""
    actor_window = list(dict.fromkeys(_string(value) for value in actor_ids if _string(value)))
    if not actor_window:
        return ()
    creatures = [
        creature
        for creature in encounter_data.get("creatures", [])
        if isinstance(creature, Mapping)
    ]
    creatures_by_id = {
        _string(creature.get("combatantId")): creature for creature in creatures
    }
    player = next(
        (creature for creature in creatures if creature.get("type") == "player"),
        None,
    )
    if player is None:
        return ()
    roster = party_tracker_data.get("partyNPCs", [])
    roster_by_name = {
        _string(row.get("name")): row
        for row in roster
        if isinstance(row, Mapping) and _string(row.get("name"))
    } if isinstance(roster, list) else {}
    if not roster_by_name:
        return ()

    store = relationship_store or RelationshipStore()
    legacy_prefix = (
        list(legacy_conversation_prefix)
        if legacy_conversation_prefix is not None
        else None
    )
    world = party_tracker_data.get("worldConditions", {})
    if not isinstance(world, Mapping):
        world = {}
    module = _string(party_tracker_data.get("module")) or "Unknown module"
    location = location_info if isinstance(location_info, Mapping) else {}
    location_id = _string(world.get("currentLocationId")) or "unknown"
    location_name = (
        _string(world.get("currentLocation"))
        or _string(location.get("name"))
        or "Unknown location"
    )
    game_day = game_day_ordinal(world)
    player_name = _string(player.get("name"))
    player_path = character_paths.get(player_name, player_name)
    player_id = store.ensure_identity(
        kind="player",
        display_name=player_name,
        sheet_path=str(player_path),
        module=module,
        location_id=location_id,
    )
    stable_present_ids = [player_id]
    committed_facts = _committed_combat_facts(encounter_data)
    state = encounter_data.get("combatState", {})
    revision = state.get("revision", 0) if isinstance(state, Mapping) else 0
    round_number = state.get("round", 1) if isinstance(state, Mapping) else 1
    scene_id = _combat_scene_id(module, location_id)
    present_names = [
        _string(creature.get("name"))
        for creature in creatures
        if _string(creature.get("name"))
        and _string(creature.get("status") or "alive").casefold()
        not in {"dead", "defeated"}
    ]
    threats = [
        {
            "name": _string(creature.get("name")) or "Unknown threat",
            "position": _string(creature.get("position")) or "in the encounter",
            "intent": _string((creature.get("actions") or {}).get("actionType"))
            if isinstance(creature.get("actions"), Mapping)
            else "",
        }
        for creature in creatures
        if creature.get("type") == "enemy" or creature.get("faction") == "hostile"
    ]
    for threat in threats:
        if not threat["intent"]:
            threat["intent"] = "oppose the party"

    packets = []
    seen_npc_ids = set()
    for actor_id in actor_window:
        creature = creatures_by_id.get(actor_id)
        if (
            not isinstance(creature, Mapping)
            or creature.get("type") != "npc"
            or _string(creature.get("name")) not in roster_by_name
        ):
            continue
        npc_name = _string(creature.get("name"))
        sheet = context_sheets.get(npc_name)
        sheet_path = character_paths.get(npc_name)
        if not isinstance(sheet, Mapping) or not sheet_path:
            continue
        if _sidecar_identity_inactive(store, npc_name, str(sheet_path)):
            continue
        npc_id = store.ensure_identity(
            kind="npc",
            display_name=npc_name,
            sheet_path=str(sheet_path),
            module=module,
            location_id=location_id,
            active=None,
        )
        store.migrate_legacy_identity(npc_id, player_id, game_day=game_day)
        try:
            relationship = store.get_relationship(npc_id, player_id, game_day=game_day)
        except StandingUnavailable:
            # #2306: no voice for this companion this beat; the others go on.
            continue
        retrieved = store.retrieve_evidence(
            npc_id,
            player_id,
            present_actor_ids=tuple(stable_present_ids + [npc_id]),
            entity_ids=(),
        )
        working = store.get_working(
            npc_id,
            scene_id=scene_id,
            current_turn=round_number if type(round_number) is int else None,
        )
        evidence = _committed_player_evidence(
            encounter_data,
            player=player,
            player_id=player_id,
            npc=creature,
            npc_id=npc_id,
        )
        if evidence is None and legacy_prefix is not None:
            accepted_summary = _accepted_legacy_combat_evidence_summary(
                legacy_prefix
            )
            if accepted_summary:
                evidence = {
                    "actorId": player_id,
                    "actor": player_name,
                    "targetId": npc_id,
                    "target": npc_name,
                    "summary": accepted_summary,
                    "witnessed": True,
                }
        hp_current = creature.get("currentHitPoints", sheet.get("hitPoints", 1))
        hp_maximum = creature.get("maxHitPoints", sheet.get("maxHitPoints", hp_current))
        hp_current = max(0, int(hp_current)) if isinstance(hp_current, (int, float)) else 0
        hp_maximum = max(1, int(hp_maximum)) if isinstance(hp_maximum, (int, float)) else 1
        armor = creature.get("armorClass", sheet.get("armorClass", 10))
        armor = max(1, min(40, int(armor))) if isinstance(armor, (int, float)) else 10
        conditions = creature.get("conditions", sheet.get("condition_affected", []))
        conditions = conditions if isinstance(conditions, list) else []
        role = _string(roster_by_name[npc_name].get("role")) or "party companion"
        from core.npc.profile_service import profile_for_packet_best_effort

        stored_profile = profile_for_packet_best_effort(
            store=store,
            npc_id=npc_id,
            npc_name=npc_name,
            sheet=sheet,
        )
        profile = _canonical_packet_profile(sheet, stored_profile)
        structured_goals = (
            list(profile.get("goals", []))
            if isinstance(profile.get("goals"), list)
            else []
        )
        arc_seeds = (
            list(profile.get("arcSeeds", []))
            if isinstance(profile.get("arcSeeds"), list)
            else []
        )
        goals = list(dict.fromkeys(
            structured_goals
            + arc_seeds[:1]
            + [profile["bonds"], profile["ideals"], role]
        ))
        goals = [value for value in goals if value]
        from core.npc.actor_facts import actor_sheet_facts

        allies = [
            actor_sheet_facts(
                _string(other.get("name")),
                context_sheets.get(_string(other.get("name"))),
                _string(other.get("status") or "alive"),
            )
            for other in creatures
            if other.get("combatantId") != actor_id
            and other.get("type") in {"player", "npc"}
            and _string(other.get("name"))
        ]
        stakes = " ".join(
            value
            for value in (
                _string(encounter_data.get("encounterSummary")),
                _string(player_input),
            )
            if value
        ) or "Resolve the current combat window."
        beat_id = "combat:%s:r%s:v%s:%s" % (
            _string(encounter_data.get("encounterId")) or "unknown",
            round_number,
            revision,
            ",".join(actor_window),
        )
        try:
            packet = compose_combat_packet(
                beat={
                    "id": beat_id,
                    "summary": stakes,
                    "relationshipEvidence": evidence,
                },
                npc={"id": npc_id, "name": npc_name, "role": role, "profile": profile},
                relationship={
                    "counterpartyId": player_id,
                    "counterpartyName": player_name,
                    "state": relationship["current"],
                    "recentEvents": _packet_recent_events(retrieved),
                },
                scene={
                    "module": module,
                    "locationId": location_id,
                    "location": location_name,
                    "presentActors": present_names,
                    "stakes": stakes,
                    "recentEvents": committed_facts,
                },
                working={
                    "currentGoal": goals[0] if goals else "",
                    "priorPrivateIntent": working.get("currentPrivateIntent", ""),
                    "openQuestion": working.get("openQuestion", ""),
                    "moodTags": working.get("moodTags", []),
                    "expiresAfterTurn": working.get("expiresAfterTurn"),
                },
                status={
                    "hitPoints": {
                        "current": min(hp_current, hp_maximum),
                        "maximum": hp_maximum,
                    },
                    "armorClass": armor,
                    "conditions": conditions,
                    "position": _string(creature.get("position")) or "in the encounter",
                },
                capabilities=_combat_capabilities(sheet),
                allies=allies,
                threats=threats,
                last_round_events=committed_facts,
            )
        except ThoughtContractError as exc:
            _LOGGER.warning("T105 combat packet invalid for %s: %s", npc_name, exc)
            if packet_invalid_handler is not None:
                try:
                    packet_invalid_handler(npc_id, npc_name, str(exc))
                except Exception:
                    pass
            continue
        packet_npc_id = packet["npc"]["id"]
        if packet_npc_id in seen_npc_ids:
            continue
        seen_npc_ids.add(packet_npc_id)
        packets.append((actor_id, packet))
    return tuple(packets)


def legacy_actor_ids_for_turn_window(
    encounter_data: Mapping[str, Any],
    turn_window: Optional[Mapping[str, Any]],
) -> tuple[str, ...]:
    """Resolve a calculated legacy name/ID window to exact combatant IDs."""
    if not isinstance(turn_window, Mapping):
        return ()
    requested = turn_window.get("turn_window")
    if not isinstance(requested, list):
        return ()
    creatures = [
        creature
        for creature in encounter_data.get("creatures", [])
        if isinstance(creature, Mapping)
    ]
    by_id = {
        _string(creature.get("combatantId")): creature
        for creature in creatures
        if _string(creature.get("combatantId"))
    }
    ids_by_name: Dict[str, list[str]] = {}
    for creature in creatures:
        name = _string(creature.get("name"))
        actor_id = _string(creature.get("combatantId"))
        if name and actor_id:
            ids_by_name.setdefault(name, []).append(actor_id)

    actor_ids = []
    for entry in requested:
        if isinstance(entry, Mapping):
            requested_id = _string(entry.get("combatantId"))
            requested_name = _string(entry.get("name"))
        else:
            requested_id = _string(entry)
            requested_name = requested_id
        actor_id = requested_id if requested_id in by_id else ""
        if not actor_id:
            matches = ids_by_name.get(requested_name, [])
            if len(matches) == 1:
                actor_id = matches[0]
        if actor_id and actor_id not in actor_ids:
            actor_ids.append(actor_id)
    return tuple(actor_ids)


def _empty_combat_stage() -> CombatVoiceStage:
    return CombatVoiceStage(
        batch=NpcVoiceBatch(batch_id="", results=()),
        intents=MappingProxyType({}),
    )


def dispatch_combat_voice_stage(
    *,
    recovery_action_name: str,
    encounter_data: Mapping[str, Any],
    actor_ids: Iterable[str],
    character_paths: Mapping[str, str],
    context_sheets: Mapping[str, Mapping[str, Any]],
    party_tracker_data: Mapping[str, Any],
    location_info: Optional[Mapping[str, Any]],
    player_input: str,
    legacy_conversation_prefix: Optional[Iterable[Any]] = None,
    service: Optional[NpcVoiceService] = None,
    relationship_store: Optional[RelationshipStore] = None,
    completion_required: bool = False,
) -> CombatVoiceHandle:
    """Dispatch one exact actor-window T105 batch for the current combat beat."""
    if recovery_action_name not in {"continue", "regenerate_intent"}:
        return CombatVoiceHandle()
    from model_config import get_companion_voices_enabled

    companion_voices_enabled = get_companion_voices_enabled()
    voice_service = service or _default_service()
    try:
        def record_packet_invalid(npc_id: str, npc_name: str, reason: str) -> None:
            voice_service.telemetry.record_disposition(
                "candidate",
                "packet_invalid",
                batch_id=_string(encounter_data.get("encounterId")),
                npc_id=npc_id,
                reason=reason,
            )

        packet_rows = build_combat_packets_for_window(
            encounter_data=encounter_data,
            actor_ids=actor_ids,
            character_paths=character_paths,
            context_sheets=context_sheets,
            party_tracker_data=party_tracker_data,
            location_info=location_info,
            player_input=player_input,
            legacy_conversation_prefix=legacy_conversation_prefix,
            relationship_store=relationship_store,
            packet_invalid_handler=record_packet_invalid,
        )
        if not packet_rows or not companion_voices_enabled:
            return CombatVoiceHandle()
        from utils.capture.live_provider_call import get_live_turn_scope

        handle = voice_service.dispatch_batch(
            [packet for _actor_id, packet in packet_rows],
            parent_scope=get_live_turn_scope(),
            completion_required=completion_required,
        )
        return CombatVoiceHandle(
            packet_rows,
            handle,
            completion_required=completion_required,
        )
    except Exception as exc:
        from utils.capture.live_provider_call import LiveProviderSuperseded

        if isinstance(exc, LiveProviderSuperseded):
            raise
        _LOGGER.warning("T105 combat dispatch degraded: %s", type(exc).__name__)
        return CombatVoiceHandle()


def run_combat_voice_stage(**kwargs) -> CombatVoiceStage:
    """Compatibility seam over the one canonical combat dispatcher."""
    return dispatch_combat_voice_stage(**kwargs).collect()


def run_legacy_combat_voice_stage(
    *,
    encounter_data: Mapping[str, Any],
    turn_window: Optional[Mapping[str, Any]],
    character_paths: Mapping[str, str],
    context_sheets: Mapping[str, Mapping[str, Any]],
    party_tracker_data: Mapping[str, Any],
    location_info: Optional[Mapping[str, Any]],
    player_input: str,
    conversation_prefix: Iterable[Any],
    service: Optional[NpcVoiceService] = None,
    relationship_store: Optional[RelationshipStore] = None,
) -> CombatVoiceStage:
    """Run one fail-open T105 batch for the calculated legacy T045 window."""
    actor_ids = legacy_actor_ids_for_turn_window(encounter_data, turn_window)
    return run_combat_voice_stage(
        recovery_action_name="continue",
        encounter_data=encounter_data,
        actor_ids=actor_ids,
        character_paths=character_paths,
        context_sheets=context_sheets,
        party_tracker_data=party_tracker_data,
        location_info=location_info,
        player_input=player_input,
        legacy_conversation_prefix=conversation_prefix,
        service=service,
        relationship_store=relationship_store,
    )


def commit_accepted_combat_voice_batch(
    batch: Optional[NpcVoiceBatch],
    party_tracker_data: Mapping[str, Any],
    *,
    relationship_store: Optional[RelationshipStore] = None,
) -> int:
    """Apply only validated prior-commit evidence, idempotently and fail-open."""
    if batch is not None and batch.results:
        # #1568: T105 stamps module|location; the combat reader asks for the
        # combat scene, so the row is written under that one.
        batch = replace(
            batch,
            results=tuple(
                replace(
                    result,
                    scene_id=_combat_scene_id(result.module, result.location_id),
                )
                for result in batch.results
            ),
        )
    return commit_accepted_ooc_voice_batch(
        batch,
        party_tracker_data,
        relationship_store=relationship_store,
    )


def _default_service() -> NpcVoiceService:
    global _DEFAULT_SERVICE
    if _DEFAULT_SERVICE is None:
        _DEFAULT_SERVICE = NpcVoiceService()
    return _DEFAULT_SERVICE


def run_ooc_voice_stage(
    *,
    party_tracker_data: Mapping[str, Any],
    player_name: str,
    raw_input: str,
    location_data: Optional[Mapping[str, Any]],
    conversation_prefix: Iterable[Any],
    path_manager: Any,
    service: Optional[NpcVoiceService] = None,
    relationship_store: Optional[RelationshipStore] = None,
    recall: bool = True,
    companion_voices_enabled: bool = True,
    ways: Optional[str] = None,
) -> NpcVoiceBatch:
    """Run one Phase 3 T105 batch and contain every failure. ``recall`` False
    (a turn whose line is the engine's) runs no T112 episode recall. ``ways`` is
    the turn's list of the ways on from here (utils/quest_leads.py)."""
    if not party_tracker_data.get("partyNPCs"):
        return NpcVoiceBatch(batch_id="", results=())
    try:
        voice_service = service or _default_service()

        def record_packet_invalid(npc_reference: str, reason: str) -> None:
            voice_service.telemetry.record_disposition(
                "candidate",
                "packet_invalid",
                npc_id=npc_reference,
                reason=reason,
            )

        packets = build_ooc_packets_for_turn(
            party_tracker_data=party_tracker_data,
            player_name=player_name,
            raw_input=raw_input,
            location_data=location_data,
            conversation_prefix=conversation_prefix,
            path_manager=path_manager,
            relationship_store=relationship_store,
            packet_invalid_handler=record_packet_invalid,
        )
        if not packets or not companion_voices_enabled:
            return NpcVoiceBatch(batch_id="", results=())
        from utils.capture.live_provider_call import get_live_turn_scope

        handle = PreparedOocVoiceHandle(
            packets,
            voice_service,
            get_live_turn_scope(),
            raw_input,
            relationship_store or RelationshipStore(),
            recall=recall,
            current_module=party_tracker_data.get("module"),
            ways=ways,
        )
        return handle
    except Exception as exc:
        _LOGGER.warning("T105 OOC stage skipped: %s", type(exc).__name__)
        if "voice_service" in locals():
            try:
                voice_service.telemetry.record_disposition(
                    "batch", "setup_failure", reason=type(exc).__name__
                )
            except Exception:
                pass
        return NpcVoiceBatch(batch_id="", results=())


def commit_accepted_ooc_voice_batch(
    batch,
    party_tracker_data: Mapping[str, Any],
    *,
    relationship_store: Optional[RelationshipStore] = None,
) -> int:
    """Commit a staged batch only after T067 validation accepts its candidate.

    Accepts an NpcVoiceBatch or a VoiceBatchHandle; the handle is collected
    non-blocking here, which also captures results that completed while the
    candidate was being validated."""
    if batch is None:
        return 0
    if hasattr(batch, "collect"):
        batch = batch.collect()
    if not batch.results:
        return 0
    store = relationship_store or RelationshipStore()
    world = party_tracker_data.get("worldConditions", {})
    game_day = game_day_ordinal(world if isinstance(world, Mapping) else {})
    committed = 0
    for result in batch.results:
        try:
            # (T7) The old generation-token rejection filter is gone: tokens
            # were deleted with the deadline machinery; every collected result
            # belongs to this handle's batch by construction.
            # M7: the accepted advisory beat (say/do/want/thought) persists in
            # the working section of the sidecar; the store keeps the last beat
            # plus a rolling history capped at 10 (oldest-out, value-idempotent).
            advisory = {
                "say": result.say or "",
                "do": result.do or "",
                "want": result.want or "",
                "thought": result.thought or "",
                "beatId": result.source_turn_id or batch.batch_id,
                "stale": bool(getattr(result, "stale", False)),
            }
            working = {
                "currentPrivateIntent": result.thought,
                "sourceTurn": result.source_turn_id or batch.batch_id,
                "currentGoalReference": result.current_goal_reference,
                "openQuestion": result.open_question,
                "moodTags": list(result.mood_tags),
                "expiresAfterTurn": result.expires_after_turn,
                "sceneId": result.scene_id,
                "advisory": advisory,
            }
            if result.affinity_event is not None:
                application = store.apply_event(
                    subject_id=result.npc_id,
                    counterparty_id=result.counterparty_id,
                    event=result.affinity_event,
                    source_turn_id=(
                        result.relationship_evidence_id
                        or result.source_turn_id
                        or batch.batch_id
                    ),
                    evidence_summary=result.relationship_evidence_summary,
                    game_day=game_day,
                    module=result.module,
                    location_id=result.location_id,
                    packet_hash=result.packet_hash,
                    working=working,
                )
                committed += int(application.mutated)
                if batch.telemetry is not None:
                    batch.telemetry.record_disposition(
                        "commit",
                        "duplicate" if application.duplicate else (
                            "applied" if application.mutated else "not_applied"
                        ),
                        batch_id=batch.batch_id,
                        npc_id=result.npc_id,
                    )
            else:
                working_mutated = store.update_working(
                    result.npc_id,
                    source_turn_id=result.source_turn_id or batch.batch_id,
                    thought=result.thought,
                    current_goal_reference=result.current_goal_reference,
                    open_question=result.open_question,
                    mood_tags=result.mood_tags,
                    expires_after_turn=result.expires_after_turn,
                    scene_id=result.scene_id,
                    advisory=advisory,
                )
                committed += int(working_mutated)
                if batch.telemetry is not None:
                    batch.telemetry.record_disposition(
                        "commit",
                        "working_updated" if working_mutated else "duplicate",
                        batch_id=batch.batch_id,
                        npc_id=result.npc_id,
                    )
        except Exception as exc:
            if batch.telemetry is not None:
                batch.telemetry.record_disposition(
                    "commit",
                    "failure",
                    batch_id=batch.batch_id,
                    npc_id=result.npc_id,
                )
            _LOGGER.warning(
                "T105 accepted event skipped: %s", type(exc).__name__
            )
    return committed


def _voice_row(result):
    """Build one compact advisory row for the DM (null say/do/want omitted)."""
    row = {"npcId": result.npc_id, "npcName": result.npc_name}
    if getattr(result, "say", None):
        row["say"] = result.say
    if getattr(result, "do", None):
        row["do"] = result.do
    if getattr(result, "want", None):
        row["want"] = result.want
    row["thought"] = result.thought
    if getattr(result, "stale", False):
        row["stale"] = True
    return row


def inject_voice_context(messages: list, batch):
    """Insert vector-free private say/do/want/thought without mutating durable messages.

    Accepts an NpcVoiceBatch OR a VoiceBatchHandle. OOC handles wait for every
    dispatched companion to reach a terminal before the DM receives one
    immutable advisory block; supersession still fences the whole batch."""
    if batch is None:
        return messages
    out_of_combat = isinstance(batch, PreparedOocVoiceHandle)
    if hasattr(batch, "collect"):
        handle = batch
        batch = batch.collect()
        handle.seal_and_cancel_pending()
    if not batch.results:
        return messages
    rows = [_voice_row(result) for result in batch.results]
    mindful = ""
    if out_of_combat:
        # With the companion diary on, out-of-combat notes carry the owner's role-play line.
        import model_config

        if getattr(model_config, "COMPANION_DIARY_ENABLED", False):
            mindful = (" These are each companion's own memories, thoughts and intended actions: role-play them"
                       " into the scene, and be mindful of what that companion would want to reveal in front of"
                       " the rest of the party, and of what they could actually have heard or seen.")
    block = (
        "Private NPC intentions for the Dungeon Master only. Each entry is advisory characterization for this immediate beat, keyed to one companion: 'say' is a possible line in that companion's voice, 'do' is the action or behavior they are inclined to take, 'want' is the desire guiding the beat, and 'thought' is private interior context, not evidence: a thought that something is unknown or not established shows only the micro-call's narrow view, and the scene data and history decide what is known. This advice comes from a limited-context NPC micro-call. You have the fuller story, conversation history, and mechanical state: take the advice as input, but override or change it whenever needed to remain consistent with the actual story. You remain the sole player-facing Dungeon Master. Weave scene-compatible say, do, and want into your own first-hand narration; even companion dialogue appears inside that narration, never as a separate model-to-player channel. Render thought only through observable demeanor, hesitation, focus, choice, or subtext. Never quote or label thought, never expose the private block, and never turn private knowledge into a world fact. Rephrase everything naturally rather than pasting it. Authoritative scene facts, player agency, mechanics, and committed actions still control; reconcile or omit advice that cannot legally fit. Use only entries supplied for this exact beat; code excludes stale or superseded work. Missing or null fields contribute nothing. The micro-call sees little context and can misread who the player's words were for: an entry that hands the player something the player just offered to a companion, or congratulates the player for a companion's moment, has misread the beat; drop that line and voice the companion's reaction yourself. Likewise, when the player addresses someone in the scene who is not a companion, the answer is theirs: a companion say that repeats, rephrases or seconds the player's question to them is not a reply, so drop it, let the addressed character answer, and keep the companion to a reaction."
        + mindful + "\n"
        "Give each reaction a specific voice and observable behavior grounded in this beat and the recent exchange. Do not reset a repeated interaction to the same warning or gesture. Preserve agency, temperament and boundaries; do not force warmth or rejection. Before speaking an NPC's tactical recommendation, check its recipient's own gear and abilities, not the speaker's. Unknown equipment is not possessed equipment. Promised aid is not applied healing: resolve a real available recovery action with the required state changes, or explain the missing resource and a concrete feasible next step. Out of combat, an ally may tend a party member at 0 HP up to 1 HP with no check; in combat, Medicine alone does not wake them.\n"
        + json.dumps(rows, ensure_ascii=True, separators=(",", ":"))
    )
    copied = [dict(message) for message in messages]
    insert_at = len(copied)
    for index in range(len(copied) - 1, -1, -1):
        if copied[index].get("role") == "user":
            insert_at = index
            break
    copied.insert(insert_at, {"role": "system", "content": block})
    return copied


def inject_legacy_combat_voice_context(
    messages: list,
    batch: Optional[NpcVoiceBatch],
):
    """Insert the OOC-format block before the final combat-state message."""
    if batch is None or not batch.results:
        return messages
    copied = inject_voice_context(messages, batch)
    private_index = next(
        (
            index
            for index, message in enumerate(copied)
            if message.get("role") == "system"
            and isinstance(message.get("content"), str)
            and message["content"].startswith(_PRIVATE_BLOCK_PREFIX)
        ),
        None,
    )
    if private_index is None:
        return messages
    private_message = copied.pop(private_index)
    insert_at = next(
        (
            index
            for index in range(len(copied) - 1, -1, -1)
            if copied[index].get("role") == "user"
            and isinstance(copied[index].get("content"), str)
            and "--- PLAYER ACTION ---" in copied[index]["content"]
        ),
        None,
    )
    if insert_at is None:
        return messages
    copied.insert(insert_at, private_message)
    return copied


def redact_voice_context(messages: list):
    """Remove private voice text from ordinary always-on diagnostics."""
    if not any(
        isinstance(message, dict)
        and message.get("role") == "system"
        and isinstance(message.get("content"), str)
        and message["content"].startswith(_PRIVATE_BLOCK_PREFIX)
        for message in messages
    ):
        return messages
    redacted = []
    for message in messages:
        copied = dict(message)
        if (
            copied.get("role") == "system"
            and isinstance(copied.get("content"), str)
            and copied["content"].startswith(_PRIVATE_BLOCK_PREFIX)
        ):
            copied["content"] = "Private NPC guidance: [redacted]"
        redacted.append(copied)
    return redacted
