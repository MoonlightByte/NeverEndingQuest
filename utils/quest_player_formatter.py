#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
# This software is subject to the terms of the Fair Source License.

"""
Quest Player Formatter Module
Uses AI to convert DM-oriented quest descriptions into immersive player-friendly journal entries
"""

import hashlib
import json
import os
import stat
from datetime import datetime
from core.ai import api_client
import config
from utils.capture.multi_model_capture import capture_and_fanout, register_callsite
register_callsite("T090", "utils/quest_player_formatter.py", 98)
from utils.module_path_manager import ModulePathManager
from utils.file_operations import safe_read_json, safe_write_json
from utils.path_transaction_lock import path_transaction_lock
from utils.module_refresh_lock import (
    module_refresh_lock,
    wait_for_module_refresh,
)
from utils.enhanced_logger import debug, info, warning, error, set_script_name, file_only
from utils.encoding_utils import sanitize_text

# Set script name for logging
set_script_name("quest_player_formatter")

# Constants
TEMPERATURE = 0.3
MAX_RETRIES = 3
SOURCE_RETRY_LIMIT = 3


class _QuestSourceDriftError(RuntimeError):
    """The plot or its owning directory changed during T090 generation."""

def _quest_file_lock(player_quests_path):
    """Lock a complete derived-file transaction across threads/processes."""
    return path_transaction_lock(player_quests_path)


def _path_identity(path):
    metadata = os.lstat(path)
    return (
        int(metadata.st_dev),
        int(metadata.st_ino),
        stat.S_IFMT(metadata.st_mode),
    )


def _capture_plot_source(module_dir, plot_path, busy_raises=None):
    """Capture exact contained plot bytes plus stable path identities.
    S8 class 4 (H3): with ``busy_raises`` the engine read waits at most the
    fail-fast bound and raises that class on a busy fence, never falling
    back to the file's authored statuses."""
    canonical_module = os.path.abspath(os.path.normpath(os.fspath(module_dir)))
    canonical_plot = os.path.abspath(os.path.normpath(os.fspath(plot_path)))
    module_metadata = os.lstat(canonical_module)
    if stat.S_ISLNK(module_metadata.st_mode) or not stat.S_ISDIR(
        module_metadata.st_mode
    ):
        raise _QuestSourceDriftError("Module target is not an ordinary directory")

    module_real = os.path.realpath(canonical_module)
    module_identity = (
        int(module_metadata.st_dev),
        int(module_metadata.st_ino),
        stat.S_IFMT(module_metadata.st_mode),
    )
    plot_real = os.path.realpath(canonical_plot)
    try:
        contained = os.path.commonpath([module_real, plot_real]) == module_real
    except ValueError:
        contained = False
    if not contained:
        raise _QuestSourceDriftError("Plot source is outside its module directory")

    flags = os.O_RDONLY
    # Issue #134 class: O_BINARY keeps Windows CRT text mode from collapsing
    # CRLF and truncating at 0x1A, so the T090 snapshot is the file's PHYSICAL
    # bytes (matching every other byte-exact reader). POSIX: attr absent -> no-op.
    flags |= getattr(os, "O_BINARY", 0)
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(canonical_plot, flags)
    try:
        file_metadata = os.fstat(descriptor)
        if not stat.S_ISREG(file_metadata.st_mode):
            raise _QuestSourceDriftError("Plot source is not a regular file")
        chunks = []
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        os.close(descriptor)
    raw = b"".join(chunks)
    file_identity = (
        int(file_metadata.st_dev),
        int(file_metadata.st_ino),
        stat.S_IFMT(file_metadata.st_mode),
    )
    # The file descriptor gives us stable bytes, but prove those bytes still
    # belong to the same directory entry and module tree at snapshot return.
    # Otherwise an atomic replacement during capture could combine an old
    # file with a new directory identity into a snapshot that never existed.
    if (
        _path_identity(canonical_module) != module_identity
        or os.path.realpath(canonical_module) != module_real
        or _path_identity(canonical_plot) != file_identity
        or os.path.realpath(canonical_plot) != plot_real
    ):
        raise _QuestSourceDriftError("Plot source changed during snapshot")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise _QuestSourceDriftError("Plot source is not valid UTF-8 JSON") from exc
    if not isinstance(payload, dict):
        raise _QuestSourceDriftError("Plot source is not a JSON object")
    # QS: statuses, impacts and requirements come from the rules engine's
    # quest record (utils/quest_record.module_plot); the file holds the
    # authored text. The digest is of what the formatter sees, so the
    # journal tracks the engine's record, not the file's bytes.
    from utils import quest_record
    engine_payload = quest_record.module_plot(os.path.basename(canonical_module),
                                              busy_raises=busy_raises, told=True)
    if isinstance(engine_payload, dict):
        payload = engine_payload
    return {
        "module_path": canonical_module,
        "module_real": module_real,
        "module_identity": module_identity,
        "plot_path": canonical_plot,
        "plot_real": plot_real,
        "plot_identity": file_identity,
        "digest": quest_record.plot_digest(payload),
        "payload": payload,
    }


def mark_journal_refresh_owed(module_name):
    """S8 class 4 (H3): record that this module's journal refresh is owed
    (quest_record.JOURNAL_OWED_FIELD in the journal file). The next turn's
    upkeep runs it until it succeeds."""
    from utils.quest_record import JOURNAL_OWED_FIELD

    path = os.path.join(
        ModulePathManager(module_name).module_dir, f"player_quests_{module_name}.json",
    )
    with _quest_file_lock(path):
        current = safe_read_json(path, quiet=True) if os.path.isfile(path) else None
        data = dict(current) if isinstance(current, dict) else {}
        if data.get(JOURNAL_OWED_FIELD) is True:
            return True
        data[JOURNAL_OWED_FIELD] = True
        return bool(safe_write_json(path, data))


def _plot_source_matches(snapshot):
    try:
        current = _capture_plot_source(
            snapshot["module_path"], snapshot["plot_path"]
        )
    except (OSError, _QuestSourceDriftError):
        return False
    return all(
        current[field] == snapshot[field]
        for field in (
            "module_path",
            "module_real",
            "module_identity",
            "plot_path",
            "plot_real",
            "plot_identity",
            "digest",
        )
    )


SYSTEM_PROMPT = """You are a quest journal formatter for a fantasy RPG. Your task is to convert DM-oriented quest descriptions into immersive, player-friendly journal entries.

CRITICAL RULES:
1. Remove ALL location IDs in parentheses (e.g., MRV001, ARL001, DC001)
2. Remove ALL meta-game language like "introduces NPCs", "sets the stage", "this quest", "plot point"
3. Write from the player's perspective using "you" instead of "the party". The player characters named with the request are 'you': never name or describe them in the third person, even where a description or log entry does.
4. Focus on what the player needs to DO, not module structure
5. Keep the mystery, atmosphere, and fantasy feel
6. Make it sound like a quest journal entry, not a module description
7. Preserve important details like NPC names, locations, and objectives
8. Keep descriptions concise but flavorful (1-3 sentences ideal)
9. Use only standard ASCII characters -- no smart quotes, no em-dashes, no Unicode symbols. Use straight quotes and double hyphens instead.

FORMATTING GUIDELINES:
- Main quests: Clear objective + atmospheric context
- Side quests: Brief, intriguing hooks
- Each quest may carry a "log": the rules engine's record of what actually happened, in order (kind: started / note / completed / failed / reopened; text; for a completion, "ahead" names the quests the party skipped and "reason" says how). Summarize ONLY what the log says happened. The description is the goal the quest was given, not what the party did; never present its objectives as achievements.
- Completed quests: past tense, what the log says was done; when the log entry names skipped quests ("ahead"), say you went another way and what it skipped
- Failed quests: past tense, how the log says it was lost
- In-progress quests: present tense, the current situation from the newest log text, then what remains of the goal

OUTPUT FORMAT:
Return ONLY a JSON object with quest IDs as keys and reformatted descriptions as values.
Do not include any markdown formatting or code blocks.

Example input: "The party arrives at Marrow's Rest Village (MRV001), shrouded in dense mist. This sets the stage for the adventure."
Example output: {"description": "You find yourself in the mist-shrouded village of Marrow's Rest, where an unsettling quiet hangs in the air."}"""


def _log_projection(record):
    """The engine's log entries of one quest, as T090 sees them."""
    out = []
    for entry in record.get("log") or []:
        if not isinstance(entry, dict):
            continue
        item = {"kind": sanitize_text(str(entry.get("kind") or "")), "text": sanitize_text(str(entry.get("text") or ""))}
        if entry.get("ahead"):
            item["ahead"] = [str(x) for x in entry["ahead"]]
            item["reason"] = sanitize_text(str(entry.get("reason") or ""))
        out.append(item)
    return out


def _quest_source_projection(plot_data):
    """Return the normalized plot fields which can affect T090 output."""
    projection = []
    for plot_point in plot_data.get("plotPoints", []):
        item = {
            key: sanitize_text(plot_point.get(key, ""))
            for key in ("id", "title", "description", "status", "plotImpact")
        }
        item["log"] = _log_projection(plot_point)
        item["bypassed"] = bool(plot_point.get("bypassed"))
        item["sideQuests"] = [
            {
                **{
                    key: sanitize_text(side_quest.get(key, ""))
                    for key in ("id", "title", "description", "status", "plotImpact")
                },
                "log": _log_projection(side_quest),
                "bypassed": bool(side_quest.get("bypassed")),
            }
            for side_quest in plot_point.get("sideQuests", [])
            if isinstance(side_quest, dict)
        ]
        projection.append(item)
    return projection


def _player_characters():
    """#1625: the committed player character names (partyMembers), so T090 knows who "you" is.
    An unreadable or malformed tracker gives no names, and the request is then unchanged."""
    party = safe_read_json("party_tracker.json")
    members = party.get("partyMembers") if isinstance(party, dict) else None
    if not isinstance(members, list):
        return []
    return [name for name in members if isinstance(name, str) and name.strip()]


def _as_read(quest):
    """What T090 reads of one quest."""
    return {
        'title': quest.get('title', ''),
        'description': quest.get('description', ''),
        'status': quest.get('status', 'not started'),
        'log': _log_projection(quest),
    }


# #1981 S3 O1: format_quest_batch's answer when the per-try wall cut its call.
BATCH_WALL_CUT = object()


def format_quest_batch(quests_to_format):
    """
    Send a batch of quests to AI for reformatting
    
    Args:
        quests_to_format (dict): Dictionary of quest data to format
        
    Returns:
        dict: Reformatted descriptions or None on failure
    """
    try:
        # Prepare the quest data for AI
        quest_input = {quest_id: _as_read(quest_data) for quest_id, quest_data in quests_to_format.items()}
        
        players = _player_characters()
        roster = (
            f'PLAYER CHARACTERS (always "you"): {json.dumps(players, ensure_ascii=False)}\n\n'
            if players else ""
        )
        user_prompt = f"Reformat these quest descriptions into player-friendly journal entries:\n\n{roster}{json.dumps(quest_input, indent=2)}"
        
        debug(f"AI_REQUEST: Sending {len(quest_input)} quests for reformatting", category="quest_formatting")

        from model_config import MODEL_PROVIDER
        if MODEL_PROVIDER in ("openai", "claude"):
            mini_cfg = config.MINI_UTIL_GPT54MINI_NONE
        elif MODEL_PROVIDER == "gemini":
            mini_cfg = config.MINI_UTIL_GEMINI_FLASH_LOW
        elif MODEL_PROVIDER == "lmstudio":
            mini_cfg = config.MINI_UTIL_LMSTUDIO
        else:  # legacy
            mini_cfg = config.MINI_UTIL_LEGACY

        response = capture_and_fanout("T090", api_client.create_completion,
            _request_provider=MODEL_PROVIDER,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt}
            ],
            model=mini_cfg["model"],
            temperature=TEMPERATURE,
            response_format={"type": "json_object"},
            **{
                k: v
                for k, v in mini_cfg.items()
                if k not in {"model", "response_format"}
            })
        
        ai_response = response.choices[0].message.content.strip()
        
        # Parse the response
        try:
            # Remove any markdown code blocks if present
            if ai_response.startswith("```"):
                ai_response = ai_response.split("```")[1]
                if ai_response.startswith("json"):
                    ai_response = ai_response[4:]

            reformatted = json.loads(ai_response)

            if type(reformatted) is not dict:
                raise ValueError("T090 response must be a JSON object")

            expected_ids = set(quest_input)
            returned_ids = set(reformatted)
            if returned_ids != expected_ids:
                missing_ids = sorted(expected_ids - returned_ids, key=str)
                extra_ids = sorted(returned_ids - expected_ids, key=str)
                raise ValueError(
                    "T090 response IDs must exactly match the requested batch "
                    f"(missing={missing_ids}, extra={extra_ids})"
                )

            normalized = {}
            for quest_id in quest_input:
                description = reformatted[quest_id]
                if not isinstance(description, str):
                    raise ValueError(
                        f"T090 description for {quest_id!r} must be a string"
                    )
                description = sanitize_text(description).strip()
                if not description:
                    raise ValueError(
                        f"T090 description for {quest_id!r} must not be empty"
                    )
                normalized[quest_id] = description

            info(f"SUCCESS: Reformatted {len(normalized)} quest descriptions", category="quest_formatting")
            return normalized
            
        except (json.JSONDecodeError, ValueError, TypeError) as e:
            error(f"FAILURE: AI response failed validation: {e}", category="quest_formatting")
            file_only(f"AI_RESPONSE: {ai_response}", category="quest_formatting")
            return None
            
    except Exception as e:
        error("FAILURE: Error calling AI for quest formatting", exception=e, category="quest_formatting")
        # #1981 S3 O1: a wall cut is not sent again (one long try is the limit):
        # the batch loop takes its fallback at once.
        if api_client.is_wall_cut(e):
            return BATCH_WALL_CUT
        return None


def format_quests_for_player(module_name):
    """
    Main function to format all active/completed quests for a module
    
    Args:
        module_name (str): Name of the module
        
    Returns:
        bool: Success or failure
    """
    from core.combat.invocation import InvocationSupersededError
    from core.managers.campaign_manager import TransitionFenceBusy
    from utils.capture.live_provider_call import LiveProviderSuperseded
    from utils.quest_record import JOURNAL_OWED_FIELD
    from utils.transient_filesystem import ReadOnlySaveStop

    try:
        path_manager = ModulePathManager(module_name)
        plot_path = path_manager.get_plot_path()
        player_quests_path = os.path.join(
            path_manager.module_dir,
            f"player_quests_{module_name}.json",
        )

        # A managed caller may already own refresh. Nested acquisition is
        # reentrant and deliberately leaves that outer fence held throughout
        # the provider call. A standalone caller owns no lower-ranked lock, so
        # exiting this first scope releases refresh during the network wait.
        for source_attempt in range(SOURCE_RETRY_LIMIT):
            # Busy refresh before any call is spent: skip (#1108). S8 class 4
            # (H3): the refresh is then owed, and the next turn's upkeep runs
            # it until it succeeds.
            with module_refresh_lock() as snapshot_acquired:
                if not snapshot_acquired:
                    warning(
                        "T090 skipped because module refresh is busy; the refresh is owed",
                        category="quest_formatting",
                    )
                    mark_journal_refresh_owed(module_name)
                    return False
                try:
                    source = _capture_plot_source(
                        path_manager.module_dir,
                        plot_path,
                        busy_raises=TransitionFenceBusy,
                    )
                    stored = safe_read_json(player_quests_path) if os.path.isfile(player_quests_path) else None
                except TransitionFenceBusy:
                    # S8 class 4 (H3): the engine stayed busy; no T090, and
                    # never the file's statuses. The refresh is owed.
                    warning(
                        "T090 skipped because the engine is busy; the refresh is owed",
                        category="quest_formatting",
                    )
                    mark_journal_refresh_owed(module_name)
                    return False
                except (OSError, _QuestSourceDriftError) as exc:
                    error(
                        f"FAILURE: Could not snapshot plot data for {module_name}: {exc}",
                        category="quest_formatting",
                    )
                    return False

            candidate = _build_player_quests(
                module_name,
                source["payload"],
                source["digest"],
                stored=stored,
            )
            if candidate is None:
                return False
            if isinstance(stored, dict) and stored.get(JOURNAL_OWED_FIELD) is True:
                # This was the owed try. What it could not write waits for the next
                # change of a quest: no turn after it pays for another call.
                candidate.pop(JOURNAL_OWED_FIELD, None)

            # The T090 call is spent: busy means wait, never a dropped result (#1108, #193 B2-ii).
            # Load, Reset or Quit still end the wait.
            with wait_for_module_refresh(
                lambda seconds: (
                    "Waiting for module work to finish before saving the quest log "
                    "(%d seconds)." % seconds
                )
            ):
                with _quest_file_lock(player_quests_path):
                    if not _plot_source_matches(source):
                        warning(
                            "T090 source changed during formatting; discarding stale result",
                            category="quest_formatting",
                        )
                        continue
                    if safe_write_json(player_quests_path, candidate):
                        info(
                            f"SUCCESS: Saved player-friendly quests to {player_quests_path}",
                            category="quest_formatting",
                        )
                        return True
                    error(
                        "FAILURE: Could not save player quests file",
                        category="quest_formatting",
                    )
                    return False

        warning(
            "T090 source remained unstable; last-good player quests were retained",
            category="quest_formatting",
        )
        return False
    except (InvocationSupersededError, LiveProviderSuperseded, ReadOnlySaveStop):
        raise
    except Exception as e:
        error("FAILURE: Unexpected error in format_quests_for_player", exception=e, category="quest_formatting")
        return False


def _format_quests_for_player_unlocked(
    module_name,
    path_manager,
    player_quests_path,
):
    """Compatibility helper for callers already holding the required locks."""
    try:
        plot_path = path_manager.get_plot_path()
        source = _capture_plot_source(path_manager.module_dir, plot_path)
        candidate = _build_player_quests(
            module_name,
            source["payload"],
            source["digest"],
            stored=safe_read_json(player_quests_path),
        )
        if candidate is None or not _plot_source_matches(source):
            return False
        return safe_write_json(player_quests_path, candidate)
    except Exception as e:
        error("FAILURE: Unexpected error in format_quests_for_player", exception=e, category="quest_formatting")
        return False


def _with_won_checks(module_name, quests):
    """#2577: the quests with one more note in the log of an open one for each check
    the party won at one of its own places, where it happened, so that the journal
    does not tell a mended thing as broken. The source digest does not know these
    notes: a won check alone starts no new journal. Never raises."""
    try:
        from core.managers.checks_runtime import won_notes

        out = {}
        for quest_id, quest in quests.items():
            notes = won_notes(module_name, quest_id, quest.get('involvedLocations') or []) if quest.get('status') == 'in progress' else []
            log = list(quest.get('log') or [])
            for at, text in reversed(notes):
                log.insert(at, {'kind': 'note', 'text': text})
            out[quest_id] = {**quest, 'log': log} if notes else quest
        return out
    except Exception as exc:  # noqa: BLE001 - optional; the journal is written as before
        warning(f"Won checks not added to the journal ({type(exc).__name__})", category="quest_formatting")
        return quests


def _as_they_ended(module_name, quests):
    """#2577: the quests, those that ended with parts of their own as the engine knows them (as_it_ended in
    utils/quest_record.py). The source digest does not know the difference: no new journal for it. Never raises."""
    try:
        from utils.quest_record import as_it_ended

        return as_it_ended(module_name, quests)
    except Exception as exc:  # noqa: BLE001 - optional; the journal is written as before
        warning(f"The journal has the bare ends of the quests ({type(exc).__name__})", category="quest_formatting")
        return quests


def _begun(plot_data):
    """{id: entry} of what the journal tells: the main steps that are begun or over, each
    with those of its side quests that are."""
    begun = {}
    for plot_point in plot_data.get('plotPoints', []):
        if plot_point.get('status') != 'not started':
            begun[plot_point.get('id')] = plot_point
            for side_quest in plot_point.get('sideQuests', []):
                if side_quest.get('status') != 'not started':
                    begun[side_quest.get('id')] = side_quest
    return begun


def _player_entries(plot_data, texts):
    """The journal's quests: the titles and statuses of the plot, with these player texts by id."""
    quests = {}
    for plot_point in plot_data.get('plotPoints', []):
        quest_id = plot_point.get('id')
        if quest_id in texts:
            quests[quest_id] = {
                "id": quest_id,
                "title": sanitize_text(plot_point.get('title', '')),
                "playerDescription": sanitize_text(texts[quest_id]),
                "originalDescription": sanitize_text(plot_point.get('description', '')),
                "status": plot_point.get('status', 'not started'),
                "type": "main",
                "sideQuests": {
                    side_quest.get('id'): {
                        "id": side_quest.get('id'),
                        "title": sanitize_text(side_quest.get('title', '')),
                        "playerDescription": sanitize_text(texts[side_quest.get('id')]),
                        "status": side_quest.get('status', 'not started'),
                        "type": "side"
                    } for side_quest in plot_point.get('sideQuests', []) if side_quest.get('id') in texts
                }
            }
    return quests


def _stored_texts(derived, current=None):
    """Keep a reopened quest's title, never its former ending or private plot text."""
    texts = {}
    quests = derived.get("quests") if isinstance(derived, dict) else None
    for quest_id, quest in (quests if isinstance(quests, dict) else {}).items():
        sides = quest.get("sideQuests") if isinstance(quest, dict) else None
        for key, entry in ((quest_id, quest), *(sides if isinstance(sides, dict) else {}).items()):
            text = entry.get("playerDescription") if isinstance(entry, dict) else None
            # A blank in an older journal is missing text. Only suppress an
            # actual ending when it would describe a different quest state.
            if not isinstance(text, str) or not text.strip():
                continue
            if (current and key in current
                    and entry.get("status") in ("completed", "failed") and entry["status"] != current[key].get("status")):
                texts[key] = ""
            else:
                texts[key] = text
    return texts


# In the journal file: {id: what T090 read of a quest that is over when it wrote the text that stands there} (#2577).
WRITTEN_FROM_FIELD = "nql_written_from"


def _still_true(stored, read):
    """{id: the stored text} of the quests in ``read`` that are over and of which nothing has changed since T090 wrote it.
    The values themselves are compared. A text without them (an older journal, a call that failed) is written anew."""
    older = stored.get(WRITTEN_FROM_FIELD) if isinstance(stored, dict) else None
    older, texts = older if isinstance(older, dict) else {}, _stored_texts(stored)
    return {key: texts[key] for key, now in read.items() if key in texts and older.get(key) == now}


def _build_player_quests(module_name, plot_data, source_digest, *, stored=None, max_attempts=MAX_RETRIES):
    """Build a complete derived candidate without performing filesystem writes.

    A quest that could not be written now keeps its text from the ``stored``
    journal; only one without any has the author's. The refresh is then owed.
    So does one that is over, while what was written of it is still true.
    """
    from utils.quest_record import JOURNAL_OWED_FIELD

    try:
        info(f"STATE_CHANGE: Starting quest formatting for module {module_name}", category="quest_formatting")

        # Prepare the player quest structure
        player_quests = {
            "module": module_name,
            "lastUpdated": datetime.now().isoformat(),
            "sourceDigest": source_digest,
            "quests": {}
        }
        
        # Collect all quests that need formatting (not "not started")
        quests_to_format = _begun(plot_data)

        if not quests_to_format:
            debug("No active or completed quests to format", category="quest_formatting")
            return player_quests
        
        debug(f"Found {len(quests_to_format)} quests to format", category="quest_formatting")
        
        # What the writer reads; the entries below are built from the plot itself.
        told = _as_they_ended(module_name, _with_won_checks(module_name, quests_to_format))

        # A quest that is over is written once, and again only when something of it has changed (#2577)
        players = _player_characters()
        read = {qid: {**_as_read(quest), 'players': players} for qid, quest in told.items()
                if quest.get('status') in ('completed', 'failed')}
        all_reformatted = _still_true(stored, read)
        written_from = {qid: read[qid] for qid in all_reformatted}

        # Send to AI for reformatting in batches (to handle large modules)
        batch_size = 10
        
        quest_ids = [qid for qid in quests_to_format if qid not in all_reformatted]
        for i in range(0, len(quest_ids), batch_size):
            batch_ids = quest_ids[i:i + batch_size]
            batch_quests = {qid: told[qid] for qid in batch_ids}
            
            reformatted = None
            for attempt in range(max_attempts):
                reformatted = format_quest_batch(batch_quests)
                if reformatted is BATCH_WALL_CUT:
                    # #1981 S3 O1: a wall cut is not sent again; the fallback below.
                    reformatted = None
                    break
                if reformatted:
                    all_reformatted.update(reformatted)
                    written_from.update({qid: read[qid] for qid in batch_ids if qid in read})
                    break
                elif attempt < max_attempts - 1:
                    warning(f"RETRY: Attempt {attempt + 1} failed, retrying...", category="quest_formatting")
            if not reformatted:
                error(f"FAILURE: Could not reformat batch after {max_attempts} attempts", category="quest_formatting")
                # What the player has read stays; the original description only without it
                older = _stored_texts(stored, quests_to_format)
                for qid in batch_ids:
                    all_reformatted[qid] = older.get(qid, quests_to_format[qid].get('description', ''))
                player_quests[JOURNAL_OWED_FIELD] = True
        
        # Build the final player quests structure
        player_quests["quests"] = _player_entries(plot_data, all_reformatted)
        if written_from:
            player_quests[WRITTEN_FROM_FIELD] = written_from
        return player_quests

    except Exception as e:
        error("FAILURE: Unexpected error building player quests", exception=e, category="quest_formatting")
        return None


def prepare_player_quests(module_name):
    """Build one advisory T090 candidate and freeze its exact file values."""
    path_manager = ModulePathManager(module_name)
    plot_path = path_manager.get_plot_path()
    player_quests_path = os.path.join(
        path_manager.module_dir,
        f"player_quests_{module_name}.json",
    )
    with module_refresh_lock() as acquired:
        if not acquired:
            raise RuntimeError("module refresh is busy during T090 snapshot")
        source = _capture_plot_source(path_manager.module_dir, plot_path)
        before = safe_read_json(player_quests_path)
        before_exists = os.path.exists(player_quests_path)
    candidate = _build_player_quests(
        module_name,
        source["payload"],
        source["digest"],
        stored=before,
        max_attempts=1,
    )
    if candidate is None:
        return {
            "status": "attempted_unavailable",
            "module": module_name,
            "plot_path": plot_path,
            "source_plot": _quest_source_projection(source["payload"]),
            "target_path": player_quests_path,
        }
    return {
        "status": "staged",
        "module": module_name,
        "plot_path": plot_path,
        "source_plot": _quest_source_projection(source["payload"]),
        "target_path": player_quests_path,
        "before_exists": before_exists,
        "before": before if before_exists else None,
        "after": candidate,
    }


def apply_staged_player_quests(receipt):
    """Apply or recognize one exact derived quest-journal candidate."""
    if receipt.get("status") == "attempted_unavailable":
        return "attempted_unavailable"
    with module_refresh_lock() as acquired:
        if not acquired:
            raise RuntimeError("module refresh is busy during T090 commit")
        with _quest_file_lock(receipt["target_path"]):
            from utils import quest_record
            plot = quest_record.module_plot(receipt["module"], told=True)
            if _quest_source_projection(plot or {}) != receipt["source_plot"]:
                return "blocked_conflict"
            exists = os.path.exists(receipt["target_path"])
            current = safe_read_json(receipt["target_path"]) if exists else None
            if exists and current == receipt["after"]:
                return "already_committed"
            if exists != bool(receipt["before_exists"]) or current != receipt["before"]:
                return "blocked_conflict"
            if not safe_write_json(receipt["target_path"], receipt["after"]):
                raise RuntimeError("player quest write failed")
    return "committed"


def refresh_staged_player_quest_source(receipt):
    """Align the legacy freshness field after an encoding-only source rewrite."""
    path_manager = ModulePathManager(receipt["module"])
    source = _capture_plot_source(
        path_manager.module_dir, receipt["plot_path"]
    )
    if _quest_source_projection(source["payload"]) != receipt["source_plot"]:
        return "blocked_conflict"
    receipt["after"]["sourceDigest"] = source["digest"]
    return "refreshed"


def _as_of_now(module_name, derived):
    """The stored journal with current titles and statuses. Drop superseded endings.
    Only a quest without any stored text has the author's.
    None before the first turn of a game: its journal is not written yet."""
    from core.nql import occupants
    from utils import quest_record

    if not os.path.exists(occupants.document_path(".")):
        return None
    plot = quest_record.module_plot(module_name)
    if quest_record.quest_view(module_name) is None or not isinstance(plot, dict):
        return derived  # the engine cannot say: as it was last written
    begun = _begun(plot)
    texts = _stored_texts(derived, begun)
    return {**derived, "quests": _player_entries(plot, {
        key: texts.get(key, entry.get("description", "")) for key, entry in begun.items()})}


def load_current_player_quests(module_name):
    """The player's journal, or None when none is written yet.

    UI/catalog readers should use this entry point instead of loading the
    derived JSON directly. When the persisted source digest is not that of the
    plot now, or the plot is busy, the stored texts are shown with the statuses
    of now, omitting endings for steps that have since reopened.
    """
    try:
        path_manager = ModulePathManager(module_name)
        plot_path = path_manager.get_plot_path()
        destination = os.path.join(
            path_manager.module_dir,
            f"player_quests_{module_name}.json",
        )
        with module_refresh_lock() as acquired:
            try:
                digest = _capture_plot_source(path_manager.module_dir, plot_path)["digest"] if acquired else None
            except (OSError, _QuestSourceDriftError):
                digest = None
            with _quest_file_lock(destination):
                derived = safe_read_json(destination)
        if not isinstance(derived, dict) or not isinstance(derived.get("quests"), dict):
            return None
        if digest is not None and derived.get("sourceDigest") == digest:
            return derived
        return _as_of_now(module_name, derived)
    except Exception:
        return None


# For testing
if __name__ == "__main__":
    # Test with current module
    try:
        party_data = safe_read_json("party_tracker.json")
        if party_data and party_data.get("module"):
            module = party_data["module"]
            print(f"Testing quest formatter with module: {module}")
            success = format_quests_for_player(module)
            print(f"Result: {'Success' if success else 'Failed'}")
        else:
            print("No active module found in party_tracker.json")
    except Exception as e:
        print(f"Test failed: {e}")
