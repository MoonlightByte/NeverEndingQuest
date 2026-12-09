"""Scope the dormant store's existing FIFO to one proved rolling squeeze."""

from __future__ import annotations

from dataclasses import dataclass

from core.npc.diary_contracts import (
    BOUNDARY_FIELDS,
    BoundaryReceipt,
    BoundaryKind,
    DiaryAttemptToken,
    validate_boundary_receipt,
)
from core.npc.diary_store import SavedRollingSqueeze


@dataclass(frozen=True)
class DiaryLivePolicy:
    campaign_id: str
    squeeze: SavedRollingSqueeze
    owner_ids: frozenset[str]
    receipt_id: str
    module: str
    location_id: str
    visit: int
    slot: int
    boundary_turn_id: str

    @classmethod
    def for_cut(cls, boundary: BoundaryReceipt, squeeze: SavedRollingSqueeze,
                owner_ids: frozenset[str]) -> DiaryLivePolicy:
        validate_boundary_receipt(boundary)
        if (boundary["kind"] != BoundaryKind.ROLLING
                or not boundary["locationId"]
                or boundary["sourceRevision"] != squeeze.source_revision
                or tuple(boundary["turnRange"]) != squeeze.turn_ids
                or not squeeze.publication_epoch
                or not isinstance(owner_ids, frozenset)
                or not owner_ids
                or not all(isinstance(owner, str) and owner for owner in owner_ids)):
            raise ValueError("Diary policy requires an exact saved rolling cut")
        return cls(
            boundary["campaignId"], squeeze, owner_ids, boundary["receiptId"],
            boundary["module"], boundary["locationId"], boundary["locationVisitOrdinal"],
            boundary["slot"], boundary["boundaryTurnId"],
        )

    def accepts_boundary(self, boundary, owner_id: str) -> bool:
        if (owner_id not in self.owner_ids
                or boundary.get("kind") != BoundaryKind.ROLLING
                or boundary.get("campaignId") != self.campaign_id
                or boundary.get("sourceRevision") != self.squeeze.source_revision
                or boundary.get("module") != self.module
                or boundary.get("locationId") != self.location_id
                or boundary.get("boundaryTurnId") != self.boundary_turn_id
                or boundary.get("locationVisitOrdinal") != self.visit
                or boundary.get("slot") != self.slot):
            return False
        run = boundary.get("turnRange")
        if not isinstance(run, list) or not run:
            return False
        turns = self.squeeze.turn_ids
        try:
            start = turns.index(run[0])
        except ValueError:
            return False
        stop = start + len(run)
        if turns[start:stop] != tuple(run):
            return False
        receipt_id = self.receipt_id
        if start or stop != len(turns):
            receipt_id = f"diary-run:{len(receipt_id)}:{receipt_id}:{start}:{stop}"
        return boundary.get("receiptId") == receipt_id

    def accepts(self, receipt, owner_id: str) -> bool:
        if (not self.accepts_boundary(receipt, owner_id)
                or owner_id not in receipt.get("ownerIds", ())
                or receipt.get("squeezeTurnIds") != list(self.squeeze.turn_ids)):
            return False
        attempt = receipt["attempts"].get(owner_id)
        if attempt is None:
            return True
        return (attempt["workerEpoch"] == self.squeeze.publication_epoch
                and attempt["count"] == 1)

    def accepts_claim(self, receipt, boundary: BoundaryReceipt, token: DiaryAttemptToken) -> bool:
        if receipt is None or not self.accepts(receipt, token.owner_id):
            return False
        attempt = receipt["attempts"].get(token.owner_id)
        return (attempt is not None and attempt["phase"] == "claimed"
                and token == DiaryAttemptToken(receipt["receiptId"], token.owner_id,
                                               attempt["lastBoundaryId"], attempt["count"])
                and boundary == {key: receipt[key] for key in BOUNDARY_FIELDS if key in receipt})
