"""Pure startup wire contracts; #114 / #193 D-114-1.

These validate structure, never approval semantics or successful persistence.
The wizard owns the conversation and validates candidates against the existing
character schema before publication.
"""

import copy
import json

from jsonschema import Draft7Validator

from utils.character_sheet_contract import extract_json_object


def _object_schema(properties):
    return {"type": "object", "properties": properties,
            "required": list(properties), "additionalProperties": False}


STARTUP_RESPONSE_SCHEMA = _object_schema({
    "version": {"type": "integer", "enum": [1]},
    "decision": {"type": "string", "enum": ["continue_interview", "finalize_character", "pause_setup"]},
    "narration": {"type": "string"},
    "confirmation": _object_schema({
        "player_message_index": {"type": ["integer", "null"], "minimum": 0},
        "whole_build_approved": {"type": "boolean"},
    }),
    "character": {"type": ["object", "null"]},
    # A new character's typed origin and starting-package picks (D-KW-16): null
    # on every response but finalize_character, like character. The class and
    # background enums come from the data at call time (startup_response_schema).
    "origin": dict(_object_schema({
        "class_key": {"type": "string"},
        "background_key": {"type": "string"},
    }), type=["object", "null"]),
    "starting_equipment": dict(_object_schema({
        "background_package": {"type": "string"},
        "class_package": {"type": "string"},
        "slot_picks": {"type": "array", "items": {"oneOf": [
            _object_schema({"slot": {"type": "string"}, "catalog_id": {"type": "string"}}),
            _object_schema({"slot": {"type": "string"}, "display_name": {"type": "string"}}),
        ]}},
        "equipped": {"type": "array", "items": {"type": "string"}},
    }), type=["object", "null"]),
})

STARTUP_REVIEW_SCHEMA = _object_schema({
    "version": {"type": "integer", "enum": [1]},
    "accepted": {"type": "boolean"},
    "feedback": {"type": "string"},
    "needs_player_clarification": {"type": "boolean"},
})

STARTUP_CHECKPOINT_SCHEMA = _object_schema({
    "startup_checkpoint_version": {"type": "integer", "enum": [1]},
    "startup_id": {"type": "string", "minLength": 1},
    "phase": {"type": "string", "enum": [
        "module_selection", "interview", "approved", "character_saved", "ready",
    ]},
    "module": {"type": ["string", "null"]},
    "latest_user_index": {"type": ["integer", "null"], "minimum": 0},
    "candidate": {"type": ["object", "null"]},
    "location": {"type": ["object", "null"]},
    "character_path": {"type": ["string", "null"]},
})


# The player's typed intent on the scoped path (D-CREATE-COST-4): what the player
# chose or approved so far, the picks keyed by the choice ids the engine scope
# issued, and the options the player is only asking about (considering).
STARTUP_INTENT_SCHEMA = _object_schema({
    "class_key": {"type": ["string", "null"]},
    "species_key": {"type": ["string", "null"]},
    "background_key": {"type": ["string", "null"]},
    "choices": {"type": "object", "additionalProperties": {"type": "array", "items": {"type": "string"}}},
    "considering": _object_schema({
        "class_keys": {"type": "array", "items": {"type": "string"}},
        "species_keys": {"type": "array", "items": {"type": "string"}},
        "background_keys": {"type": "array", "items": {"type": "string"}},
    }),
    # D-CREATE-COST-5 (amendment 1f): the method the player chose and the base score per ability, as typed
    # fields the author sets; null until chosen. A random method's numbers are the engine's roll item.
    "ability_scores": dict(_object_schema({
        "method": {"type": "string", "enum": ["standard_array", "point_buy", "random"]},
        "assignment": dict(_object_schema({ability: {"type": "integer"} for ability in (
            "strength", "dexterity", "constitution", "intelligence", "wisdom", "charisma")}),
            type=["object", "null"]),
    }), type=["object", "null"]),
    # The player wants to start over: the engine clears the build but the adventure and a roll already made.
    "start_over": {"type": ["boolean", "null"]},
})

# What the narration asks and refuses this turn, as typed claims the engine checks against the scope (#1325):
# a refusal of an offered option, or a question about a choice that is not open, is corrected, never published.
STARTUP_CHOICE_TURN_SCHEMA = _object_schema({
    "asks": {"type": "array", "items": {"type": "string"}},
    "refused": {"type": "array", "items": _object_schema({
        "choice_id": {"type": "string"},
        "value": {"type": "string"},
    })},
    # What the narration offers this turn (creation speed 1): build_for_you, to build the whole hero from the
    # player's idea for approval. The opening reply must carry it (startup_wizard._presentation_problems).
    "offers": {"type": "array", "items": {"type": "string", "enum": ["build_for_you"]}},
    # The options the guide offers this turn; the game shows each say below the narration. An asked open choice that
    # has options and no entry here is refused once (startup_wizard._presentation_problems).
    "options": {"type": "array", "items": _object_schema({
        "choice_id": {"type": "string"},
        "option": {"type": "string"},
        "say": {"type": "string"},
    })},
})
# offers is optional: a reply without it reads it as empty. Saved replies are not parsed again: one from before options
# holds its options in the narration (and may hold "listed", which nothing reads).
STARTUP_CHOICE_TURN_SCHEMA["required"] = ["asks", "refused", "options"]

# The creative fields of an engine-built character (D-CREATE-COST-5, amendment 1a): copied verbatim, never
# read for mechanics. backstory and appearance never reach the sheet (char_schema is frozen); they ride in
# the startup_engine_build item. feature_descriptions: display text per engine-named feature (D1).
# The six required creative fields hold text (leg 1: every captured finalize left flaws empty); an empty one
# is a schema retry for the author, never an engine refusal.
_CREATIVE_TEXT = {"type": "string", "minLength": 1, "pattern": "\\S"}
STARTUP_CREATIVE_SCHEMA = _object_schema({
    "name": dict(_CREATIVE_TEXT),
    "alignment": {"type": "string"},
    "personality_traits": dict(_CREATIVE_TEXT),
    "ideals": dict(_CREATIVE_TEXT),
    "bonds": dict(_CREATIVE_TEXT),
    "flaws": dict(_CREATIVE_TEXT),
    "backstory": {"type": ["string", "null"]},
    "appearance": {"type": ["string", "null"]},
    "feature_descriptions": {"type": ["object", "null"], "additionalProperties": {"type": "string"}},
})


def startup_response_schema(*, scoped=False):
    """STARTUP_RESPONSE_SCHEMA with the origin enums from the data: the 12 class
    keys of choices.json and the background keys of the origins file. Built at
    each call, never at import; when the data cannot be read the schema is
    returned without the enums, and a finalize then reaches the grant, which
    reports the data unavailable. scoped adds the required intent, with the
    class, species and background enums (null until chosen)."""
    from core.nql.startup_rows import package_records
    schema = copy.deepcopy(STARTUP_RESPONSE_SCHEMA)
    records = package_records()
    if records is not None:
        origin = schema["properties"]["origin"]["properties"]
        origin["class_key"]["enum"] = sorted(records.classes)
        origin["background_key"]["enum"] = sorted(records.backgrounds)
    if scoped:
        from core.nql import creation_scope
        intent = copy.deepcopy(STARTUP_INTENT_SCHEMA)
        for field, keys in (("class_key", creation_scope.class_keys()),
                            ("species_key", creation_scope.species_keys()),
                            ("background_key", creation_scope.background_keys())):
            if keys:
                intent["properties"][field]["enum"] = keys + [None]
        schema["properties"]["intent"] = intent
        schema["required"].append("intent")
        creative = dict(copy.deepcopy(STARTUP_CREATIVE_SCHEMA), type=["object", "null"])
        alignment = (_char_schema().get("properties") or {}).get("alignment") or {}
        if alignment.get("enum"):
            creative["properties"]["alignment"]["enum"] = list(alignment["enum"])
        schema["properties"]["creative"] = creative
        schema["required"].append("creative")
        schema["properties"]["choice_turn"] = STARTUP_CHOICE_TURN_SCHEMA
        schema["required"].append("choice_turn")
        # D-CREATE-COST-5: the engine builds the sheet from intent; the author never writes it, and origin is
        # intent's class and background.
        for field in ("character", "origin"):
            del schema["properties"][field]
            schema["required"].remove(field)
        # The adventure the player changes to, before the words that tell it. The note of a turn that may change it
        # names the field and the adventures; a form without the field forbids what the note asks for.
        properties = {}
        for field, form in schema["properties"].items():
            if field == "narration":
                properties["adventure"] = {"type": ["string", "null"]}
            properties[field] = form
        schema["properties"] = properties
        # D-CREATE-FLEX-3: a reply names only what it adds or changes; a key left out keeps what is recorded.
        schema["required"] = ["version", "decision", "narration", "confirmation"]
        intent["required"] = []
        intent["properties"]["ability_scores"]["required"] = []
        creative["required"] = []
        schema["properties"]["starting_equipment"]["required"] = []
        # D-CREATE-COST-5 amendment 2 (D-ALLCLASS-2): package and slot picks are recorded as the player gives
        # them, so an interview turn may carry a partial starting_equipment; a package not yet chosen is null.
        packages = schema["properties"]["starting_equipment"]["properties"]
        for key in ("background_package", "class_package"):
            packages[key] = {"type": ["string", "null"]}
    return schema


def _scoped_reply_schema():
    """What a scoped reply is checked against before it is merged: the wire schema, except that the blocks checked
    one at a time (creation_blocks.merge) are only of the right JSON kind, so a bad one costs no other block."""
    schema = startup_response_schema(scoped=True)
    properties = schema["properties"]
    properties["creative"] = {"type": ["object", "null"]}
    properties["intent"]["properties"]["ability_scores"]["properties"]["assignment"] = {"type": ["object", "null"]}
    properties["intent"]["properties"]["considering"]["required"] = []  # a part left out keeps what is recorded
    gear = properties["starting_equipment"]["properties"]
    gear["slot_picks"] = {"type": ["array", "null"], "items": {"type": "object"}}
    gear["equipped"] = {"type": ["array", "null"]}
    return schema


def creation_alignments():
    """The character schema's alignments, or an empty list."""
    return list(((_char_schema().get("properties") or {}).get("alignment") or {}).get("enum") or [])


def _char_schema():
    from utils.encoding_utils import safe_json_load
    return safe_json_load("schemas/char_schema.json") or {}


class StartupContractError(ValueError):
    """A contract refusal with a fixed code for the log (#2090). ``kind`` and ``detail`` never hold reply text;
    the message, which can, goes only to the author."""

    def __init__(self, message, kind, detail=()):
        super().__init__(message)
        self.kind = kind
        self.detail = list(detail)


def _property_names(schema):
    """Every property name a schema declares."""
    if isinstance(schema, list):
        return set().union(*map(_property_names, schema)) if schema else set()
    if not isinstance(schema, dict):
        return set()
    properties = schema.get("properties")
    names = set(properties) if isinstance(properties, dict) else set()
    return names.union(*map(_property_names, schema.values()))


def _safe_errors(errors, schema):
    """The errors as [path, validator] (and the missing names for required): schema names only, "*" for a key
    the reply made up and "#" for an index."""
    known = _property_names(schema)
    out = []
    for error in errors:
        entry = [".".join("#" if isinstance(part, int) else part if part in known else "*"
                          for part in error.absolute_path) or "$", error.validator]
        if error.validator == "required":
            entry.append([name for name in error.validator_value if name not in error.instance])
        if entry not in out:
            out.append(entry)
    return out


def _validate(value, schema):
    errors = list(Draft7Validator(schema).iter_errors(value))
    if errors:
        raise StartupContractError("; ".join(
            f"{'.'.join(map(str, error.absolute_path)) or '$'}: {error.message}"
            for error in errors
        ), "schema", _safe_errors(errors, schema))
    return value


def _parse_object(text, schema):
    if not isinstance(text, str):
        raise ValueError("Startup response must be JSON text")
    extracted = extract_json_object(text)
    if extracted is None:
        raise StartupContractError("Startup response must contain one JSON object", "no_json")
    try:
        value = json.loads(extracted)
    except (TypeError, json.JSONDecodeError) as exc:
        raise StartupContractError(f"Invalid startup JSON: {exc}", "bad_json") from exc
    return _validate(value, schema)


# The most faults of one reply that are settled one by one; a reply with more is refused whole.
SETTLE_LIMIT = 60


class Settled:
    """What a scoped reply's check settled at its own place (#2090 B3). refused: the blocks left out, as typed
    problems; unread: the places (key paths) of those that were not read; notes: every settled place for the log, in
    schema names only. told: the places an earlier reply to the same player message was corrected for as not read."""

    def __init__(self, told=()):
        self.told = frozenset(told)
        self.refused, self.unread, self.notes = [], [], []


def _at(value, path):
    for part in path:
        value = value[part]
    return value


def _empty(value):
    return value is None or value in ("", [], {})


def _holds_nothing(value):
    """Empty all the way down: what a part the game does not read records when it is left out. A zero or a false is a
    value. Not for a part the game reads, where an empty list can clear what is recorded."""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return all(map(_holds_nothing, value))
    return value is None or value == ""


def _echo(schema, key, sent):
    """True when a sent key is a keyword of the schema at that place, with that schema's own value (or one of its listed
    values): "type": "object". The reply repeats the form; it cannot be a player's choice (D-CREATE-FLEX-14)."""
    if key not in schema:
        return False
    held = schema[key]
    return any(type(one) is type(sent) and one == sent for one in [held] + (held if isinstance(held, list) else []))


def _settle_reply(value, schema, settled):
    """Settle every fault of a scoped reply that costs only its own place: a key or part the game does not read is set
    aside, a block it cannot take is left out and reported. False when one of them is none of these, or they are too
    many: the whole reply is then refused."""
    known = _property_names(schema)
    for _ in range(SETTLE_LIMIT):
        errors = sorted(Draft7Validator(schema).iter_errors(value), key=lambda e: (len(e.absolute_path), list(map(str, e.absolute_path))))
        if not errors:
            return True
        if not _settle_one(value, errors[0], settled, known, schema):
            return False
    return False


def _settle_one(value, error, settled, known, schema):
    path = list(error.absolute_path)
    top = path[0] if path else None
    interview = isinstance(value, dict) and value.get("decision") == "continue_interview"
    if top == "confirmation" and not interview:
        return False  # what approves or pauses is never repaired
    if top not in (None, "confirmation", "intent", "starting_equipment", "choice_turn"):
        return False

    def note(kind, at):
        settled.notes.append([kind, ".".join("#" if isinstance(p, int) else p if p in known else "*" for p in at)])

    def aside(at):
        """Take a part out that records nothing."""
        gone = _at(value, at[:-1]).pop(at[-1])
        # A claim taken out goes unchecked (#1325), so it is counted by itself.
        note("claim" if at[:2] == ["choice_turn", "refused"] and len(at) < 4 and not _empty(gone) else "aside", at)
        return True

    def refuse(at, choice_id, **more):
        """Leave a block out that the narration may claim: one typed problem."""
        gone = _at(value, at[:-1]).pop(at[-1])
        settled.refused.append(dict({"choice_id": choice_id, "problem": "not_offered", "options": [gone]}, **more))
        note("refused", at)
        return True

    if error.validator == "additionalProperties":
        extra = [k for k in error.instance if k not in error.schema["properties"]]
        for key in [k for k in extra if _echo(error.schema, k, error.instance[k])]:
            extra.remove(key)
            error.instance.pop(key)
            note("echo", path + [key])
        # What ends on a player's approval keeps the shallow rule: a clear sent at a wrong place is corrected there.
        nothing = _empty if value.get("decision") == "finalize_character" else _holds_nothing
        if path == ["intent", "ability_scores"] and not all(map(nothing, (error.instance[k] for k in extra))):
            return refuse(path, "ability_scores", problem="refused", why="ability_scores holds method and assignment only")
        # A value here may be the player's choice, which the narration may call recorded: it is refused. Sent again at
        # the same place it is set aside, but never on a finalize. A part that records nothing either way is not.
        records = top not in ("confirmation", "choice_turn") and path[:2] != ["intent", "considering"]
        for key in extra:
            place = path + [key]
            if not records or nothing(error.instance[key]):
                aside(place)
            elif tuple(place) in settled.told and value.get("decision") != "finalize_character":
                error.instance.pop(key)
                note("unread", place)
            else:
                settled.unread.append(tuple(place))
                refuse(place, ".".join(map(str, place)), problem="not_read",
                       why="the game does not read this part; send what it holds in its own field, or leave it out")
        return True
    if error.validator == "required":
        if not path and "version" not in error.instance:
            error.instance["version"] = 1  # the form has one version, so leaving it out says nothing (replay52)
            note("absent", ["version"])
            return True
        blank = {"confirmation": {"player_message_index": None, "whole_build_approved": False}}
        if path == ["confirmation"]:
            blank = blank["confirmation"]
        elif path == ["choice_turn"]:
            blank = {"asks": [], "refused": [], "offers": [], "options": []}
        elif path[:2] in (["choice_turn", "refused"], ["choice_turn", "options"]) and len(path) == 3:
            return aside(path)  # half a claim is none
        elif path or not interview:
            return False
        missing = [name for name in error.validator_value if name not in error.instance]
        if any(name not in blank for name in missing):
            return False
        error.instance.update({name: copy.deepcopy(blank[name]) for name in missing})
        note("absent", path + missing[:1])
        return True
    if not path:
        return False
    if top == "confirmation":
        if path[1:] and path[1] not in ("player_message_index", "whole_build_approved"):
            return False
        aside(path[:2])  # what is taken out is absent, and reads as null and false
        return True
    if top == "choice_turn":
        return aside(path[:3])
    if error.instance is None and not isinstance(path[-1], int):
        return aside(path)  # nothing sent: it keeps what is recorded
    if top == "intent" and len(path) > 1:
        field = path[1]
        if field in ("class_key", "species_key", "background_key"):
            return refuse(path[:2], field, offered=[k for k in error.schema.get("enum") or [] if k is not None])
        if field == "considering":
            return aside(path[:3])
        if field == "choices" and len(path) > 2:
            if len(path) == 3 and _echo(schema["properties"]["intent"]["properties"]["choices"], path[2], error.instance):
                value["intent"]["choices"].pop(path[2])
                note("echo", path)
                return True
            return refuse(path[:3], path[2], problem="not_a_list")
        if field == "ability_scores":
            if path[2:] == ["method"]:
                return refuse(path[:2], "ability_scores", offered=list(error.schema.get("enum") or []))
            if path[2:] == ["assignment"]:
                return refuse(path, "ability_scores.assignment", problem="refused", why="the assignment is an object of the six scores")
            return len(path) == 2 and refuse(path, "ability_scores", problem="refused", why="ability_scores is an object")
    if top == "starting_equipment" and len(path) > 1:
        return refuse(path[:2], "starting_equipment." + path[1], problem="refused", why="wrong type")
    return False


def parse_startup_response(text, *, latest_user_index, scoped=False, settled=None):
    """Check wire shape/reference; the caller supplies its actual user index.
    scoped: the engine path (D-CREATE-COST-5): the response carries the blocks it adds or changes (D-CREATE-FLEX-3)
    instead of a sheet; the caller merges them, then calls check_finalize. settled (a Settled): a fault that costs only
    its own place is settled there and reported in it (#2090 B3), instead of refusing the reply."""
    if scoped and settled is not None:
        schema = _scoped_reply_schema()
        sent = _parse_object(text, {})
        value = copy.deepcopy(sent)
        try:
            clean = _settle_reply(value, schema, settled)
        except Exception as fault:  # a shape nobody thought of: refused whole, logged with its class only (NEQ-OPS-05)
            from utils.enhanced_logger import file_only
            file_only(f"STARTUP_NOTE settle failed: {type(fault).__name__}", category="startup")
            clean = False
        if not clean:
            settled.__init__(settled.told)
            value = _validate(sent, schema)  # refused whole, for all that was sent
        return _check_engine_response(value, latest_user_index, settled)
    value = _parse_object(text, _scoped_reply_schema() if scoped else startup_response_schema())
    if scoped:
        return _check_engine_response(value, latest_user_index)
    confirmation = value["confirmation"]
    index = confirmation["player_message_index"]
    if value["decision"] == "finalize_character":
        if (confirmation["whole_build_approved"] is not True
                or value["character"] is None
                or type(index) is not int
                or type(latest_user_index) is not int
                or index != latest_user_index):
            raise ValueError("Finalization requires whole-build approval of the latest actual player input and a character")
        if value["origin"] is None or value["starting_equipment"] is None:
            raise ValueError("Finalization requires origin (class_key, background_key) and starting_equipment "
                             "(the chosen package keys, slot_picks and equipped)")
        if scoped and (value["origin"]["class_key"], value["origin"]["background_key"]) != (
                value["intent"]["class_key"], value["intent"]["background_key"]):
            raise ValueError("Finalization requires origin class_key and background_key equal to intent's")
    elif value["character"] is not None or confirmation["whole_build_approved"]:
        raise ValueError("An interview response cannot approve or contain a character")
    elif value["origin"] is not None or value["starting_equipment"] is not None:
        raise ValueError("An interview response has origin and starting_equipment null; they are set at finalization")
    elif value["decision"] == "pause_setup" and (
            type(index) is not int or type(latest_user_index) is not int
            or index != latest_user_index):
        raise ValueError("A pause must cite the latest actual player input, which asked to stop")
    elif index is not None and (type(index) is not int or index != latest_user_index):
        raise ValueError("Confirmation reference must be null or the latest actual player input")
    return value


def _check_engine_response(value, latest_user_index, settled=None):
    confirmation = value["confirmation"]
    index = confirmation["player_message_index"]
    if value["decision"] == "finalize_character":
        if (confirmation["whole_build_approved"] is not True
                or type(index) is not int or type(latest_user_index) is not int
                or index != latest_user_index):
            raise StartupContractError("Finalization requires whole-build approval of the latest actual player input", "finalize_approval")
    elif confirmation["whole_build_approved"] and value["decision"] == "pause_setup":
        raise StartupContractError("An interview response cannot approve the build", "approve_interview")
    elif value["decision"] == "pause_setup" and (
            type(index) is not int or type(latest_user_index) is not int
            or index != latest_user_index):
        raise StartupContractError("A pause must cite the latest actual player input, which asked to stop", "pause_index")
    elif index is not None and (type(index) is not int or index != latest_user_index):
        if settled is not None:
            confirmation["player_message_index"] = None  # it approves nothing here
            settled.notes.append(["aside", "confirmation.player_message_index"])
            return value
        raise StartupContractError("Confirmation reference must be null or the latest actual player input", "confirm_index")
    return value


def check_finalize(value):
    """A finalize's blocks, as the reply and the recorded ones leave them together."""
    equipment, creative = value["starting_equipment"], value["creative"]
    if (any(not creative.get(k) for k in ("name", "alignment", "personality_traits", "ideals", "bonds", "flaws"))
            or equipment["background_package"] is None or equipment["class_package"] is None):
        raise StartupContractError(
            "Finalization requires creative (name, alignment, personality_traits, ideals, bonds, "
            "flaws) and starting_equipment (the chosen package keys, slot_picks and equipped)", "finalize_fields")
    intent = value["intent"]
    missing = [k for k in ("class_key", "species_key", "background_key", "ability_scores") if intent.get(k) is None]
    if missing or (intent["ability_scores"] or {}).get("assignment") is None:
        raise StartupContractError("Finalization requires the intent's class_key, species_key, background_key and "
                                   "ability_scores (method and assignment)", "finalize_intent")


def parse_startup_review(text, *, decision=None):
    """Validate the independent review, without treating prose as a verdict.

    An accepted continue_interview may also need the player: publishing it asks
    them (#887). For any other decision, or none given, that pair stays invalid,
    so an accepted finalize_character is never saved without the player's answer."""
    value = _parse_object(text, STARTUP_REVIEW_SCHEMA)
    if (value["accepted"] and value["needs_player_clarification"]
            and decision != "continue_interview"):
        raise ValueError("An accepted proposal cannot still need player clarification")
    if not value["accepted"] and not value["feedback"].strip():
        raise ValueError("A rejected proposal requires corrective feedback")
    return value


def parse_startup_checkpoint(messages):
    """Read the latest valid code-authored record without changing history.

    Old unstructured histories return None. Invalid-only records raise a
    diagnostic for the wizard to reconcile using real history and files.
    Assistant or user JSON cannot become a code-authored progress record.
    """
    if not isinstance(messages, list):
        raise ValueError("Startup history must be a message list")
    latest = None
    invalid = None
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "system":
            continue
        try:
            record = json.loads(message.get("content", ""))
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(record, dict) or "startup_checkpoint_version" not in record:
            continue
        try:
            _validate(record, STARTUP_CHECKPOINT_SCHEMA)
        except ValueError as exc:
            invalid = exc
        else:
            latest = record
    if latest is None and invalid is not None:
        raise invalid
    return latest
