# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
# This software is subject to the terms of the Fair Source License.

"""The game's own marker messages in conversation history (prose sweep family 3).

A marker is a history message the game writes to record an event: a location
or module transition, a location summary, a chronicle, a rolling summary. The
player's typed text is stored verbatim in user messages, so finding markers by
searching for their words also finds a player who types them. Markers
therefore carry a field naming their kind, and readers test that field.

Histories saved before the field existed are read as they always were: a
message without the field is a marker only when its role matches and its
content STARTS with the marker's exact opening words. Every player turn starts
with "Dungeon Master Note:", so a player's text can never match. Nothing on
disk is rewritten. New player turns and code-written notes never carry the
field either, so the same start rule keeps protecting them.

The field stays inside the game: providers receive role and content only (the
Responses and Gemini paths), or the message without it (Chat Completions).

The player's own turn carries the player's typed words in a second field
(#449). Player speech is read from that field only; every other user message
(an engine note, a marker, a summary) is not player speech. A turn saved before
the field existed is read from the engine's turn envelope as it always was.
"""

MARKER_FIELD = "nql_marker"
PLAYER_INPUT_FIELD = "nql_player_input"
# The combat round a combat history message belongs to, written by the game.
ROUND_FIELD = "nql_round"
# True on the turn whose DM note carries the module creation prompt, written by the game.
MODULE_CREATION_FIELD = "nql_module_creation_prompt"
# True on the newest message of a history the game rebuilt for a DM request
# (#223): each request from it gets the current party state appended.
CURRENT_STATE_FIELD = "nql_current_state_note"
# S8 R7: on a context message (value "location", "atlas", "present" or "plot") the reply loop kept
# from an earlier turn because the engine stayed busy. No DM request is sent
# with it: conversation_utils.refresh_stale_context rebuilds it first. Saved
# with the history, so a Load or a restart keeps it.
CONTEXT_STALE_FIELD = "nql_context_stale"
# The game's own fields on a history message; providers never receive them.
GAME_FIELDS = (MARKER_FIELD, PLAYER_INPUT_FIELD, ROUND_FIELD, MODULE_CREATION_FIELD, CURRENT_STATE_FIELD,
               CONTEXT_STALE_FIELD)

LOCATION_TRANSITION = "location_transition"
MODULE_TRANSITION = "module_transition"
# A module transition the campaign archive neutralized ("[Archived] Module
# transition: ..."). Returning to a module loads its archive back into
# history, where these still bound segments and are dropped like markers.
ARCHIVED_MODULE_TRANSITION = "archived_module_transition"
LOCATION_SUMMARY = "location_summary"
CHRONICLE = "chronicle"
ROLLING_SUMMARY = "rolling_summary"
VALIDATION_ERROR = "validation_error"
# The note the game adds at load when the player returns to a saved game.
RETURN_NOTE = "return_note"
# A legacy combat turn message for an automatic initiative window (the
# game resolves non-player turns; no player action was submitted).
COMBAT_CONTINUATION = "combat_continuation"
# The summary the game writes in place of an old combat round.
COMBAT_ROUND_SUMMARY = "combat_round_summary"
# The turn after a dice submission: the engine asks the DM to narrate the
# settled check; the player typed nothing.
CHECK_CONTINUATION = "check_continuation"
# A model-facing note the game writes about an in-game module build (#2039:
# the dropped second build; #2052: every build note). It marks the note as the
# game's, never as player speech; build_marker reads its build and state.
MODULE_BUILD = "module_build"
# #2052: a build note's message_id prefix and the state it records. ready,
# failed, closed and not_finished end a build; started, dropped and waiting do
# not (a dropped note says a second build was refused while this one is still
# open; a waiting one that the finished adventure's content check has not passed yet).
BUILD_NOTE_IDS = (
    ("module-build-preparing-", "started"),
    ("module-build-dropped-", "dropped"),
    ("module-build-waiting-", "waiting"),
    ("module-followup-", "ready"),
    ("module-build-ready-", "ready"),
    ("module-build-failure-", "failed"),
    ("module-build-closed-", "closed"),
    ("module-build-notfinished-", "not_finished"),
)
BUILD_ENDS = frozenset(("ready", "failed", "closed", "not_finished"))

SUMMARY_KINDS = (LOCATION_SUMMARY, CHRONICLE)
MODULE_KINDS = (MODULE_TRANSITION, ARCHIVED_MODULE_TRANSITION)

_CHRONICLE_TAG = "[AI-Generated Chronicle Summary]"
_ARCHIVED_PREFIX = "[Archived] "
# (role, opening words) of markers written before the field existed
_LEGACY_OPENINGS = (
    ("user", "Location transition:", LOCATION_TRANSITION),
    ("user", "Module transition:", MODULE_TRANSITION),
    # Every "Error Note:" the game wrote asked the DM to correct its last
    # reply (failed validation, a refused transition, an unavailable reply);
    # a player's turn opens with the engine's envelope, never with this.
    ("user", "Error Note:", VALIDATION_ERROR),
    ("assistant", "=== LOCATION SUMMARY ===", LOCATION_SUMMARY),
    ("assistant", "[SUMMARY OF EVENTS AT THIS LOCATION]", ROLLING_SUMMARY),
    ("user", "Dungeon Master Note: Resume the game, the player has returned", RETURN_NOTE),
)


def marker(role, content, kind, **extra):
    """A history message the game writes as a marker of ``kind``."""
    message = {"role": role, "content": content}
    message.update(extra)
    message[MARKER_FIELD] = kind
    return message


def marker_kind(message):
    """The marker kind of a history message, or None for any other message."""
    if not isinstance(message, dict):
        return None
    if MARKER_FIELD in message:
        return message[MARKER_FIELD]
    content = message.get("content")
    if not isinstance(content, str):
        return None
    role = message.get("role")
    if role == "user" and content.startswith(_ARCHIVED_PREFIX):
        while content.startswith(_ARCHIVED_PREFIX):
            content = content[len(_ARCHIVED_PREFIX):]
        if content.startswith("Module transition:"):
            return ARCHIVED_MODULE_TRANSITION
        return None
    for legacy_role, opening, kind in _LEGACY_OPENINGS:
        if role == legacy_role and content.startswith(opening):
            if kind == LOCATION_SUMMARY and _CHRONICLE_TAG in content:
                return CHRONICLE
            return kind
    return None


_ENVELOPE = "Dungeon Master Note:"
_ENVELOPE_PLAYER = " Player: "
_ENVELOPE_BLOCKS = ("\n[Inventory Context:", "\n[SRD CONTEXT")


def player_turn(content, player_input):
    """The player's turn message: the engine's envelope as content and the
    player's own words beside it (#449)."""
    return {"role": "user", "content": content, PLAYER_INPUT_FIELD: player_input}


def player_input(message):
    """The player's own words on a history message, or None when it is not a
    player turn.

    A turn saved before the field existed (#449, owner D-449-1 A) has no game
    field; it is read as it always was, only when it is the engine's own turn
    envelope: it starts with "Dungeon Master Note:" and holds " Player: ".
    """
    if not isinstance(message, dict) or message.get("role") != "user":
        return None
    if PLAYER_INPUT_FIELD in message:
        value = message[PLAYER_INPUT_FIELD]
        return value.strip() if isinstance(value, str) else None
    if MARKER_FIELD in message:
        return None
    content = message.get("content")
    if not isinstance(content, str) or not content.startswith(_ENVELOPE) or _ENVELOPE_PLAYER not in content:
        return None
    value = content.rsplit(_ENVELOPE_PLAYER, 1)[1]
    cutoffs = [index for index in (value.find(block) for block in _ENVELOPE_BLOCKS) if index >= 0]
    if cutoffs:
        value = value[: min(cutoffs)]
    return value.strip()


def message_round(message):
    """The combat round the game wrote on a history message, or None."""
    value = message.get(ROUND_FIELD) if isinstance(message, dict) else None
    return value if type(value) is int else None


def build_marker(message):
    """#2052: (build_id, state) of a build note, or None for any other message.

    A note carrying the field is read only when its kind is MODULE_BUILD; one
    written before the field existed (no field) is read by its message_id
    prefix alone, as it always was. A message whose field names any other kind
    is never a build note. The state is never read from content.
    """
    if not isinstance(message, dict):
        return None
    if MARKER_FIELD in message and message[MARKER_FIELD] != MODULE_BUILD:
        return None
    message_id = message.get("message_id")
    if not isinstance(message_id, str):
        return None
    for prefix, state in BUILD_NOTE_IDS:
        if message_id.startswith(prefix):
            return message_id[len(prefix):], state
    return None



def open_build_ids(history):
    """#2052: the build ids with a started note and no ending state
    (BUILD_ENDS) for that id anywhere in history, in the order of their first
    started note. No summary rule: the persisted compressors keep an open
    build's start and an end whose start they did not summarize
    (build_notes_to_keep), so a settled build never reads as open."""
    states = {}
    order = []
    for message in history:
        note = build_marker(message)
        if note is None:
            continue
        if note[1] == "started" and note[0] not in order:
            order.append(note[0])
        states.setdefault(note[0], set()).add(note[1])
    return [build_id for build_id in order if "started" in states[build_id] and not states[build_id] & BUILD_ENDS]


def build_notes_to_keep(window, history, system_notes="rule"):
    """#2052: the build notes of a compression window that the compacted
    history keeps, in their order (the compressor puts them right after its
    new summary).

    A build's notes in the window are dropped when the window holds both its
    started note and an ending note (settled inside the window), or when
    history holds no started note for it at all (an orphan, as the in-turn
    module follow-up). Every other build note is kept verbatim: an open
    build's start and dropped note, and an end whose start lies outside the
    window. Never kept: a role-assistant note (the announcement's follow-up;
    the ready note beside it carries the end), so a kept note never puts two
    assistant messages side by side.

    A role-system note (a build failure line) follows the summariser that
    reads the window: "rule" when it reads system messages (the chronicle),
    "keep" when it does not (the departure summary, T016: the line is kept
    whatever the rule says, or "that build failed" is lost), "omit" when the
    compressor already keeps system messages itself (the rolling summary,
    #317)."""
    window_states = {}
    for message in window:
        note = build_marker(message)
        if note is not None:
            window_states.setdefault(note[0], set()).add(note[1])
    started = set()
    for message in history:
        note = build_marker(message)
        if note is not None and note[1] == "started":
            started.add(note[0])
    kept = []
    for message in window:
        note = build_marker(message)
        if note is None or message.get("role") == "assistant":
            continue
        if message.get("role") == "system":
            if system_notes == "omit":
                continue
            if system_notes == "keep":
                kept.append(message)
                continue
        states = window_states[note[0]]
        if "started" in states and states & BUILD_ENDS:
            continue
        if note[0] not in started:
            continue
        kept.append(message)
    return kept

def is_marker(message, *kinds):
    """Whether ``message`` is a game marker of one of ``kinds``."""
    return marker_kind(message) in kinds


def same_message(a, b):
    """Whether two history messages are equal apart from the marker field.

    Recovery code checks whether a marker it is about to write is already in
    history; one saved before the field existed must still count as present.
    """
    if not (isinstance(a, dict) and isinstance(b, dict)):
        return a == b
    strip = lambda m: {k: v for k, v in m.items() if k != MARKER_FIELD}
    return strip(a) == strip(b) and marker_kind(a) == marker_kind(b)
