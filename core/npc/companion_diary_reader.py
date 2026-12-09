"""Give each companion its own plain diary on its out-of-combat voice call (T105).

The voice service imports this module only while
model_config.COMPANION_DIARY_ENABLED is true. Any failure gives that companion
no diary, so its request stays stock. Nothing here writes a file.

Secrets: a private entry goes whole only when everyone present other than the
diary's owner is the one it was confided with. Present means the player, every
companion in the batch and everyone the engine lists as present at the place,
of any kind. When that is not known, every private entry becomes a stub. The
engine is asked only when some page in the batch has a private entry.
The diary file is the game's own saved data, so a stub may carry its stored withName.

Known limit: the always-on debug log (debug/api_captures/api_calls_master.jsonl) keeps every T105 request and reply.
Known limit: a secret the storyteller narrates aloud to its confider becomes scene history that later calls read.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

DIARY_DIR = Path("data/companion_memories")
BLOCK_PATH = Path(__file__).resolve().parents[2] / "prompts" / "npc" / "npc_voice_diary_t105.txt"
ANCHOR = "\n\nPERSONALITY IN THE MOMENT:"
SECTIONS = frozenset({"memory", "promise", "feeling", "onMind"})


@dataclass(frozen=True)
class VoiceDiary:
    block: str
    whole_private: bool


def _text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def read_diary(npc_id):
    """The owner's diary file in the frozen shape, or None."""
    if not _text(npc_id) or not npc_id.replace("-", "").isalnum():
        return None
    try:
        diary = json.loads((DIARY_DIR / ("diary_%s.json" % npc_id)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (not isinstance(diary, dict) or diary.get("format") != "neq-companion-diary"
            or diary.get("version") != 1 or not isinstance(diary.get("owner"), dict)
            or diary["owner"].get("id") != npc_id or not isinstance(diary.get("entries"), list)):
        return None
    return diary


def well_formed(entries):
    """Entries with an id of "e" plus digits, a known section and a private key; others are dropped."""
    return [entry for entry in entries
            if isinstance(entry, dict) and isinstance(entry.get("id"), str) and entry["id"][:1] == "e"
            and entry["id"][1:].isascii() and entry["id"][1:].isdigit()
            and entry.get("section") in SECTIONS and "private" in entry]


def present_at_place(module, location_id):
    """{id: name or None} for everyone the engine lists as present at the place,
    any kind, or None when the engine view is unknown. Never waits: a busy
    engine lock counts as unknown."""
    if not _text(module) or not _text(location_id) or location_id == "unknown":
        return None
    from core.nql import occupants
    from utils.path_transaction_lock import path_transaction_lock

    place = occupants.place_id(module, location_id)
    with path_transaction_lock(
        "party_tracker.json", suffix=".module-transition.lock", timeout_seconds=0
    ) as held:
        if held is None:
            return None
        response = occupants.request(view=(place,), create=False)
    views = response.get("locations") if isinstance(response, dict) and response.get("ok") else None
    view = views[0] if isinstance(views, list) and len(views) == 1 else None
    if (not isinstance(view, dict) or not isinstance(view.get("location"), dict)
            or view["location"].get("id") != place or not isinstance(view.get("present"), list)):
        return None
    found = {}
    for row in view["present"]:
        if not isinstance(row, dict) or not _text(row.get("id")):
            return None
        found[row["id"]] = row.get("name") if _text(row.get("name")) else None
    return found


def page_entries(entries, owner_id, present, names):
    """Project well-formed entries; returns (page, whether a private entry went
    whole). A stub names its confider from the live typed names for its id
    first, else from the entry's stored withName, else not at all."""
    others = None if present is None else set(present) - {owner_id}
    page = []
    whole_private = False
    for entry in entries:
        private = entry["private"]
        with_id = private.get("withId") if isinstance(private, dict) else None
        if private is None:
            page.append(entry)
        elif _text(with_id) and others == {with_id}:
            page.append(entry)
            whole_private = True
        else:
            stub = {"id": entry["id"], "section": entry["section"]}
            name = names.get(with_id) if isinstance(with_id, str) else None
            name = name if _text(name) else private.get("withName") if isinstance(private, dict) else None
            if _text(name):
                stub["confidedWith"] = name
            stub["withheld"] = True
            page.append(stub)
    return page, whole_private


def _voice_diary(packet, diary, entries, present, names):
    npc = packet["npc"]
    from utils.module_path_manager import character_sheet_path

    sheet = json.loads(Path(character_sheet_path(npc["name"])).read_text(encoding="utf-8"))
    race, character_class = sheet.get("race"), sheet.get("class")
    if not _text(race) or not _text(character_class):
        return None
    kind = "%s %s" % (race.strip(), character_class.strip())
    article = "an" if kind[0].lower() in "aeiou" else "a"
    block = BLOCK_PATH.read_text(encoding="ascii").format(
        name=npc["name"],
        identity="%s %s, the party's %s" % (article, kind, npc["role"]),
        player=packet["relationship"]["counterpartyName"],
        situation="at %s" % packet["scene"]["location"],
        how_you_remember=diary["voice"].strip(),
    )
    page, whole_private = page_entries(entries, npc["id"], present, names)
    text = block.rstrip("\n") + "\n\n" + json.dumps(
        {"diary": page}, ensure_ascii=True, separators=(",", ":")
    )
    return VoiceDiary(text, whole_private)


def voice_diaries(packets):
    """Map npc id -> VoiceDiary for one validated out-of-combat batch."""
    packets = [packet for packet in packets if packet.get("mode") == "OUT_OF_COMBAT"]
    diaries = {}
    for packet in packets:
        try:
            diary = read_diary(packet["npc"]["id"])
            if diary is not None and _text(diary.get("voice")):
                diaries[packet["npc"]["id"]] = (diary, well_formed(diary["entries"]))
        except Exception:
            continue
    if not diaries:
        return {}
    names = {packet["npc"]["id"]: packet["npc"]["name"] for packet in packets}
    names.update((packet["relationship"]["counterpartyId"], packet["relationship"]["counterpartyName"])
                 for packet in packets)
    present = None
    # Ask the engine only when a page has something to withhold. Every party name
    # the scene lists must have a packet here, else presence is unknown.
    if (any(entry["private"] is not None for _, entries in diaries.values() for entry in entries)
            and len({packet["relationship"]["counterpartyId"] for packet in packets}) == 1
            and all(set(packet["scene"]["presentActors"]) <= set(names.values()) for packet in packets)):
        try:
            scene = packets[0]["scene"]
            engine = present_at_place(scene["module"], scene["locationId"])
        except Exception:
            engine = None
        if engine is not None:
            present = set(names) | set(engine)
            names.update((key, value) for key, value in engine.items() if key not in names)
    result = {}
    for packet in packets:
        npc_id = packet["npc"]["id"]
        try:
            diary = _voice_diary(packet, *diaries[npc_id], present, names) if npc_id in diaries else None
        except Exception:
            diary = None
        if diary is not None:
            result[npc_id] = diary
    return result


def splice(system, block):
    """Put the block right before PERSONALITY IN THE MOMENT, as the trials did."""
    head, anchor, tail = system.partition(ANCHOR)
    return head + "\n\n" + block + anchor + tail if anchor else system
