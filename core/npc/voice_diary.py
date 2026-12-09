"""Pure helpers for the disconnected T105 diary reader."""

from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass, field
from json import dumps
from string import Formatter
from typing import Callable, Literal, Mapping

DiaryPage = dict[str, list[dict]]
_SUPPORT_KINDS = frozenset({
    "relationshipEvidence", "committedOutcome", "authoredProfile", "lifecycleReceipt", "item",
})
_VISIBLE_LINK_FIELDS = (
    "activeChangeIds", "sharedWordIds", "habitIds", "obligationIds", "linkedRecordIds",
    "voicePatternIds", "keepsakeId", "storyId", "supersedesId",
)
_C5_FIELDS = frozenset({"name", "identity", "player", "situation", "how_you_remember"})


@dataclass(frozen=True, eq=False)
class VoiceDiaryBinding:
    owner_id: str
    read_id: str
    beat_id: str


@dataclass(frozen=True)
class _SourceRef:
    kind: str
    source_id: str
    span: tuple[int, int] | None = None
    observation_id: str | None = None


@dataclass(frozen=True)
class _RowProvenance:
    linked_record_ids: frozenset[str]
    sources: frozenset[_SourceRef]
    complete: bool


@dataclass(frozen=True, init=False, eq=False)
class VoiceDiaryRead:
    """Own a native read and its host's attestation of complete ancestry.

    A host can attest only when it knows no rewind or fallback erased
    ancestry needed for withholding. The returned document alone may
    contain a well-formed prefix even after a rewind.
    """

    binding: VoiceDiaryBinding
    _snapshot: object = field(repr=False)
    _history_complete: bool

    def __init__(self, snapshot, *, owner_id: str, read_id: str, beat_id: str,
                 history_complete: bool = False):
        object.__setattr__(self, "binding", VoiceDiaryBinding(owner_id, read_id, beat_id))
        object.__setattr__(self, "_snapshot", deepcopy(snapshot))
        object.__setattr__(self, "_history_complete", history_complete is True)


@dataclass(frozen=True)
class VoiceDiaryPresence:
    binding: VoiceDiaryBinding
    person_ids: tuple[str, ...]
    complete: bool = False


@dataclass(frozen=True)
class _VoiceDiaryPreparation:
    """Final detached output for both message columns."""

    binding: VoiceDiaryBinding
    page_json: bytes
    c5: bytes | None


def _text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _ids(values) -> frozenset[str] | None:
    if isinstance(values, (list, tuple, set, frozenset)) and all(_text(value) for value in values):
        return frozenset(values)
    return None


def _matches(expected, *bindings) -> bool:
    return (isinstance(expected, VoiceDiaryBinding)
            and all(_text(value) for value in (expected.owner_id, expected.read_id, expected.beat_id))
            and all(binding is expected for binding in bindings))


def _confidence_stub(row, owner_id, known, display_names):
    stub = {
        "id": row["id"], "section": row["section"], "counterpartId": None, "speakableNow": False,
    }
    if display_names is None:
        return stub
    routes = row["details"].get("disclosures", ())
    if not isinstance(routes, (list, tuple)):
        return stub
    counterparts = set()
    for route in routes:
        if not isinstance(route, dict):
            return stub
        speaker = route.get("speakerId")
        recipients = _ids(route.get("recipientIds"))
        if not _text(speaker) or recipients is None:
            return stub
        if speaker == owner_id:
            counterparts.update(recipients - {owner_id})
        elif owner_id in recipients:
            counterparts.add(speaker)
    if len(counterparts) == 1:
        person_id = next(iter(counterparts))
        if person_id in known and _text(display_names.get(person_id)):
            stub["counterpartId"] = person_id
    return stub


def _turn_ref(node):
    turn_id = node.get("turnId")
    observation_id = node.get("observationId")
    span = node.get("literalSpan")
    if not _text(turn_id) or ("observationId" in node and not _text(observation_id)):
        return None
    if "literalSpan" not in node:
        return _SourceRef("turn", turn_id, observation_id=observation_id)
    if not isinstance(span, dict):
        return None
    start, end = span.get("startByte"), span.get("endByte")
    if type(start) is not int or type(end) is not int or not 0 <= start < end:
        return None
    return _SourceRef("turn", turn_id, (start, end), observation_id)


def _references(row):
    """Collect typed references on any level of an original or visible row."""
    sources, links = set(), set()
    complete = True
    pending = [row]
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            pending.extend(node)
        if not isinstance(node, dict):
            continue
        for field, kind in (("receiptId", "receipt"), ("episodeId", "episode"),
                            ("sourceEpisodeId", "episode"), ("sourceTurnId", "turn")):
            if field not in node:
                continue
            if _text(node[field]):
                sources.add(_SourceRef(kind, node[field]))
            else:
                complete = False
        kind = node.get("kind")
        if "turnId" in node or kind == "acceptedTurn" or "literalSpan" in node or "observationId" in node:
            ref = _turn_ref(node)
            if ref is None:
                complete = False
            else:
                sources.add(ref)
        if _text(kind) and kind in _SUPPORT_KINDS:
            if _text(node.get("id")):
                sources.add(_SourceRef(kind, node["id"]))
            else:
                complete = False
        for field in _VISIBLE_LINK_FIELDS:
            if field in node:
                value = node[field]
                ids = _ids((value,) if isinstance(value, str) else value)
                if ids is None:
                    complete = False
                else:
                    links.update(ids)
        pending.extend(node.values())
    return _RowProvenance(frozenset(links), frozenset(sources), complete)


def _copies_agree(projected, original):
    details, stored = projected.get("details"), original.get("details")
    copied = original.get("copiedText", {})
    if not all(isinstance(value, dict) for value in (details, stored, copied)):
        return False
    for text, ref in (("literal", "literalRef"), ("content", "contentRef")):
        if text in copied or text in details:
            if not isinstance(stored.get(ref), dict) or _turn_ref(stored[ref]) is None:
                return False
            if text in details and (text not in copied or details[text] != copied[text]):
                return False
    line = original.get("personalLine")
    return isinstance(line, str) and projected.get("personalLine") == line


def _stored_provenance(row):
    """Separate current citation membership from all-revision withholding."""
    history = row.get("history")
    if (not isinstance(history, list) or type(row.get("revision")) is not int
            or row["revision"] != len(history) + 1):
        return None

    current = _references({key: value for key, value in row.items() if key != "history"})
    links, sources = set(current.linked_record_ids), set(current.sources)
    for number, revision in enumerate(history, start=1):
        if (not isinstance(revision, dict) or revision.get("id") != row["id"]
                or revision.get("section") != row["section"] or "history" in revision
                or type(revision.get("revision")) is not int or revision["revision"] != number
                or not _text(revision.get("receiptId")) or not _copies_agree(revision, revision)):
            return None
        prior = _references(revision)
        if not prior.complete:
            return None
        links.update(prior.linked_record_ids)
        sources.update(prior.sources)
    return current, _RowProvenance(frozenset(links), frozenset(sources), current.complete)


def _withheld_closure(provenance, seeds, originals):
    dependents = defaultdict(list)
    by_turn = defaultdict(list)
    confidence_turns = {}
    for record_id, proof in provenance.items():
        for linked_id in proof.linked_record_ids:
            dependents[linked_id].append(record_id)
        section = originals[record_id]["section"]
        if section == "identityVoice":
            continue
        turns = {source.source_id for source in proof.sources if source.kind == "turn"}
        if section == "confidences":
            confidence_turns[record_id] = turns
        for turn_id in turns:
            by_turn[turn_id].append(record_id)

    # A missing link target supplies no proof that the dependent can be shown.
    pending = list(seeds | (dependents.keys() - provenance.keys()))
    hidden = set()
    while pending:
        record_id = pending.pop()
        if record_id in hidden:
            continue
        hidden.add(record_id)
        pending.extend(dependents.pop(record_id, ()))
        # Only a withheld confidence can spread withholding through a shared turn.
        for turn_id in confidence_turns.get(record_id, ()):
            pending.extend(by_turn.pop(turn_id, ()))
    return hidden


def _original_rows(snapshot, owner_id):
    document = getattr(getattr(snapshot, "diaries", None), "document", None)
    if not isinstance(document, Mapping) or not isinstance(document.get("diaries"), Mapping):
        return None
    diary = document["diaries"].get(owner_id)
    if not isinstance(diary, Mapping) or not isinstance(diary.get("sections"), Mapping):
        return None
    originals = {}
    for section, rows in diary["sections"].items():
        if not isinstance(rows, Mapping):
            return None
        for record_id, row in rows.items():
            if (not _text(record_id) or not isinstance(row, dict) or record_id in originals
                    or row.get("id") != record_id or row.get("section") != section):
                return None
            originals[record_id] = row
    return originals


def _project_voice_page(read, expected, build_native_page, fitting_record_ids, presence) -> DiaryPage | None:
    owner_id = expected.owner_id
    originals = _original_rows(read._snapshot, owner_id)
    if originals is None:
        return None
    active_proofs, provenance = {}, {}
    for record_id, row in originals.items():
        proof = _stored_provenance(row)
        if proof is None:
            # A missing revision can hide shared-source edges outside this row.
            return None
        active_proofs[record_id], provenance[record_id] = proof

    listeners = None
    present = frozenset()
    if isinstance(presence, VoiceDiaryPresence) and presence.binding is expected:
        present = _ids(presence.person_ids) or frozenset()
    if (isinstance(presence, VoiceDiaryPresence) and presence.complete is True
            and owner_id in present):
        listeners = present
    display_names = getattr(read._snapshot, "display_names", None)
    if not isinstance(display_names, Mapping):
        return None
    snapshot = deepcopy(read._snapshot)
    page, _ = build_native_page(
        snapshot, owner_id=owner_id, context=snapshot.context,
        present_person_ids=tuple(present | {owner_id}), fitting_record_ids=fitting_record_ids,
    )
    if not isinstance(page, dict):
        return None
    visible_ids = set()
    withheld_ids = set()
    stubs = {}
    for section, rows in page.items():
        if not isinstance(rows, list):
            return None
        for row in rows:
            if not isinstance(row, dict):
                return None
            record_id = row.get("id")
            if not _text(record_id) or record_id in visible_ids or record_id not in originals:
                return None
            visible_ids.add(record_id)
            original = originals[record_id]
            active = active_proofs[record_id]
            visible = _references(row)
            if (original["section"] != section or row.get("section") != section
                    or "history" in row or not _text(original.get("receiptId"))
                    or not active.complete or not visible.complete
                    or not visible.sources <= active.sources
                    or not visible.linked_record_ids <= active.linked_record_ids
                    or not _copies_agree(row, original)):
                withheld_ids.add(record_id)
                continue
            scope = row.get("visibility")
            known = _ids(scope.get("knownByIds")) if isinstance(scope, dict) else None
            if known is None or owner_id not in known:
                withheld_ids.add(record_id)
                continue
            if section == "confidences":
                if listeners is None or not listeners <= known:
                    withheld_ids.add(record_id)
                    stubs[record_id] = _confidence_stub(row, owner_id, known, display_names)
                # Native disclosure authority certifies only the current revision.
                if original["history"]:
                    withheld_ids.add(record_id)

    hidden = _withheld_closure(provenance, withheld_ids | (provenance.keys() - visible_ids), originals)
    result = {}
    for section, rows in page.items():
        projected = []
        for row in rows:
            record_id = row["id"]
            if record_id in hidden:
                if record_id in stubs:
                    projected.append(stubs[record_id])
                continue
            entry = deepcopy(row)
            entry.pop("speakableNow", None)
            projected.append(entry)
        result[section] = projected
    return result


@dataclass(frozen=True)
class VoiceDiaryIntent:
    binding: VoiceDiaryBinding
    packet: dict


@dataclass(frozen=True)
class C5FocalInputs:
    binding: VoiceDiaryBinding
    player_id: str
    race: str
    character_class: str
    module: str
    location_id: str
    location_name: str
    situation: str
    article: Literal["a", "an"] = "a"


def _focal_values(intent, expected, focal):
    if (not isinstance(intent, VoiceDiaryIntent) or not isinstance(intent.packet, dict)
            or not isinstance(focal, C5FocalInputs)
            or not _matches(expected, intent.binding, focal.binding)):
        return None
    beat, npc, relationship, scene = (
        intent.packet.get(key) for key in ("beat", "npc", "relationship", "scene")
    )
    if not all(isinstance(row, dict) for row in (beat, npc, relationship, scene)):
        return None
    if (beat.get("id") != expected.beat_id or npc.get("id") != expected.owner_id
            or relationship.get("counterpartyId") != focal.player_id
            or (scene.get("module"), scene.get("locationId"), scene.get("location"))
            != (focal.module, focal.location_id, focal.location_name)):
        return None
    if not all(_text(value) for value in (
        focal.player_id, focal.module, focal.location_id, focal.location_name,
    )):
        return None
    return (npc.get("name"), npc.get("role"), relationship.get("counterpartyName"),
            focal.race, focal.character_class, focal.situation, focal.article)


def _active_voice_line(page):
    first_active = None
    for entry in page.get("identityVoice", ()):
        details = entry.get("details", {})
        line = entry.get("personalLine")
        if details.get("state") != "active" or not _text(line):
            continue
        if details.get("kind") == "speechPattern":
            return line
        if first_active is None:
            first_active = line
    return first_active


def prepare_voice_diary(
    read: VoiceDiaryRead | None, *, expected: VoiceDiaryBinding, build_native_page: Callable,
    fitting_record_ids, intent: VoiceDiaryIntent, focal: C5FocalInputs, block: bytes,
    presence: VoiceDiaryPresence | None = None,
) -> _VoiceDiaryPreparation | None:
    """Prepare both columns using a complete current read and the trusted native projector."""
    if (not isinstance(read, VoiceDiaryRead) or not _matches(expected, read.binding)
            or not read._history_complete or not callable(build_native_page)):
        return None
    if presence is not None and (
        not isinstance(presence, VoiceDiaryPresence) or not _matches(expected, presence.binding)
    ):
        return None
    focal_values = _focal_values(intent, expected, focal)
    if focal_values is None:
        return None
    page = _project_voice_page(read, expected, build_native_page, fitting_record_ids, presence)
    if page is None:
        return None
    page_json = dumps(page, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    line = _active_voice_line(page)
    name, role, player, race, character_class, situation, article = focal_values
    if (line is None or not all(_text(value) for value in (name, player, race, character_class, situation))
            or article not in ("a", "an") or (role is not None and not isinstance(role, str))
            or not isinstance(block, bytes)):
        return _VoiceDiaryPreparation(expected, page_json, None)

    identity = f"{article} {race} {character_class}"
    if _text(role):
        identity += f", the party's {role}"
    values = dict(name=name, identity=identity, player=player, situation=situation, how_you_remember=line)
    try:
        parsed = tuple(Formatter().parse(block.decode("utf-8")))
    except (UnicodeDecodeError, ValueError):
        return _VoiceDiaryPreparation(expected, page_json, None)
    if (any(field is not None and (field not in _C5_FIELDS or spec or conversion is not None)
            for _, field, spec, conversion in parsed)
            or {field for _, field, _, _ in parsed if field is not None} != _C5_FIELDS):
        return _VoiceDiaryPreparation(expected, page_json, None)
    try:
        c5 = "".join(literal + (values[field] if field is not None else "")
                     for literal, field, _, _ in parsed).encode("utf-8")
    except UnicodeEncodeError:
        c5 = None
    return _VoiceDiaryPreparation(expected, page_json, c5)


def guard_carry_forward(packet: dict) -> dict | None:
    """Build the protected candidate, including when the host uses the stock prompt."""
    working, context = packet.get("working"), packet.get("context")
    if not isinstance(working, dict) or not isinstance(context, dict) or "diary" in context:
        return None
    guarded = deepcopy(packet)
    guarded["working"]["priorPrivateIntent"] = ""
    guarded["working"]["openQuestion"] = ""
    guarded["context"].pop("recentOwnSayDo", None)
    guarded["context"].pop("recalledEpisodes", None)
    return guarded
