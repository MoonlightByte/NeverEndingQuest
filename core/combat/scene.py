"""Typed combat-scene reconciliation at the model/code authority boundary.

The model proposes semantic participation, control, relationships, objectives,
and disclosure.  This module accepts only exact participant keys from a
canonical snapshot and returns persistence-ready values; it performs no I/O.
"""

from __future__ import annotations


CONTRACT_VERSION = "typed-agentic-v1"
PARTICIPATION_VALUES = {"active", "observer", "hidden", "unaware", "departed"}
PERSISTENCE_VALUES = {"encounter", "canonical_character", "owner_gated_companion"}
CONTROLLER_VALUES = {"human", "actor_agent"}
# #1449: whom a listed NPC fights for in this fight (npc:N keys only). Staying
# out is participation/initiativeEligible, never a side.
SIDE_VALUES = {"hostile", "party"}
CONTROLLER_SCOPE_VALUES = {"encounter", "turn", "temporary", "persistent"}
OBJECTIVE_STATUS_VALUES = {"active", "satisfied", "failed", "abandoned"}


class SceneReconciliationError(ValueError):
    """A scene proposal cannot be reconciled to exact canonical identities."""


def _require_object(value, label):
    if not isinstance(value, dict):
        raise SceneReconciliationError(f"{label} must be an object")
    return value


def _require_list(value, label):
    if not isinstance(value, list):
        raise SceneReconciliationError(f"{label} must be a list")
    return value


def _require_string(value, label):
    if not isinstance(value, str) or not value:
        raise SceneReconciliationError(f"{label} must be a non-empty string")
    return value


def _canonical_index(canonical_snapshot):
    canonical = {}
    combatant_ids = set()
    for index, raw in enumerate(_require_list(canonical_snapshot, "canonical snapshot")):
        item = _require_object(raw, f"canonical participant {index}")
        key = _require_string(item.get("participantKey"), "canonical participantKey")
        combatant_id = _require_string(item.get("combatantId"), "canonical combatantId")
        if key in canonical:
            raise SceneReconciliationError(f"duplicate canonical participantKey: {key}")
        if combatant_id in combatant_ids:
            raise SceneReconciliationError(f"duplicate canonical combatantId: {combatant_id}")
        canonical[key] = {
            "combatantId": combatant_id,
            "sourceKind": _require_string(item.get("sourceKind"), "canonical sourceKind"),
            "sourceRef": _require_string(item.get("sourceRef"), "canonical sourceRef"),
            "displayName": _require_string(item.get("displayName"), "canonical displayName"),
        }
        combatant_ids.add(combatant_id)
    if not canonical:
        raise SceneReconciliationError("canonical snapshot must contain participants")
    return canonical


def _participant_id(key, canonical, label):
    if type(key) is not str or key not in canonical:
        raise SceneReconciliationError(f"{label} references unknown participant key: {key}")
    return canonical[key]["combatantId"]


def _folded(value):
    return value.strip().casefold() if isinstance(value, str) and value.strip() else None


def _roster_change_marks(roster_changes):
    """The (folded names, occupant ids) the same response's updatePartyNPCs
    changes name, or None when one change is addressed only by rosterSlot
    (the gate cannot tell whom it means)."""
    changed_names, changed_ids = set(), set()
    for change in roster_changes or ():
        if not isinstance(change, dict):
            continue
        npc = change.get("npc") if isinstance(change.get("npc"), dict) else {}
        named = _folded(npc.get("name"))
        occupant = change.get("occupantId") if isinstance(change.get("occupantId"), str) else None
        if named:
            changed_names.add(named)
        if occupant and occupant != "new":
            changed_ids.add(occupant)
        if not named and not (occupant and occupant != "new"):
            return None
    return changed_names, changed_ids


def companion_participant_keys(parameters, party_tracker, roster_changes=()):
    """#1551: the ``npc:N`` keys of this proposal that are roster companions.

    A slot is a companion when its ``npcs`` name equals a ``partyNPCs`` name
    (case and surrounding spaces aside) or its ``occupantIds`` entry equals a
    companion's ``occupantId``; values only. ``roster_changes`` are the
    updatePartyNPCs parameters of the same response: a slot one of them names
    is not exempt (the roster is changing), and a change addressed only by
    rosterSlot exempts no slot at all, since the gate cannot tell whom it means.
    """
    params = parameters if isinstance(parameters, dict) else {}
    tracker = party_tracker if isinstance(party_tracker, dict) else {}
    names, ids = set(), set()
    for entry in tracker.get("partyNPCs") or []:
        if isinstance(entry, dict):
            if _folded(entry.get("name")):
                names.add(_folded(entry.get("name")))
            if isinstance(entry.get("occupantId"), str) and entry["occupantId"]:
                ids.add(entry["occupantId"])
    changes = _roster_change_marks(roster_changes)
    if changes is None:
        return frozenset()
    changed_names, changed_ids = changes
    declared = params.get("occupantIds") if isinstance(params.get("occupantIds"), dict) else {}
    keys = set()
    for index, name in enumerate(params.get("npcs") or []):
        key = f"npc:{index}"
        occupant = declared.get(key) if isinstance(declared.get(key), str) else None
        if _folded(name) in changed_names or (occupant and occupant in changed_ids):
            continue
        if _folded(name) in names or (occupant and occupant in ids):
            keys.add(key)
    return frozenset(keys)


def reconcile_scene_manifest(parameters, canonical_snapshot, companion_keys=frozenset()):
    """Reconcile one T067 scene proposal against exact canonical participants.

    ``companion_keys`` (#1551) are the npc slots that are roster companions:
    they fight on the party side without a stated side. Any other npc whose
    participation is active must state its side.

    A companion slot may carry playerOrderedStayOut true (#2147, owner B):
    the DM's typed statement that the player told that companion to stay out
    of this fight. It is allowed only as an observer with initiativeEligible
    false and no side, and it is never written to the scene row.
    """
    params = _require_object(parameters, "createEncounter parameters")
    scene = _require_object(params.get("scene"), "scene")
    canonical = _canonical_index(canonical_snapshot)

    proposed_by_key = {}
    for index, raw in enumerate(_require_list(scene.get("participants"), "scene participants")):
        item = _require_object(raw, f"scene participant {index}")
        key = _require_string(item.get("participantKey"), "scene participantKey")
        if key in proposed_by_key:
            raise SceneReconciliationError(f"duplicate scene participantKey: {key}")
        proposed_by_key[key] = item
    if set(proposed_by_key) != set(canonical):
        raise SceneReconciliationError("scene participant keys must exactly match canonical participant keys")

    participants = []
    controllers = {}
    for key, source in canonical.items():
        proposal = proposed_by_key[key]
        participation = proposal.get("participation")
        # #1361: the engine sets persistence from the canonical source (built from real files); a
        # model-supplied value is ignored.
        persistence = "encounter" if source["sourceKind"] == "monster" else "canonical_character"
        controller = proposal.get("controller")
        if type(participation) is not str or participation not in PARTICIPATION_VALUES:
            raise SceneReconciliationError(f"invalid participation for {key}")
        if type(proposal.get("initiativeEligible")) is not bool:
            raise SceneReconciliationError(f"initiativeEligible must be boolean for {key}")
        if type(controller) is not str or controller not in CONTROLLER_VALUES:
            raise SceneReconciliationError(f"invalid controller for {key}")
        scope = proposal.get("controllerScope", "encounter")
        if type(scope) is not str or scope not in CONTROLLER_SCOPE_VALUES:
            raise SceneReconciliationError(f"invalid controller scope for {key}")
        expires_at = proposal.get("controllerExpiresAtRevision")
        if expires_at is not None and (type(expires_at) is not int or expires_at < 0):
            raise SceneReconciliationError(f"invalid controller expiry for {key}")
        surprised = proposal.get("surprised", False)
        if type(surprised) is not bool:
            raise SceneReconciliationError(f"surprised must be boolean for {key}")
        if surprised and source["sourceKind"] != "monster":
            raise SceneReconciliationError(
                f"surprised applies only to monster participants, not {key}"
            )
        side = proposal.get("side")
        # #1967 (D-1967-1): "side": "party" on the player, or "hostile" on a monster, says what that
        # participant always is; it means nothing and is dropped here, so its scene row is written as
        # if it were never sent. Any other side on the player or a monster is still refused below.
        if (side == "party" and key.startswith("player:")) or (side == "hostile" and key.startswith("monster:")):
            side = None
        if side is None and key.startswith("npc:") and participation == "active" and key not in companion_keys:
            raise SceneReconciliationError(
                f"{key} fights (participation active) and needs side: hostile (against the party) "
                "or party (beside it)"
            )
        if side is not None:
            if not key.startswith("npc:"):
                raise SceneReconciliationError(f"side applies only to npc participants, not {key}")
            if type(side) is not str or side not in SIDE_VALUES:
                raise SceneReconciliationError(f"invalid side for {key}: side is hostile or party")
            # #1935 (D-1935-1): a party companion is never seated on the hostile side.
            # #2147 (owner, Q5-1): an objecting companion still fights beside the party.
            if side == "hostile" and key in companion_keys:
                raise SceneReconciliationError(
                    f"{key} is {source['displayName']}, a party companion, and a party companion is never "
                    "side hostile: seat them side party; a companion who objects to this fight still fights "
                    "beside the party, and their objection is told in the story (or they leave the party "
                    "first, which the player sees)"
                )
        # #2147 (owner B): the player's own order keeps a party companion out of this fight.
        stay_out = proposal.get("playerOrderedStayOut", False)
        if type(stay_out) is not bool:
            raise SceneReconciliationError(f"playerOrderedStayOut must be boolean for {key}")
        if stay_out:
            if key not in companion_keys:
                raise SceneReconciliationError(
                    f"playerOrderedStayOut applies only to a party companion's npc row, not {key}"
                )
            if participation != "observer" or proposal["initiativeEligible"] is not False or side is not None:
                raise SceneReconciliationError(
                    f"{key} has playerOrderedStayOut true: seat them participation observer, "
                    "initiativeEligible false, with no side"
                )

        combatant_id = source["combatantId"]
        participant = {
            **source,
            "participation": participation,
            "initiativeEligible": proposal["initiativeEligible"],
            "persistence": persistence,
        }
        if surprised:
            participant["surprised"] = True
        if side is not None:
            participant["side"] = side
        participants.append(participant)
        controllers[combatant_id] = {
            "controller": controller,
            "revision": 0,
            "cause": proposal.get("controllerCause", "initial_scene"),
            "scope": scope,
            "expiresAtRevision": expires_at,
            "consentEventId": proposal.get("consentEventId"),
        }

    relations = []
    for index, raw in enumerate(_require_list(scene.get("relations"), "scene relations")):
        item = _require_object(raw, f"scene relation {index}")
        relations.append(
            {
                "relationId": f"scene-relation-{index + 1}",
                "subjectId": _participant_id(item.get("subjectKey"), canonical, "relation subject"),
                "objectId": _participant_id(item.get("objectKey"), canonical, "relation object"),
                "disposition": _require_string(item.get("disposition"), "relation disposition"),
                "revision": 0,
            }
        )

    objectives = []
    for index, raw in enumerate(_require_list(scene.get("objectives"), "scene objectives")):
        item = _require_object(raw, f"scene objective {index}")
        status = item.get("status", "active")
        if type(status) is not str or status not in OBJECTIVE_STATUS_VALUES:
            raise SceneReconciliationError(f"invalid objective status at index {index}")
        objectives.append(
            {
                "objectiveId": f"scene-objective-{index + 1}",
                "ownerIds": [
                    _participant_id(key, canonical, "objective owner")
                    for key in _require_list(item.get("ownerKeys"), "objective ownerKeys")
                ],
                "kind": _require_string(item.get("kind"), "objective kind"),
                "targetIds": [
                    _participant_id(key, canonical, "objective target")
                    for key in _require_list(item.get("targetKeys"), "objective targetKeys")
                ],
                "status": status,
            }
        )

    grants = []
    for index, raw in enumerate(_require_list(scene.get("disclosureGrants"), "disclosure grants")):
        item = _require_object(raw, f"disclosure grant {index}")
        fact_paths = _require_list(item.get("factPaths"), "disclosure factPaths")
        if any(not isinstance(path, str) or not path for path in fact_paths):
            raise SceneReconciliationError("disclosure factPaths must contain non-empty strings")
        grants.append(
            {
                "grantId": f"scene-disclosure-{index + 1}",
                "observerId": _participant_id(item.get("observerKey"), canonical, "disclosure observer"),
                "factPaths": list(fact_paths),
                "sceneRevision": 0,
                "status": "active",
            }
        )

    return {
        "sceneFacts": {
            "contractVersion": CONTRACT_VERSION,
            "revision": 0,
            "participants": participants,
            "relations": relations,
            "objectives": objectives,
            "disclosureGrants": grants,
        },
        "controllers": controllers,
    }


def validate_scene_proposal_shape(parameters, companion_keys=frozenset()):
    """Validate the typed proposal before canonical files are loaded.

    This validates only exact structure and positional references. The builder
    later replaces these placeholders with authoritative canonical sources and
    runs the same reconciliation boundary again before persistence.
    """
    params = _require_object(parameters, "createEncounter parameters")
    player = _require_string(params.get("player"), "createEncounter player")
    npcs = _require_list(params.get("npcs"), "createEncounter npcs")
    monsters = _require_list(params.get("monsters"), "createEncounter monsters")
    if any(not isinstance(name, str) or not name for name in npcs + monsters):
        raise SceneReconciliationError("createEncounter participant arrays require non-empty strings")

    placeholder = [
        {
            "participantKey": "player:0",
            "combatantId": "proposal-player-0",
            "sourceKind": "character",
            "sourceRef": f"proposal:player:{player}",
            "displayName": player,
        }
    ]
    placeholder.extend(
        {
            "participantKey": f"npc:{index}",
            "combatantId": f"proposal-npc-{index}",
            "sourceKind": "character",
            "sourceRef": f"proposal:npc:{index}",
            "displayName": name,
        }
        for index, name in enumerate(npcs)
    )
    placeholder.extend(
        {
            "participantKey": f"monster:{index}",
            "combatantId": f"proposal-monster-{index}",
            "sourceKind": "monster",
            "sourceRef": f"proposal:monster:{index}",
            "displayName": name,
        }
        for index, name in enumerate(monsters)
    )
    reconcile_scene_manifest(params, placeholder, companion_keys)


def _companion_seating_problems(parameters, party_tracker, roster_changes, down_companions):
    """#2147: a standing roster companion is with the party, so at the fight
    they fight beside it. Typed values only: the roster (partyNPCs), this
    proposal's npcs, occupantIds and scene rows, the same response's
    updatePartyNPCs changes and the caller's down marks. A companion whose
    sheet is down, or whom this response takes off the roster, is exempt, and
    so is one seated with playerOrderedStayOut true (the shape check has
    already held that row to observer, initiativeEligible false, no side)."""
    tracker = party_tracker if isinstance(party_tracker, dict) else {}
    down = down_companions or frozenset()
    companion_keys = companion_participant_keys(parameters, tracker, roster_changes)
    npcs = parameters.get("npcs") or []
    declared = parameters.get("occupantIds") if isinstance(parameters.get("occupantIds"), dict) else {}
    scene = parameters.get("scene") if isinstance(parameters.get("scene"), dict) else {}
    proposed = {
        item.get("participantKey"): item
        for item in scene.get("participants") or []
        if isinstance(item, dict)
    }
    roster = [
        entry for entry in tracker.get("partyNPCs") or []
        if isinstance(entry, dict) and _folded(entry.get("name"))
    ]

    def is_down(name, occupant):
        return _folded(name) in down or (isinstance(occupant, str) and occupant in down)

    changes = _roster_change_marks(roster_changes)
    changed_names, changed_ids = changes if changes is not None else (set(), set())

    def leaving(entry):
        return _folded(entry.get("name")) in changed_names or entry.get("occupantId") in changed_ids

    problems = []
    for index, name in enumerate(npcs):
        key = f"npc:{index}"
        if key not in companion_keys:
            continue
        occupant = declared.get(key) if isinstance(declared.get(key), str) else None
        companion = next(
            (entry for entry in roster
             if _folded(entry.get("name")) == _folded(name)
             or (occupant and entry.get("occupantId") == occupant)),
            {},
        )
        if is_down(name, occupant) or is_down(companion.get("name"), companion.get("occupantId")):
            continue
        if companion and leaving(companion):
            continue
        row = proposed.get(key) or {}
        if row.get("playerOrderedStayOut") is True:
            continue
        if row.get("participation") != "active" or row.get("initiativeEligible") is not True:
            problems.append(
                f"{key} is {name}, a standing party companion, and a standing party companion at the "
                "fight fights beside the party: seat them participation active, initiativeEligible true "
                f"(side party, or no side). Only if the player, in their own words in this scene, told {name} "
                "to stay out of this fight, seat them participation observer, initiativeEligible false, "
                "playerOrderedStayOut true; never for the companion's own wish or for your staging."
            )
    if changes is not None:
        listed_names = {_folded(name) for name in npcs}
        listed_ids = {value for value in declared.values() if isinstance(value, str)}
        for entry in roster:
            occupant = entry.get("occupantId") if isinstance(entry.get("occupantId"), str) else None
            if leaving(entry):
                continue
            if is_down(entry["name"], occupant):
                continue
            if _folded(entry["name"]) in listed_names or (occupant and occupant in listed_ids):
                continue
            problems.append(
                f"{entry['name']} is a standing party companion and is with the party: list them in npcs "
                "and seat them participation active, initiativeEligible true. Only if the player, in their "
                f"own words in this scene, told {entry['name']} to stay out of this fight, list them and seat "
                "them participation observer, initiativeEligible false, playerOrderedStayOut true; never for "
                "the companion's own wish or for your staging."
            )
    return problems


ROSTER_LISTS = ("npcs", "monsters")


def with_empty_rosters(parameters):
    """#1487: a copy of createEncounter parameters in which an absent or null
    npcs/monsters list reads as []. Any other non-list value is left for
    _require_list to reject. A non-object is returned as it is."""
    if not isinstance(parameters, dict):
        return parameters
    filled = dict(parameters)
    for key in ROSTER_LISTS:
        if filled.get(key) is None:
            filled[key] = []
    return filled


def _listed_key_gaps(parameters):
    """#1377: the scene's npc:N / monster:N keys whose position its own list
    does not reach, in scene order. A key read as anything but a plain
    position (npc:x, npc:-1, npc:01) is not a gap; today's sentence answers it.
    Only the key strings and the list lengths are read."""
    lengths = {
        "npc": len(parameters.get("npcs") or []) if isinstance(parameters.get("npcs"), list) else 0,
        "monster": len(parameters.get("monsters") or []) if isinstance(parameters.get("monsters"), list) else 0,
    }
    scene = parameters.get("scene")
    participants = scene.get("participants") if isinstance(scene, dict) else None
    gaps = []
    for item in participants if isinstance(participants, list) else []:
        key = item.get("participantKey") if isinstance(item, dict) else None
        kind, _, position = key.partition(":") if isinstance(key, str) else ("", "", "")
        if kind not in lengths or not (position.isascii() and position.isdigit()):
            continue
        try:
            slot = int(position)
        except ValueError:
            continue
        if position == str(slot) and slot >= lengths[kind] and key not in gaps:
            gaps.append(key)
    return gaps


def validate_typed_encounter_actions(response, party_tracker=None, down_companions=None):
    """Reject incomplete typed encounter actions before any stateful handler runs.

    ``party_tracker`` (#1551) is the roster this response was written against;
    without it no npc slot counts as a companion.

    ``down_companions`` (#2147) are the folded names and occupant ids of the
    roster companions whose sheet is down; the caller reads the sheets (this
    module does no I/O). With it, a standing roster companion must be listed
    and seated active; None leaves that rule off.
    """
    payload = _require_object(response, "DM response")
    actions = _require_list(payload.get("actions"), "DM response actions")
    roster_changes = [
        raw.get("parameters")
        for raw in actions
        if isinstance(raw, dict) and raw.get("action") == "updatePartyNPCs"
    ]
    for index, raw_action in enumerate(actions):
        if not isinstance(raw_action, dict) or raw_action.get("action") != "createEncounter":
            continue
        parameters = with_empty_rosters(_require_object(
            raw_action.get("parameters"),
            f"createEncounter action {index} parameters",
        ))
        expected_keys = ["player:0"]
        for kind, roster in (("npc", parameters["npcs"]), ("monster", parameters["monsters"])):
            if isinstance(roster, list):
                expected_keys.extend(f"{kind}:{position}" for position in range(len(roster)))
        try:
            companion_keys = frozenset()
            if isinstance(parameters["npcs"], list):
                companion_keys = companion_participant_keys(parameters, party_tracker, roster_changes)
            validate_scene_proposal_shape(parameters, companion_keys)
        except SceneReconciliationError as exc:
            keys = ", ".join(expected_keys)
            gaps = _listed_key_gaps(parameters)
            remedy = (
                " ".join(
                    f"{key} needs {'an npcs' if key.startswith('npc:') else 'a monsters'} entry, "
                    f"the {'occupant' if key.startswith('npc:') else 'monster'}'s name, or "
                    "remove it if they are not here."
                    for key in gaps
                )
                if gaps
                else f"Use participant keys exactly [{keys}]."
            )
            raise SceneReconciliationError(
                f"{exc}. {remedy} scene must contain "
                "participants, relations, objectives, and disclosureGrants arrays. "
                "Every participant requires participantKey, participation, "
                "initiativeEligible boolean, and controller. "
                "A monster participant may add surprised: true (boolean). "
                "An npc participant whose participation is active must have side: hostile or party "
                "(whom it fights for in this fight), unless it is a party companion; any other npc omits it. "
                "A party companion's npc row may add playerOrderedStayOut: true (boolean) only on the "
                "player's own order. "
                "participation is one of active, observer, hidden, unaware, departed; "
                "controller is human or actor_agent; the engine sets persistence. "
                "Each relation is {subjectKey, objectKey, disposition}. Each objective "
                "is {ownerKeys array, kind, targetKeys array, status}; status is active, "
                "satisfied, failed, or abandoned. Each disclosure grant is "
                "{observerKey, factPaths array}. Empty arrays are valid."
            ) from exc
        if down_companions is not None:
            problems = _companion_seating_problems(
                parameters, party_tracker, roster_changes, down_companions
            )
            if problems:
                raise SceneReconciliationError(" ".join(problems))
