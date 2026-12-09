"""An explicit offline host for one settled source-probe packet."""

from __future__ import annotations

import re
import time
from copy import deepcopy
from dataclasses import dataclass, field
from enum import Enum
from functools import partial
from types import MappingProxyType
from typing import Callable, Mapping

from core.npc.diary_contracts import (
    BoundaryKind,
    BoundaryReceipt,
    DiaryContractError,
    ReadingMode,
    validate_boundary_source,
)
from core.npc.diary_driver import (
    DiaryCoverageGap,
    DiaryCutEvidence,
    DiarySqueezeResult,
    DiarySqueezeSuperseded,
    DiaryWriterInputs,
    drive_squeeze,
)
from core.npc.diary_live_policy import DiaryLivePolicy
from core.npc.diary_native_sender import FakeDiaryTransport, _FakeSender
from core.npc.diary_source_probe import SourceProbe
from core.npc.diary_store import (
    DiaryCoverageBasis,
    DiaryStoreError,
    FreshOwnerTurns,
    SavedRollingSqueeze,
    _residual_cut,
)
from core.npc.diary_trial import DiaryTrial, DiaryTrialCut

_ROLLING_SLOT = re.compile(r"roll-([0-9]{1,20})\.([0-9]{1,20})")
SelectionReader = Callable[[], "tuple[str, str] | None"]


class DiaryHostStatus(str, Enum):
    CUT_CLOSED = "cut_closed"
    NO_PROVED_PACKET = "no_proved_packet"
    SELECTION_MISMATCH = "selection_mismatch"
    REVOKED = "revoked"
    STORE_UNAVAILABLE = "store_unavailable"
    DRIVER_RESULT = "driver_result"


@dataclass(frozen=True)
class DiaryHostResult:
    status: DiaryHostStatus
    result: DiarySqueezeResult | None = None


@dataclass(frozen=True)
class SavedCutSelection:
    """Independent, offline evidence from the selected Save inventory."""

    selection_id: str
    campaign_epoch: str
    evidence: DiaryCutEvidence
    trusted_turn_ids: frozenset[str]
    location_labels: Mapping[tuple[str, str], str] = field(default_factory=dict)
    fresh: FreshOwnerTurns | None = None

    def __post_init__(self):
        # The offline caller supplies labels from this selection's pinned module data.
        object.__setattr__(self, "location_labels", MappingProxyType(dict(self.location_labels)))

    def matches(self, cut, packet, epoch: str) -> bool:
        evidence = self.evidence
        return (isinstance(self.selection_id, str) and bool(self.selection_id)
                and isinstance(self.campaign_epoch, str) and bool(self.campaign_epoch)
                and self.campaign_epoch == packet.campaign_epoch
                and isinstance(evidence, DiaryCutEvidence)
                and isinstance(evidence.coverage_basis, DiaryCoverageBasis)
                and evidence.campaign_id == cut.campaign_id
                and evidence.squeeze == SavedRollingSqueeze(cut.turns, packet.source_revision, epoch)
                and isinstance(self.trusted_turn_ids, frozenset)
                and self.trusted_turn_ids.issuperset(cut.turns))


def _boundary(observation, packet, cut) -> BoundaryReceipt | None:
    coordinates = _ROLLING_SLOT.fullmatch(observation.slot or "")
    if coordinates is None or len(observation.visit) != 4:
        return None
    _, module, location, prefix = observation.visit
    if not module or not location or prefix != observation.slot.rsplit(".", 1)[0]:
        return None
    visit, slot = map(int, coordinates.groups())
    return BoundaryReceipt(
        receiptId=packet.source_revision, campaignId=cut.campaign_id,
        sourceRevision=packet.source_revision, turnRange=list(cut.turns),
        kind=BoundaryKind.ROLLING.value, module=module, locationId=location,
        boundaryTurnId=observation.slot, locationVisitOrdinal=visit, slot=slot,
    )


def _matches_packet(observation, packet, cut) -> bool:
    previews = tuple(preview for preview, _, _ in packet.companions)
    return (observation.reason == "extraction" and observation.source_proven is True
            and observation.attempt is not None and observation.window_id is not None
            and observation.turns == cut.turns == tuple(turn for turn, _ in packet.turns)
            and observation.audience == previews and bool(previews)
            and len(set(previews)) == len(previews)
            and bool(packet.episode_id))


def _cut_place(selection, observation, boundary):
    coordinate = observation.visit[1:3]
    if coordinate != (boundary["module"], boundary["locationId"]):
        raise ValueError("Diary receipt and settled visit have different coordinates")
    label = selection.location_labels.get(coordinate)
    if not isinstance(label, str) or not label.strip():
        return None
    module, location_id = coordinate
    return {"module": module, "locationId": location_id, "displayName": label}


def _verified_writer_inputs(writer_inputs, packet, owners, boundary):
    prepared = {}
    for owner in owners:
        inputs = writer_inputs.get(owner)
        if not isinstance(inputs, DiaryWriterInputs):
            continue
        episode = inputs.recorded_episode
        if episode is not None and (
            not isinstance(episode, dict)
            or (episode.get("episodeId"), episode.get("module"), episode.get("locationId"),
                episode.get("boundaryTurnId"))
            != (packet.episode_id, boundary["module"], boundary["locationId"], boundary["boundaryTurnId"])
            or episode.get("witnessIds") != list(owners)
        ):
            continue
        prepared[owner] = deepcopy(inputs)
    return prepared


def _open_scoped_store(authority, *, current_epoch, policy, place, selection_reader,
                       worker_is_fenced, episode_versions):
    # C4's public packet open has no options. Preserve its exact source grant
    # and pinned generation while supplying the store's dormant policy.
    store = authority._generation._open_store(
        current_epoch, live_policy=policy, boundary_place=place,
        current_selection_id=selection_reader, worker_is_fenced=worker_is_fenced,
        current_episode_versions=episode_versions,
    )
    store._packet_authority = authority
    return store


def _drive_packet(*, pair, cut, trial, selection, read_selection, writer_inputs,
                  transport, episode_versions):
    observation, handoff = pair
    use = handoff.use(deadline=cut.deadline)
    if use is None:
        return DiaryHostResult(DiaryHostStatus.REVOKED)
    packet = use._packet
    authority = use._authority
    epoch = observation.generation
    selection_key = (selection.selection_id, selection.campaign_epoch)

    def selection_reader():
        try:
            return selection.selection_id if read_selection() == selection_key else None
        except Exception:
            return None

    def current_epoch():
        if selection_reader() is None:
            return None
        current = authority.current_epoch()
        return current if current == epoch else None

    if (authority._generation.ticket.issuer.campaign_id != cut.campaign_id
            or not _matches_packet(observation, packet, cut)
            or not selection.matches(cut, packet, epoch)):
        return DiaryHostResult(DiaryHostStatus.SELECTION_MISMATCH)
    if current_epoch() is None:
        return DiaryHostResult(DiaryHostStatus.REVOKED)
    try:
        boundary = _boundary(observation, packet, cut)
        source = use.boundary_source()
        if source is None:
            return DiaryHostResult(DiaryHostStatus.REVOKED)
        if boundary is None:
            return DiaryHostResult(DiaryHostStatus.NO_PROVED_PACKET)
        validate_boundary_source(boundary, source)
        owners = tuple(owner for _, owner, _ in packet.companions)
        owner_ids = frozenset(owners)
        if selection.fresh is not None and (
            not isinstance(selection.fresh, FreshOwnerTurns)
            or not isinstance(selection.fresh.owner_ids, frozenset)
            or not selection.fresh.owner_ids.issubset(owner_ids)
            or selection.fresh.turn_ids != cut.turns
            or selection.fresh.publication_epoch != epoch
        ):
            return DiaryHostResult(DiaryHostStatus.SELECTION_MISMATCH)
        policy = DiaryLivePolicy.for_cut(boundary, selection.evidence.squeeze, owner_ids)
        prepared = _verified_writer_inputs(writer_inputs, packet, owners, boundary)
        place = _cut_place(selection, observation, boundary)

        def verify(squeeze, offered_boundary, offered_source, deadline):
            if current_epoch() is None:
                raise DiarySqueezeSuperseded()
            if (squeeze != selection.evidence.squeeze or offered_boundary != boundary
                    or offered_source != source or time.monotonic() >= deadline):
                return DiaryCoverageGap.IDENTITY_UNPROVEN
            return selection.evidence

        def prepare(owner_id, offered_boundary, offered_source, _diary, deadline):
            if not trial.can_prepare(cut, owner_id, deadline):
                return None
            if current_epoch() is None:
                raise DiarySqueezeSuperseded()
            if not policy.accepts_boundary(offered_boundary, owner_id):
                return None
            turns = offered_boundary["turnRange"]
            start = cut.turns.index(turns[0])
            expected = _residual_cut(boundary, source, start, start + len(turns))
            if expected != (offered_boundary, offered_source):
                return None
            return prepared.get(owner_id)

        worker_is_fenced = partial(trial.worker_is_fenced, deadline=use.deadline)
        store = _open_scoped_store(
            authority, current_epoch=current_epoch, policy=policy, place=place,
            selection_reader=selection_reader, worker_is_fenced=worker_is_fenced,
            episode_versions=episode_versions,
        )
        # Exact-token recovery bypasses head selection, using the current packet grant.
        for token in trial.finished_prior_claims(cut, epoch, owners):
            if time.monotonic() >= use.deadline:
                break
            store.recover_attempt(token, deadline=use.deadline)

        send = _FakeSender(transport=transport, trial=trial, cut=cut, policy=policy,
                           store=store, current_epoch=current_epoch)
        result = drive_squeeze(
            store, boundary=boundary, source=source, squeeze=selection.evidence.squeeze,
            owner_ids=owners, verify_coverage=verify, prepare=prepare, send=send,
            deadline=use.deadline, trusted_turn_ids=selection.trusted_turn_ids,
            reading_mode=ReadingMode.CAPTURE_GATE, fresh=selection.fresh,
        )
        return DiaryHostResult(DiaryHostStatus.DRIVER_RESULT, result)
    except DiarySqueezeSuperseded:
        return DiaryHostResult(DiaryHostStatus.REVOKED)
    except DiaryStoreError:
        status = DiaryHostStatus.REVOKED if current_epoch() is None else DiaryHostStatus.STORE_UNAVAILABLE
        return DiaryHostResult(status)
    except (DiaryContractError, KeyError, TypeError, ValueError, RecursionError):
        return DiaryHostResult(DiaryHostStatus.SELECTION_MISMATCH)


def run_fake_diary_cut(
    probe: SourceProbe, serial: int, *, trial: DiaryTrial, cut: DiaryTrialCut,
    selection: SavedCutSelection, read_selection: SelectionReader,
    writer_inputs: Mapping[str, DiaryWriterInputs], transport: FakeDiaryTransport,
    episode_versions: Callable[[], Mapping[str, str]] | None = None,
) -> DiaryHostResult:
    """Run outside the game and probe locks, using only the scripted fake."""
    if type(trial) is not DiaryTrial or type(transport) is not FakeDiaryTransport:
        return DiaryHostResult(DiaryHostStatus.CUT_CLOSED)
    with trial.run_cut(cut) as admitted:
        if not admitted:
            return DiaryHostResult(DiaryHostStatus.CUT_CLOSED)
        if type(probe) is not SourceProbe or not isinstance(selection, SavedCutSelection):
            return DiaryHostResult(DiaryHostStatus.NO_PROVED_PACKET)
        pair = next((pair for pair in probe.packets() if pair[0].serial == serial), None)
        if pair is None:
            return DiaryHostResult(DiaryHostStatus.NO_PROVED_PACKET)
        return _drive_packet(
            pair=pair, cut=cut, trial=trial, selection=selection, read_selection=read_selection,
            writer_inputs=writer_inputs, transport=transport, episode_versions=episode_versions,
        )
