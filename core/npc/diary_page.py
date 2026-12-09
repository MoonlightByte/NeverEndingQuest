"""Project the authorized full and compact diary pages from one saved read."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping, Sequence

from core.npc.diary_contracts import (
    SECTION_KEYS,
    DiaryContractError,
    ReadingMode,
    Section,
    _RECORD_ID_SECTIONS,
    validate_capture_gate_record,
    validate_stored_record,
)
from core.npc.diary_store import (
    DiaryOwnerReadResult,
    DiaryReadReason,
    DiaryReadResult,
    DiaryReadStatus,
)


class DiaryPageOmissionReason(str, Enum):
    INVALID_DIARY = "invalid_diary"
    DIARY_UNAVAILABLE = "diary_unavailable"
    WRONG_READER = "wrong_reader"
    WRONG_LINEAGE = "wrong_lineage"
    STALE_CONTEXT = "stale_context"
    INVALID_RECORD = "invalid_record"
    INVALID_RECEIPT = "invalid_receipt"
    INVALID_AUDIENCE = "invalid_audience"
    UNVERIFIED_AUDIENCE = "unverified_audience"
    INVALID_DISPLAY_NAME = "invalid_display_name"
    LEDGER_UNAVAILABLE = "ledger_unavailable"
    MISSING_EPISODE = "missing_episode"
    INVALID_EPISODE = "invalid_episode"
    SUPERSEDED_EPISODE = "superseded_episode"
    CANONICAL_CONFLICT = "canonical_conflict"
    UNAUTHORIZED_HEADLINE = "unauthorized_headline"


@dataclass(frozen=True)
class DiaryPageOmission:
    reason: DiaryPageOmissionReason
    record_id: str | None = None
    section: Section | None = None
    episode_id: str | None = None
    read_reason: DiaryReadReason | None = None


@dataclass(frozen=True)
class DiaryPageContext:
    campaign_id: str
    lineage_id: str
    read_revision: str


@dataclass(frozen=True)
class DiaryHeadlineAuthority:
    """Independent evidence for this exact headline in the selected read."""

    context: DiaryPageContext
    episode_id: str
    version_ref: str
    headline: str
    known_by_ids: frozenset[str]


@dataclass(frozen=True)
class DiaryEpisodeBinding:
    """Host-attested version and lineage of a row in the selected ledger."""

    campaign_id: str
    lineage_id: str
    version_ref: str
    row: Mapping[str, Any]
    headline_authority: DiaryHeadlineAuthority | None = None


@dataclass(frozen=True)
class DiaryLedgerSnapshot:
    """Detached selected ledger rows, including inherited receipt dependencies."""

    context: DiaryPageContext
    episodes: Mapping[str, DiaryEpisodeBinding] | None


@dataclass(frozen=True)
class DiaryDisclosureAuthority:
    """The exact disclosure and who has independent evidence of that route."""

    disclosure: Mapping[str, Any]
    known_by_ids: frozenset[str]


@dataclass(frozen=True)
class DiaryRecordAuthority:
    """Host review of one stored revision's line, content and typed audience.

    Confidence authority supplies each disclosure in stored order, including
    its exact source. Known actors come from accepted evidence or human review
    of that evidence. Presence and the writer's claims do not supply authority.
    """

    context: DiaryPageContext
    receipt_id: str
    record_revision: int
    known_by_ids: frozenset[str]
    disclosures: tuple[DiaryDisclosureAuthority, ...] = ()


@dataclass(frozen=True)
class DiaryPageSnapshot:
    """One host-owned read with detached data kept stable for the whole beat.

    Authorities are keyed by (owner ID, record ID). An isolated preview can
    include reviewed writer-reading material, subject to the same source gates.
    """

    context: DiaryPageContext
    diaries: DiaryReadResult
    ledger: DiaryLedgerSnapshot | None
    display_names: Mapping[str, str]
    roster_ids: tuple[str, ...]
    record_authorities: Mapping[tuple[str, str], DiaryRecordAuthority] | None = None
    isolated_preview: bool = False


DiaryPage = dict[str, list[dict[str, Any]]]
CompactDiaryPage = dict[str, Any]

_SCOPED_FIELDS = ("feelings", "worries", "unsaid", "ownStand")
_SCOPED_LISTS = {"milestones": "note", "rivalFeelings": "note", "otherStands": "position"}


def _always_include(section, details, present_others):
    if section == Section.IDENTITY_VOICE:
        return details["state"] == "active"
    if section == Section.SHARED_WORDS:
        return details["state"] == "active" and bool(
            present_others.intersection((details["speakerId"], details["addresseeId"]))
        )
    if section == Section.ROMANCE:
        return details["personId"] in present_others
    return section == Section.ON_MIND and details["stage"] == "open"


def _visibility(scope):
    return {
        "mode": scope["mode"],
        "knownByIds": list(scope["knownByIds"]),
        "storytellerUse": (
            "characterizationOnly" if scope["mode"] == "private" else "knownCharactersOnly"
        ),
    }


def _within_scope(inner, outer):
    return (
        set(inner["knownByIds"]) <= set(outer["knownByIds"])
        and (outer["mode"] != "private" or inner["mode"] == "private")
    )


def _scoped_text(value, parent_scope, owner_id):
    scope = value["visibility"]
    if owner_id not in scope["knownByIds"] or not _within_scope(scope, parent_scope):
        return None
    return {
        "text": value["text"],
        "visibility": _visibility(scope),
        "sources": value["sources"],
    }


def _details(record, owner_id):
    details = copy.deepcopy(record["details"])
    scope = record["visibility"]
    for key in _SCOPED_FIELDS:
        if key not in details:
            continue
        projected = _scoped_text(details[key], scope, owner_id)
        if projected is not None:
            details[key] = projected
        elif key == "ownStand":
            # A disagreement cannot be shown without the owner's position.
            return None
        else:
            del details[key]
    for key, text_key in _SCOPED_LISTS.items():
        if key not in details:
            continue
        visible = []
        for item in details[key]:
            projected = _scoped_text(item[text_key], scope, owner_id)
            if projected is not None:
                visible.append({**item, text_key: projected})
        details[key] = visible

    copied = record.get("copiedText", {})
    for ref_key, text_key in (("literalRef", "literal"), ("contentRef", "content")):
        if ref_key in details:
            del details[ref_key]
            if text_key in copied:
                details[text_key] = copied[text_key]
    return details


def _confidence_consistent(record):
    details = record["details"]
    known = set(record["visibility"]["knownByIds"])
    withheld = set(details["withheldFromIds"])
    disclosed = {details["originatorId"]}
    for disclosure in details["disclosures"]:
        disclosed.add(disclosure["speakerId"])
        disclosed.update(disclosure["recipientIds"])
    return (record["visibility"]["mode"] == "private" and known.isdisjoint(withheld)
            and disclosed == known)


def _approved_record(record, owner_id, snapshot):
    authorities = snapshot.record_authorities
    if not isinstance(authorities, Mapping):
        return None
    approval = authorities.get((owner_id, record["id"]))
    if (not isinstance(approval, DiaryRecordAuthority) or approval.context != snapshot.context
            or approval.receipt_id != record["receiptId"]
            or type(approval.record_revision) is not int
            or approval.record_revision != record["revision"]
            or not _is_id_list(approval.known_by_ids)
            or not set(record["visibility"]["knownByIds"]) <= set(approval.known_by_ids)):
        return None
    return approval


def _confidence_scope(record, approval, owner_id):
    stored_routes = record["details"]["disclosures"]
    if (not isinstance(approval.disclosures, tuple)
            or len(stored_routes) != len(approval.disclosures)):
        return None
    scope = record["visibility"]
    eligible = set(scope["knownByIds"])
    for route, proof in zip(stored_routes, approval.disclosures):
        if (not isinstance(proof, DiaryDisclosureAuthority)
                or not isinstance(proof.disclosure, Mapping) or proof.disclosure != route
                or not _is_id_list(proof.known_by_ids)
                or not {route["speakerId"], *route["recipientIds"]} <= set(proof.known_by_ids)):
            return None
        eligible.intersection_update(proof.known_by_ids)
    if owner_id not in eligible:
        return None
    return {**scope, "knownByIds": [actor for actor in scope["knownByIds"] if actor in eligible]}


def _projection_scope(record, owner_id, snapshot):
    if record["reading"]["mode"] == ReadingMode.CAPTURE_GATE:
        try:
            validate_capture_gate_record(Section(record["section"]), record, owner_id)
        except DiaryContractError:
            return None, DiaryPageOmissionReason.INVALID_AUDIENCE
    is_confidence = record["section"] == Section.CONFIDENCES
    writer_reading = record["reading"]["mode"] == ReadingMode.WRITER_READING_UNVERIFIED
    if is_confidence and not _confidence_consistent(record):
        return None, DiaryPageOmissionReason.INVALID_AUDIENCE
    if writer_reading and snapshot.isolated_preview is not True:
        return None, DiaryPageOmissionReason.UNVERIFIED_AUDIENCE
    scope = record["visibility"]
    if not is_confidence and not writer_reading:
        return scope, None
    approval = _approved_record(record, owner_id, snapshot)
    if approval is None:
        return None, DiaryPageOmissionReason.UNVERIFIED_AUDIENCE
    if is_confidence:
        scope = _confidence_scope(record, approval, owner_id)
        if scope is None:
            return None, DiaryPageOmissionReason.UNVERIFIED_AUDIENCE
    return scope, None


def _receipt_reason(receipt, record, owner_id, diary_revision, context):
    if not isinstance(receipt, Mapping):
        return DiaryPageOmissionReason.INVALID_RECEIPT
    if (receipt.get("campaignId"), receipt.get("lineageId")) != (
        context.campaign_id, context.lineage_id
    ):
        return DiaryPageOmissionReason.WRONG_LINEAGE
    committed = receipt.get("committedOwners")
    if not isinstance(committed, Mapping):
        return DiaryPageOmissionReason.INVALID_RECEIPT
    owner_commit = committed.get(owner_id)
    if (not isinstance(owner_commit, Mapping) or
            not isinstance(owner_commit.get("recordIds"), list) or
            record["id"] not in owner_commit["recordIds"]):
        return DiaryPageOmissionReason.WRONG_READER
    revision = owner_commit.get("revision")
    if type(revision) is not int or not record["revision"] <= revision <= diary_revision:
        return DiaryPageOmissionReason.INVALID_RECEIPT
    return None


def _matching_episode(ledger, context, episode_id, version_ref):
    if (not isinstance(ledger, DiaryLedgerSnapshot) or
            not isinstance(ledger.episodes, Mapping)):
        return None, DiaryPageOmissionReason.LEDGER_UNAVAILABLE
    if not _valid_context(ledger.context):
        return None, DiaryPageOmissionReason.LEDGER_UNAVAILABLE
    if (ledger.context.campaign_id, ledger.context.lineage_id) != (
        context.campaign_id, context.lineage_id
    ):
        return None, DiaryPageOmissionReason.WRONG_LINEAGE
    if ledger.context.read_revision != context.read_revision:
        return None, DiaryPageOmissionReason.STALE_CONTEXT

    if episode_id not in ledger.episodes:
        return None, DiaryPageOmissionReason.MISSING_EPISODE
    binding = ledger.episodes[episode_id]
    if (not isinstance(binding, DiaryEpisodeBinding) or
            not isinstance(binding.version_ref, str) or not binding.version_ref):
        return None, DiaryPageOmissionReason.INVALID_EPISODE
    if (binding.campaign_id, binding.lineage_id) != (context.campaign_id, context.lineage_id):
        return None, DiaryPageOmissionReason.WRONG_LINEAGE
    row = binding.row
    if not isinstance(row, Mapping) or row.get("episodeId") != episode_id:
        return None, DiaryPageOmissionReason.INVALID_EPISODE
    if binding.version_ref != version_ref:
        return None, DiaryPageOmissionReason.SUPERSEDED_EPISODE
    return binding, None


def _receipt_dependency_issue(owner_commit, snapshot):
    if "episodeVersions" not in owner_commit:
        return None, None
    versions = owner_commit["episodeVersions"]
    if not isinstance(versions, Mapping) or not versions or any(
        not isinstance(episode_id, str) or not episode_id
        or not isinstance(version, str) or not version
        for episode_id, version in versions.items()
    ):
        return DiaryPageOmissionReason.INVALID_RECEIPT, None
    for episode_id, version in versions.items():
        _, reason = _matching_episode(snapshot.ledger, snapshot.context, episode_id, version)
        if reason is not None:
            return reason, episode_id
    return None, None


def _episode_authority(record, receipt, ledger, context, scope):
    episode_id = record["basis"]["episodeId"]
    binding, reason = _matching_episode(ledger, context, episode_id, record["episodeVersion"])
    if reason is not None:
        return None, reason
    row = binding.row
    if (not all(isinstance(row.get(key), str) for key in
                    ("headline", "module", "locationId", "boundaryTurnId")) or
            not _is_id_list(row.get("witnessIds")) or
            not isinstance(row.get("salientFacts"), list)):
        return None, DiaryPageOmissionReason.INVALID_EPISODE
    if (row["module"], row["locationId"] or None, row["boundaryTurnId"]) != (
        receipt.get("module"), receipt.get("locationId"), receipt.get("boundaryTurnId")
    ):
        return None, DiaryPageOmissionReason.CANONICAL_CONFLICT
    place = record["place"]
    if place is not None and (place["module"], place["locationId"]) != (
        row["module"], row["locationId"]
    ):
        return None, DiaryPageOmissionReason.CANONICAL_CONFLICT
    facts = row["salientFacts"]
    if any(not isinstance(fact, Mapping) or not isinstance(fact.get("kind"), str)
           or not isinstance(fact.get("subject"), Mapping)
           or not isinstance(fact.get("object", {}), Mapping) for fact in facts):
        return None, DiaryPageOmissionReason.INVALID_EPISODE
    for claim in record["basis"]["factClaims"]:
        fact_index = claim["factIndex"]
        if type(fact_index) is not int:
            return None, DiaryPageOmissionReason.INVALID_RECORD
        if not 0 <= fact_index < len(facts):
            return None, DiaryPageOmissionReason.CANONICAL_CONFLICT
        fact = facts[fact_index]
        if (fact.get("kind") != claim["kind"] or fact["subject"].get("id") != claim["subjectId"]
                or ("objectId" in claim and fact.get("object", {}).get("id") != claim["objectId"])):
            return None, DiaryPageOmissionReason.CANONICAL_CONFLICT
    proof = binding.headline_authority
    if (not isinstance(proof, DiaryHeadlineAuthority) or proof.context != context
            or (proof.episode_id, proof.version_ref, proof.headline) != (
                episode_id, binding.version_ref, row["headline"]
            ) or not _is_id_list(proof.known_by_ids)
            or not set(scope["knownByIds"]) <= set(proof.known_by_ids) <= set(row["witnessIds"])):
        return None, DiaryPageOmissionReason.UNAUTHORIZED_HEADLINE
    return row, None


def _source_fields(record, section, receipt, snapshot, scope, omissions):
    basis = record["basis"]
    if basis["kind"] == "diaryOnly":
        if basis["turnId"] in receipt["turnRange"]:
            return {"diaryOnly": True, "sourceTurnId": basis["turnId"]}
        omissions.append(DiaryPageOmission(DiaryPageOmissionReason.INVALID_RECEIPT,
                                          record["id"], section))
        return None

    row, reason = _episode_authority(record, receipt, snapshot.ledger, snapshot.context, scope)
    if reason is not None:
        omissions.append(DiaryPageOmission(reason, record["id"], section, basis["episodeId"]))
        return None
    return {
        "diaryOnly": False,
        "sourceEpisodeId": row["episodeId"],
        "recordedHeadline": row["headline"],
    }


def _keep_visible_links(entry, included_by_id):
    details = entry["details"]

    def allowed(record_id, section):
        target = included_by_id.get(record_id)
        return (
            target is not None and (section is None or target["section"] == section)
            and _within_scope(entry["visibility"], target["visibility"])
        )

    for key, section in _RECORD_ID_SECTIONS.items():
        if key not in details:
            continue
        value = details[key]
        if isinstance(value, list):
            details[key] = [record_id for record_id in value if allowed(record_id, section)]
        elif not allowed(value, section):
            del details[key]


def _is_id_list(value):
    return isinstance(value, (list, tuple, set, frozenset)) and all(
        isinstance(item, str) and bool(item) for item in value
    )


def _valid_context(context):
    return isinstance(context, DiaryPageContext) and _is_id_list((
        context.campaign_id, context.lineage_id, context.read_revision,
    ))


def _select_owner(snapshot, owner_id):
    read = snapshot.diaries
    if (not isinstance(read, DiaryReadResult) or not isinstance(read.document, Mapping)
            or not isinstance(read.status, DiaryReadStatus)
            or not isinstance(read.coverage_status, DiaryReadStatus)
            or not isinstance(read.owner_results, Mapping)):
        return None, DiaryPageOmission(DiaryPageOmissionReason.INVALID_DIARY)
    owner_status = read.owner_results.get(owner_id)
    if owner_status is not None and not isinstance(owner_status, DiaryOwnerReadResult):
        return None, DiaryPageOmission(DiaryPageOmissionReason.INVALID_DIARY)
    status = owner_status.status if owner_status is not None else read.coverage_status
    if not isinstance(status, DiaryReadStatus):
        return None, DiaryPageOmission(DiaryPageOmissionReason.INVALID_DIARY)
    if status == DiaryReadStatus.INVALID or (
        read.status == DiaryReadStatus.INVALID and not read.owner_results
    ):
        reason = owner_status.reason if owner_status is not None else read.reason
        return None, DiaryPageOmission(DiaryPageOmissionReason.DIARY_UNAVAILABLE,
                                       read_reason=reason)
    if status == DiaryReadStatus.EMPTY:
        return None, None
    if read.document.get("campaignId") != snapshot.context.campaign_id:
        return None, DiaryPageOmission(DiaryPageOmissionReason.WRONG_LINEAGE)
    diaries = read.document.get("diaries")
    if not isinstance(diaries, Mapping):
        return None, DiaryPageOmission(DiaryPageOmissionReason.INVALID_DIARY)
    if owner_id not in diaries:
        return None, None
    diary = diaries[owner_id]
    if (not isinstance(diary, Mapping) or not isinstance(diary.get("sections"), Mapping)
            or type(diary.get("revision")) is not int or diary["revision"] < 0):
        return None, DiaryPageOmission(DiaryPageOmissionReason.INVALID_DIARY)
    return diary, None


def build_diary_page(
    snapshot: DiaryPageSnapshot | None,
    *,
    owner_id: str,
    context: DiaryPageContext,
    present_person_ids: Sequence[str],
    fitting_record_ids: Sequence[str] | set[str] | frozenset[str],
) -> tuple[DiaryPage | None, list[DiaryPageOmission]]:
    """Select the actual owner's diary from one current, preloaded read.

    Supply the acting companion's ID for their own request, or the actual row
    owner for a storyteller request. The context identifies that exact read.
    Fitting IDs are chosen upstream. This projection has no I/O, callback or
    cross-owner cache, and copies only detached data into the outgoing form.
    """
    if not _is_id_list(present_person_ids) or not isinstance(owner_id, str) or not owner_id:
        return None, [DiaryPageOmission(DiaryPageOmissionReason.WRONG_READER)]
    present = set(present_person_ids)
    if owner_id not in present:
        return None, []
    if snapshot is None or (isinstance(snapshot, dict) and not snapshot):
        return None, []
    if (not isinstance(snapshot, DiaryPageSnapshot) or not _valid_context(context)
            or not _valid_context(snapshot.context) or not _is_id_list(fitting_record_ids)
            or not isinstance(snapshot.display_names, Mapping)):
        return None, [DiaryPageOmission(DiaryPageOmissionReason.INVALID_DIARY)]
    if (snapshot.context.campaign_id, snapshot.context.lineage_id) != (
        context.campaign_id, context.lineage_id
    ):
        return None, [DiaryPageOmission(DiaryPageOmissionReason.WRONG_LINEAGE)]
    if snapshot.context.read_revision != context.read_revision:
        return None, [DiaryPageOmission(DiaryPageOmissionReason.STALE_CONTEXT)]
    diary, issue = _select_owner(snapshot, owner_id)
    if diary is None:
        return None, [issue] if issue is not None else []

    present_others = present - {owner_id}
    fitting = set(fitting_record_ids)
    sections = diary["sections"]
    receipts = snapshot.diaries.document.get("receipts")
    if not isinstance(receipts, Mapping):
        return None, [DiaryPageOmission(DiaryPageOmissionReason.INVALID_RECEIPT)]
    page: DiaryPage = {key: [] for key in SECTION_KEYS}
    included_by_id = {}
    omissions: list[DiaryPageOmission] = []
    for section in Section:
        records = sections.get(section.value, {})
        if not isinstance(records, Mapping):
            omissions.append(DiaryPageOmission(DiaryPageOmissionReason.INVALID_DIARY,
                                              section=section))
            continue
        # The store updates records in place and appends new IDs in creation order.
        for record_id, record in records.items():
            candidate_id = record_id if isinstance(record_id, str) else None
            try:
                validate_stored_record(record)
            except (DiaryContractError, KeyError, TypeError, ValueError, RecursionError):
                omissions.append(DiaryPageOmission(DiaryPageOmissionReason.INVALID_RECORD,
                                                  candidate_id, section))
                continue
            if record["id"] != record_id or record["section"] != section or record_id in included_by_id:
                omissions.append(DiaryPageOmission(DiaryPageOmissionReason.INVALID_RECORD,
                                                  candidate_id, section))
                continue
            scope = record["visibility"]
            if owner_id not in scope["knownByIds"]:
                omissions.append(DiaryPageOmission(DiaryPageOmissionReason.INVALID_AUDIENCE,
                                                  record_id, section))
                continue
            if record_id not in fitting and not _always_include(
                section, record["details"], present_others
            ):
                continue
            receipt = receipts.get(record["receiptId"])
            reason = _receipt_reason(receipt, record, owner_id, diary["revision"], context)
            if reason is not None:
                omissions.append(DiaryPageOmission(reason, record_id, section))
                continue
            if (receipt.get("receiptId") != record["receiptId"] or
                    not _is_id_list(receipt.get("turnRange")) or not receipt["turnRange"]):
                omissions.append(DiaryPageOmission(DiaryPageOmissionReason.INVALID_RECEIPT,
                                                  record_id, section))
                continue
            reason, episode_id = _receipt_dependency_issue(receipt["committedOwners"][owner_id], snapshot)
            if reason is not None:
                omissions.append(DiaryPageOmission(reason, record_id, section, episode_id))
                continue
            scope, reason = _projection_scope(record, owner_id, snapshot)
            if reason is not None:
                omissions.append(DiaryPageOmission(reason, record_id, section))
                continue
            details = _details(record, owner_id)
            if details is None:
                omissions.append(DiaryPageOmission(DiaryPageOmissionReason.INVALID_AUDIENCE,
                                                  record_id, section))
                continue
            names = [snapshot.display_names.get(person["id"]) for person in record["people"]]
            if any(not isinstance(name, str) for name in names):
                omissions.append(DiaryPageOmission(DiaryPageOmissionReason.INVALID_DISPLAY_NAME,
                                                  record_id, section))
                continue
            source = _source_fields(record, section, receipt, snapshot, scope, omissions)
            if source is None:
                continue
            entry = {
                "id": record_id,
                "section": section.value,
                "personalLine": record["personalLine"],
                "people": [
                    {"id": person["id"], "displayName": name, "role": person["role"]}
                    for person, name in zip(record["people"], names)
                ],
                "place": copy.deepcopy(record["place"]),
                **source,
                "visibility": _visibility(scope),
                "details": details,
            }
            page[section.value].append(entry)
            included_by_id[record_id] = entry

    for entry in included_by_id.values():
        _keep_visible_links(entry, included_by_id)
    return (page if included_by_id else None), omissions



@dataclass(frozen=True)
class _ActorHandle:
    actor_id: str


def _section_fields(section, details):
    actor = _ActorHandle
    if section == Section.IDENTITY_VOICE:
        fields = {"kind": details.get("speechKind", details["kind"])}
        if "example" in details:
            fields["example"] = details["example"]
        return fields
    if section == Section.SHARED_WORDS:
        fields = {"kind": details["kind"], "tone": details["tone"]}
        if "literal" in details:
            fields["word"] = details["literal"]
        if details["state"] == "retired":
            fields["retired"] = True
        return fields
    if section == Section.ROMANCE:
        fields = {"with": actor(details["personId"]), "stage": details["stage"]}
        if details["milestones"]:
            fields["milestones"] = [[item["kind"], item["note"]["text"]]
                                    for item in details["milestones"]]
        for key in ("feelings", "worries", "unsaid"):
            if key in details:
                fields[key] = details[key]["text"]
        if details["rivalFeelings"]:
            fields["rivals"] = [[actor(item["personId"]), item["note"]["text"]]
                                for item in details["rivalFeelings"]]
        return fields
    if section == Section.PERSON_STORIES:
        fields = {"with": actor(details["personId"])}
        if details["relationshipRole"] != "unknown":
            fields["role"] = details["relationshipRole"]
        return fields
    if section == Section.KEEPSAKES:
        fields = {"feeling": details["feeling"], "why": details["whyItMatters"]}
        if details["importance"] == "enduring":
            fields["lasting"] = True
        return fields
    if section == Section.OBLIGATIONS:
        return {
            "kind": details["kind"], "by": actor(details["owedById"]),
            "to": actor(details["owedToId"]), "terms": details["terms"],
            "status": details["status"],
        }
    if section == Section.CONFIDENCES:
        fields = {
            "about": actor(details["subjectId"]), "from": actor(details["originatorId"]),
            "told": [[actor(item["speakerId"]), [actor(key) for key in item["recipientIds"]]]
                     for item in details["disclosures"]],
        }
        if details["withheldFromIds"]:
            fields["keptFrom"] = [actor(key) for key in details["withheldFromIds"]]
        return fields
    if section == Section.PERSONAL_KNOWLEDGE:
        fields = {
            "about": actor(details["personId"]), "kind": details["kind"],
            "detail": details["detail"], "how": details["basisOfKnowledge"],
        }
        if details["basisOfKnowledge"] == "told":
            fields["by"] = actor(details["statedById"])
        if details["meaning"] == "important":
            fields["important"] = True
        return fields
    if section == Section.DISAGREEMENTS:
        fields = {
            "with": [actor(key) for key in details["otherActorIds"]],
            "issue": details["issueKind"], "mine": details["ownStand"]["text"],
            "theirs": [[actor(item["actorId"]), item["position"]["text"]]
                       for item in details["otherStands"]],
            "state": details["state"],
        }
        if details["enduringPrinciple"]:
            fields["principle"] = True
        return fields
    if section == Section.GOALS_FEARS_CHANGES:
        kind = details["kind"]
        if kind == "goal":
            return {"kind": kind, "text": details["text"], "status": details["status"],
                    "progress": details["progress"]}
        if kind == "fear":
            return {"kind": kind, "text": details["text"], "status": details["state"]}
        return {"kind": kind, "was": details["fromText"], "now": details["toText"]}
    fields = {"kind": details["kind"]}
    if details["stage"] != "open":
        fields["stage"] = details["stage"]
    return fields


def _compact_entry(section, entry, owner_id):
    fields = {"line": entry["personalLine"]}
    if not entry["diaryOnly"]:
        fields["head"] = entry["recordedHeadline"]
    if entry["place"] is not None:
        fields["at"] = [entry["place"]["displayName"], entry["place"]["module"]]
    scope = entry["visibility"]
    knowers = [_ActorHandle(key) for key in scope["knownByIds"] if key != owner_id]
    if knowers:
        fields["knows"] = knowers
        if scope["mode"] == "private":
            fields["secret"] = True
    detail_fields = _section_fields(section, entry["details"])
    who = []
    for person in entry["people"]:
        actor_id, role = person["id"], person["role"]
        if actor_id == owner_id and role == "owner":
            continue
        # The worked compact example uses "with" for the same counterpart.
        if role == "counterpart" and detail_fields.get("with") == _ActorHandle(actor_id):
            continue
        who.append([_ActorHandle(actor_id), role])
    if who:
        fields["who"] = who
    return {**fields, **detail_fields}


def _actor_ids(value):
    if isinstance(value, _ActorHandle):
        yield value.actor_id
    elif isinstance(value, dict):
        for item in value.values():
            yield from _actor_ids(item)
    elif isinstance(value, list):
        for item in value:
            yield from _actor_ids(item)


def _write_handles(value, handles):
    if isinstance(value, _ActorHandle):
        return handles[value.actor_id]
    if isinstance(value, dict):
        return {key: _write_handles(item, handles) for key, item in value.items()}
    if isinstance(value, list):
        return [_write_handles(item, handles) for item in value]
    return value


_LABEL_PREFIXES = ("v", "w", "r", "s", "k", "o", "c", "u", "d", "g", "m")


def _link_targets(entry):
    seen = set()
    for key in _RECORD_ID_SECTIONS:
        value = entry["details"].get(key, [])
        for target in value if isinstance(value, list) else (value,):
            if target not in seen:
                seen.add(target)
                yield target


def _compact_labels(entries):
    referenced = {target for rows in entries.values() for entry, _ in rows
                  for target in _link_targets(entry)}
    labels = {}
    for key, prefix in zip(SECTION_KEYS, _LABEL_PREFIXES):
        next_label = 1
        for entry, _ in entries.get(key, []):
            if entry["id"] in referenced:
                labels[entry["id"]] = f"{prefix}{next_label}"
                next_label += 1
    return labels


def build_compact_diary_page(
    snapshot: DiaryPageSnapshot | None,
    *,
    owner_id: str,
    context: DiaryPageContext,
    present_person_ids: Sequence[str],
    fitting_record_ids: Sequence[str] | set[str] | frozenset[str],
) -> tuple[CompactDiaryPage | None, list[DiaryPageOmission]]:
    """Return the owner's compact projection after applying the full page gates."""
    full_page, omissions = build_diary_page(
        snapshot, owner_id=owner_id, context=context, present_person_ids=present_person_ids,
        fitting_record_ids=fitting_record_ids,
    )
    if full_page is None:
        return None, omissions
    if not isinstance(snapshot.roster_ids, tuple) or not _is_id_list(snapshot.roster_ids):
        omissions.append(DiaryPageOmission(DiaryPageOmissionReason.INVALID_DIARY))
        return None, omissions

    entries = {}
    needed = {}
    for section in Section:
        for entry in full_page[section.value]:
            if section == Section.IDENTITY_VOICE and entry["details"]["state"] == "superseded":
                continue
            try:
                compact = _compact_entry(section, entry, owner_id)
            except (KeyError, TypeError, ValueError):
                omissions.append(DiaryPageOmission(DiaryPageOmissionReason.INVALID_RECORD,
                                                  entry["id"], section))
                continue
            ids = tuple(dict.fromkeys(key for key in _actor_ids(compact) if key != owner_id))
            if any(not isinstance(snapshot.display_names.get(key), str) for key in ids):
                omissions.append(DiaryPageOmission(DiaryPageOmissionReason.INVALID_DISPLAY_NAME,
                                                  entry["id"], section))
                continue
            entries.setdefault(section.value, []).append((entry, compact))
            needed.update(dict.fromkeys(ids))
    if not entries:
        return None, omissions

    # Current roster order comes first. Earlier source actors absent from the
    # current scene fill in by first occurrence, with names from the same read.
    ordered = dict.fromkeys(key for key in snapshot.roster_ids if key in needed)
    ordered.update(needed)
    handles = {key: f"p{index}" for index, key in enumerate(ordered, start=1)}
    page = {"people": {handle: snapshot.display_names[key] for key, handle in handles.items()}}
    handles[owner_id] = "me"
    labels = _compact_labels(entries)
    for section, rows in entries.items():
        projected = []
        for entry, compact in rows:
            label = labels.get(entry["id"])
            if label is not None:
                compact["ref"] = label
            links = [labels[key] for key in _link_targets(entry) if key in labels]
            if links:
                compact["re"] = links
            projected.append(_write_handles(compact, handles))
        page[section] = projected
    return page, omissions
