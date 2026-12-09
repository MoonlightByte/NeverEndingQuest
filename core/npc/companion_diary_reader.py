"""Give each companion its own plain diary on its out-of-combat voice call (T105).

The voice service imports this module only while
model_config.COMPANION_DIARY_ENABLED is true. Any failure gives that companion
no diary, so its request stays stock. Nothing here writes a file.

Secrets: a private entry goes whole only when every person present other than
the diary's owner is the one it was confided with. Present means the player,
every companion in the batch and the person occupants at the place from the
engine. When that is not known, every private entry becomes a stub.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

DIARY_DIR = Path("data/companion_memories")
BLOCK_PATH = Path(__file__).resolve().parents[2] / "prompts" / "npc" / "npc_voice_diary_t105.txt"
ANCHOR = "\n\nPERSONALITY IN THE MOMENT:"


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


def present_occupant_ids(module, location_id):
    """Ids of the person occupants at the place, or None when the engine view
    is unknown. Never waits: a busy engine lock counts as unknown."""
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
    if not isinstance(response, dict) or not response.get("ok"):
        return None
    rows = (response.get("live_state") or {}).get("occupants")
    if not isinstance(rows, list):
        return None
    ids = set()
    for row in rows:
        if (isinstance(row, dict) and row.get("location") == place and row.get("kind") == "person"
                and isinstance(row.get("count", 1), int) and row.get("count", 1) > 0):
            if not _text(row.get("id")):
                return None
            ids.add(row["id"])
    return frozenset(ids)


def page_entries(entries, owner_id, present):
    """Project the entries; returns (page, whether a private entry went whole)."""
    others = None if present is None else set(present) - {owner_id}
    page = []
    whole_private = False
    for entry in entries:
        if (not isinstance(entry, dict) or not _text(entry.get("id"))
                or not _text(entry.get("section")) or "private" not in entry):
            continue
        private = entry["private"]
        if private is None:
            page.append(entry)
        elif isinstance(private, dict) and _text(private.get("withId")) and others == {private["withId"]}:
            page.append(entry)
            whole_private = True
        else:
            name = private.get("withName") if isinstance(private, dict) else None
            page.append({"id": entry["id"], "section": entry["section"],
                         "confidedWith": name if _text(name) else None, "withheld": True})
    return page, whole_private


def _voice_diary(packet, present):
    npc = packet["npc"]
    diary = read_diary(npc["id"])
    if diary is None or not _text(diary.get("voice")):
        return None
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
    page, whole_private = page_entries(diary["entries"], npc["id"], present)
    text = block.rstrip("\n") + "\n\n" + json.dumps(
        {"diary": page}, ensure_ascii=True, separators=(",", ":")
    )
    return VoiceDiary(text, whole_private)


def voice_diaries(packets):
    """Map npc id -> VoiceDiary for one validated out-of-combat batch."""
    packets = [packet for packet in packets if packet.get("mode") == "OUT_OF_COMBAT"]
    if not packets:
        return {}
    player_ids = {packet["relationship"]["counterpartyId"] for packet in packets}
    names = {packet["npc"]["name"] for packet in packets}
    names.update(packet["relationship"]["counterpartyName"] for packet in packets)
    present = None
    # Every party name the scene lists must have a packet here, else presence is unknown.
    if len(player_ids) == 1 and all(set(packet["scene"]["presentActors"]) <= names for packet in packets):
        try:
            scene = packets[0]["scene"]
            occupant_ids = present_occupant_ids(scene["module"], scene["locationId"])
        except Exception:
            occupant_ids = None
        if occupant_ids is not None:
            present = player_ids | {packet["npc"]["id"] for packet in packets} | occupant_ids
    result = {}
    for packet in packets:
        try:
            diary = _voice_diary(packet, present)
        except Exception:
            diary = None
        if diary is not None:
            result[packet["npc"]["id"]] = diary
    return result


def splice(system, block):
    """Put the block right before PERSONALITY IN THE MOMENT, as the trials did."""
    head, anchor, tail = system.partition(ANCHOR)
    return head + "\n\n" + block + anchor + tail if anchor else system
