# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""Typed proof for additional fight-exit and explicit named effect removals."""

from collections import Counter
from hashlib import sha256
import json
import os

from core.combat.sleeper import is_wake_effect
from core.effects.effective import effective_sheet
from core.effects.model import canonical_stat
from core.effects.lifecycle import exit_combat_effect
from core.managers.combat_state import (
    all_hostiles_resolved, all_party_resolved, combat_provenance, ended_in_standoff,
    has_left_fight, initiative_eligible_ids, left_by_resolution, no_opposition_left,
    party_withdrawn, turn_awaits_recovery,
)
from core.nql import effects as nql_effects
from core.nql.stats import concentration_of, state_names
from utils.encoding_utils import safe_json_load
from utils.module_path_manager import character_sheet_path

HARMFUL = frozenset({
    "blinded", "charmed", "deafened", "frightened", "grappled", "incapacitated",
    "paralyzed", "poisoned", "prone", "restrained", "stunned",
})
PROTECTED = frozenset({"petrified", "exhaustion", "invisible"})
EXIT_KINDS = ("victory", "withdrawal", "standoff")


def _names(values):
    return {value.strip().casefold() for value in values or [] if isinstance(value, str) and value.strip()}


def conditions(effect):
    return _names(effect.get("conditions")) if isinstance(effect.get("conditions"), list) else set()


def named_fight_grants(sheet, condition):
    """The durable-target named fallback shared with the combat resolver."""
    return [e for e in sheet.get("temporaryEffects") or []
            if isinstance(e, dict) and e.get("sourceEncounterId") and condition in conditions(e)]


def _hp_op(effect, field):
    return any(isinstance(op, dict) and op.get("stat") == "hitPoints" for op in effect.get(field) or [])


def _maximum_change(effect):
    return any(isinstance(m, dict) and
               (canonical_stat(m.get("stat")) == "maxHitPoints" or
                (canonical_stat(m.get("stat")) == "hitPoints" and m.get("affectsMax") is True))
               for m in effect.get("modifiers") or [])


def safe_sheet(sheet):
    listed = _names(sheet.get("condition_affected"))
    primary = sheet.get("condition")
    if isinstance(primary, str) and primary.strip().casefold() not in {"", "none"} | listed:
        return False
    # Loaded modifiers can cancel before removal and change effective HP
    # when only one grant is removed. Keep all such sheets on the old path.
    if any(isinstance(m, dict) and canonical_stat(m.get("stat")) == "hitPoints"
           for e in sheet.get("temporaryEffects") or []
           if isinstance(e, dict) and isinstance(e.get("modifiers"), list)
           for m in e["modifiers"]):
        return False
    if any(_hp_op(e, "onApply") or _maximum_change(e) for e in nql_effects.pending_effects(sheet)):
        return False
    return effective_sheet(sheet).get("hitPoints") == sheet.get("hitPoints")


def safe_grant(effect, ids):
    eid = effect.get("effectId")
    group = effect.get("concentrationId")
    if (effect.get("concentration") is True or group is not None) and not (isinstance(group, str) and group):
        return False
    return (isinstance(eid, str) and eid and ids[eid] == 1
            and not _hp_op(effect, "onRemove") and not _maximum_change(effect)
            and "unconscious" not in conditions(effect))


def effect_ids(effects):
    return Counter(e.get("effectId") for e in effects
                   if isinstance(e, dict) and isinstance(e.get("effectId"), str))


def close_kind(encounter):
    """Choose the extra release boundary from the settled combat state."""
    state = encounter.get("combatState") or {}
    if (combat_provenance(encounter) != "typed" or state.get("pipelineMode") != "agentic"
            or state.get("pendingDelivery") is not None or turn_awaits_recovery(encounter)
            or state.get("phase") == "recovery_required"):
        return None
    eligible = initiative_eligible_ids(encounter)
    if (party_withdrawn(encounter) or no_opposition_left(encounter)) and any(
        r.get("combatantId") in eligible and r.get("faction") == "party"
        and left_by_resolution(r) and has_left_fight(r) for r in encounter.get("creatures") or []
    ):
        return "withdrawal"
    if all_party_resolved(encounter):
        return None
    if ended_in_standoff(encounter):
        return "standoff"
    if all_hostiles_resolved(encounter):
        return "victory"
    return None


def active_for(encounter, party):
    return (isinstance(party, dict) and bool(encounter.get("encounterId"))
            and (party.get("worldConditions") or {}).get("activeCombatEncounter") == encounter["encounterId"])


def exit_stage(encounter):
    state = (encounter or {}).get("combatState") or {}
    return (state.get("completion") or {}).get("effectExit")


def _same_exit(encounter):
    state = (encounter or {}).get("combatState") or {}
    completion = state.get("completion") or {}
    stage = exit_stage(encounter)
    return (isinstance(stage, dict) and bool(completion.get("recordId"))
            and stage.get("recordId") == completion["recordId"] and stage.get("encounterId") == encounter.get("encounterId")
            and stage.get("kind") in EXIT_KINDS and type(stage.get("scalar")) is int
            and isinstance(stage.get("grants"), list) and bool(stage["grants"]))


def committed_grants(encounter):
    """Read only the grant facts committed with the matching clock receipt."""
    state = (encounter or {}).get("combatState") or {}
    if _same_exit(encounter) and state.get("effectsClockExited") is True:
        stage = exit_stage(encounter)
        if state.get("effectsClockExitScalar") == stage["scalar"]:
            return stage["grants"]
    return []


def recorded_close(encounter, party):
    """Recognize only the active, same-completion stage or its committed receipt."""
    state = encounter.get("combatState") or {}
    completion = state.get("completion") or {}
    if (not active_for(encounter, party) or completion.get("status") not in ("active", "complete")
            or state.get("pendingDelivery") is not None or turn_awaits_recovery(encounter)
            or not _same_exit(encounter)):
        return None
    if state.get("effectsClockExited") and not committed_grants(encounter):
        return None
    return exit_stage(encounter)["kind"]


def _canonical(path):
    if not isinstance(path, (str, os.PathLike)) or not path:
        return None
    return os.path.realpath(os.fspath(path))


def _key(path):
    canonical = _canonical(path)
    return canonical.replace("\\", "/").casefold() if canonical else None


def _sheet_ref(path):
    """Resolve a live character file inside the unified character authority."""
    if not isinstance(path, (str, os.PathLike)) or not path:
        return None
    absolute = os.path.abspath(os.fspath(path))
    canonical = _canonical(path)
    if (not absolute.endswith(".json") or os.path.dirname(absolute) != os.path.abspath("characters")
            or canonical != absolute):
        return None
    return canonical


def _roster_claim(party, row, participant):
    name, cid = row.get("name"), row.get("occupantId")
    participant_id = participant.get("occupantId")
    if cid and participant_id and cid != participant_id:
        return None
    cid = cid or participant_id
    players = [n for n in party.get("partyMembers") or [] if isinstance(n, str)]
    companions = [n for n in party.get("partyNPCs") or [] if isinstance(n, dict)]
    if row.get("type") == "player":
        if players.count(name) == 1 and not any(n.get("name") == name for n in companions):
            return name
    if row.get("type") == "npc" and name not in players:
        found = [n for n in companions if n.get("name") == name or (cid and n.get("occupantId") == cid)]
        if len(found) == 1 and found[0].get("name") == name:
            stored = found[0].get("occupantId")
            if not cid or not stored or cid == stored:
                return name
    return None


def _unique_records(records, key):
    counts = Counter(r.get(key) for r in records if isinstance(r.get(key), str))
    return {r[key]: r for r in records if isinstance(r.get(key), str) and counts[r[key]] == 1}


def holder_proofs(encounter, party, character_paths):
    """Prove canonical roster identities before using name-keyed paths."""
    if combat_provenance(encounter) != "typed" or not isinstance(party, dict):
        return {}
    rows = [r for r in encounter.get("creatures") or [] if isinstance(r, dict)]
    participants = [r for r in (encounter.get("sceneFacts") or {}).get("participants") or [] if isinstance(r, dict)]
    by_id = _unique_records(rows, "combatantId")
    by_name = _unique_records(rows, "name")
    refs = _unique_records(participants, "combatantId")
    path_counts = Counter(_key(p.get("sourceRef")) for p in participants if p.get("sourceKind") == "character")
    path_claims = Counter(_key(p) for p in character_paths.values())
    proofs = {}
    for cid, row in by_id.items():
        name = row.get("name")
        ref = refs.get(cid) or {}
        source_ref = ref.get("sourceRef")
        source_path = _sheet_ref(source_ref)
        if (not name or by_name.get(name) is not row or row.get("faction") != "party"
                or row.get("statsPending") is True or ref.get("sourceKind") != "character"
                or ref.get("participation") in ("hidden", "unaware")
                or not source_path or path_counts[_key(source_path)] != 1 or path_claims[_key(source_path)] != 1
                or _sheet_ref(character_paths.get(name)) != source_path
                or _roster_claim(party, row, ref) != name or _sheet_ref(character_sheet_path(name)) != source_path):
            continue
        proofs[cid] = {"combatantId": cid, "holder": name, "sourceRef": source_ref, "path": source_path}
    return proofs


def _source(encounter, cid):
    rows = [r for r in encounter.get("creatures") or [] if isinstance(r, dict) and r.get("combatantId") == cid]
    if isinstance(cid, str) and cid and len(rows) == 1:
        return rows[0]
    return {}


def _source_ref(encounter, cid):
    found = [r for r in (encounter.get("sceneFacts") or {}).get("participants") or []
             if isinstance(r, dict) and r.get("combatantId") == cid]
    return found[0] if len(found) == 1 else {}


def _live(effect, scalar):
    if not isinstance(effect, dict) or not effect:
        return False
    tick = effect.get("expiresTick")
    if type(tick) is int:
        return tick > scalar
    expiration = effect.get("expiration")
    if expiration:
        from core.effects.clock import scalar_from_display_iso

        try:
            return scalar_from_display_iso(expiration) > scalar
        except (ValueError, TypeError):
            pass  # unresolved timing cannot disprove an overlap
    rounds = effect.get("roundsRemaining")
    return type(rounds) is not int or rounds > 0


def _live_peer(effect, scalar):
    """A positive round counter stays live at exit despite a stale deadline."""
    rounds = effect.get("roundsRemaining") if isinstance(effect, dict) else None
    return (type(rounds) is int and rounds > 0) or _live(effect, scalar)


def _live_overlap(effect, effects, scalar):
    names = conditions(effect)
    return any(e is not effect and _live_peer(e, scalar) and names & conditions(e) for e in effects)


def _ordinary_end(effect, scalar):
    return exit_combat_effect(effect, scalar) is None or is_wake_effect(effect)


def _fingerprint(effect):
    return sha256(json.dumps(effect, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _canonical_sheets(overrides):
    """All live canonical targets, including off-roster ones that block release."""
    from updates.update_character_info import is_character_backup_file

    try:
        with os.scandir("characters") as directory:
            files = [p.name for p in directory if p.name.endswith(".json") and not is_character_backup_file(p.name)]
        sheets = {}
        for name in sorted(files):
            path = _sheet_ref(os.path.join("characters", name))
            if not path or path in sheets:
                return None
            sheet = overrides.get(path) if path in overrides else safe_json_load(path)
            if (not isinstance(sheet, dict) or not isinstance(sheet.get("name"), str)
                    or _sheet_ref(character_sheet_path(sheet["name"])) != path):
                return None
            sheets[path] = sheet
        return sheets if set(overrides) <= set(sheets) else None
    except (ValueError, OSError):
        return None


def _sweep_covers(path, sheet, party):
    from core.managers.effects_runtime import _party_sheets

    sheets, paths = _party_sheets(party)
    name = sheet.get("name")
    return name in sheets and _sheet_ref(paths.get(name)) == path


def _complete_group(encounter, party, sheets, proposed, scalar):
    """Every live target is being released, and any old pointer is sweep-visible."""
    group = proposed[0]["group"]
    source = proposed[0]["sourceId"]
    if any(r["sourceId"] != source for r in proposed):
        return False
    if combat_provenance(encounter) != "typed" or sheets is None:
        return False
    if any(e.get("concentrationId") == group and _live_peer(e, scalar)
           for row in encounter.get("creatures") or [] for e in row.get("activeEffects") or []
           if isinstance(e, dict)):
        return False
    wanted = {(r["path"], r["effectId"]) for r in proposed}
    actual = {(p, e.get("effectId")) for p, s in sheets.items() for e in s.get("temporaryEffects") or []
              if _live_peer(e, scalar) and e.get("concentrationId") == group}
    if not actual <= wanted:
        return False
    row = _source(encounter, source)
    ref = _source_ref(encounter, source)
    source_path = _sheet_ref(ref.get("sourceRef")) if ref.get("sourceKind") == "character" else None
    pointers = [(path, sheet, record) for path, sheet in sheets.items()
                if (record := concentration_of(sheet)) and record["group"] == group]
    if not source_path:
        return not pointers and row.get("type") == "enemy" and ref.get("sourceKind") == "monster"
    if source_path not in sheets or sheets[source_path].get("name") != row.get("name") or len(pointers) > 1:
        return False
    if not pointers:
        return True  # a newer unrelated pointer belongs to a different group
    path, sheet, record = pointers[0]
    holders = {r["holder"] for r in proposed}
    return (path == source_path and _sweep_covers(path, sheet, party)
            and isinstance(record.get("targets"), list) and set(record["targets"]) <= holders)


def _grouped(entries):
    groups = {}
    for entry in entries:
        if entry.get("group"):
            groups.setdefault(entry["group"], []).append(entry)
    return groups


def exit_grants(encounter, party, proofs, sheets, scalar, hostile_ids):
    """Choose only safe, still-running hostile grants of this encounter."""
    eid = encounter["encounterId"]
    grants = []
    for cid, proof in proofs.items():
        sheet = sheets.get(proof["holder"])
        if not isinstance(sheet, dict) or sheet.get("name") != proof["holder"] or not safe_sheet(sheet):
            continue
        effects = [e for e in sheet.get("temporaryEffects") or [] if isinstance(e, dict)]
        ids = effect_ids(effects)
        for effect in effects:
            names = conditions(effect)
            source = effect.get("sourceCombatantId")
            if (effect.get("sourceEncounterId") != eid or source not in hostile_ids
                    or not names & HARMFUL or names & PROTECTED or not safe_grant(effect, ids)
                    or not _live(effect, scalar) or _ordinary_end(effect, scalar)
                    or _live_overlap(effect, effects, scalar)):
                continue
            grants.append({**proof, "effectId": effect["effectId"], "name": effect["name"],
                           "conditions": sorted(names & set(state_names(sheet, []))),
                           "fingerprint": _fingerprint(effect), "group": effect.get("concentrationId"),
                           "sourceId": source})
    groups = _grouped(grants)
    if not groups:
        return grants
    disk = _canonical_sheets({proof["path"]: sheets[proof["holder"]] for proof in proofs.values()})
    blocked = {group for group, entries in groups.items()
               if not _complete_group(encounter, party, disk, entries, scalar)}
    return [r for r in grants if r.get("group") not in blocked]


def validate_stage(encounter, party, stage, proofs, sheets, hostile_ids):
    """Recheck exact surviving rows and group scope before any replay writes."""
    scalar = stage["scalar"]
    grants = stage["grants"]
    if len({(e["combatantId"], e["effectId"]) for e in grants}) != len(grants):
        return False
    for entry in grants:
        proof = proofs.get(entry["combatantId"])
        if (not proof or entry["sourceId"] not in hostile_ids
                or any(entry.get(k) != v for k, v in proof.items())):
            return False
        sheet = sheets[entry["holder"]]
        if not safe_sheet(sheet) or sheet.get("name") != entry["holder"]:
            return False
        effects = [e for e in sheet.get("temporaryEffects") or [] if isinstance(e, dict)]
        matches = [e for e in effects if e.get("effectId") == entry["effectId"]]
        if matches:
            effect = matches[0]
            if (len(matches) != 1 or _fingerprint(effect) != entry["fingerprint"]
                    or not safe_grant(effect, effect_ids(effects))
                    or _live_overlap(effect, effects, scalar)):
                return False
    groups = _grouped(grants)
    if groups:
        disk = _canonical_sheets({proof["path"]: sheets[proof["holder"]] for proof in proofs.values()})
        if any(not _complete_group(encounter, party, disk, entries, scalar) for entries in groups.values()):
            return False
    return True


def named_grants_safe(sheet, named, scalar):
    effects = sheet.get("temporaryEffects") or []
    ids = effect_ids(effects)
    return safe_sheet(sheet) and all(
        safe_grant(effect, ids) and not _live_overlap(effect, effects, scalar) for effect in named
    )


def named_groups_safe(sheet, path, named, party, scalar):
    """A named cure may release a group only when this operation empties it."""
    candidates = [e for e in named if e.get("concentrationId")]
    if not candidates:
        return True
    path = _sheet_ref(path)
    if not path or not isinstance(party, dict):
        return False
    disk = _canonical_sheets({path: sheet})
    if disk is None:
        return False
    for encounter_id in {effect.get("sourceEncounterId") for effect in candidates}:
        if not isinstance(encounter_id, str) or not encounter_id or os.path.basename(encounter_id) != encounter_id:
            return False
        encounter = safe_json_load(f"modules/encounters/encounter_{encounter_id}.json")
        if not isinstance(encounter, dict) or encounter.get("encounterId") != encounter_id:
            return False
        corresponding = [r for r in encounter.get("creatures") or []
                         if isinstance(r, dict) and r.get("name") == sheet.get("name")]
        if len(corresponding) != 1:
            return False
        by_name = {sheet["name"]: path}
        proofs = holder_proofs(encounter, party, by_name)
        proof = proofs.get(corresponding[0].get("combatantId"))
        if not proof:
            return False
        entries = [{**proof, "effectId": e["effectId"], "group": e["concentrationId"],
                    "sourceId": e.get("sourceCombatantId")}
                   for e in candidates if e["sourceEncounterId"] == encounter_id]
        if any(not _complete_group(encounter, party, disk, group, scalar) for group in _grouped(entries).values()):
            return False
    return True
