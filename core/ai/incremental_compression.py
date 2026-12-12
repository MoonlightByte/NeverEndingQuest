#!/usr/bin/env python3
"""
Apply incremental compression to actual conversation history.
Filters validation errors and preserves recent valid context.
"""

import json
from core.ai import history_markers as hm
from core.ai.rolling_turn_ids import turn_ids
import os
import sys
from datetime import datetime
from threading import Lock
from typing import List, Dict, Optional, Tuple
from core.ai import api_client
from utils.capture.multi_model_capture import capture_and_fanout, register_callsite
register_callsite("T020", "core/ai/incremental_compression.py", 247)
import shutil

# Add project root to path for standalone execution
if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import config
from utils.encoding_utils import safe_json_load, safe_json_dump
from utils.enhanced_logger import info, debug, warning, error
from utils.capture.live_provider_call import (
    LiveProviderCompletedError,
    LiveProviderSuperseded,
    LiveProviderUnavailable,
    game_epoch,
    get_live_provider_scope,
)


def _uncompressed_system_messages(window: List[Dict]) -> List[Dict]:
    """The system messages of a compression window, in order (#317). T020
    never summarises them (compress_messages skips them), so a compressed list
    keeps them; dropping them left the saved history without its context."""
    return [message for message in window if message.get("role") == "system"]


_last_rolling_cut = None
_rolling_lock = Lock()


class IncrementalLocationCompressor:
    """Handles incremental compression of messages at current location."""
    
    def __init__(self):
        # Model selection deferred to compress call; temperature stays at callsite
        self.COMPRESSION_TEMP = 0.3
        self.TRIGGER_THRESHOLD = 15  # Compress when reaching 15 pairs
        self.PRESERVE_RECENT = 5     # Always keep last 5 VALID pairs uncompressed
        self._rolling_capture = None

    def record_rolling_history_saved(self):
        """Release the exact source only after its replacement history lands."""
        if self._rolling_capture is not None:
            self._rolling_capture.mark_capture_source_saved()
            from core.npc.episode_capture import retry_unscheduled_rolling_capture

            retry_unscheduled_rolling_capture(self._rolling_capture)

    def record_uncompressed_history_saved(self):
        """Ordinary persistence has adopted a window below the squeeze threshold."""
        global _last_rolling_cut
        if _last_rolling_cut is not None:
            with _rolling_lock:
                _last_rolling_cut = None
        
    def is_validation_error(self, msg: Dict) -> bool:
        """Check if a message is a validation error."""
        return hm.is_marker(msg, hm.VALIDATION_ERROR)
    
    def filter_validation_errors(self, messages: List[Dict]) -> List[Dict]:
        """Remove validation error pairs from messages."""
        filtered = []
        i = 0
        while i < len(messages):
            # Check if this is a validation error message
            if self.is_validation_error(messages[i]):
                # Skip this message, but DON'T skip the previous assistant message
                # because we need to track what the assistant tried
                i += 1
                continue
            
            # Check if next message is a validation error
            if i + 1 < len(messages) and self.is_validation_error(messages[i + 1]):
                # Include this message but mark that next will be skipped
                filtered.append(messages[i])
                i += 1  # Move to the error message, which will be skipped in next iteration
            else:
                # Normal message, include it
                filtered.append(messages[i])
                i += 1
                
        return filtered
    
    def count_valid_conversation_pairs(self, messages: List[Dict]) -> int:
        """Count user-assistant pairs, excluding validation errors."""
        # First filter out validation errors
        valid_messages = self.filter_validation_errors(messages)
        
        pairs = 0
        i = 0
        while i < len(valid_messages) - 1:
            if valid_messages[i]["role"] == "user" and valid_messages[i + 1]["role"] == "assistant":
                pairs += 1
                i += 2
            else:
                i += 1
        return pairs
    
    def should_compress(self, messages: List[Dict]) -> bool:
        """Check if we should trigger compression based on VALID pairs."""
        valid_pairs = self.count_valid_conversation_pairs(messages)
        return valid_pairs >= self.TRIGGER_THRESHOLD
    
    def find_compression_range(self, messages: List[Dict]) -> Optional[Tuple[int, int, List[Dict]]]:
        """
        Find the range of messages to compress.
        Returns: (start_idx, end_idx, filtered_messages_to_compress)
        """
        # Filter validation errors for counting
        valid_messages = self.filter_validation_errors(messages)
        valid_pairs = self.count_valid_conversation_pairs(messages)
        
        if valid_pairs < self.TRIGGER_THRESHOLD:
            return None
        
        # Calculate how many pairs to compress
        pairs_to_compress = valid_pairs - self.PRESERVE_RECENT
        if pairs_to_compress <= 0:
            return None
        
        # Find the actual messages to compress (including any validation attempts)
        pairs_found = 0
        compress_until_idx = None
        
        # Walk through original messages to find compression boundary
        i = 0
        while i < len(messages) - 1 and pairs_found < pairs_to_compress:
            # Skip validation error messages for pair counting
            if self.is_validation_error(messages[i]):
                i += 1
                continue
                
            if messages[i]["role"] == "user" and i + 1 < len(messages) and messages[i + 1]["role"] == "assistant":
                pairs_found += 1
                if pairs_found == pairs_to_compress:
                    compress_until_idx = i + 2  # Include the assistant message
                    break
                i += 2
            else:
                i += 1
        
        if compress_until_idx is None:
            return None
            
        # Extract messages to compress and filter out validation errors
        messages_to_compress = messages[:compress_until_idx]
        filtered_to_compress = self.filter_validation_errors(messages_to_compress)
        
        return (0, compress_until_idx, filtered_to_compress)
    
    def compress_messages(self, messages: List[Dict], location_info: Dict) -> Optional[Dict]:
        """Compress a segment of messages into a summary."""
        # #290: T020 runs only as an advisory call of a live provider scope
        # (cancellable, heartbeat, reaped). With no scope it is deferred to the
        # next save inside a turn; the history is saved uncompressed.
        if get_live_provider_scope() is None:
            debug("Compression deferred: no live provider scope", category="compression")
            return None

        # Build context for compression
        context_parts = []
        for msg in messages:
            role = msg["role"]
            content = msg["content"]
            if role == "user":
                # Skip location transition messages
                if hm.is_marker(msg, hm.LOCATION_TRANSITION):
                    continue
                context_parts.append(f"Player: {content}")
            elif role == "assistant":
                # Extract narration from JSON responses if present
                if content.startswith("{") and "narration" in content:
                    try:
                        data = json.loads(content)
                        narration = data.get("narration", content)
                        context_parts.append(f"DM: {narration}")
                    except:
                        context_parts.append(f"DM: {content}")
                else:
                    context_parts.append(f"DM: {content}")
            # System messages are context the game rebuilds every turn, not
            # events at this location; summaries in history are assistant markers.
        
        if not context_parts:
            warning("No content to compress after filtering")
            return None
            
        full_context = "\n\n".join(context_parts)
        
        compression_prompt = f"""Compress this D&D 5e game segment into a narrative summary.

Location: {location_info.get('name', 'Unknown')} ({location_info.get('id', 'Unknown')})
Description: {location_info.get('description', 'No description')}

CONVERSATION TO COMPRESS:
{full_context}

Create a compressed narrative that:
1. Preserves all key events, decisions, and outcomes
2. Maintains story continuity and character development
3. Keeps track of items gained/lost and inventory changes
4. Notes all NPC interactions and important dialogue
5. Records combat results, damage taken, and resources used
6. Documents any plot revelations or quest progress
7. Maintains emotional beats and character relationships

Format as a flowing narrative in 2-3 paragraphs. Focus on what happened, not meta-game mechanics."""

        try:
            # Select model config per provider
            from model_config import MODEL_PROVIDER
            if MODEL_PROVIDER in ("openai", "claude"):
                compress_config = config.NARR_COMPRESS_GPT54MINI_NONE
            elif MODEL_PROVIDER == "gemini":
                compress_config = config.NARR_COMPRESS_GEMINI_FLASH_LOW
            elif MODEL_PROVIDER == "lmstudio":
                compress_config = config.NARR_COMPRESS_LMSTUDIO
            else:  # legacy
                compress_config = config.NARR_COMPRESS_LEGACY

            api_response = capture_and_fanout(
                "T020",
                api_client.create_completion,
                _live_selected="advisory",
                _request_provider=MODEL_PROVIDER,
                messages=[{"role": "user", "content": compression_prompt}],
                model=compress_config["model"],
                temperature=self.COMPRESSION_TEMP,
                **{k: v for k, v in compress_config.items() if k != "model"},
            )
            response = api_response.choices[0].message.content
            
            if response and response.strip():
                location_id = location_info.get('id', 'Unknown')
                
                # Format as assistant message with clear context
                summary_content = (
                    f"[SUMMARY OF EVENTS AT THIS LOCATION]\n\n"
                    f"The following is a summary of your party's activities at the current location ({location_id}) "
                    f"up to this point:\n\n{response}"
                )
                
                return hm.marker("assistant", summary_content, hm.ROLLING_SUMMARY)
        except LiveProviderSuperseded:
            raise
        except LiveProviderUnavailable as exc:
            warning(
                "Incremental conversation compression was unavailable; "
                f"continuing with uncompressed history ({exc})"
            )
        except LiveProviderCompletedError as exc:
            if exc.envelope.get("error_class") == "turn_call_ceiling":
                # The turn spent its provider generations: compression waits
                # for a later turn.
                warning(
                    "Incremental conversation compression deferred: "
                    "the turn's provider calls are spent"
                )
            else:
                error(f"Compression failed: {exc}")
        except Exception as e:
            error(f"Compression failed: {e}")
        
        return None
    
    def apply_compression_to_list(self, messages: List[Dict]) -> Optional[List[Dict]]:
        """
        Apply compression to a list of messages and return compressed list.
        This version doesn't save to file, just returns the compressed messages.
        """
        if not messages:
            return None
            
        # Count valid pairs
        valid_pairs = self.count_valid_conversation_pairs(messages)
        debug(f"Valid conversation pairs (excluding errors): {valid_pairs}")
        
        if valid_pairs < self.TRIGGER_THRESHOLD:
            debug(f"Not enough valid pairs for compression (need {self.TRIGGER_THRESHOLD}, have {valid_pairs})")
            return None
        
        # Find last location transition
        last_transition_idx = 0
        for i, msg in enumerate(messages):
            if hm.is_marker(msg, hm.LOCATION_TRANSITION):
                last_transition_idx = i
        
        # Get messages since last transition
        current_segment = messages[last_transition_idx:]
        debug(f"Messages at current location: {len(current_segment)}")
        
        # Get current location info
        party_data = safe_json_load("party_tracker.json")
        location_info = {
            "id": party_data.get("worldConditions", {}).get("currentLocationId", "Unknown"),
            "name": party_data.get("worldConditions", {}).get("currentLocationName", "Unknown Location"),
            "description": party_data.get("worldConditions", {}).get("currentDescription", "")
        }
        
        # Find compression range
        compress_result = self.find_compression_range(current_segment)
        if not compress_result:
            self.record_uncompressed_history_saved()
            debug("Could not find enough valid pairs to compress")
            return None
        
        start, end, filtered_to_compress = compress_result
        debug(f"Compressing {len(filtered_to_compress)} messages")

        # W3: capture a companion episode from THIS raw window before it is
        # compressed away (long locations lose their early beats here, before the
        # location ever closes). Offloaded, gated, fail-open, non-mutating.
        coordinate = _rolling_boundary_turn_id(messages, current_segment)
        self._rolling_capture = _claim_rolling_cut(
            filtered_to_compress, location_info, party_data, coordinate,
        )

        # Perform compression
        compressed = self.compress_messages(filtered_to_compress, location_info)
        if not compressed:
            return None
        
        # Build new message list
        new_messages = messages[:last_transition_idx]
        
        # Add location transition if exists
        if last_transition_idx > 0:
            new_messages.append(messages[last_transition_idx])

        new_messages.extend(_uncompressed_system_messages(current_segment[:end]))

        # Add compressed summary
        new_messages.append(compressed)
        # #2052: the window's open build notes, after the summary.
        new_messages.extend(
            hm.build_notes_to_keep(current_segment[:end], messages, system_notes="omit")
        )
        
        # Add remaining messages
        new_messages.extend(current_segment[end:])
        
        # Log compression stats
        original_length = sum(len(m.get("content", "")) for m in messages)
        new_length = sum(len(m.get("content", "")) for m in new_messages)
        compression_ratio = (1 - new_length / original_length) * 100
        
        info(f"Compressed {len(messages)} messages to {len(new_messages)} (ratio: {compression_ratio:.1f}%)")
        
        return new_messages
    
    def apply_compression(self, conversation_file: str = "modules/conversation_history/conversation_history.json"):
        """Apply incremental compression to actual conversation history."""
        
        # Create backup first
        backup_file = f"modules/conversation_history/conversation_history_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        info(f"Creating backup: {backup_file}")
        shutil.copy2(conversation_file, backup_file)
        
        # Load conversation
        messages = safe_json_load(conversation_file)
        if not messages:
            warning("No conversation history found")
            return False
        
        # Handle both list and dict formats
        if isinstance(messages, dict):
            messages = messages.get("messages", [])
        
        if not messages:
            warning("No messages in conversation history")
            return False
            
        info(f"Total messages: {len(messages)}")
        
        # Count valid pairs
        valid_pairs = self.count_valid_conversation_pairs(messages)
        info(f"Valid conversation pairs (excluding errors): {valid_pairs}")
        
        if not self.should_compress(messages):
            info(f"Not enough valid pairs for compression (need {self.TRIGGER_THRESHOLD}, have {valid_pairs})")
            return False
        
        # Find last location transition
        last_transition_idx = 0
        current_location_msg = None
        for i, msg in enumerate(messages):
            if hm.is_marker(msg, hm.LOCATION_TRANSITION):
                last_transition_idx = i
                current_location_msg = msg
        
        info(f"Last location transition at index: {last_transition_idx}")
        
        # Get messages since last transition
        current_segment = messages[last_transition_idx:]
        info(f"Messages at current location: {len(current_segment)}")
        
        # Get current location info
        party_data = safe_json_load("party_tracker.json")
        location_info = {
            "id": party_data.get("worldConditions", {}).get("currentLocationId", "Unknown"),
            "name": party_data.get("worldConditions", {}).get("currentLocationName", "Unknown Location"),
            "description": party_data.get("worldConditions", {}).get("currentDescription", "")
        }
        
        info(f"Current location: {location_info['name']} ({location_info['id']})")
        
        # Find compression range in current segment
        compress_result = self.find_compression_range(current_segment)
        if not compress_result:
            warning("Could not find enough valid pairs to compress")
            return False
        
        start, end, filtered_to_compress = compress_result
        info(f"Compressing messages {start} to {end} in current segment")
        info(f"Filtered {len(current_segment[:end]) - len(filtered_to_compress)} validation errors")
        
        # Perform compression
        info(f"Compressing {len(filtered_to_compress)} messages...")
        compressed = self.compress_messages(filtered_to_compress, location_info)
        if not compressed:
            error("Compression failed")
            return False
        
        # Build new message list
        new_messages = messages[:last_transition_idx]  # Keep everything before current location
        
        # Add location transition if it exists
        if current_location_msg and last_transition_idx > 0:
            new_messages.append(current_location_msg)

        new_messages.extend(_uncompressed_system_messages(current_segment[:end]))

        # Add compressed summary
        new_messages.append(compressed)
        # #2052: the window's open build notes, after the summary.
        new_messages.extend(
            hm.build_notes_to_keep(current_segment[:end], messages, system_notes="omit")
        )
        
        # Add remaining messages (those not compressed)
        new_messages.extend(current_segment[end:])
        
        # Calculate compression stats
        original_length = sum(len(m.get("content", "")) for m in messages)
        new_length = sum(len(m.get("content", "")) for m in new_messages)
        compression_ratio = (1 - new_length / original_length) * 100
        
        info(f"\n=== COMPRESSION RESULTS ===")
        info(f"Original messages: {len(messages)}")
        info(f"New messages: {len(new_messages)}")
        info(f"Messages compressed: {end}")
        info(f"Character reduction: {original_length} -> {new_length}")
        info(f"Compression ratio: {compression_ratio:.1f}%")
        
        # Save compressed version back to original file
        safe_json_dump(new_messages, conversation_file)
        info(f"\nCompressed conversation saved to: {conversation_file}")
        info(f"Backup preserved at: {backup_file}")
        
        # Show the compressed content
        print("\n" + "="*50)
        print("COMPRESSED SUMMARY:")
        print("="*50)
        print(compressed["content"])
        print("="*50)
        
        return True

def _rolling_boundary_turn_id(messages, current_segment):
    """W3 coordinate: roll-<N>.<k>, distinct from close-<N> so a rolling capture and
    the eventual location-close never overwrite each other.

    N = Location-transition count in the whole history (which location VISIT this is).
    k = the number of rolling summaries still in the current segment, a lower
    bound once an older summary has been folded into a replacement.
    """
    n = sum(
        1 for m in messages
        if hm.is_marker(m, hm.LOCATION_TRANSITION)
    )
    k = sum(
        1 for m in current_segment
        if hm.is_marker(m, hm.ROLLING_SUMMARY)
    )
    return "roll-%d.%d" % (n, k)


def _claim_rolling_cut(messages, location_info, party_data, coordinate):
    """One capture for the cut, even when several saves squeeze the same turns."""
    from core.npc.episode_capture import retry_owed_rolling_capture

    global _last_rolling_cut
    scope = get_live_provider_scope()
    if scope is None:
        return None
    prefix, _ = coordinate.rsplit(".", 1)
    visit = (game_epoch(), str(party_data.get("module") or ""), str(location_info["id"] or ""), prefix)
    turns = turn_ids(messages)
    if not turns:
        return None
    with _rolling_lock:
        if _last_rolling_cut is not None and _last_rolling_cut[:2] == (visit, turns):
            child, last_scope = _last_rolling_cut[2:]
            if child is None or not child.sealed.is_set() or last_scope is scope:
                if last_scope is not scope:
                    retry_owed_rolling_capture()
                    _last_rolling_cut = (visit, turns, child, scope)
                return child if child is not None and child.parent is scope else None
        retry_owed_rolling_capture()
        child = _capture_rolling_episode_best_effort(messages, location_info, party_data, coordinate)
        _last_rolling_cut = (visit, turns, child, scope)
        return child


def _available_rolling_slot(visit, slot, turns):
    """Find a new slot, or skip a window already covered by this visit's ledger."""
    from core.npc.episode_store import DEFAULT_LEDGER_PATH, read_rolling_projection, rolling_receipt

    _, module, location_id, prefix = visit
    episodes = read_rolling_projection(DEFAULT_LEDGER_PATH)
    if episodes is None:
        raise OSError("Could not read the rolling episode ledger")
    for item in episodes:
        if item["module"] != module or item["locationId"] != location_id:
            continue
        base, _, value = item["boundaryTurnId"].rpartition(".")
        if base == prefix:
            if turns and set(turns).issubset(rolling_receipt(item).get("turnIds", ())):
                return None
            slot = max(slot, int(value) + 1)
    return slot


def _capture_rolling_episode_best_effort(
    filtered_to_compress, location_info, party_data, boundary
):
    """Offload a companion episode from the raw window about to be compressed.
    Fail-open, never mutates or blocks the save path."""
    try:
        if not isinstance(party_data, dict) or not filtered_to_compress:
            return
        from core.npc.episode_capture import capture_location_episode_async
        from utils.module_path_manager import ModulePathManager
        import copy as _copy

        module_name = str(party_data.get("module") or "").replace(" ", "_")
        path_manager = ModulePathManager(module_name) if module_name else ModulePathManager()
        members = party_data.get("partyMembers") or []
        first = members[0] if members else ""
        player_name = (
            str(first.get("name") or "").strip() if isinstance(first, dict)
            else str(first or "").strip()
        )
        return capture_location_episode_async(
            source_saved=False,
            leaving_location_name=str(location_info.get("name") or "Unknown Location"),
            leaving_location_id=str(location_info.get("id") or ""),
            segment_messages=_copy.deepcopy(list(filtered_to_compress)),
            # Snapshot the tracker: the offloaded worker reads module/world after the
            # luna call while the main loop mutates the live dict on the next action.
            party_tracker_data=_copy.deepcopy(party_data),
            path_manager=path_manager,
            boundary_turn_id=boundary,
            player_name=player_name,
            derived_from="location_summary",
        )
    except Exception:
        pass


def main():
    """Apply incremental compression to conversation history."""
    compressor = IncrementalLocationCompressor()
    
    print("\n=== APPLYING INCREMENTAL COMPRESSION ===")
    print(f"Settings:")
    print(f"  - Trigger at: {compressor.TRIGGER_THRESHOLD} valid pairs")
    print(f"  - Keep recent: {compressor.PRESERVE_RECENT} valid pairs uncompressed")
    print(f"  - Filter out: Validation error messages")
    print(f"\nStrategy: Compress all but the last 5 valid conversation pairs")
    print("="*50 + "\n")
    
    success = compressor.apply_compression()
    
    if success:
        print("\n=== COMPRESSION SUCCESSFUL ===")
        print("Conversation history has been compressed.")
        print("A backup was created before compression.")
    else:
        print("\n=== COMPRESSION NOT NEEDED ===")
        print("Not enough valid pairs to trigger compression.")

if __name__ == "__main__":
    main()
