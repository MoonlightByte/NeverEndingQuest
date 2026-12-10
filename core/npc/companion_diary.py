"""Companion diary, writing side (#1403): one private diary file per companion.

When the party leaves a location, each companion writes one diary page on a
daemon thread under its own provider scope: it never waits on, spends from or
blocks a turn, Save, Load, Reset or quit. Load and Reset move the game epoch,
which supersedes the call and refuses the commit. A failed, late or invalid
write is dropped and never retried. The file sits in data/companion_memories/,
so Save, Load and Reset carry it. Callers check COMPANION_DIARY_ENABLED first.

Who gets a page is the engine's party, checked against the roster (party_view).
A join the engine missed in an outage is healed by a DM re-add of that companion;
a lost join_new (a new person created and joined) is not healed by stock today.
"""

import atexit
import copy
import json
import logging
import os
import queue
import re
import tempfile
import threading
import time
import uuid
from pathlib import Path

from utils.capture.multi_model_capture import register_callsite

TASK_ID = "T130"
register_callsite(TASK_ID, "core/npc/companion_diary.py", 155)

DIARY_DIR = os.path.join("data", "companion_memories")
FORMAT = "neq-companion-diary"
SECTIONS = ("memory", "promise", "feeling", "onMind")
REPLY_KEYS = {"voice", "add", "change", "retire"}
ENTRY_ID = re.compile(r"e([1-9][0-9]*)")
PROMPT_PATH = Path(__file__).resolve().parents[2] / "prompts" / "npc" / "npc_companion_diary_writer.txt"
DEADLINE_SECONDS = 180.0
_JOBS = queue.Queue()  # one worker runs the writes in departure order
_WORKER = []
_WORKER_GUARD = threading.Lock()
_RUNNING = {}
_LOGGER = logging.getLogger(__name__)


# File I/O ------------------------------------------------------------------

def diary_path(npc_id):
    """The diary file of one companion identity id (a UUID string)."""
    if not isinstance(npc_id, str) or str(uuid.UUID(npc_id)) != npc_id:
        raise ValueError("a diary is named by a companion identity id")
    return os.path.join(DIARY_DIR, "diary_%s.json" % npc_id)


def _read_page(npc_id):
    """The stored page. FileNotFoundError when there is none; any other
    OSError or ValueError when the file is not this companion's diary."""
    with open(diary_path(npc_id), "rb") as handle:
        diary = json.loads(handle.read().decode("utf-8"))
    if (not isinstance(diary, dict) or diary.get("format") != FORMAT or diary.get("version") != 1
            or not isinstance(diary.get("owner"), dict) or diary["owner"].get("id") != npc_id
            or not isinstance(diary.get("voice"), str) or not isinstance(diary.get("entries"), list)):
        raise ValueError("not this companion's diary page")
    return diary


def read_diary(npc_id):
    """The companion's diary dict, or None when there is none or it is
    unreadable."""
    try:
        return _read_page(npc_id)
    except (OSError, ValueError):
        return None


def _commit(npc_id, diary, epoch, deadline):
    """Replace the file under the lock Load and Reset hold while they change
    files, only while the game epoch is the one the write started in."""
    from utils.capture.live_provider_call import game_epoch
    from utils.path_transaction_lock import path_transaction_lock
    from utils.transient_filesystem import raise_if_save_stopped

    data = (json.dumps(diary, ensure_ascii=True, indent=2) + "\n").encode("ascii")
    while True:
        with path_transaction_lock("party_tracker.json", suffix=".module-transition.lock",
                                   timeout_seconds=0) as acquired:
            if acquired:
                if game_epoch() != epoch:
                    return False
                raise_if_save_stopped()
                os.makedirs(DIARY_DIR, exist_ok=True)
                descriptor, temporary = tempfile.mkstemp(prefix="diary_", suffix=".tmp", dir=DIARY_DIR)
                try:
                    with os.fdopen(descriptor, "wb") as handle:
                        handle.write(data)
                        handle.flush()
                        os.fsync(handle.fileno())
                    os.replace(temporary, diary_path(npc_id))
                except BaseException:
                    if os.path.exists(temporary):
                        os.unlink(temporary)
                    raise
                return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)


# Request -------------------------------------------------------------------

def scene_text(messages, player=None):
    """The departed scene as the episode extractor flattens it, the player's
    lines under the player character's name, plus the visit's rolling summaries."""
    from core.ai import history_markers as hm
    from core.npc.episode_extraction import flatten_scene

    lines = []
    for message in messages or ():
        if isinstance(message, dict) and hm.is_marker(message, hm.ROLLING_SUMMARY):
            lines.append("Earlier here: %s" % str(message.get("content") or "").strip())
        elif isinstance(message, dict) and (line := flatten_scene([message])):
            lines.append(player + line[len("Player"):] if player and message.get("role") == "user" else line)
    return "\n\n".join(lines)


def _wire(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def build_messages(companion, place, present, diary, scene):
    """System: the writer instruction (its final newline dropped) with the
    companion's name and role. User: the record of the scene, one JSON object."""
    instruction = PROMPT_PATH.read_bytes().decode("utf-8")
    instruction = instruction[:-1] if instruction.endswith("\n") else instruction
    record = {"companion": companion, "place": place, "present": present,
              "diary": {"voice": diary["voice"] or None, "entries": diary["entries"]}, "scene": scene}
    return [{"role": "system",
             "content": instruction.replace("{name}", companion["name"]).replace("{role}", companion["role"])},
            {"role": "user", "content": _wire(record)}]


def _unique(pairs):
    if len({key for key, _ in pairs}) != len(pairs):
        raise ValueError("a reply repeats a key")
    return dict(pairs)


def _ask(messages, scope):
    """One advisory call through the game's provider path; the parsed reply."""
    import model_config
    from core.ai import api_client
    from utils.capture.multi_model_capture import capture_and_fanout

    provider = model_config.get_provider()
    # JSON mode on every provider (LM Studio drops it in the adapter). The reply
    # schema lives in the prompt text; the validator below is the guard.
    kwargs = dict(model_config.resolve_callsite_config(TASK_ID, provider), response_format={"type": "json_object"})
    response = capture_and_fanout(TASK_ID, api_client.create_completion, _request_provider=provider,
                                  _live_selected="advisory", _detached_scope=scope, messages=messages, **kwargs)
    return json.loads(response.choices[0].message.content or "", object_pairs_hook=_unique)


# Validator -----------------------------------------------------------------

def _text_ok(value):
    """A non-blank string that encodes as UTF-8 (a lone surrogate does not)."""
    try:
        return isinstance(value, str) and bool(value.strip()) and bool(value.encode("utf-8"))
    except UnicodeEncodeError:
        return False


def _listed(reply, key):
    value = reply.get(key, [])
    return value if isinstance(value, list) else []


def _add_ok(item, names, owner_id):
    """Typed checks of one add item; a missing people list reads as [] and a
    missing private as null."""
    if not isinstance(item, dict) or not isinstance(item.get("section"), str) or item["section"] not in SECTIONS:
        return False
    people, private = item.get("people", []), item.get("private")
    if not _text_ok(item.get("text")) or not isinstance(people, list):
        return False
    if not all(isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"] in names for row in people):
        return False
    return private is None or (isinstance(private, dict) and isinstance(private.get("withId"), str)
                               and private["withId"] in names and private["withId"] != owner_id)


def apply_reply(diary, reply, present, owner_id, place, when):
    """The diary after the reply's typed operations, or None when the reply
    drops whole or changes nothing. A bad item drops only itself. Stored names
    come from present; new ids count up from the page as read. A changed entry
    keeps its id, section, people and private mark and takes this place and when."""
    if not isinstance(reply, dict) or not set(reply) <= REPLY_KEYS:
        return None
    names = {row["id"]: row["name"] for row in present}
    updated = copy.deepcopy(diary)
    if not diary["voice"]:  # a voice sent to a page that has one drops as an item
        if not _text_ok(reply.get("voice")):
            return None
        updated["voice"] = reply["voice"]
    existing = {entry.get("id") for entry in diary["entries"]}
    changes, retires = _listed(reply, "change"), _listed(reply, "retire")
    both = ({item.get("id") for item in changes if isinstance(item, dict) and isinstance(item.get("id"), str)}
            & {value for value in retires if isinstance(value, str)})
    texts = {}
    for item in changes:
        if (isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"] in existing
                and item["id"] not in both and item["id"] not in texts and _text_ok(item.get("text"))):
            texts[item["id"]] = item["text"]
    gone = {value for value in retires if isinstance(value, str) and value in existing and value not in both}
    entries = []
    for entry in updated["entries"]:
        if entry.get("id") in gone:
            continue
        text = texts.get(entry.get("id"), entry.get("text"))
        if text != entry.get("text"):  # rewritten text is about this scene: its place and day move here
            entry = dict(entry, text=text, place=dict(place), when=dict(when))
        entries.append(entry)
    number = max([int(match.group(1)) for match in map(ENTRY_ID.fullmatch, filter(None, existing)) if match],
                 default=0)
    for item in _listed(reply, "add"):
        if not _add_ok(item, names, owner_id):
            continue
        number += 1
        people = []
        for person in item.get("people", []):
            if all(row["id"] != person["id"] for row in people):
                people.append({"id": person["id"], "name": names[person["id"]]})
        private = item.get("private")
        entries.append({"id": "e%d" % number, "section": item["section"], "text": item["text"],
                        "people": people, "place": dict(place), "when": dict(when),
                        "private": None if private is None else {"withId": private["withId"],
                                                                 "withName": names[private["withId"]]}})
    updated["entries"] = entries
    return updated if updated != diary else None


# Worker --------------------------------------------------------------------

def _scope(beat_id, deadline):
    """The write's own advisory scope: its own call budget, registered with no
    turn (a turn's close never seals it), superseded when Load or Reset moves
    the game epoch or when the deadline passes."""
    from utils.capture.live_provider_call import AdvisoryProviderScope, LiveTurnScope, game_epoch

    scope = AdvisoryProviderScope(LiveTurnScope(purpose="accepted_control", controls_open=False), beat_id,
                                  completion_required=True, capture_epoch=game_epoch(), capture_deadline=deadline)
    scope.capture_completed = True
    scope.capture_ready.set()
    return scope


def _write_one(job, companion, scope):
    from utils.capture.live_provider_call import game_epoch

    epoch = game_epoch()
    if epoch != scope.capture_epoch:
        return "superseded"
    owner = {"id": companion["id"], "name": companion["name"]}
    try:  # only a missing file starts a page; an unreadable one drops the write and stays
        diary = _read_page(owner["id"])
    except FileNotFoundError:
        diary = {"format": FORMAT, "version": 1, "owner": owner, "voice": "", "entries": []}
    present = [owner] + [row for row in job["people"] if row["id"] != owner["id"]] + job["occupants"]
    reply = _ask(build_messages(companion, job["place"], present, diary, job["scene"]), scope)
    updated = apply_reply(diary, reply, present, owner["id"], job["place"], job["when"])
    if updated is None:
        return "unchanged"
    return "written" if _commit(owner["id"], updated, epoch, scope.capture_deadline) else "dropped"


def _run(job, scope):
    """One departure's writes; a superseded or expired scope drops the rest."""
    try:
        for companion in job["companions"]:
            try:
                outcome = "superseded" if scope.is_superseded() else _write_one(job, companion, scope)
            except Exception as exc:
                outcome = "dropped (%s)" % type(exc).__name__
            _LOGGER.info("Companion diary for %s: %s", companion["name"], outcome)
    except BaseException as exc:  # a daemon thread never raises into the game
        _LOGGER.warning("Companion diary dropped: %s", type(exc).__name__)
    finally:
        _RUNNING.pop(id(scope), None)
        scope.finish()


def _serve():
    while True:
        _run(*_JOBS.get())


@atexit.register
def seal_writes(timeout=1.0):
    """Quit (reap_episode_captures(stop=True)) and process exit: seal the
    writes in flight or queued, as Quit seals the episode captures, and wait
    up to timeout for them so their provider child ends before the game."""
    for scope in tuple(_RUNNING.values()):
        scope.seal()
    end = time.monotonic() + timeout
    for scope in tuple(_RUNNING.values()):
        scope.quiescent.wait(max(0.0, end - time.monotonic()))


def party_view(module, location_id):
    """The engine's party, read with the tracker in one engine read under the
    transition lock. None when it cannot be read (lock busy, engine down, a
    malformed answer, or the engine's one player character is not the
    tracker's player at the tracker's place). Else "rows": each roster row with
    whether the engine holds its occupantId as joined; "strays": joined people
    no row carries; "others": everyone else the engine lists present at this
    place, any kind. Never waits."""
    if not _text_ok(module) or not _text_ok(location_id) or location_id == "unknown":
        return None
    from core.nql import occupants
    from utils import travel_map
    from utils.path_transaction_lock import path_transaction_lock

    place = occupants.place_id(module, location_id)
    with path_transaction_lock(
        "party_tracker.json", suffix=".module-transition.lock", timeout_seconds=0
    ) as held:
        if held is None:
            return None
        tracker = json.loads(Path("party_tracker.json").read_text(encoding="utf-8"))
        response = occupants.request(view=(place,), create=False)
    views = response.get("locations") if isinstance(response, dict) and response.get("ok") else None
    view = views[0] if isinstance(views, list) and len(views) == 1 else None
    live = response.get("live_state") if view is not None else None
    if (not isinstance(view, dict) or not isinstance(view.get("location"), dict) or not isinstance(live, dict)
            or view["location"].get("id") != place or not isinstance(view.get("present"), list)):
        return None
    player = [ident for ident, _ in travel_map.party_members(tracker)]
    where = {c.get("id"): c.get("location") for c in live.get("characters") or [] if isinstance(c, dict)}
    if (len(player) != 1 or (live.get("map") or {}).get("party") != player
            or where.get(player[0]) != travel_map.tracker_place(tracker)):
        return None
    rows = [row for row in tracker.get("partyNPCs") or [] if isinstance(row, dict) and _text_ok(row.get("name"))]
    carried = {row["occupantId"] for row in rows if _text_ok(row.get("occupantId"))}
    joined = {o["id"]: o for o in live.get("occupants") or [] if isinstance(o, dict) and o.get("kind") == "person"
              and _text_ok(o.get("id")) and occupants.joined_entry(o) is not None}
    others = []
    for row in view["present"]:
        if not isinstance(row, dict) or not _text_ok(row.get("id")):
            return None
        if row["id"] not in carried:
            others.append({"id": row["id"], "name": row["name"] if _text_ok(row.get("name")) else None,
                           "kind": row.get("kind")})
    return {"rows": [(row, _text_ok(row.get("occupantId")) and row["occupantId"] in joined) for row in rows],
            "strays": [{"id": key, "name": str(person.get("name") or key)} for key, person in joined.items()
                       if key not in carried],
            "others": others}


def submit(*, segment, party, module, location_id, location_name):
    """Game thread, at a departure: name who was there and queue the write.
    Returns the write's scope, or None when there is nothing to write. A roster
    companion the engine holds as joined gets a page; one it does not gets
    none but stays in the others' present. A person the engine holds as joined
    that no roster row carries is left out of the present, with a log line
    naming its id: it may have left the party elsewhere, and a page must not
    place it here. A view that cannot be read skips the departure."""
    from core.npc.relationship_store import RelationshipStore, game_day_ordinal
    from core.npc.voice_context import _canonical_packet_profile
    from utils.encoding_utils import safe_json_load
    from utils.module_path_manager import ModulePathManager

    scene = scene_text(segment)
    if not party.get("partyNPCs") or not scene:
        return None
    view = party_view(module, location_id)
    if view is None:
        _LOGGER.info("Companion diary skipped at %s: the engine party cannot be read", location_id)
        return None
    paths, store = ModulePathManager(module), RelationshipStore()

    def identity(kind, name):
        return store.ensure_identity(kind=kind, display_name=name, sheet_path=paths.get_character_path(name),
                                     preview=True)

    companions, writers = [], []
    for row, joined in view["rows"]:
        name = row["name"].strip()
        npc_id, sheet = identity("npc", name), safe_json_load(paths.get_character_path(name))
        companions.append({"id": npc_id, "name": name, "role": str(row.get("role") or "").strip() or "party companion",
                           "profile": _canonical_packet_profile(sheet if isinstance(sheet, dict) else {},
                                                                store.get_profile(npc_id))})
        if joined:
            writers.append(companions[-1])
        else:
            _LOGGER.info("Companion diary: no page for occupantId %r: not joined in the engine", row.get("occupantId"))
    if not writers:
        return None
    people = [{"id": row["id"], "name": row["name"]} for row in companions]
    first = (party.get("partyMembers") or [""])[0]
    player = first.get("name") if isinstance(first, dict) else first
    if _text_ok(player):  # the request names the player: its row is flagged and its scene lines carry the name
        people.append({"id": identity("player", player.strip()), "name": player.strip(), "player": True})
        scene = scene_text(segment, player.strip())
    world = party.get("worldConditions") if isinstance(party.get("worldConditions"), dict) else {}
    for row in view["strays"]:
        _LOGGER.info("Companion diary: %r left out of present: joined in the engine, on no roster row", row["id"])
    job = {"companions": writers, "people": people, "scene": scene,
           "occupants": [{"id": row["id"], "name": str(row["name"] or row["id"])} for row in view["others"]
                         if row["kind"] == "person"],
           "place": {"module": module, "locationId": location_id, "name": location_name},
           "when": {"day": game_day_ordinal(world)}}
    scope = _scope("%s-diary-%s" % (TASK_ID, location_id), time.monotonic() + DEADLINE_SECONDS)
    _RUNNING[id(scope)] = scope
    _JOBS.put((job, scope))
    with _WORKER_GUARD:
        if not _WORKER or not _WORKER[0].is_alive():
            _WORKER[:] = [threading.Thread(target=_serve, name="companion-diary", daemon=True)]
            _WORKER[0].start()
    return scope


def submit_module_final(history, party, module):
    """Module completion: the last location's segment, sliced as module-final
    episode memory slices it (after the last location transition)."""
    from core.ai import history_markers as hm

    marks = [i for i, m in enumerate(history) if isinstance(m, dict) and hm.is_marker(m, hm.LOCATION_TRANSITION)]
    segment = [m for m in history[(marks or [-1])[-1] + 1:] if isinstance(m, dict) and m.get("role") != "system"]
    world = party.get("worldConditions") if isinstance(party.get("worldConditions"), dict) else {}
    return submit(segment=segment, party=party, module=module, location_id=str(world.get("currentLocationId") or ""),
                  location_name=str(world.get("currentLocation") or "Unknown location"))
