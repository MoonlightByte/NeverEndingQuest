"""Build a volatile diary source from one actual T108 publication."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from core.ai import rolling_turn_ids


def _try_turn_id(message):
    # The existing lookup takes this RLock again, so it cannot wait once held.
    lock = rolling_turn_ids._lock
    if not lock.acquire(blocking=False):
        raise BlockingIOError("Diary turn binding is busy")
    try:
        return rolling_turn_ids._identity(message)
    finally:
        lock.release()


@dataclass(frozen=True)
class SourcePacket:
    scene_bytes: bytes
    turns: tuple[tuple[str, tuple[tuple[int, int], ...]], ...]
    companions: tuple[tuple[str, str, str], ...]  # preview ID, published ID, display name
    player: tuple[str, str] | None
    source_revision: str
    source_scope_id: int
    campaign_epoch: str | None
    episode_id: str
    # Leading narration has no player span or accepted-turn ID.
    leading_narration: tuple[tuple[None, tuple[int, int]], ...] = ()

    def boundary_source(self):
        """Produce a detached BoundarySource for the caller's exact receipt."""
        people = [
            {"id": identity, "displayName": name, "kind": "companion"}
            for _, identity, name in self.companions
        ]
        if self.player is not None:
            identity, name = self.player
            people.append({"id": identity, "displayName": name, "kind": "player"})
        return {
            "sceneText": self.scene_bytes.decode("utf-8"),
            "people": people,
            "acceptedTurns": [
                {"turnId": turn, "place": None,
                 "spans": [{"startByte": start, "endByte": end} for start, end in spans]}
                for turn, spans in self.turns
            ],
        }


class SceneSpans:
    """Use the exact emitted lines, with dialogue spans excluding their labels."""

    def __init__(self):
        self.utf8 = bytearray()
        self.turns = {}
        self.anchor = None
        self.leading_narration = []

    def observe(self, index, original, role, emitted_line):
        if role == "user":
            turn = _try_turn_id(original)
            if turn is None:
                raise ValueError("An emitted player line has no accepted turn identity")
            if turn in self.turns:
                raise ValueError("A source turn appears twice")
        elif role == "assistant" and self.anchor is None:
            turn = None
        elif role == "assistant" and index == self.anchor[0] + 1:
            turn = self.anchor[1]
        else:
            raise ValueError("An emitted narrator line has no adjacent accepted player line")
        line = emitted_line.encode("utf-8")
        if self.utf8:
            self.utf8.extend(b"\n\n")
        start = len(self.utf8)
        self.utf8.extend(line)
        end = len(self.utf8)
        if role == "user":
            self.turns[turn] = [(start + len(b"Player: "), end)]
            self.anchor = index, turn
            return
        narration = (start + len(b"Dungeon Master: "), end)
        if turn is None:
            self.leading_narration.append((None, narration))
        else:
            self.turns[turn].append(narration)

    def packet(self, turns, source, serial, episode_id, receipt, preview_ids, player_name):
        if not turns or tuple(self.turns) != turns or tuple(receipt["turnIds"]) != turns:
            return None
        for turn in turns:
            parsed = UUID(turn)
            if parsed.version != 4 or str(parsed) != turn:
                return None
        witnesses = receipt["witnesses"]
        if len(witnesses) != len(preview_ids):
            return None
        # The staged writer creates receipt witnesses in the extractor's order.
        companions = tuple((preview, row["id"], row["display_name"])
                           for preview, row in zip(preview_ids, witnesses))
        player = receipt["player"]
        if player_name and player is None:
            return None
        player = (player["id"], player["display_name"]) if player is not None else None
        identities = [identity for _, identity, _ in companions]
        if player is not None:
            identities.append(player[0])
        if not all(isinstance(identity, str) and identity for identity in identities):
            return None
        if len(set(identities)) != len(identities):
            return None
        spans = tuple((turn, tuple(self.turns[turn])) for turn in turns)
        return SourcePacket(bytes(self.utf8), spans, companions, player,
                            f"{source.operation_id}:{serial}", id(source),
                            source.capture_campaign_epoch, episode_id, tuple(self.leading_narration))
