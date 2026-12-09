"""Give each companion its own plain diary on its out-of-combat voice call (T105).

The voice service imports this module only while
model_config.COMPANION_DIARY_ENABLED is true. Any failure gives that companion
no diary, so its request stays stock. Nothing here writes a file.

The companion sees its whole diary, each private entry and whom it was shared with included.
Discretion is the companion's role-play; the Dungeon Master is the referee of what reaches the scene.

Known limit: the always-on debug log (debug/api_captures/api_calls_master.jsonl) keeps every T105 request and reply.
Known limit: a secret that reaches the narration becomes scene history that later calls read.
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


def _voice_diary(packet, diary, entries):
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
    text = block.rstrip("\n") + "\n\n" + json.dumps(
        {"diary": entries}, ensure_ascii=True, separators=(",", ":")
    )
    return VoiceDiary(text)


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
    result = {}
    for packet in packets:
        npc_id = packet["npc"]["id"]
        try:
            diary = _voice_diary(packet, *diaries[npc_id]) if npc_id in diaries else None
        except Exception:
            diary = None
        if diary is not None:
            result[npc_id] = diary
    return result


def splice(system, block):
    """Put the block right before PERSONALITY IN THE MOMENT, as the trials did."""
    head, anchor, tail = system.partition(ANCHOR)
    return head + "\n\n" + block + anchor + tail if anchor else system
