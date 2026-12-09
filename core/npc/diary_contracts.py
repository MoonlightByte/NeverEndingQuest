"""Typed shapes and local validation for the companion diary writer."""

from __future__ import annotations

import copy
import json
import uuid
from dataclasses import dataclass
from enum import Enum
from typing import Any, Iterable, Mapping, Sequence, TypedDict

from jsonschema import Draft202012Validator

from core.npc.voice_contracts import AFFINITY_EVENT_TYPES, PROFILE_SCHEMA, strict_object


class ReadingMode(str, Enum):
    """Host setting for writer validation, independent of companion voices."""

    OBSERVATION_BOUND = "observation_bound"
    CAPTURE_GATE = "capture_gate"
    WRITER_READING_UNVERIFIED = "writer_unverified"


class DropReason(str, Enum):
    SHAPE = "shape"
    RECEIPT = "receipt"
    OWNER = "owner"
    REVISION = "revision"
    UNKNOWN_ID = "unknown_id"
    UNKNOWN_SECTION = "unknown_section"
    UNKNOWN_OPERATION = "unknown_operation"
    TURN_NOT_IN_SLICE = "turn_not_in_slice"
    UNKEYED_TURN = "unkeyed_turn"
    MISSING_DIARY_ENTRY = "missing_diary_entry"
    OPTIONAL_LINK_DROPPED = "optional_link_dropped"
    OPTIONAL_CITATION_DROPPED = "optional_citation_dropped"
    INVALID_AUDIENCE = "invalid_audience"
    OBSERVATION = "observation"
    CANONICAL_CONFLICT = "canonical_conflict"
    STATE = "state"


class AttemptFailure(str, Enum):
    ALL_DROPPED = "all_dropped"
    INVALID_REPLY = "invalid_reply"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    WRITE_FAILED = "write_failed"
    INTERRUPTED = "interrupted"
    SOURCE_SUPERSEDED = "source_superseded"


class Section(str, Enum):
    IDENTITY_VOICE = "identityVoice"
    SHARED_WORDS = "sharedWords"
    ROMANCE = "romance"
    PERSON_STORIES = "personStories"
    KEEPSAKES = "keepsakes"
    OBLIGATIONS = "obligations"
    CONFIDENCES = "confidences"
    PERSONAL_KNOWLEDGE = "personalKnowledge"
    DISAGREEMENTS = "disagreements"
    GOALS_FEARS_CHANGES = "goalsFearsChanges"
    ON_MIND = "onMind"


class BoundaryKind(str, Enum):
    LOCATION_CLOSE = "locationClose"
    ROLLING = "rolling"
    FIGHT_END = "fightEnd"
    MODULE_CLOSE = "moduleClose"
    MULTI_LOCATION_CHRONICLE = "multiLocationChronicle"
    LEGACY_LOCATION_SQUEEZE = "legacyLocationSqueeze"


class Role(str, Enum):
    OWNER = "owner"
    ACTOR = "actor"
    SUBJECT = "subject"
    WITNESS = "witness"
    LISTENER = "listener"
    SPEAKER = "speaker"
    ADDRESSEE = "addressee"
    ORIGINATOR = "originator"
    COUNTERPART = "counterpart"
    RECIPIENT = "recipient"
    OWED_BY = "owedBy"
    OWED_TO = "owedTo"
    RIVAL = "rival"


SECTION_KEYS = tuple(section.value for section in Section)
OPERATIONS = {
    Section.IDENTITY_VOICE: ("record", "revise", "supersede"),
    Section.SHARED_WORDS: ("record", "reaffirm", "retire"),
    Section.ROMANCE: ("record", "revise"),
    Section.PERSON_STORIES: ("record", "revise"),
    Section.KEEPSAKES: ("record", "revise"),
    Section.OBLIGATIONS: ("record", "update"),
    Section.CONFIDENCES: ("record", "disclose", "update"),
    Section.PERSONAL_KNOWLEDGE: ("record", "revise"),
    Section.DISAGREEMENTS: ("record", "revise", "settle"),
    Section.GOALS_FEARS_CHANGES: ("record", "revise"),
    Section.ON_MIND: ("open", "update", "say", "settle"),
}
NEW_OPERATIONS = frozenset({"record", "open"})
ACTIVE_STATES = ("active", "superseded")
WORD_STATES = ("active", "retired")
ROMANCE_STAGES = ("unknown", "spark", "courting", "together", "strained", "over")
OBLIGATION_STATES = ("open", "kept", "broken")
DISAGREEMENT_STATES = ("open", "settled", "historical")
GOAL_STATES = ("active", "progressed", "completed", "abandoned")
FEAR_STATES = ("current", "changed", "resolved")
THREAD_STAGES = ("open", "said", "settled")
VISIBILITY_MODES = ("private", "shared")
UNVERIFIED_FIELDS = ("recipients", "witnesses", "speaker", "addressee", "visibility")
FACT_KINDS = (
    "defeat", "near_death", "rescue", "protect", "sacrifice", "loss", "discovery",
    "vow", "betrayal", "victory", "defeat_suffered", "first_meeting", "reunion",
    "bond", "tender", "joke", "fear", "vulnerability", "habit", "gift", "confession",
)
SUPPORT_KINDS = ("relationshipEvidence", "committedOutcome", "authoredProfile",
                 "lifecycleReceipt", "item")


class _BoundaryRequired(TypedDict):
    receiptId: str
    campaignId: str
    sourceRevision: str
    turnRange: list[str]
    kind: str
    module: str
    locationId: str | None
    boundaryTurnId: str | None


class BoundaryReceipt(_BoundaryRequired, total=False):
    locationVisitOrdinal: int
    slot: int
    encounterId: str
    moduleVisit: int
    operationId: str
    sourceRangeId: str


class BoundarySource(TypedDict):
    sceneText: str
    people: list[dict[str, Any]]
    acceptedTurns: list[dict[str, Any]]


class WriterRequest(BoundarySource):
    boundary: BoundaryReceipt
    companion: dict[str, Any]
    relationshipRows: list[dict[str, Any]]
    baseDiaryRevision: int
    existingRecords: list[dict[str, Any]]
    supportRefs: list[dict[str, Any]]
    recordedEpisode: dict[str, Any] | None


class WriterUpdates(TypedDict):
    receiptId: str
    ownerId: str
    baseDiaryRevision: int
    sectionUpdates: dict[str, list[dict[str, Any]]]


class WriterResponse(TypedDict):
    diaryUpdates: WriterUpdates


@dataclass(frozen=True)
class SliceIdentity:
    """The full ordered cut inside the diary selected by the host."""

    turn_ids: tuple[str, ...]
    source_revision: str


@dataclass(frozen=True)
class DiaryAttemptToken:
    receipt_id: str
    owner_id: str
    boundary_id: str
    count: int


@dataclass(frozen=True)
class AcceptedOperation:
    section: Section
    proposal: dict[str, Any]
    copied_text: dict[str, str]


@dataclass(frozen=True)
class AcceptedOperations:
    """Validated batch, including a valid reply with no changes."""

    boundary: BoundaryReceipt
    owner_id: str
    base_revision: int
    reading_mode: ReadingMode
    episode_version: str | None
    operations: tuple[AcceptedOperation, ...]
    publication_epoch: str | None = None
    attempt: DiaryAttemptToken | None = None
    failure: AttemptFailure | None = None
    validation_input: bytes = b""


@dataclass(frozen=True)
class DroppedOperation:
    reason: DropReason
    section: str | None = None
    index: int | None = None
    field: str | None = None


class DiaryContractError(ValueError):
    def __init__(self, reason: DropReason):
        super().__init__(reason.value)
        self.reason = reason


def _object(required, **optional):
    return strict_object({**required, **optional}, required)


def _choices(*values):
    return {"type": "string", "enum": list(values)}


def _array(item, *, unique=False):
    return {"type": "array", "items": item, "uniqueItems": unique}


def _nullable(shape):
    return {"anyOf": [shape, {"type": "null"}]}


def _union(*shapes):
    return {"oneOf": list(shapes)}


_TEXT = {"type": "string"}
_ID = {"type": "string", "minLength": 1}
_INTEGER = {"type": "integer", "minimum": 0}
_BOOL = {"type": "boolean"}
_NUMBER = {"type": "number"}
_IDS = _array(_ID, unique=True)
_PLACE = _object({"module": _ID, "locationId": _ID, "displayName": _TEXT})
_SPAN = _object({"startByte": _INTEGER, "endByte": _INTEGER})
_TURN_REF = _object({"turnId": _ID}, observationId=_ID, literalSpan=_SPAN)
_SOURCE_REF = _union(
    _object({"kind": _choices("acceptedTurn"), "turnId": _ID}, observationId=_ID),
    _object({"kind": _choices(*SUPPORT_KINDS), "id": _ID}),
)
_SOURCES = _array(_SOURCE_REF)
_VISIBILITY = _object({"mode": _choices(*VISIBILITY_MODES), "knownByIds": _IDS})
_SCOPED_TEXT = _object({"text": _TEXT, "visibility": _VISIBILITY, "sources": _SOURCES})
_PERSON = _object({"id": _ID, "displayName": _TEXT,
                   "kind": _choices("player", "companion", "other")})
_ROLE = _object({"id": _ID, "role": _choices(*(role.value for role in Role))})
_MILESTONE = _object({
    "kind": _choices("firstTalk", "firstKiss", "gift", "promise", "change", "ending",
                     "other"),
    "note": _SCOPED_TEXT,
})
_DISCLOSURE = _object({"speakerId": _ID, "recipientIds": _IDS, "source": _TURN_REF})
_FACT_CLAIM = _object({
    "factIndex": _INTEGER, "kind": _choices(*FACT_KINDS), "subjectId": _ID,
}, objectId=_ID)
_BASIS = _union(
    _object({"kind": _choices("episode"), "episodeId": _ID,
             "factClaims": _array(_FACT_CLAIM)}),
    _object({"kind": _choices("diaryOnly"), "turnId": _ID}),
)
_RECORD_FIELDS = {
    "personalLine": _TEXT, "people": _array(_ROLE), "place": _nullable(_PLACE),
    "visibility": _VISIBILITY, "basis": _BASIS, "sources": _SOURCES,
}

_DETAILS = {
    Section.IDENTITY_VOICE: _union(
        _object({"kind": _choices("selfDescription", "value"),
                 "state": _choices(*ACTIVE_STATES), "valueRefs": _SOURCES,
                 "activeChangeIds": _IDS}),
        _object({"kind": _choices("speechPattern"), "state": _choices(*ACTIVE_STATES),
                 "valueRefs": _SOURCES, "activeChangeIds": _IDS,
                 "speechKind": _choices("cadence", "diction", "phrase", "taboo", "ritual"),
                 "example": _TEXT}),
    ),
    Section.SHARED_WORDS: _object({
        "kind": _choices("nickname", "petName", "title", "joke", "phrase", "ritual"),
        "speakerId": _ID, "addresseeId": _ID, "literalRef": _TURN_REF,
        "tone": _choices("teasing", "fond", "mocking", "formal", "neutral", "unknown"),
        "state": _choices(*WORD_STATES), "firstSource": _TURN_REF, "latestSource": _TURN_REF,
    }, originatorId=_ID, retiredSource=_TURN_REF),
    Section.ROMANCE: _object({
        "personId": _ID, "stage": _choices(*ROMANCE_STAGES),
        "milestones": _array(_MILESTONE), "sharedWordIds": _IDS, "giftRefs": _SOURCES,
        "obligationIds": _IDS, "habitIds": _IDS, "places": _array(_PLACE),
        "rivalFeelings": _array(_object({"personId": _ID, "note": _SCOPED_TEXT})),
    }, originRef=_TURN_REF, feelings=_SCOPED_TEXT, worries=_SCOPED_TEXT,
       unsaid=_SCOPED_TEXT, endingRef=_TURN_REF),
    Section.PERSON_STORIES: _object({
        "personId": _ID,
        "relationshipRole": _choices("friend", "rival", "mentor", "employer",
                                     "other", "unknown"),
        "turningPoints": _SOURCES, "linkedRecordIds": _IDS,
    }),
    Section.KEEPSAKES: _object({
        "feeling": _choices("grateful", "tender", "proud", "hurt", "afraid", "amused",
                            "grieving", "protective", "uneasy", "other"),
        "importance": _choices("enduring", "personal"), "whyItMatters": _TEXT,
        "linkedItemRefs": _SOURCES, "linkedRecordIds": _IDS,
    }),
    Section.OBLIGATIONS: _object({
        "kind": _choices("promise", "debt", "oath"), "owedById": _ID, "owedToId": _ID,
        "terms": _TEXT, "status": _choices(*OBLIGATION_STATES),
        "statusSource": _SOURCE_REF, "linkedRecordIds": _IDS,
    }),
    Section.CONFIDENCES: _object({
        "subjectId": _ID, "originatorId": _ID, "contentRef": _TURN_REF,
        "disclosures": _array(_DISCLOSURE), "withheldFromIds": _IDS,
    }),
    Section.PERSONAL_KNOWLEDGE: _object({
        "personId": _ID,
        "kind": _choices("origin", "family", "preference", "fear", "habit", "goal", "other"),
        "detail": _TEXT, "basisOfKnowledge": _choices("told", "noticed"),
        "meaning": _choices("ordinary", "important"),
    }, statedById=_ID, supersedesId=_ID),
    Section.DISAGREEMENTS: _object({
        "otherActorIds": _IDS,
        "issueKind": _choices("choice", "belief", "allegiance", "principle", "other"),
        "ownStand": _SCOPED_TEXT,
        "otherStands": _array(_object({"actorId": _ID, "position": _SCOPED_TEXT})),
        "state": _choices(*DISAGREEMENT_STATES), "enduringPrinciple": _BOOL,
        "linkedRecordIds": _IDS,
    }, chosenOutcomeRef=_SOURCE_REF, outcomeCode=_ID),
    Section.GOALS_FEARS_CHANGES: _union(
        _object({"kind": _choices("goal"), "text": _TEXT, "status": _choices(*GOAL_STATES),
                 "progress": _TEXT}, keepsakeId=_ID, storyId=_ID, outcomeRef=_SOURCE_REF,
                outcomeCode=_ID),
        _object({"kind": _choices("fear"), "text": _TEXT, "state": _choices(*FEAR_STATES)}),
        _object({"kind": _choices("change"),
                 "dimension": _choices("value", "voice", "belief", "goal", "fear", "other"),
                 "fromText": _TEXT, "toText": _TEXT, "turningPointRef": _SOURCE_REF,
                 "voicePatternIds": _IDS}),
    ),
    Section.ON_MIND: _object({
        "kind": _choices("ask", "say", "hurt", "worry", "unfinishedBusiness"),
        "stage": _choices(*THREAD_STAGES), "openingSource": _TURN_REF,
        "latestSource": _TURN_REF, "linkedRecordIds": _IDS,
    }, resolutionSource=_TURN_REF),
}

# The writer may propose a literal only as an unverified reading. The stored
# payload keeps the materialized text separately from the writer's proposal.
_WRITER_DETAILS = copy.deepcopy(_DETAILS)
_WRITER_DETAILS[Section.SHARED_WORDS]["properties"]["literal"] = _ID

_RECEIPT_FIELDS = {
    "receiptId": _ID, "campaignId": _ID, "sourceRevision": _ID,
    "turnRange": _IDS, "module": _ID, "locationId": _nullable(_ID),
}
_RECEIPT_VARIANTS = {
    BoundaryKind.LOCATION_CLOSE: ({"locationVisitOrdinal": _INTEGER}, {"operationId": _ID}),
    BoundaryKind.ROLLING: ({"locationVisitOrdinal": _INTEGER, "slot": _INTEGER}, {}),
    BoundaryKind.FIGHT_END: ({"encounterId": _ID}, {}),
    BoundaryKind.MODULE_CLOSE: ({"moduleVisit": _INTEGER}, {}),
    BoundaryKind.MULTI_LOCATION_CHRONICLE: ({"sourceRangeId": _ID}, {}),
    BoundaryKind.LEGACY_LOCATION_SQUEEZE: ({"sourceRangeId": _ID}, {}),
}
BOUNDARY_RECEIPT_SCHEMA = _union(*(
    _object({
        **_RECEIPT_FIELDS, "kind": _choices(kind.value),
        "boundaryTurnId": {"type": "null"} if "sourceRangeId" in fields else _ID,
        **fields,
    }, **optional)
    for kind, (fields, optional) in _RECEIPT_VARIANTS.items()
))
BOUNDARY_FIELDS = frozenset(
    field for variant in BOUNDARY_RECEIPT_SCHEMA["oneOf"] for field in variant["properties"]
)

_OBSERVATION = _object({
    "observationId": _ID, "actorId": _ID, "recipientIds": _IDS, "witnessIds": _IDS,
    "kind": _choices(
        "speechPattern", "sharedWordUsed", "sharedWordRetired", "relationshipChanged",
        "milestone", "event", "obligationMade", "obligationKept", "obligationBroken",
        "disclosure", "told", "noticed", "stance", "choice", "goalChanged",
        "fearChanged", "lifeChanged", "concernOpened", "concernSaid", "concernSettled",
    ),
}, subjectId=_ID, literalSpan=_SPAN, state=_choices(*dict.fromkeys(
    ACTIVE_STATES + WORD_STATES + ROMANCE_STAGES + OBLIGATION_STATES
    + DISAGREEMENT_STATES + GOAL_STATES + FEAR_STATES + THREAD_STAGES
)))
_ACCEPTED_TURN = _object({
    "turnId": _ID, "place": _nullable(_PLACE), "spans": _array(_SPAN),
}, presentIds=_IDS, observations=_array(_OBSERVATION))
_SOURCE_FIELDS = {
    "sceneText": _TEXT, "people": _array(_PERSON), "acceptedTurns": _array(_ACCEPTED_TURN),
}
_BOUNDARY_SOURCE_VALIDATOR = Draft202012Validator(_object(_SOURCE_FIELDS))
_SUPPORT = _union(
    _object({"id": _ID, "kind": _choices("committedOutcome"), "actorIds": _IDS,
             "place": _nullable(_PLACE), "outcomeCode": _ID}, turnId=_ID),
    _object({"id": _ID, "kind": _choices(*(x for x in SUPPORT_KINDS
                                          if x != "committedOutcome")),
             "actorIds": _IDS}, turnId=_ID),
)
_ACTOR = _object({"label": _TEXT}, id=_ID)
_RECORDED_EPISODE = _object({
    "episodeId": _ID, "versionRef": _ID, "module": _ID, "locationId": _TEXT,
    "boundaryTurnId": _ID, "headline": _TEXT, "canonicalSummary": _TEXT,
    "witnessIds": _IDS, "salientFacts": _array(_object({
        "kind": _choices(*FACT_KINDS), "subject": _ACTOR, "oneLine": _TEXT,
    }, object=_ACTOR)),
})
_VECTOR = _object(dict.fromkeys(("trust", "power", "intimacy", "fear", "respect"), _NUMBER))
_RELATIONSHIP = _object({
    "subjectId": _ID, "counterpartyId": _ID, "baseline": _VECTOR, "current": _VECTOR,
    "evidence": _array(_object({
        "eventId": _ID, "actorId": _ID, "targetId": _ID, "sourceTurnId": _ID,
        "module": _TEXT, "locationId": _TEXT, "summary": _TEXT, "witnessed": _BOOL,
        "applied": _BOOL, "magnitude": _INTEGER, "kind": _choices("typedEvent", "legacyEvidence"),
        "eventType": _nullable(_choices(*AFFINITY_EVENT_TYPES)),
    })),
})
_READING = _union(
    _object({"mode": _choices(ReadingMode.OBSERVATION_BOUND.value)}),
    _object({"mode": _choices(ReadingMode.CAPTURE_GATE.value)}),
    _object({"mode": _choices(ReadingMode.WRITER_READING_UNVERIFIED.value),
             "fields": {"const": list(UNVERIFIED_FIELDS)}}),
)
_COPY_FIELDS = strict_object({"literal": _TEXT, "content": _TEXT}, ())
_RECORD_METADATA = {
    "receiptId": _ID, "reading": _READING, "episodeVersion": _nullable(_ID),
    "copiedText": _COPY_FIELDS,
}
_RECORD_BASE = {**_RECORD_FIELDS, "id": _ID, "revision": _INTEGER}
_HISTORY_VALIDATORS = {
    section: Draft202012Validator({**_object({
        **_RECORD_BASE, **_RECORD_METADATA, "section": _choices(section.value),
        "details": details,
    }), "additionalProperties": True})
    for section, details in _DETAILS.items()
}
_DISK_RECORD_VALIDATORS = {
    section: Draft202012Validator(
        {**_object({**validator.schema["properties"], "history": _array(validator.schema)}),
         "additionalProperties": True}
    )
    for section, validator in _HISTORY_VALIDATORS.items()
}
_REQUEST_RECORD_SCHEMA = _union(*(
    _object({
        **_RECORD_BASE, "section": _choices(section.value), "details": details,
    })
    for section, details in _WRITER_DETAILS.items()
))
_OPERATION_VALIDATORS = {
    section: Draft202012Validator(_object({
        **_RECORD_FIELDS, "op": _choices(*OPERATIONS[section]), "details": details,
    }, recordId=_ID, priorRevision=_INTEGER))
    for section, details in _WRITER_DETAILS.items()
}
_RECEIPT_VALIDATOR = Draft202012Validator(BOUNDARY_RECEIPT_SCHEMA)
_REQUEST_VALIDATOR = Draft202012Validator(_object({
    **_SOURCE_FIELDS, "boundary": BOUNDARY_RECEIPT_SCHEMA,
    "companion": _object({"identity": _PERSON, "role": _TEXT, "profile": PROFILE_SCHEMA}),
    "relationshipRows": _array(_RELATIONSHIP), "baseDiaryRevision": _INTEGER,
    "existingRecords": _array(_REQUEST_RECORD_SCHEMA), "supportRefs": _array(_SUPPORT),
    "recordedEpisode": _nullable(_RECORDED_EPISODE),
}))
_ENVELOPE_VALIDATOR = Draft202012Validator(_object({"diaryUpdates": _object({
    "receiptId": _ID, "ownerId": _ID, "baseDiaryRevision": _INTEGER,
    "sectionUpdates": {"type": "object"},
})}))


def validate_turn_identities(turn_ids: Iterable[object]) -> None:
    """Check the engine-issued UUID representation without deriving a turn ID."""
    if isinstance(turn_ids, (str, bytes)):
        raise DiaryContractError(DropReason.UNKEYED_TURN)
    for turn_id in turn_ids:
        if not isinstance(turn_id, str):
            raise DiaryContractError(DropReason.UNKEYED_TURN)
        try:
            parsed = uuid.UUID(turn_id)
        except ValueError as exc:
            raise DiaryContractError(DropReason.UNKEYED_TURN) from exc
        if parsed.version != 4 or str(parsed) != turn_id:
            raise DiaryContractError(DropReason.UNKEYED_TURN)


def validate_slice_identity(identity: SliceIdentity, turn_range: Sequence[str]) -> None:
    """Check that a cut has exactly the host's ordered accepted-turn IDs."""
    if not isinstance(identity, SliceIdentity) or not isinstance(turn_range, Sequence):
        raise DiaryContractError(DropReason.RECEIPT)
    if not isinstance(identity.source_revision, str) or not identity.source_revision:
        raise DiaryContractError(DropReason.RECEIPT)
    validate_turn_identities(turn_range)
    if not isinstance(identity.turn_ids, tuple):
        raise DiaryContractError(DropReason.RECEIPT)
    validate_turn_identities(identity.turn_ids)
    if (not identity.turn_ids or identity.turn_ids != tuple(turn_range)
            or len(set(identity.turn_ids)) != len(identity.turn_ids)):
        raise DiaryContractError(DropReason.RECEIPT)


def validate_boundary_receipt(receipt: Any) -> None:
    """Raise a typed error for an invalid code-owned boundary."""
    if isinstance(receipt, dict) and isinstance(receipt.get("turnRange"), list):
        validate_turn_identities(receipt["turnRange"])
    if not _RECEIPT_VALIDATOR.is_valid(receipt) or not receipt["turnRange"]:
        raise DiaryContractError(DropReason.RECEIPT)
    boundary = receipt["boundaryTurnId"]
    kind = receipt["kind"]
    if kind == BoundaryKind.LOCATION_CLOSE:
        expected = f"close-{receipt['locationVisitOrdinal']}"
        if receipt["locationVisitOrdinal"] == 0:
            raise DiaryContractError(DropReason.RECEIPT)
    elif kind == BoundaryKind.ROLLING:
        expected = f"roll-{receipt['locationVisitOrdinal']}.{receipt['slot']}"
    elif kind == BoundaryKind.FIGHT_END:
        expected = "combat-" + receipt["encounterId"].replace("/", "_")
    elif kind == BoundaryKind.MODULE_CLOSE:
        expected = f"module-visit-{receipt['moduleVisit']}"
        if receipt["moduleVisit"] == 0:
            raise DiaryContractError(DropReason.RECEIPT)
    else:
        expected = None
    if boundary != expected:
        raise DiaryContractError(DropReason.RECEIPT)


def _span_is_valid(span, scene: bytes) -> bool:
    start, end = span["startByte"], span["endByte"]
    if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(scene):
        return False
    try:
        scene[start:end].decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _within_turn(span, turn) -> bool:
    return any(
        outer["startByte"] <= span["startByte"] < span["endByte"] <= outer["endByte"]
        for outer in turn["spans"]
    )


def validate_boundary_source(receipt: BoundaryReceipt, source: BoundarySource) -> None:
    """Validate the frozen source common to every writer at a boundary."""
    validate_boundary_receipt(receipt)
    if isinstance(source, dict) and isinstance(source.get("acceptedTurns"), list):
        validate_turn_identities(
            turn.get("turnId") for turn in source["acceptedTurns"] if isinstance(turn, dict)
        )
    if not _BOUNDARY_SOURCE_VALIDATOR.is_valid(source):
        raise DiaryContractError(DropReason.SHAPE)
    turns = source["acceptedTurns"]
    if [turn["turnId"] for turn in turns] != receipt["turnRange"]:
        raise DiaryContractError(DropReason.TURN_NOT_IN_SLICE)
    ids = {person["id"] for person in source["people"]}
    if len(ids) != len(source["people"]):
        raise DiaryContractError(DropReason.SHAPE)
    try:
        scene = source["sceneText"].encode("utf-8")
    except UnicodeEncodeError as exc:
        raise DiaryContractError(DropReason.SHAPE) from exc
    for turn in turns:
        if not turn["spans"] or not all(_span_is_valid(span, scene) for span in turn["spans"]):
            raise DiaryContractError(DropReason.SHAPE)
        if "presentIds" in turn and set(turn["presentIds"]) != ids:
            raise DiaryContractError(DropReason.UNKNOWN_ID)
        observations = turn.get("observations", ())
        if len({obs["observationId"] for obs in observations}) != len(observations):
            raise DiaryContractError(DropReason.SHAPE)
        for obs in observations:
            people = {obs["actorId"], *obs["recipientIds"], *obs["witnessIds"]}
            # An observation can concern a known absent person. Only speakers,
            # recipients and witnesses must belong to the recorded roster.
            if not people <= ids:
                raise DiaryContractError(DropReason.UNKNOWN_ID)
            span = obs.get("literalSpan")
            if span is not None and (not _span_is_valid(span, scene) or not _within_turn(span, turn)):
                raise DiaryContractError(DropReason.SHAPE)


def _place_key(place):
    return (place["module"], place["locationId"]) if place is not None else None


def _coordinate(record):
    return record["module"], record["locationId"] or None, record["boundaryTurnId"]


def validate_writer_request(request: Any) -> None:
    """Validate the host's writer packet without changing or reading external state."""
    if not isinstance(request, dict) or not {"boundary", *_SOURCE_FIELDS} <= request.keys():
        raise DiaryContractError(DropReason.SHAPE)
    boundary = request["boundary"]
    validate_boundary_source(boundary, {key: request[key] for key in _SOURCE_FIELDS})
    if not _REQUEST_VALIDATOR.is_valid(request):
        raise DiaryContractError(DropReason.SHAPE)
    people = {person["id"]: person["kind"] for person in request["people"]}
    owner = request["companion"]["identity"]
    if owner["kind"] != "companion" or people.get(owner["id"]) != "companion":
        raise DiaryContractError(DropReason.OWNER)
    if len({row["id"] for row in request["existingRecords"]}) != len(request["existingRecords"]):
        raise DiaryContractError(DropReason.SHAPE)
    if len({(ref["kind"], ref["id"]) for ref in request["supportRefs"]}) != len(request["supportRefs"]):
        raise DiaryContractError(DropReason.SHAPE)
    for row in request["relationshipRows"]:
        if row["subjectId"] != owner["id"] or row["counterpartyId"] not in people:
            raise DiaryContractError(DropReason.UNKNOWN_ID)
    episode = request["recordedEpisode"]
    if episode is not None and (boundary["boundaryTurnId"] is None
                                or _coordinate(episode) != _coordinate(boundary)):
        raise DiaryContractError(DropReason.RECEIPT)


def staged_create_count(request: WriterRequest, response: Any) -> int:
    """Check the saved, accepted reply shape and count its allocated new IDs.

    This check is independent of the current owner revision and canonical
    ledger. A valid staged result can wait for those proofs at publication.
    """
    validate_writer_request(request)
    if not _ENVELOPE_VALIDATOR.is_valid(response):
        raise DiaryContractError(DropReason.SHAPE)
    updates = response["diaryUpdates"]
    if (updates["receiptId"], updates["ownerId"], updates["baseDiaryRevision"]) != (
        request["boundary"]["receiptId"], request["companion"]["identity"]["id"],
        request["baseDiaryRevision"],
    ):
        raise DiaryContractError(DropReason.RECEIPT)
    creations = 0
    for section, operations in updates["sectionUpdates"].items():
        validator = _OPERATION_VALIDATORS.get(section)
        if validator is None or not isinstance(operations, list) or not operations:
            raise DiaryContractError(DropReason.SHAPE)
        for operation in operations:
            if not validator.is_valid(operation):
                raise DiaryContractError(DropReason.SHAPE)
            is_new = operation["op"] in NEW_OPERATIONS
            target_fields = {"recordId", "priorRevision"} & operation.keys()
            if (is_new and target_fields) or (not is_new and len(target_fields) != 2):
                raise DiaryContractError(DropReason.SHAPE)
            creations += is_new
    return creations


def validate_stored_record(record: Any) -> None:
    """Validate one persisted entry and its append-only revision history."""
    section = record.get("section") if isinstance(record, dict) else None
    validator = _DISK_RECORD_VALIDATORS.get(section) if isinstance(section, str) else None
    if validator is None or not validator.is_valid(record):
        raise DiaryContractError(DropReason.SHAPE)
    history = record["history"]
    if record["revision"] != len(history) + 1:
        raise DiaryContractError(DropReason.REVISION)
    for revision, old in enumerate(history, start=1):
        if (old["id"], old["section"], old["revision"]) != (
            record["id"], record["section"], revision
        ):
            raise DiaryContractError(DropReason.REVISION)
    for version in (*history, record):
        if (version["basis"]["kind"] == "episode") != (version["episodeVersion"] is not None):
            raise DiaryContractError(DropReason.RECEIPT)
        if (section == Section.SHARED_WORDS and version["details"]["kind"] in {
            "nickname", "petName", "title",
        } and not version["copiedText"].get("literal")):
            raise DiaryContractError(DropReason.SHAPE)


def writer_record_view(record: Mapping[str, Any]) -> dict[str, Any]:
    """Project a stored record for the writer without its host-only metadata."""
    view = copy.deepcopy({
        key: record[key] for key in (*_RECORD_BASE, "section", "details")
    })
    if record["section"] == Section.SHARED_WORDS:
        literal = record.get("copiedText", {}).get("literal")
        if literal:
            view["details"]["literal"] = literal
    return view

_ACTOR_ID_FIELDS = {
    "speakerId", "addresseeId", "originatorId", "personId", "owedById", "owedToId",
    "subjectId", "actorId", "objectId", "statedById",
}
_ACTOR_LIST_FIELDS = {"knownByIds", "recipientIds", "withheldFromIds", "otherActorIds"}
_RECORD_ID_SECTIONS = {
    "activeChangeIds": Section.GOALS_FEARS_CHANGES, "sharedWordIds": Section.SHARED_WORDS,
    "habitIds": Section.SHARED_WORDS, "obligationIds": Section.OBLIGATIONS,
    "linkedRecordIds": None, "voicePatternIds": Section.IDENTITY_VOICE,
    "keepsakeId": Section.KEEPSAKES, "storyId": Section.PERSON_STORIES,
    "supersedesId": Section.PERSONAL_KNOWLEDGE,
}


def _objects(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _objects(child)
    elif isinstance(value, list):
        for child in value:
            yield from _objects(child)


def _turn_key(ref):
    span = ref.get("literalSpan")
    return (ref["turnId"], ref.get("observationId"),
            None if span is None else (span["startByte"], span["endByte"]))


def _support_key(ref):
    return ref["kind"], ref["id"]


@dataclass
class _RequestIndex:
    people: set[str]
    turns: dict[str, dict[str, Any]]
    observations: dict[tuple[str, str], dict[str, Any]]
    support: dict[tuple[str, str], dict[str, Any]]
    records: dict[str, dict[str, Any]]
    offered_records: dict[str, dict[str, Any]]
    known_pairs: set[tuple[str, str]]
    places: dict[tuple[str, str], str]
    episode: dict[str, Any] | None
    scene: bytes
    owner_id: str

    @classmethod
    def from_request(cls, request, existing_records):
        records = {}
        for offered in request["existingRecords"]:
            actual = existing_records.get(offered["id"])
            _require(isinstance(actual, dict) and actual.get("id") == offered["id"],
                     DropReason.MISSING_DIARY_ENTRY)
            _require((actual.get("section"), actual.get("revision")) ==
                     (offered["section"], offered["revision"]), DropReason.REVISION)
            records[actual["id"]] = actual
        turns = {turn["turnId"]: turn for turn in request["acceptedTurns"]}
        places = {
            _place_key(place): place["displayName"]
            for record in records.values()
            for place in _objects({"place": record["place"], "details": record["details"]})
            if {"module", "locationId", "displayName"} <= place.keys()
        }
        places.update({
            _place_key(place): place["displayName"]
            for source in (*request["supportRefs"], *turns.values())
            if (place := source.get("place")) is not None
        })
        return cls(
            people={person["id"] for person in request["people"]},
            turns=turns,
            observations={
                (turn_id, obs["observationId"]): obs
                for turn_id, turn in turns.items()
                for obs in turn.get("observations", ())
            },
            support={_support_key(ref): ref for ref in request["supportRefs"]},
            records=records,
            offered_records={record["id"]: record for record in request["existingRecords"]},
            known_pairs={
                (record["section"], record["details"]["personId"])
                for record in existing_records.values()
                if record["section"] in {Section.ROMANCE, Section.PERSON_STORIES}
            },
            places=places,
            episode=request["recordedEpisode"],
            scene=request["sceneText"].encode("utf-8"),
            owner_id=request["companion"]["identity"]["id"],
        )

    def with_boundary_place(self, boundary, place):
        if place is None:
            return self
        _require(Draft202012Validator(_PLACE).is_valid(place), DropReason.SHAPE)
        coordinate = (boundary["module"], boundary["locationId"])
        _require(_place_key(place) == coordinate, DropReason.UNKNOWN_ID)
        view = copy.copy(self)
        view.places = {**self.places, coordinate: place["displayName"]}
        return view

    def observation(self, ref):
        return self.observations.get((ref.get("turnId"), ref.get("observationId")))


def _require(condition, reason):
    if not condition:
        raise DiaryContractError(reason)


def _existing_record(section, proposal, index):
    if proposal["op"] in NEW_OPERATIONS:
        _require("recordId" not in proposal and "priorRevision" not in proposal,
                 DropReason.SHAPE)
        return None
    _require("recordId" in proposal and "priorRevision" in proposal, DropReason.SHAPE)
    record = index.records.get(proposal["recordId"])
    _require(record is not None and record["section"] == section, DropReason.MISSING_DIARY_ENTRY)
    _require(record["revision"] == proposal["priorRevision"], DropReason.REVISION)
    return record


def _prior_turn_refs(record):
    if record is None:
        return set()
    data = {key: record[key] for key in (*_RECORD_FIELDS, "details")}
    return {_turn_key(value) for value in _objects(data) if "turnId" in value}


def _prune_optional_references(proposal, record, index, prior_turns):
    """Remove individually optional references before validating all remaining evidence."""
    removed = []
    details = proposal["details"]
    earlier = record["details"] if record is not None else {}
    for key in ("storyId", "keepsakeId"):
        if key not in details or details[key] == earlier.get(key):
            continue
        target = index.records.get(details[key])
        if target is None or target["section"] != _RECORD_ID_SECTIONS[key]:
            del details[key]
            removed.append((DropReason.OPTIONAL_LINK_DROPPED, f"details.{key}"))

    sources = []
    for offset, source in enumerate(proposal["sources"]):
        if (source["kind"] == "acceptedTurn" and source["turnId"] not in index.turns
                and _turn_key(source) not in prior_turns):
            removed.append((DropReason.OPTIONAL_CITATION_DROPPED, f"sources[{offset}]"))
        else:
            sources.append(source)
    proposal["sources"] = sources
    return removed


def _same_json_value(left, right):
    """Compare exact decoded values, including the types of JSON numbers."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            _same_json_value(value, right[key]) for key, value in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json_value(a, b) for a, b in zip(left, right))
    return left == right


def _detail_anchor(section, proposal, record, index):
    """Identify an opening or status link and its exact retained evidence."""
    if section == Section.ON_MIND:
        field = "openingSource"
    elif section == Section.OBLIGATIONS:
        field = "statusSource"
    else:
        return None, False
    details = proposal["details"]
    anchor = details[field]
    if record is None:
        return anchor, False
    prior = record["details"]
    offered = index.offered_records[record["id"]]["details"]
    retained = _same_json_value(anchor, prior.get(field)) and _same_json_value(anchor, offered.get(field))
    if section == Section.OBLIGATIONS:
        retained = retained and details["status"] == prior.get("status") == offered.get("status")
    return anchor, retained


def _check_references(section, proposal, record, index, prior_turns):
    anchor, retained_anchor = _detail_anchor(section, proposal, record, index)
    prior_support = set()
    prior_actors: dict[str, set[str]] = {}
    prior_roles = set()
    prior_links = set()
    if record is not None:
        prior_roles = {(role["id"], role["role"]) for role in record["people"]}
        for value in _objects({key: record[key] for key in _RECORD_FIELDS} |
                              {"details": record["details"]}):
            if value.get("kind") in SUPPORT_KINDS and "id" in value:
                prior_support.add(_support_key(value))
            for key in _ACTOR_ID_FIELDS & value.keys():
                prior_actors.setdefault(key, set()).add(value[key])
            for key in _ACTOR_LIST_FIELDS & value.keys():
                prior_actors.setdefault(key, set()).update(value[key])
            for key in _RECORD_ID_SECTIONS.keys() & value.keys():
                ids = value[key] if isinstance(value[key], list) else [value[key]]
                prior_links.update((key, entry_id) for entry_id in ids)
    for role in proposal["people"]:
        _require(role["id"] in index.people or (role["id"], role["role"]) in prior_roles,
                 DropReason.UNKNOWN_ID)
    for value in _objects(proposal):
        if value is anchor and retained_anchor:
            continue
        if {"module", "locationId", "displayName"} <= value.keys():
            _require(_place_key(value) in index.places, DropReason.UNKNOWN_ID)
        # Canonical fact actors can be outside the squeeze roster. Their exact
        # authority is the cited fact checked by _check_episode.
        if "factIndex" not in value:
            for key in _ACTOR_ID_FIELDS & value.keys():
                _require(value[key] in index.people or value[key] in prior_actors.get(key, ()),
                         DropReason.UNKNOWN_ID)
        for key in _ACTOR_LIST_FIELDS & value.keys():
            _require(set(value[key]) <= index.people.union(prior_actors.get(key, ())),
                     DropReason.UNKNOWN_ID)
        for key in _RECORD_ID_SECTIONS.keys() & value.keys():
            ids = value[key] if isinstance(value[key], list) else [value[key]]
            for entry_id in ids:
                if (key, entry_id) in prior_links:
                    continue
                entry = index.records.get(entry_id)
                section = _RECORD_ID_SECTIONS[key]
                _require(entry is not None and (section is None or entry["section"] == section),
                         DropReason.MISSING_DIARY_ENTRY)
        if value.get("kind") in SUPPORT_KINDS and "id" in value:
            key = _support_key(value)
            _require(key in index.support or (value is not anchor and key in prior_support),
                     DropReason.UNKNOWN_ID)
        if "turnId" in value and value.get("kind") != "diaryOnly":
            if value is not anchor and _turn_key(value) in prior_turns:
                continue
            turn = index.turns.get(value["turnId"])
            _require(turn is not None, DropReason.TURN_NOT_IN_SLICE)
            if "observationId" in value:
                _require(index.observation(value) is not None, DropReason.UNKNOWN_ID)
            if "literalSpan" in value:
                span = value["literalSpan"]
                _require(_span_is_valid(span, index.scene) and _within_turn(span, turn),
                         DropReason.SHAPE)
    current_turns = {
        source["turnId"] for source in proposal["sources"]
        if source["kind"] == "acceptedTurn" and source["turnId"] in index.turns
    }
    _require(bool(current_turns), DropReason.TURN_NOT_IN_SLICE)
    if proposal["basis"]["kind"] == "diaryOnly":
        _require(proposal["basis"]["turnId"] in current_turns, DropReason.TURN_NOT_IN_SLICE)


def _check_episode(proposal, index):
    # A diary-only basis makes no claim against a ledger row. Free-text
    # contradictions cannot be decided here in either reading mode.
    basis = proposal["basis"]
    if basis["kind"] != "episode":
        return
    episode = index.episode
    _require(episode is not None and basis["episodeId"] == episode["episodeId"],
             DropReason.UNKNOWN_ID)
    for claim in basis["factClaims"]:
        fact_index = claim["factIndex"]
        _require(type(fact_index) is int, DropReason.SHAPE)
        _require(fact_index < len(episode["salientFacts"]), DropReason.UNKNOWN_ID)
        fact = episode["salientFacts"][fact_index]
        _require(claim["kind"] == fact["kind"] and
                 claim["subjectId"] == fact["subject"].get("id"), DropReason.CANONICAL_CONFLICT)
        if "objectId" in claim:
            _require(claim["objectId"] == fact.get("object", {}).get("id"),
                     DropReason.CANONICAL_CONFLICT)
    place = proposal["place"]
    if place is not None:
        _require(_place_key(place) == (episode["module"], episode["locationId"]),
                 DropReason.CANONICAL_CONFLICT)


def _check_outcome(proposal, record, index):
    details = proposal["details"]
    ref = details.get("chosenOutcomeRef") or details.get("outcomeRef")
    if ref is None and "outcomeCode" not in details:
        return
    if ref is not None and ref["kind"] != "committedOutcome" and "chosenOutcomeRef" not in details:
        _require("outcomeCode" not in details, DropReason.CANONICAL_CONFLICT)
        return
    _require(ref is not None and ref["kind"] == "committedOutcome", DropReason.CANONICAL_CONFLICT)
    outcome = index.support.get(_support_key(ref))
    if outcome is None and record is not None:
        prior = record["details"]
        prior_ref = prior.get("chosenOutcomeRef") or prior.get("outcomeRef")
        if (prior_ref is not None and prior_ref["kind"] == "committedOutcome"
                and _support_key(prior_ref) == _support_key(ref)
                and details.get("outcomeCode") == prior.get("outcomeCode")):
            return
    _require(outcome is not None, DropReason.UNKNOWN_ID)
    if "outcomeCode" in details:
        _require(details["outcomeCode"] == outcome["outcomeCode"], DropReason.CANONICAL_CONFLICT)
    if outcome["place"] is not None and proposal["place"] is not None:
        _require(_place_key(outcome["place"]) == _place_key(proposal["place"]),
                 DropReason.CANONICAL_CONFLICT)


def _participants(obs):
    return {obs["actorId"], *obs["recipientIds"], *obs["witnessIds"]}


def _retained_detail_objects(details, earlier):
    """Preserve an unchanged field or list item in its original typed role."""
    for key, value in details.items():
        prior = earlier.get(key)
        if isinstance(value, dict) and value == prior:
            yield from _objects(value)
        if isinstance(value, list) and isinstance(prior, list):
            for item in value:
                if isinstance(item, dict) and item in prior:
                    yield from _objects(item)


def _check_observations(section, proposal, record, index):
    observations = [
        index.observation(ref) for ref in proposal["sources"] if ref["kind"] == "acceptedTurn"
    ]
    available = [obs for obs in observations if obs is not None]
    witnessed = [obs for obs in available if index.owner_id in _participants(obs)]
    _require(bool(witnessed), DropReason.OBSERVATION)
    place = proposal["place"]
    if place is not None:
        _require(any(
            ref["kind"] == "acceptedTurn" and index.observation(ref) in witnessed
            and _place_key(index.turns[ref["turnId"]]["place"]) == _place_key(place)
            for ref in proposal["sources"]
        ), DropReason.OBSERVATION)
    participants = set().union(*(_participants(obs) for obs in witnessed))
    prior_roles = {(row["id"], row["role"]) for row in record["people"]} if record else set()
    for role in proposal["people"]:
        person, kind = role["id"], role["role"]
        if person not in participants and (person, kind) in prior_roles:
            continue
        _require(person in participants, DropReason.OBSERVATION)
        if kind == Role.OWNER:
            _require(person == index.owner_id, DropReason.OBSERVATION)
        elif kind in {Role.ACTOR, Role.SPEAKER, Role.ORIGINATOR}:
            _require(any(obs["actorId"] == person for obs in witnessed), DropReason.OBSERVATION)
        elif kind in {Role.ADDRESSEE, Role.RECIPIENT, Role.LISTENER}:
            _require(any(person in obs["recipientIds"] for obs in witnessed),
                     DropReason.OBSERVATION)
        elif kind == Role.WITNESS:
            _require(any(person in obs["witnessIds"] for obs in witnessed),
                     DropReason.OBSERVATION)
        elif kind == Role.SUBJECT:
            _require(any(obs.get("subjectId", obs["actorId"]) == person for obs in witnessed),
                     DropReason.OBSERVATION)
    allowed = set(proposal["visibility"]["knownByIds"])
    prior_viewers = set(record["visibility"]["knownByIds"]) if record else set()
    new_viewers = allowed - prior_viewers
    _require(index.owner_id in allowed and new_viewers <= participants, DropReason.OBSERVATION)
    if section != Section.CONFIDENCES:
        _require(any(new_viewers <= _participants(obs) for obs in witnessed),
                 DropReason.OBSERVATION)
    retained = list(_retained_detail_objects(proposal["details"], record["details"] if record else {}))
    for scoped in _objects(proposal["details"]):
        if "visibility" not in scoped:
            continue
        scope = scoped["visibility"]
        viewers = set(scope["knownByIds"])
        _require(index.owner_id in viewers and viewers <= allowed, DropReason.OBSERVATION)
        if proposal["visibility"]["mode"] == "private":
            _require(scope["mode"] == "private", DropReason.OBSERVATION)
        if any(scoped is prior for prior in retained):
            continue
        witnesses = [
            index.observation(ref) for ref in scoped["sources"] if ref["kind"] == "acceptedTurn"
        ]
        _require(any(obs is not None and viewers <= _participants(obs) for obs in witnesses),
                 DropReason.OBSERVATION)
    unsaid = proposal["details"].get("unsaid")
    if unsaid is not None:
        scope = unsaid["visibility"]
        _require(scope["mode"] == "private" and scope["knownByIds"] == [index.owner_id],
                 DropReason.OBSERVATION)
    return witnessed


def _check_required_details(section, details):
    if section == Section.SHARED_WORDS and details["state"] == "retired":
        _require("retiredSource" in details, DropReason.SHAPE)
    elif section == Section.ROMANCE and details["stage"] == "over":
        _require("endingRef" in details, DropReason.SHAPE)
    elif section == Section.PERSONAL_KNOWLEDGE and details["basisOfKnowledge"] == "told":
        _require("statedById" in details, DropReason.SHAPE)
    elif section == Section.ON_MIND and details["stage"] != "open":
        _require("resolutionSource" in details, DropReason.SHAPE)


def _require_observation(index, ref, kind):
    obs = index.observation(ref)
    _require(obs is not None and obs["kind"] == kind, DropReason.OBSERVATION)
    _require(index.owner_id in _participants(obs), DropReason.OBSERVATION)
    return obs


def _disclosure_key(value):
    return value["speakerId"], frozenset(value["recipientIds"]), _turn_key(value["source"])


def _check_typed_state(section, proposal, record):
    """Enforce identity and state transitions independently of observation proof."""
    details = proposal["details"]
    old = record["details"] if record is not None else {}
    op = proposal["op"]
    if section == Section.IDENTITY_VOICE:
        _require((details["state"] == "superseded") == (op == "supersede"), DropReason.STATE)
        if old:
            _require(old["state"] == "active" and old["kind"] == details["kind"], DropReason.STATE)
    elif section == Section.SHARED_WORDS:
        _require((details["state"] == "retired") == (op == "retire"), DropReason.STATE)
        if old:
            _require(old["state"] == "active" and all(
                details.get(key) == old.get(key)
                for key in ("kind", "speakerId", "addresseeId", "originatorId")
            ) and _turn_key(details["literalRef"]) == _turn_key(old["literalRef"])
                and _turn_key(details["firstSource"]) == _turn_key(old["firstSource"]),
                DropReason.STATE)
    elif section in {Section.ROMANCE, Section.PERSON_STORIES, Section.PERSONAL_KNOWLEDGE}:
        if old:
            _require(details["personId"] == old["personId"], DropReason.STATE)
    elif section == Section.OBLIGATIONS:
        if old:
            _require(old["status"] in {"open", details["status"]} and all(
                old[key] == details[key] for key in ("kind", "owedById", "owedToId")
            ), DropReason.STATE)
    elif section == Section.CONFIDENCES:
        _require(proposal["visibility"]["mode"] == "private", DropReason.STATE)
        if old:
            _require(all(old[key] == details[key] for key in ("subjectId", "originatorId"))
                     and _turn_key(old["contentRef"]) == _turn_key(details["contentRef"]),
                     DropReason.STATE)
            prior = {_disclosure_key(value) for value in old["disclosures"]}
            proposed = {_disclosure_key(value) for value in details["disclosures"]}
            _require(prior <= proposed and (op == "disclose") == bool(proposed - prior),
                     DropReason.STATE)
    elif section == Section.DISAGREEMENTS:
        if op == "settle":
            _require(old["state"] == "open" and details["state"] == "settled", DropReason.STATE)
        elif old:
            allowed = {old["state"], "historical"} if old["state"] != "open" else {"open"}
            _require(details["state"] in allowed, DropReason.STATE)
    elif section == Section.GOALS_FEARS_CHANGES and old:
        _require(old["kind"] == details["kind"], DropReason.STATE)
        if old["kind"] == "goal" and old["status"] in {"completed", "abandoned"}:
            _require(old["status"] == details["status"], DropReason.STATE)
    elif section == Section.ON_MIND:
        expected = {"open": "open", "update": "open", "say": "said", "settle": "settled"}[op]
        _require(details["stage"] == expected, DropReason.STATE)
        if old:
            _require(old["stage"] == "open" or (old["stage"] == "said" and op == "settle"),
                     DropReason.STATE)
            _require(old["kind"] == details["kind"] and
                     _same_json_value(old["openingSource"], details["openingSource"]),
                     DropReason.STATE)


def _check_confidence_observations(proposal, old, index):
    details = proposal["details"]
    known = {details["originatorId"]}
    prior = {_disclosure_key(value) for value in old.get("disclosures", [])}
    for entry in details["disclosures"]:
        if _disclosure_key(entry) not in prior:
            obs = _require_observation(index, entry["source"], "disclosure")
            _require(entry["speakerId"] == obs["actorId"]
                     and set(entry["recipientIds"]) == set(obs["recipientIds"]),
                     DropReason.OBSERVATION)
        known.update((entry["speakerId"], *entry["recipientIds"]))
    _require(set(proposal["visibility"]["knownByIds"]) <= known, DropReason.OBSERVATION)


def _check_obligation_observations(details, index, observations):
    kind = {"open": "obligationMade", "kept": "obligationKept",
            "broken": "obligationBroken"}[details["status"]]
    source = details["statusSource"]
    if source["kind"] == "acceptedTurn":
        proof = [_require_observation(index, source, kind)]
    else:
        outcome = index.support.get(_support_key(source))
        _require(source["kind"] == "committedOutcome" and outcome is not None and
                 {details["owedById"], details["owedToId"]} <= set(outcome["actorIds"]),
                 DropReason.OBSERVATION)
        proof = [obs for obs in observations if obs["kind"] == kind]
    _require(any(obs["actorId"] == details["owedById"] and
                 details["owedToId"] in obs["recipientIds"] for obs in proof),
             DropReason.OBSERVATION)


def _check_state_observations(section, proposal, record, index, observations):
    details = proposal["details"]
    old = record["details"] if record is not None else {}
    op = proposal["op"]
    if section == Section.SHARED_WORDS:
        kind = "sharedWordRetired" if op == "retire" else "sharedWordUsed"
        ref = details["retiredSource"] if op == "retire" else details["latestSource"]
        obs = _require_observation(index, ref, kind)
        directed = details["addresseeId"] in obs["recipientIds"]
        about = op == "retire" and details["addresseeId"] == obs.get("subjectId")
        _require(obs["actorId"] == details["speakerId"] and (directed or about),
                 DropReason.OBSERVATION)
    elif section == Section.ROMANCE and details["stage"] != old.get("stage", "unknown"):
        _require(any(obs["kind"] == "relationshipChanged" and
                     obs.get("state") == details["stage"] and
                     (obs.get("subjectId") == details["personId"] or
                      details["personId"] in obs["recipientIds"]) for obs in observations),
                 DropReason.OBSERVATION)
    elif section == Section.PERSONAL_KNOWLEDGE:
        _require(any(obs["kind"] == details["basisOfKnowledge"] and
                     obs.get("subjectId") == details["personId"] and
                     ("statedById" not in details or obs["actorId"] == details["statedById"])
                     for obs in observations), DropReason.OBSERVATION)
    elif section == Section.OBLIGATIONS and details["status"] != old.get("status"):
        _check_obligation_observations(details, index, observations)
    elif section == Section.CONFIDENCES:
        _check_confidence_observations(proposal, old, index)
    elif section == Section.DISAGREEMENTS and op == "settle":
        _require(any(obs["kind"] in {"choice", "stance"} and obs.get("state") == "settled"
                     for obs in observations), DropReason.OBSERVATION)
    elif section == Section.GOALS_FEARS_CHANGES and details["kind"] == "goal":
        if details["status"] != old.get("status", "active"):
            _require(any(obs["kind"] == "goalChanged" and obs.get("state") == details["status"]
                         for obs in observations), DropReason.OBSERVATION)
    elif section == Section.ON_MIND and op in {"say", "settle"}:
        _require_observation(index, details["resolutionSource"],
                             "concernSaid" if op == "say" else "concernSettled")


def _copied_text(section, proposal, record, index, *, strict):
    if section == Section.SHARED_WORDS:
        key, ref_key, kind = "literal", "literalRef", "sharedWordUsed"
    elif section == Section.CONFIDENCES:
        key, ref_key, kind = "content", "contentRef", "disclosure"
    else:
        return {}
    ref = proposal["details"][ref_key]
    if record is not None and _turn_key(record["details"][ref_key]) == _turn_key(ref):
        prior = record.get("copiedText", {})
        if key in prior:
            return {key: prior[key]}
    obs = index.observation(ref)
    if strict:
        obs = _require_observation(index, ref, kind)
        span = obs.get("literalSpan")
        _require(span is not None, DropReason.OBSERVATION)
        if "literalSpan" in ref:
            _require(ref["literalSpan"] == span, DropReason.OBSERVATION)
        if section == Section.SHARED_WORDS:
            details = proposal["details"]
            _require(obs["actorId"] == details["speakerId"] and
                     details["addresseeId"] in obs["recipientIds"], DropReason.OBSERVATION)
        else:
            _require(obs["actorId"] == proposal["details"]["originatorId"],
                     DropReason.OBSERVATION)
    else:
        span = obs.get("literalSpan", ref.get("literalSpan")) if obs else ref.get("literalSpan")
    if span is None:
        if not strict and key == "literal" and proposal["details"].get("literal"):
            return {key: proposal["details"]["literal"]}
        return {}
    return {key: index.scene[span["startByte"]:span["endByte"]].decode("utf-8")}


def operation_reading_mode(batch_mode, section, record):
    if batch_mode != ReadingMode.CAPTURE_GATE:
        return batch_mode
    if section == Section.CONFIDENCES or (
        record is not None and record["reading"]["mode"] == ReadingMode.OBSERVATION_BOUND
    ):
        return ReadingMode.OBSERVATION_BOUND
    return ReadingMode.CAPTURE_GATE


def validate_capture_gate_record(section, record, owner_id):
    _require(section != Section.CONFIDENCES, DropReason.OBSERVATION)
    scope = {"mode": "private", "knownByIds": [owner_id]}
    _require(record["visibility"] == scope, DropReason.INVALID_AUDIENCE)
    _require(bool(record["personalLine"].strip()), DropReason.SHAPE)
    for person in record["people"]:
        if person["role"] == Role.OWNER:
            _require(person["id"] == owner_id, DropReason.OWNER)
    for value in _objects(record["details"]):
        if "visibility" in value:
            _require(value["visibility"] == scope, DropReason.INVALID_AUDIENCE)


def _locate_capture_literal(proposal, record, index):
    details = proposal["details"]
    ref = details["literalRef"]
    if (record is not None and record.get("copiedText", {}).get("literal")
            and _turn_key(record["details"]["literalRef"]) == _turn_key(ref)):
        return
    if "literalSpan" in ref or "observationId" in ref:
        return
    literal = details.get("literal")
    _require(isinstance(literal, str) and bool(literal), DropReason.SHAPE)
    try:
        needle = literal.encode("utf-8")
    except UnicodeEncodeError:
        raise DiaryContractError(DropReason.SHAPE) from None
    turn = index.turns.get(ref["turnId"])
    _require(turn is not None, DropReason.TURN_NOT_IN_SLICE)
    hits = set()
    for span in turn["spans"]:
        start, end = span["startByte"], span["endByte"]
        offset = index.scene.find(needle, start, end)
        while offset >= 0:
            hits.add(offset)
            _require(len(hits) == 1, DropReason.SHAPE)
            offset = index.scene.find(needle, offset + 1, end)
    _require(len(hits) == 1, DropReason.SHAPE)
    start = hits.pop()
    ref["literalSpan"] = {"startByte": start, "endByte": start + len(needle)}


def _check_capture_literal(proposal, record, index):
    ref = proposal["details"]["literalRef"]
    if (record is not None
            and record["reading"]["mode"] in {
                ReadingMode.OBSERVATION_BOUND, ReadingMode.CAPTURE_GATE,
            }
            and _turn_key(record["details"]["literalRef"]) == _turn_key(ref)
            and record.get("copiedText", {}).get("literal")):
        _require(proposal["details"].get("literal", record["copiedText"]["literal"])
                 == record["copiedText"]["literal"], DropReason.SHAPE)
        return
    observation = index.observation(ref)
    span = (observation.get("literalSpan", ref.get("literalSpan"))
            if observation else ref.get("literalSpan"))
    turn = index.turns.get(ref["turnId"])
    _require(span is not None and turn is not None, DropReason.OBSERVATION)
    _require(_span_is_valid(span, index.scene) and _within_turn(span, turn), DropReason.SHAPE)


def validate_writer_response(
    request: WriterRequest, response: Any, *, reading_mode: ReadingMode,
    publication_epoch: str | None = None,
    existing_records: Mapping[str, dict[str, Any]] | None = None,
    attempt: DiaryAttemptToken | None = None,
    boundary_place: Mapping[str, str] | None = None,
) -> tuple[AcceptedOperations | None, list[DroppedOperation]]:
    """Validate against host records and report omitted operations or optional fields."""
    if not isinstance(reading_mode, ReadingMode):
        raise DiaryContractError(DropReason.SHAPE)
    if publication_epoch is not None and (
        not isinstance(publication_epoch, str) or not publication_epoch
    ):
        raise DiaryContractError(DropReason.RECEIPT)
    validate_writer_request(request)
    boundary = request["boundary"]
    owner = request["companion"]["identity"]["id"]
    if attempt is not None and (not isinstance(attempt, DiaryAttemptToken) or
                                (attempt.receipt_id, attempt.owner_id) !=
                                (boundary["receiptId"], owner)):
        return None, [DroppedOperation(DropReason.RECEIPT)]

    def batch(operations, failure=None):
        episode = request["recordedEpisode"]
        sections = {}
        for operation in operations:
            sections.setdefault(operation.section.value, []).append(operation.proposal)
        replay = None if failure is not None else {"diaryUpdates": {
            "receiptId": boundary["receiptId"], "ownerId": owner,
            "baseDiaryRevision": request["baseDiaryRevision"], "sectionUpdates": sections,
        }}
        evidence = json.dumps({"request": request, "response": replay}, ensure_ascii=True,
                              allow_nan=False, separators=(",", ":")).encode("ascii")
        return AcceptedOperations(
            boundary=copy.deepcopy(boundary), owner_id=owner,
            base_revision=request["baseDiaryRevision"], reading_mode=reading_mode,
            episode_version=episode["versionRef"] if episode is not None else None,
            operations=tuple(operations), publication_epoch=publication_epoch,
            attempt=attempt, failure=failure, validation_input=evidence,
        )

    def invalid_reply(reason):
        failed = batch((), AttemptFailure.INVALID_REPLY) if attempt is not None else None
        return failed, [DroppedOperation(reason)]

    if not _ENVELOPE_VALIDATOR.is_valid(response):
        return invalid_reply(DropReason.SHAPE)
    updates = response["diaryUpdates"]
    if updates["receiptId"] != boundary["receiptId"]:
        return invalid_reply(DropReason.RECEIPT)
    if updates["ownerId"] != owner:
        return invalid_reply(DropReason.OWNER)
    if updates["baseDiaryRevision"] != request["baseDiaryRevision"]:
        return invalid_reply(DropReason.REVISION)

    if existing_records is not None and not isinstance(existing_records, Mapping):
        raise DiaryContractError(DropReason.SHAPE)
    native_index = _RequestIndex.from_request(request, existing_records or {})
    capture_index = None
    accepted = []
    dropped = []
    revised_ids = set()
    sections = updates["sectionUpdates"]
    for key in sections:
        if key not in SECTION_KEYS:
            dropped.append(DroppedOperation(DropReason.UNKNOWN_SECTION, key))
    for section in Section:
        if section.value not in sections:
            continue
        proposals = sections[section.value]
        if not isinstance(proposals, list):
            dropped.append(DroppedOperation(DropReason.SHAPE, section.value))
            continue
        for offset, proposal in enumerate(proposals):
            try:
                _require(isinstance(proposal, dict) and isinstance(proposal.get("op"), str),
                         DropReason.SHAPE)
                _require(proposal["op"] in OPERATIONS[section], DropReason.UNKNOWN_OPERATION)
                _require(_OPERATION_VALIDATORS[section].is_valid(proposal), DropReason.SHAPE)
                record = _existing_record(section, proposal, native_index)
                mode = operation_reading_mode(reading_mode, section, record)
                strict = mode == ReadingMode.OBSERVATION_BOUND
                if reading_mode == ReadingMode.CAPTURE_GATE and record is not None:
                    _require(record["reading"]["mode"] != ReadingMode.WRITER_READING_UNVERIFIED,
                             DropReason.OBSERVATION)
                _require(record is None or record["id"] not in revised_ids, DropReason.REVISION)
                index = native_index
                if mode == ReadingMode.CAPTURE_GATE:
                    if capture_index is None:
                        capture_index = native_index.with_boundary_place(boundary, boundary_place)
                    index = capture_index
                proposal = copy.deepcopy(proposal)
                if mode == ReadingMode.CAPTURE_GATE and proposal["visibility"]["mode"] == "shared":
                    for value in (proposal, *_objects(proposal["details"])):
                        if "visibility" in value:
                            value["visibility"] = {"mode": "private", "knownByIds": [index.owner_id]}
                _require(index.owner_id in proposal["visibility"]["knownByIds"], DropReason.INVALID_AUDIENCE)
                prior_turns = _prior_turn_refs(record)
                removed = _prune_optional_references(proposal, record, index, prior_turns)
                _check_required_details(section, proposal["details"])
                if mode == ReadingMode.CAPTURE_GATE and section == Section.SHARED_WORDS:
                    _locate_capture_literal(proposal, record, index)
                _check_references(section, proposal, record, index, prior_turns)
                _check_episode(proposal, index)
                _check_outcome(proposal, record, index)
                _check_typed_state(section, proposal, record)
                pair = None
                if record is None and section in {Section.ROMANCE, Section.PERSON_STORIES}:
                    pair = (section, proposal["details"]["personId"])
                    _require(pair not in index.known_pairs, DropReason.STATE)
                if mode == ReadingMode.CAPTURE_GATE:
                    validate_capture_gate_record(section, proposal, index.owner_id)
                    if section == Section.SHARED_WORDS:
                        _check_capture_literal(proposal, record, index)
                if strict:
                    if record is not None:
                        _require(record.get("reading", {}).get("mode") !=
                                 ReadingMode.WRITER_READING_UNVERIFIED, DropReason.OBSERVATION)
                    observations = _check_observations(section, proposal, record, index)
                    _check_state_observations(section, proposal, record, index, observations)
                copied = _copied_text(section, proposal, record, index, strict=strict)
                if section == Section.SHARED_WORDS and proposal["details"]["kind"] in {
                    "nickname", "petName", "title",
                }:
                    _require(bool(copied.get("literal")), DropReason.SHAPE)
            except DiaryContractError as exc:
                dropped.append(DroppedOperation(exc.reason, section.value, offset))
                continue
            if record is not None:
                revised_ids.add(record["id"])
            if pair is not None:
                index.known_pairs.add(pair)
            if section == Section.SHARED_WORDS:
                proposal["details"].pop("literal", None)
            for value in _objects(proposal):
                if {"module", "locationId", "displayName"} <= value.keys():
                    value["displayName"] = index.places[_place_key(value)]
            accepted.append(AcceptedOperation(section, proposal, copied))
            dropped.extend(DroppedOperation(reason, section.value, offset, field) for reason, field in removed)

    if dropped and not accepted:
        failed = batch((), AttemptFailure.ALL_DROPPED) if attempt is not None else None
        return failed, dropped
    return batch(accepted), dropped
