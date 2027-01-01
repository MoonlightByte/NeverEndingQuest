"""D-1323-1: offline casting payment and archived origin grants.

Provider calls are scripted; networking and operator credentials are forbidden
by the existing wizard fixture. Resource subtraction uses the real NQL binary.
"""
import copy
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_startup_review_provenance import ROOT, wizard  # noqa: F401


NAME = "Magic Initiate (Wizard)"
BINDING = [{"spell": "longstrider", "resource": NAME}]


@pytest.fixture(autouse=True)
def offline(wizard, monkeypatch):
    from core.nql import creation_scope

    # Load the repository's actual choice tables, without using a live save.
    original = creation_scope._Data
    previous = __import__("os").getcwd()
    monkeypatch.chdir(ROOT)
    data = original()
    monkeypatch.chdir(previous)
    monkeypatch.setattr(creation_scope, "_Data", lambda: copy.deepcopy(data))
    return data


@pytest.mark.parametrize("choice,expected", [
    ({"kind": "feature", "featureName": NAME}, {"featureUseDelta": {NAME: -1}}),
    ({"kind": "slot", "level": 1}, {"spellSlotDelta": {"level1": -1}}),
    ({"kind": "slot", "level": 9}, {"spellSlotDelta": {"level9": -1}}),
])
def test_casting_payment(choice, expected):
    from core.nql.resources import casting_resource_delta
    assert casting_resource_delta(choice) == expected


@pytest.mark.parametrize("choice,message", [
    (None, "must be an object"), ([], "must be an object"),
    ({}, "kind must be"), ({"kind": "other"}, "kind must be"),
    ({"kind": "feature"}, "requires featureName"),
    ({"kind": "feature", "featureName": ""}, "requires featureName"),
    ({"kind": "feature", "featureName": " "}, "requires featureName"),
    ({"kind": "feature", "featureName": 1}, "requires featureName"),
    *[({"kind": "slot", "level": level}, "integer level 1..9")
      for level in (None, 0, 10, -1, True, 1.0, "1")],
])
def test_casting_payment_refusals(choice, message):
    from core.nql.resources import casting_resource_delta
    with pytest.raises(ValueError, match=message):
        casting_resource_delta(choice)


def _archive(folder, data, sheet_path, background_key="sage"):
    from core.nql.creation_scope import _feat_spell_points
    background = data.backgrounds()[background_key]
    sid = next(sid for sid, point in _feat_spell_points(background, data)
               if point.get("kind") != "cantrip"
               and str(point.get("option_source", "")).startswith("spells:"))
    records = [
        ("assistant", {"decision": "finalize_character", "intent": {
            "species_key": "elf", "background_key": background_key,
            "choices": {sid: ["longstrider"]}}}),
        ("system", {"task_purpose": "startup_engine_build", "startup_id": "test"}),
        ("system", {"startup_checkpoint_version": 1, "startup_id": "test",
                    "character_path": str(sheet_path)}),
    ]
    (folder / "startup_conversation_archive_001.json").write_text(
        json.dumps([{"role": role, "content": json.dumps(record)}
                    for role, record in records]), encoding="utf-8")


def test_recovery_from_paired_archive(tmp_path, offline):
    from core.leveling.creation_picks import recover_feat_spell_bindings
    path = tmp_path / "hero.json"
    _archive(tmp_path, offline, path)
    sheet = {"feats": [{"name": NAME}, {"name": "Alert"}]}
    assert recover_feat_spell_bindings(sheet, str(path), str(tmp_path))
    assert sheet["feats"] == [{"name": NAME, "grantedSpells": BINDING}, {"name": "Alert"}]


def test_recovery_without_archive_unchanged(tmp_path):
    from core.leveling.creation_picks import recover_feat_spell_bindings
    sheet = {"feats": [{"name": NAME}]}
    before = copy.deepcopy(sheet)
    assert not recover_feat_spell_bindings(sheet, str(tmp_path / "hero.json"), str(tmp_path))
    assert sheet == before


@pytest.mark.parametrize("feats", [
    [{"name": NAME, "grantedSpells": BINDING}, {"name": "Alert"}],
    [{"name": "Alert"}], [{"name": "Tough"}], [],
])
def test_bound_or_non_spell_feats_never_read_archive(feats, monkeypatch):
    from core.leveling import creation_picks
    def forbidden(*args):
        pytest.fail("Archive must not be read for this sheet")
    monkeypatch.setattr(creation_picks, "creation_picks", forbidden)
    sheet = {"feats": copy.deepcopy(feats)}
    assert not creation_picks.recover_feat_spell_bindings(sheet, "hero.json")
    assert sheet["feats"] == feats


def test_recovery_uses_origin_name_fallback(tmp_path, offline, monkeypatch):
    from core.nql import creation_scope
    from core.leveling.creation_picks import recover_feat_spell_bindings
    data = copy.deepcopy(offline)
    background = data.backgrounds()["sage"]
    background.pop("feat", None)
    origin = next(f for f in data.origins["origin_feats"]
                  if f["key"] == background["feat_ref"]["feat_key"])
    sheet = {"feats": [{"name": origin["name"]}]}
    path = tmp_path / "hero.json"
    _archive(tmp_path, data, path)
    monkeypatch.setattr(creation_scope, "_Data", lambda: data)
    assert recover_feat_spell_bindings(sheet, str(path), str(tmp_path))
    assert sheet["feats"][0]["grantedSpells"] == [
        {"spell": "longstrider", "resource": origin["name"]}]


def test_unpaired_archive_cannot_supply_binding(tmp_path, offline):
    from core.leveling.creation_picks import recover_feat_spell_bindings
    _archive(tmp_path, offline, tmp_path / "someone_else.json")
    sheet = {"feats": [{"name": NAME}]}
    assert not recover_feat_spell_bindings(sheet, str(tmp_path / "hero.json"), str(tmp_path))
    assert sheet == {"feats": [{"name": NAME}]}


@pytest.mark.parametrize("view", ["validator", "dm_flat", "dm_text"])
def test_all_context_views_keep_binding(view):
    from core.ai.character_sheet_compressor import format_flatlist
    from core.ai.conversation_utils import _feats_text
    from core.validation.compact_evidence import compact_sheet
    sheet = {"name": "Test Hero", "feats": [{"name": NAME, "grantedSpells": BINDING}]}
    text = {"validator": lambda: compact_sheet(sheet),
            "dm_flat": lambda: format_flatlist(sheet),
            "dm_text": lambda: _feats_text(sheet["feats"])}[view]()
    assert "grantedSpells" in text
    assert "longstrider" in text
    assert NAME in text


def test_updater_overrides_model_slot_payment_once(tmp_path, monkeypatch):
    from core.nql import resources
    from core.managers import effects_state
    updater = importlib.import_module("updates.update_character_info")
    sheet = json.loads((ROOT / "tests/fixtures/startup-authored-alden.json").read_text(
        encoding="utf-8"))["character"]
    sheet["feats"] = [{"name": NAME, "grantedSpells": BINDING,
                      "usage": {"current": 1, "max": 1, "refreshOn": "longRest"}}]
    sheet["spellcasting"]["spellSlots"]["level1"] = {"current": 2, "max": 2}
    path = tmp_path / "hero.json"
    path.write_text(json.dumps(sheet), encoding="utf-8")
    monkeypatch.setattr(updater, "get_character_path", lambda *args: str(path))
    monkeypatch.setattr(updater, "safe_json_load", lambda *args: {})
    monkeypatch.setattr(updater, "repair_character_data", copy.deepcopy)
    monkeypatch.setattr(updater, "load_conversation_history", lambda: [])
    monkeypatch.setattr(updater, "armor_contract_errors", lambda *args: [])
    monkeypatch.setattr(effects_state, "campaign_effects_migrated", lambda: False)
    monkeypatch.setattr(updater, "USAGE_TRACKING_AVAILABLE", False)
    calls, deltas = [], []

    def scripted(task, provider, **kwargs):
        calls.append(task)
        # Deliberately conflicting payments from the updater must both be replaced.
        content = json.dumps({"spellSlotDelta": {"level1": -1},
                              "featureUseDelta": {NAME: -2}})
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=content))], model="offline-script")

    def prepare(before, delta, *args, **kwargs):
        deltas.append(copy.deepcopy(delta))
        # Exercise actual resource arithmetic, not a fabricated engine result.
        outcome = resources.apply_deltas(copy.deepcopy(before), delta)
        assert outcome.ok, outcome.reason
        return delta, outcome.sheet, {"critical_warnings": [], "removed_fields": [],
                                      "schema_valid": True, "error_message": None}

    monkeypatch.setattr(updater, "capture_and_fanout", scripted)
    monkeypatch.setattr(updater, "prepare_character_delta", prepare)
    result = updater._update_character_info_unlocked(
        sheet["name"], "Casts the granted spell", "player", prepare_only=True,
        affects=["spellcasting"], casting_resource={"kind": "feature", "featureName": NAME})
    assert calls == ["T079"]
    assert deltas == [{"featureUseDelta": {NAME: -1}}]
    assert result["after"]["spellcasting"]["spellSlots"]["level1"]["current"] == 2
    assert result["after"]["feats"][0]["usage"]["current"] == 0
    assert json.loads(path.read_text(encoding="utf-8")) == sheet  # preparation does not commit


_EARLY = {"name": "Entangle", "description": "Reeds grip those in the area.", "source": "Ysolde Karr",
          "modifiers": [], "conditions": [], "incapacitates": False, "durationKind": "minutes", "durationValue": 1,
          "restKind": "none", "concentration": True, "caster": "Ysolde Karr", "onApply": [], "onRemove": []}


def _pay_opening(tmp_path, monkeypatch, effect, offered, slots=1, spell="entangle", friend=None, **fields):
    """The payment step of a fight that begins with "I cast Entangle around the eel": the real update of a real
    sheet file, only T079 is scripted. effect: what T079 adds to the sheet beside the payment, or None. friend:
    what an earlier action of the same reply adds to the sheet of Bero, who stands beside the hero."""
    from core.ai import action_handler
    from core.managers import concentration_runtime, effects_runtime, effects_state
    updater = importlib.import_module("updates.update_character_info")
    sheet = json.loads((ROOT / "tests/fixtures/startup-authored-alden.json").read_text(encoding="utf-8"))["character"]
    sheet.update(name="Ysolde Karr", temporaryEffects=[], hitPoints=5, **fields)
    sheet["spellcasting"]["spellSlots"]["level1"] = {"current": slots, "max": 2}
    path, other = tmp_path / "hero.json", tmp_path / "friend.json"
    path.write_text(json.dumps(sheet), encoding="utf-8")
    other.write_text(json.dumps({**{key: value for key, value in sheet.items() if key != "concentration"},
                                 "name": "Bero Vint"}), encoding="utf-8")
    tracker = {"module": "The_Salt_Pans", "partyMembers": ["Ysolde Karr"], "partyNPCs": [
        {"name": "Bero Vint", "role": "guide"}] if friend else [], "worldConditions": {
        "year": 1492, "month": "Springmonth", "day": 1, "time": "09:00:00"}}
    (tmp_path / "party_tracker.json").write_text(json.dumps(tracker), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    for module in (updater, effects_runtime, concentration_runtime):
        monkeypatch.setattr(module, "get_character_path",
                            lambda name, *args: str(other if name == "Bero Vint" else path), raising=False)
    for module in (effects_runtime, effects_state):
        monkeypatch.setattr(module, "campaign_effects_migrated", lambda: True)
    monkeypatch.setattr(updater, "load_conversation_history", lambda: [])
    logged = []
    monkeypatch.setattr(updater, "info", lambda text, **kwargs: logged.append(text))
    replies = [{} if added is None else {
        "effectChange": {"operation": "add", "effect": dict(_EARLY, **added), "remove": {}}}
        for added in ([friend] if friend else []) + [effect]]
    monkeypatch.setattr(updater, "capture_and_fanout", lambda *args, **kwargs: SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(replies[0])))], model="offline-script"))
    actions = [
        {"action": "updateCharacterInfo", "parameters": {
            "characterName": "Ysolde Karr", "changes": "Ysolde casts her spell.",
            "castingResource": {"kind": "slot", "level": 1, "spell": spell}}},
        {"action": "createEncounter", "parameters": {
            "openingAction": offered, "openingActionSource": "latest_player_message"}}]
    if friend:
        actions.insert(0, {"action": "updateCharacterInfo", "parameters": {
            "characterName": "Bero Vint", "changes": "Ysolde's spell takes hold on Bero."}})
    payments = action_handler.stage_encounter_payments(actions)
    if friend:
        laid = action_handler.process_action(actions[0], tracker, {}, [],
                                             action_context={"actions": actions, "current_index": 0})
        assert laid["status"] == "continue" and json.loads(other.read_text(encoding="utf-8"))["temporaryEffects"]
        replies.pop(0)
    result = action_handler._pay_encounter(payments, tracker, {}, [], None, None)
    saved = json.loads(path.read_text(encoding="utf-8"))
    return SimpleNamespace(
        result=result, payments=payments, slots=saved["spellcasting"]["spellSlots"]["level1"]["current"],
        running=[row["name"] for row in saved.get("temporaryEffects") or []],
        concentration=(saved.get("concentration") or {}).get("name"),
        held=[line for line in logged if line.startswith("OPENING_HOLD")])


@pytest.mark.parametrize("effect", [None, {}, {"conditions": ["restrained"]}], ids=["none", "in-words", "condition"])
@pytest.mark.parametrize("before", [None, "Speak with Animals", "Entangle"])  # the last: the same spell, cast earlier
def test_a_declared_opening_spell_is_paid_when_it_is_cast(tmp_path, monkeypatch, effect, before):
    fields = {"concentration": {"name": before, "group": "CN-1", "targets": ["Ysolde Karr"], "expiration": None}
              } if before else {}
    end = _pay_opening(tmp_path, monkeypatch, effect, "I cast Entangle around the eel.", **fields)
    assert end.result is None and end.payments["held"] == [0] and end.payments["committed"] == []
    # Nothing says that the spell runs, so the fight can cast it; what ran before goes on until then.
    assert (end.slots, end.running, end.concentration) == (1, [], before)
    line, = end.held
    assert "Ysolde Karr: entangle " in line and '{"spellSlotDelta": {"level1": -1}}' in line
    assert ("effect left out: Entangle" in line) == (effect is not None)


@pytest.mark.parametrize("effect,offered", [
    ({"modifiers": [{"stat": "attackRolls", "die": "1d4"}]}, "I strike the eel."),
    ({"onApply": [{"stat": "hitPoints", "delta": 5}]}, "I strike the eel."),
    ({"onRemove": [{"stat": "hitPoints", "delta": -5}]}, "I strike the eel."),
    ({"conditions": ["Invisible"]}, "I strike the eel."),
    ({}, None),  # the fight offers no declared act
], ids=["1d4", "on-apply", "on-remove", "invisible", "no-offer"])
def test_a_spell_that_already_counts_stays_paid_before_the_fight(tmp_path, monkeypatch, effect, offered):
    end = _pay_opening(tmp_path, monkeypatch, effect, offered)
    assert end.result is None and end.payments["committed"] == [0] and end.payments["held"] == []
    assert (end.slots, end.running, end.concentration, end.held) == (0, ["Entangle"], "Entangle", [])


_ON_A_FRIEND = {"name": "Shield of Faith", "description": "A shimmering field.",
                "modifiers": [{"stat": "armorClass", "value": 2}]}


@pytest.mark.parametrize("effect", [None, {"name": "Shield of Faith"}], ids=["nothing", "in-words"])
@pytest.mark.parametrize("before", [None, "Speak with Animals", "Shield of Faith"])
def test_a_spell_laid_on_a_friend_right_before_the_fight_is_paid(tmp_path, monkeypatch, effect, before):
    fields = {"concentration": {"name": before, "group": "CN-1", "targets": ["Mira Holt"], "expiration": None}
              } if before else {}
    end = _pay_opening(tmp_path, monkeypatch, effect, "I strike the eel.", spell="shield_of_faith",
                       friend=_ON_A_FRIEND, **fields)
    assert end.result is None and end.payments["committed"] == [0, 1] and end.payments["held"] == []
    assert (end.slots, end.concentration, end.held) == (0, "Shield of Faith", [])


def test_a_spell_on_a_friend_does_not_pay_for_the_one_that_is_declared(tmp_path, monkeypatch):
    end = _pay_opening(tmp_path, monkeypatch, {}, "I cast Entangle around the eel.", friend=_ON_A_FRIEND)
    assert end.result is None and end.payments["committed"] == [0] and end.payments["held"] == [1]
    assert (end.slots, end.running, end.concentration) == (1, [], "Shield of Faith")


@pytest.mark.parametrize("effect", [None, {}], ids=["none", "in-words"])
def test_an_opening_spell_without_a_slot_still_stops_the_fight(tmp_path, monkeypatch, effect):
    end = _pay_opening(tmp_path, monkeypatch, effect, "I cast Entangle around the eel.", slots=0)
    assert end.result["status"] == "needs_response"
    assert end.payments["held"] == [] and end.payments["committed"] == [] and end.payments["staged"] == [0]
    assert (end.slots, end.running, end.concentration, end.held) == (0, [], None, [])


# The use of a class feature: an invented one with a pool, and Rage, whose effect the engine owns.
_KILN = {"name": "Kiln Breath", "description": "You breathe out the heat of the kiln.", "usage": {
    "current": 2, "max": 2, "refreshOn": "longRest"}}
_RAGE = {"name": "Rage", "description": "You fly into a rage.", "usage": {"current": 2, "max": 2, "refreshOn": "shortRest"}}
_TYPED = {"kind": "feature", "featureName": "Kiln Breath"}


def _use_feature(tmp_path, monkeypatch, feature, pays, said, offered="I breathe on the eel and strike it.", others=(),
                 who="Ysolde Karr", **fields):
    """A reply whose hero uses a class feature and starts a fight, from the turn loop's staging to the payment step;
    real sheet files, only T079 is scripted (said). pays: the reply's castingResource, or None for words alone."""
    from core.ai import action_handler
    from core.managers import concentration_runtime, effects_runtime, effects_state
    updater = importlib.import_module("updates.update_character_info")
    sheet = json.loads((ROOT / "tests/fixtures/startup-authored-alden.json").read_text(encoding="utf-8"))["character"]
    sheet.update(name="Ysolde Karr", temporaryEffects=[], hitPoints=5, equipment=[], **fields)
    sheet["classFeatures"] = [json.loads(json.dumps(feature))]
    sheet["spellcasting"]["spellSlots"]["level1"] = {"current": 2, "max": 2}
    paths = {name: tmp_path / file for name, file in (("Ysolde Karr", "hero.json"), ("Bero Vint", "friend.json"))}
    for name, path in paths.items():
        path.write_text(json.dumps({**sheet, "name": name}), encoding="utf-8")
    tracker = {"module": "The_Salt_Pans", "partyMembers": ["Ysolde Karr"], "partyNPCs": [
        {"name": "Bero Vint", "role": "guide"}], "worldConditions": {
        "year": 1492, "month": "Springmonth", "day": 1, "time": "09:00:00"}}
    (tmp_path / "party_tracker.json").write_text(json.dumps(tracker), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    for module in (updater, effects_runtime, concentration_runtime):
        monkeypatch.setattr(module, "get_character_path", lambda name, *args: str(paths[name]), raising=False)
    for module in (effects_runtime, effects_state):
        monkeypatch.setattr(module, "campaign_effects_migrated", lambda: True)
    monkeypatch.setattr(updater, "load_conversation_history", lambda: [])
    asked, history = [], []

    def updater_model(*args, **kwargs):
        asked.append(json.dumps(kwargs["messages"]))
        mine = '"name\\\\\\": \\\\\\"Bero' not in asked[-1]
        return SimpleNamespace(model="offline-script", choices=[SimpleNamespace(message=SimpleNamespace(
            content=json.dumps(said if len(asked) == 1 or mine else {})))])

    monkeypatch.setattr(updater, "capture_and_fanout", updater_model)
    actions = [{"action": "updateCharacterInfo", "parameters": dict(
        {"characterName": who, "changes": "Uses the feature."}, **({"castingResource": pays} if pays else {}))},
        *others, {"action": "createEncounter", "parameters": {
            "openingAction": offered, "openingActionSource": "latest_player_message"}}]
    payments = action_handler.stage_encounter_payments(actions)
    result = None
    for index in list(payments["committed"]):  # as the turn loop runs them
        result = action_handler.process_action(
            actions[index], tracker, {}, history, action_context={"actions": actions, "current_index": index},
            opening_hold=action_handler.declared_use_hold(payments, index, tracker))
        assert result["status"] in ("continue", "needs_response")
    if payments["staged"]:
        result = action_handler._pay_encounter(payments, tracker, {}, history, None, None)
    saved = json.loads(paths[who].read_text(encoding="utf-8"))
    return SimpleNamespace(sheet=saved, left=(saved["classFeatures"][0].get("usage") or {}).get("current"),
                           slots=saved["spellcasting"]["spellSlots"]["level1"]["current"], asked=asked, history=history,
                           running=[row["name"] for row in saved["temporaryEffects"]], payments=payments,
                           stopped=(result or {}).get("status") == "needs_response",
                           lines=action_handler._encounter_payment_lines(payments))


_FORMS = {"typed": _TYPED, "typed-with-a-made-up-spell": dict(_TYPED, spell="kiln_breath"), "in-words": None}


@pytest.mark.parametrize("pays", _FORMS.values(), ids=_FORMS)
@pytest.mark.parametrize("effect", [None, {"name": "Kiln Breath"}], ids=["none", "in-words"])
def test_a_feature_declared_for_the_fight_is_left_to_the_fight(tmp_path, monkeypatch, pays, effect):
    said = {"featureUseDelta": {"Kiln Breath": -1}, **({"effectChange": {
        "operation": "add", "effect": dict(_EARLY, concentration=False, **effect), "remove": {}}} if effect else {})}
    end = _use_feature(tmp_path, monkeypatch, _KILN, pays, said)
    assert (end.left, end.running, end.stopped) == (2, [], False)
    assert end.lines.startswith("Not spent: Ysolde Karr's Kiln Breath use") and end.lines.endswith("in this reply: none.")
    assert "Typed castingResource" not in end.asked[0]


@pytest.mark.parametrize("pays", _FORMS.values(), ids=_FORMS)
@pytest.mark.parametrize("offered", ["I rage and strike the eel.", "I strike the eel."])
def test_a_feature_whose_effect_runs_is_paid_once_before_the_fight(tmp_path, monkeypatch, pays, offered):
    from core.effects.features import startable, start
    end = _use_feature(tmp_path, monkeypatch, _RAGE, pays and dict(pays, featureName="Rage"),
                       {"featureUseDelta": {"Rage": -1}}, offered=offered)
    assert (end.left, end.running, end.stopped) == (1, ["Rage"], False)
    # The fight has no second one to sell, and would charge nothing for it.
    assert startable(end.sheet) == [] and start(end.sheet, {"featureUseDelta": {"Rage": -1}}, [], None) == ({}, [], None)


@pytest.mark.parametrize("pays", _FORMS.values(), ids=_FORMS)
@pytest.mark.parametrize("feature,running", [(_KILN, []), (_RAGE, ["Rage"])], ids=["invented", "rage"])
@pytest.mark.parametrize("why", ["no-first-act", "a-friend-is-changed-too"])
def test_a_feature_used_before_the_fight_is_paid_once(tmp_path, monkeypatch, feature, running, pays, why):
    name = feature["name"]
    pays = pays and dict(pays, featureName=name)
    friend = [{"action": "updateCharacterInfo", "parameters": {"characterName": "Bero Vint", "changes": "Takes heart."}}]
    end = _use_feature(tmp_path, monkeypatch, feature, pays, {"featureUseDelta": {name: -1}},
                       **({"offered": None} if why == "no-first-act" else {"others": friend}))
    assert (end.left, end.running, end.stopped) == (1, running, False)
    assert "Not spent" not in end.lines


@pytest.mark.parametrize("said,left", [
    ({"featureUseDelta": {"Kiln Breath": -1}, "hpDelta": 3}, 1),  # it did something already
    ({"effectChange": {"operation": "add", "effect": dict(_EARLY, name="Kiln Breath", modifiers=[
        {"stat": "attackRolls", "value": 1}]), "remove": {}}}, 1),
], ids=["healed", "counts"])
def test_a_feature_that_already_did_something_is_paid_before_the_fight(tmp_path, monkeypatch, said, left):
    assert _use_feature(tmp_path, monkeypatch, _KILN, _TYPED, said).left == left


_CAST = {"name": "Spellcasting", "description": "You cast spells."}


@pytest.mark.parametrize("name", ["cure_wounds", "Cure Wounds", "cure wounds", "CURE_WOUNDS", "Cure Wounds [cure_wounds]"])
@pytest.mark.parametrize("feature", [_CAST, _KILN], ids=["spellcasting", "a-feature-with-uses"])
def test_a_real_spell_is_never_paid_as_a_feature(tmp_path, monkeypatch, feature, name):
    pays = {"kind": "feature", "featureName": feature["name"], "spell": name}
    end = _use_feature(tmp_path, monkeypatch, feature, pays, {"spellSlotDelta": {"level1": -1}}, offered=None)
    assert end.stopped and (end.left, end.slots) == (2 if feature is _KILN else None, 2)


@pytest.mark.parametrize("feature,said,left,slots", [
    (_CAST, {"spellSlotDelta": {"level1": -1}}, None, 1),  # no uses of its own, and the change spends a slot
    (_KILN, {"spellSlotDelta": {"level1": -1}}, 1, 1),
    (_KILN, {"spellSlotDelta": {"level1": 1}}, 2, 2),  # a slot comes back only through regainsSlots, as in words
], ids=["spellcasting", "a-feature-with-uses", "regained"])
def test_a_slot_that_the_change_of_a_feature_spends_stays_spent(tmp_path, monkeypatch, feature, said, left, slots):
    for offered in (None, "I breathe on the eel."):
        end = _use_feature(tmp_path, monkeypatch, feature, {"kind": "feature", "featureName": feature["name"]}, said,
                           offered=offered)
        assert (end.left, end.slots, end.stopped) == (left, slots, said["spellSlotDelta"]["level1"] > 0)


@pytest.mark.parametrize("pays", [_TYPED, None], ids=["typed", "in-words"])
@pytest.mark.parametrize("feature", [_KILN, _RAGE], ids=["invented", "rage"])
def test_a_feature_without_a_use_still_stops_the_fight(tmp_path, monkeypatch, feature, pays):
    name, spent = feature["name"], dict(feature, usage=dict(feature["usage"], current=0))
    end = _use_feature(tmp_path, monkeypatch, spent, pays and dict(pays, featureName=name), {"featureUseDelta": {name: -1}})
    assert end.stopped and (end.left, end.running) == (0, []) and end.history[-1]["content"].startswith("Rules Error: ")


@pytest.mark.parametrize("choice,said,left", [
    (_TYPED, {"featureUseDelta": {"kiln breath": -5}}, 5),  # points of a pool, as the change states them
    (dict(_TYPED, uses=3), {}, 7), (_TYPED, {}, 9), (_TYPED, {"featureUseDelta": {"Kiln Breath": 4}}, 9),
])
def test_a_typed_feature_payment_takes_the_stated_amount(tmp_path, monkeypatch, choice, said, left):
    pool = dict(_KILN, usage={"current": 10, "max": 10, "refreshOn": "longRest"})
    assert _use_feature(tmp_path, monkeypatch, pool, choice, said, offered=None).left == left


@pytest.mark.parametrize("last", [False, True], ids=["first-draft", "last-draft"])
def test_the_gate_lets_a_feature_payment_through(monkeypatch, last):
    import main
    updater = importlib.import_module("updates.update_character_info")
    monkeypatch.setattr(updater, "resolve_character_target", lambda name, role=None: (name, "player"))
    monkeypatch.setattr(updater, "get_character_path", lambda *args: "hero.json")
    monkeypatch.setattr(main, "safe_json_load", lambda path: {"classFeatures": [_KILN]})
    gate = lambda **choice: main._casting_resource_refusal([{"action": "updateCharacterInfo", "parameters": {
        "characterName": "Ysolde Karr", "castingResource": dict({"kind": "feature"}, **choice)}}], last)
    for pays in filter(None, _FORMS.values()):
        assert gate(**pays) is None
    unknown = "feature 'Unknown Art' is not on the sheet"
    assert gate(featureName="Unknown Art", spell="unknown_art") == unknown
    assert gate(featureName="Unknown Art") == (None if last else unknown)


def test_which_feature_payments_need_a_spell():
    from core.nql import resources

    feat = {"name": "Magic Initiate (Cleric)", "usage": {"current": 1, "max": 1}, "grantedSpells": [
        {"spell": "bless", "resource": "Magic Initiate (Cleric)"}]}
    sheet = {"classFeatures": [_KILN, {"name": "Old Lore"}], "feats": [feat],
             "racialTraits": [{"name": "Tide Song"}]}
    problem = lambda **choice: (resources.casting_resource_problem(dict({"kind": "feature"}, **choice), sheet) or [None])
    assert problem(featureName="Kiln Breath") == problem(featureName="kiln breath", spell="kiln_breath") == [None]
    assert problem(featureName=feat["name"], spell="bless") == [None]
    assert problem(featureName=feat["name"])[1].startswith("castingResource needs spell")
    assert problem(featureName="Kiln Breath", spell="bless")[0] == "feature_not_bound"
    # Nothing counts the uses of these: taken, and free.
    for name in ("Old Lore", "Tide Song"):
        assert problem(featureName=name) == [None] and resources.feature_use_delta(sheet, name, {}, None) == {}
    # An option without uses of its own is paid by the pool the change names.
    assert resources.feature_use_delta(sheet, "Tide Song", {}, {"Kiln Breath": -1}) == {
        "featureUseDelta": {"Kiln Breath": -1}}
    assert problem(featureName="Unknown Art") == ("missing_spell", "feature 'Unknown Art' is not on the sheet")
    assert resources.feature_use_paid(_TYPED, None) is None


def test_goodberry_cast_and_short_rest_do_not_heal_the_caster():
    from core.nql import resources

    sheet = {"name": "Gareth", "level": 1, "class": "Ranger", "hitPoints": 6, "maxHitPoints": 12,
             "hitDice": {"d10": 1}, "abilities": {"constitution": 14},
             "spellcasting": {"spellSlots": {"level1": {"current": 2, "max": 2}}}}
    cast = {"kind": "slot", "level": 1, "spell": "goodberry"}
    with pytest.raises(ValueError):
        resources.casting_resource_delta(dict(cast, level=0), sheet)
    for expected in (1, 0):
        result = resources.apply_deltas(sheet, resources.casting_resource_delta(cast, sheet))
        assert result.ok, result.reason
        rested = resources.rest([result.sheet], "short")
        assert rested.ok, rested.reason
        sheet, = rested.sheets
        assert sheet["spellcasting"]["spellSlots"]["level1"]["current"] == expected
        assert sheet["hitPoints"] == 6 and sheet["hitDice"] == {"d10": 1}
        assert not rested.rolls


@pytest.mark.parametrize("case,accepted", [
    ("wake", True), ("partial", False), ("complete", True), ("hp_only", True),
    ("condition_only", False), ("non_party", False), ("defeated", False),
    ("poison", False), ("held_poison", False), ("prone", True), ("seat22", True), ("seat22_577", True), ("cure", True),
    ("dead", False), ("independent_complete", True),
])
@pytest.mark.parametrize("provider", ["openai", "gemini"])
def test_revive_companion_with_declared_condition(tmp_path, monkeypatch, case, accepted, provider):
    import main
    import model_config
    from core.managers import checks_runtime, checks_state, effects_runtime
    from core.nql import game_clock
    from web import shared_state

    monkeypatch.setattr(model_config, "MODEL_PROVIDER", provider)
    updater = importlib.import_module("updates.update_character_info")
    sheet = json.loads((ROOT / "tests/fixtures/startup-authored-alden.json").read_text(
        encoding="utf-8"))["character"]
    sheet.update(name="Scout Kira", hitPoints=0, maxHitPoints=11, status="unconscious",
                 condition="unconscious", condition_affected=["unconscious"])
    affects = ["hitPoints", "condition"]
    changes = {"hpDelta": 1, "status": "alive"}
    extra = {}
    if case == "condition_only":
        changes, affects = "Becomes prone", ["condition"]
    elif case == "hp_only":
        changes, affects = "Regains 1 HP", ["hitPoints"]
    elif case in ("poison", "held_poison", "cure"):
        sheet["condition_affected"].append("poisoned")
        if case in ("poison", "cure"):
            changes = "Regains 1 HP and is cured of poison"
        if case == "cure":
            extra = {"condition": "none", "condition_affected": []}
    elif case in ("prone", "independent_complete"):
        changes = "Regains 1 HP and becomes prone"
        if case == "independent_complete":
            extra = {"condition": "prone", "condition_affected": ["prone"]}
    elif case in ("seat22", "seat22_577"):
        changes = "Regains 1 HP; wakes from unconsciousness"
    elif case == "dead":
        sheet["status"] = "dead"
    elif case == "partial":
        extra = {"condition_affected": []}
    elif case == "complete":
        extra = {"condition": "none", "condition_affected": []}
    params = dict(characterName="Scout Kira", affects=affects, changes=changes)
    oid = "occ:trial/scout_kira"
    party = {"partyMembers": ["Sylwen"], "partyNPCs": [] if case == "non_party" else [
        {"name": "Scout Kira", "occupantId": oid}]}
    outcome = "defeated" if case in ("non_party", "defeated") else "joined"
    world = {"occupants": [{"id": oid, "kind": "person", "tally": [{"outcome": outcome}]}]}
    (tmp_path / "live_state.json").write_text(json.dumps(world))
    path = tmp_path / "scout_kira.json"
    path.write_text(json.dumps(sheet), encoding="utf-8")
    monkeypatch.setattr(updater, "get_character_path", lambda *args: str(path))
    monkeypatch.setattr(updater, "load_conversation_history", lambda: [])
    monkeypatch.setattr(updater, "USAGE_TRACKING_AVAILABLE", False)
    calls, schemas = [], []

    def scripted(task, client, **kwargs):
        calls.append(task)
        schemas.append(kwargs.get("response_schema"))
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
            content=json.dumps({"hpDelta": 1, **extra})))], model="offline-script")

    monkeypatch.setattr(updater, "capture_and_fanout", scripted)
    monkeypatch.setattr(updater.AICharacterValidator, "validate_and_correct_character_smart_with_result",
                        lambda self, candidate, **kw: SimpleNamespace(data=candidate, changed=False, success=True))
    # Seat22 API 563 and 577 actions, T079 replies from 780-782 and 797-799.
    monkeypatch.setattr(effects_runtime, "campaign_effects_migrated", lambda: True)
    monkeypatch.setattr(effects_runtime, "get_character_path", lambda *args: str(path))
    monkeypatch.setattr(checks_state, "CHECKS_STATE_PATH", str(tmp_path / "modules/checks_state.json"))
    party.update(worldConditions=dict(game_clock.START), module="The_Thornwood_Watch")
    (tmp_path / "party_tracker.json").write_text(json.dumps(party))
    shown, advances = [], []
    monkeypatch.setattr(shared_state, "emit_player_output", lambda row, **kw: shown.append(row) or True)
    monkeypatch.setattr(game_clock, "advance_minutes", lambda minutes, *a: advances.append(int(minutes)) or True)
    actions = [{"action": "updateCharacterInfo", "parameters": params}]
    if case != "seat22_577":
        actions.append({"action": "updateTime", "parameters": {"timeEstimate": 480}})
    # Beside a settlement the same change is worked out first and written later.
    from core.ai import action_handler
    try:
        carried, = action_handler.prepare_carried_changes(actions[:1], party, actions=actions)
    except effects_runtime.CharacterProposalDropped:
        carried = None
    assert (carried is not None) == accepted and json.loads(path.read_text(encoding="utf-8")) == sheet
    calls.clear(), schemas.clear()
    result = main.process_ai_response(json.dumps({"narration": "Fixture.", "actions": actions}),
                                      party, {}, [{"role": "user", "content": "Fixture"}])
    assert advances == ([480] if accepted and case != "seat22_577" else [])
    if accepted:
        assert "player_message" not in result
        assert shared_state.SAFE_ACTION_FAILURE_MESSAGE not in json.dumps(shown)
    note = checks_runtime.check_results_note(1)
    if case in ("wake", "seat22", "seat22_577", "prone"):
        assert note.count('{"characterName":"Scout Kira","hpAfter":1,"notApplied":["condition"]}') == 1
        assert "notApplied" not in json.dumps(shown)
        assert not checks_state.consume_results(2)
    else:
        assert not note
    if provider == "gemini":
        required = {"hpDelta" if key == "hitPoints" else key for key in affects}
        if case in ("wake", "partial", "complete", "prone", "seat22", "seat22_577", "independent_complete"):
            required.remove("condition")
        if "condition" in required:
            required.add("condition_affected")
        assert schemas
        for schema in schemas:
            assert set(schema["required"]) == required
            assert {"condition", "condition_affected"} <= schema["properties"].keys()
    saved = json.loads(path.read_text(encoding="utf-8"))
    if not accepted:
        assert calls == ["T079"] * 3 and saved == sheet
        return
    assert calls == ["T079"] and carried["before"] == sheet
    path.write_text(json.dumps(carried["after"]), encoding="utf-8")
    action_handler.finish_carried_changes([carried], party, [])
    assert json.loads(path.read_text(encoding="utf-8")) == saved
    assert checks_runtime.check_results_note(3) == note
    if case == "independent_complete":
        assert saved["condition_affected"] == ["prone"] and saved["condition"] == "prone"
        assert saved["hitPoints"] == 1
        return
    assert saved["hitPoints"] == 1 and saved["status"] == "alive"
    assert "unconscious" not in saved["condition_affected"] and saved["condition"] == "none"


def test_two_rows_of_one_short_name_are_asked_about_again():
    """Which map is meant is for the updater to say: its entry stays, and is refused and asked again as before."""
    updater = importlib.import_module("updates.update_character_info")
    sheet = {"equipment": [{"item_name": name, "quantity": 1} for name in ("Map (upper halls)", "Map (lower halls)")]}
    for last in (False, True):
        delta = {"equipment": [_less("Map")]}
        assert updater._drop_removals_not_asked(sheet, delta, "Hands over the map.", last) == []
        assert delta == {"equipment": [_less("Map")]}
        assert "not on the sheet" in updater._split_equipment_quantity_deltas(sheet, delta, True)[1]
        delta = {"equipment": [_less("Map (lower halls)")]}
        assert updater._drop_removals_not_asked(sheet, delta, "Hands over the map.", last) == []
        assert delta == {"equipment": [_less("Map (lower halls)")]}


def test_the_words_that_name_an_item():
    updater = importlib.import_module("updates.update_character_info")
    words = updater._name_words
    assert words("The Key of the 3 Guilds and Halls") == {"key", "guilds", "guild", "halls", "hall"}
    assert words("Sila\u2019s Axes") == {"axes", "axe", "ax"} and words("SILA'S KEY") == {"key"}
    assert words("Odrik's") == {"odrik"} and words("The 13") == set()

    def left_out(changes, *names):
        sheet = {"equipment": [{"item_name": name, "quantity": 1} for name in dict.fromkeys(names)]}
        return updater._drop_removals_not_asked(sheet, {"equipment": [_less(name) for name in names]}, changes, False)

    # The end of a word will do, from three letters on; so will any change for a name without a word.
    for changes, name in [("Eats two berries.", "Goodberry"), ("Drops the sword.", "Longsword"), ("Sells the bow.", "Shortbow"),
                          ("Throws an axe.", "Handaxe"), ("Throws both axes.", "Handaxe"), ("Leans on the staff.", "Quarterstaff"),
                          ("Burns the book.", "Spellbook"), ("Leaves the pack.", "Backpack"), ("Deals the cards.", "The 13")]:
        assert left_out(changes, name) == [], (changes, name)
    for changes, name in [("Lights one lamp.", "Potion of Healing"), ("Walks on.", "Potion of Healing"), ("Bends the bar.", "Scythe"),
                          ("No longer carries it.", "Nose Ring"), ("Throws the longsword.", "Sword"),
                          ("Lifts a hand.", "Handaxe"),
                          # Known limits: another word for the thing.
                          ("Loses the lockpicks.", "Thieves' Tools"), ("Uses a bandage.", "Healer's Kit")]:
        assert left_out(changes, name) == [name], (changes, name)
    # Two rows nobody named are a change about everything; one row said twice is still one pick.
    assert left_out("The jailers take all weapons and gear.", "Hammer Head", "Guild Key") == []
    assert left_out("Remove the bellows valve.", "Guild Key", "Guild Key") == ["Guild Key", "Guild Key"]
    # What is on no row is left out of it on the last try all the same.
    sheet = {"equipment": [{"item_name": name, "quantity": 1} for name in ("Hammer Head", "Guild Key")]}
    delta = {"equipment": [_less(name) for name in ("Hammer Head", "Bellows Valve", "Guild Key")]}
    assert updater._drop_removals_not_asked(sheet, delta, "The jailers take all of it.", True) == ["Bellows Valve"]
    assert [entry["item_name"] for entry in delta["equipment"]] == ["Hammer Head", "Guild Key"]


def _less(name, count=-1, **more):
    return dict({"item_name": name, "quantityDelta": count}, **more)


POTION = "Potion of Healing"
ONE_MORE = _less(POTION, 1)
HELD = {"Guild Key": 1, "Hammer Head": 1, "Torch": 5, "Rations (1 day)": 3, "Brunna's Thanks": 1, POTION: 2,
        "Hempen Rope (50 feet)": 1, "Silver bell clapper": 1, "Letter bearing the twisted-tree sigil": 1,
        "Brass Token of the Low Fire": 3, "Goodberry": 10, "Sila's Key": 1}
@pytest.mark.parametrize("changes,tries,kept,left_out", [
    # Everyday words: one word of the name is enough.
    ("Drank a healing potion.", [[_less(POTION)]], {POTION: 1}, None),
    ("Gave the potion to Kael.", [[_less(POTION)]], {POTION: 1}, None),
    ("Left the rope behind.", [[_less("Hempen Rope (50 feet)")]], {"Hempen Rope (50 feet)": 0}, None),
    ("Fitted the clapper into the North Tower bell.", [[_less("Silver bell clapper")]], {"Silver bell clapper": 0}, None),
    ("Handed the letter over to Maelo.", [[_less("Letter bearing the twisted-tree sigil")]],
     {"Letter bearing the twisted-tree sigil": 0}, None),
    ("Pays the sluice keeper with two tokens.", [[_less("Brass Token of the Low Fire", -2)]],
     {"Brass Token of the Low Fire": 1}, None),
    ("Eats two goodberries.", [[_less("Goodberry", -2)]], {"Goodberry": 8}, None),
    ("Eats two berries.", [[_less("Goodberry", -2)]], {"Goodberry": 8}, None),
    # A change about everything: rows nobody named go, alone or beside one that is named. A single one is a wrong pick.
    ("The jailers take all weapons and gear.", [[_less("Hammer Head"), _less("Torch", -5), _less("Guild Key")]],
     {"Hammer Head": 0, "Torch": 0, "Guild Key": 0}, None),
    ("The jailers take the torches and all other gear.", [[_less("Torch", -5), _less("Hammer Head"), _less("Guild Key")]],
     {"Hammer Head": 0, "Torch": 0, "Guild Key": 0}, None),
    # (As counts of 0 the whole sheet is refused, with or without this rule: "Critical array reduction".)
    ("Gives everything carried to the smith.", [[_less(name, -count) for name, count in HELD.items()]],
     dict.fromkeys(HELD, 0), None),
    ("The jailers take all weapons and gear.", [[_less("Hammer Head")]], {}, "Hammer Head"),
    # Two recorded evenings: the thing was not on the sheet, and another item was taken for it.
    ("Remove the iron-banded chest and its alchemical supplies from inventory. Add 1 Potion of Healing to inventory.",
     [[_less("Sila's Key"), ONE_MORE]], {POTION: 3}, "Sila's Key"),
    ("Remove 1 Uncorrupted heartwood staff. Remove 1 Vial of dryad tears.", [[_less("Silver bell clapper")]], {},
     "Silver bell clapper"),
    ("Returns the iron-banded chest to Sila.", [[_less("Sila's Key")]], {}, "Sila's Key"),
    # A name that is on no row is asked for again: the updater finds the right one, or takes the guild's key, or gives up.
    ("Drank a healing potion.", [[_less("Healing Potion")], [_less(POTION)]], {POTION: 1}, None),
    ("Drank a healing potion.", [[{"item_name": "Healing Potion", "quantity": 0}], [_less(POTION)]], {POTION: 1}, None),
    ("Gives the guild\u2019s key back.", [[_less("Guild's Key")], [_less("Guild Key")]], {"Guild Key": 0}, None),
    ("Remove the bellows valve and its bolts. Add 1 Potion of Healing.",
     [[_less("Bellows Valve"), ONE_MORE], [_less("Guild Key"), ONE_MORE]], {POTION: 3}, "Guild Key"),
    ("Remove the bellows valve and its bolts. Add 1 Potion of Healing.", [[_less("Bellows Valve"), ONE_MORE]] * 3,
     {POTION: 3}, "Bellows Valve"),
    ("Remove the bellows valve.", [[{"item_name": "Bellows Valve", "quantity": 0}]] * 3, {}, "Bellows Valve"),
    ("Remove the bellows valve.", [[{"item_name": "Guild Key", "quantity": 0}]], {}, "Guild Key"),
    ("Finds the torchbearer's bellows valve gone.", [[_less("Torch")]], {}, "Torch"),
    ("Remove the hammer head (item:1) and the bellows valve.", [[_less("hammer head"), _less("Guild Key")]],
     {"Hammer Head": 0}, "Guild Key"),
    ("Remove the hammer head, the bellows valve and the sluice pin.",
     [[_less("Hammer Head"), _less("Bellows Valve"), _less("Sluice Pin"), _less("Torch", -5)]] * 3, {"Hammer Head": 0},
     "Bellows Valve, Sluice Pin, Torch"),
    # A stack, some of it and all of it; the end in brackets may be missing in the updater's answer.
    ("Hands over 5 torches.", [[_less("Torches", -5)]], {"Torch": 0}, None),
    ("Eats one ration.", [[_less("Rations")]], {"Rations (1 day)": 2}, None),
    ("Eats 1 Rations (1 day).", [[_less("Ration (1 day)")]], {"Rations (1 day)": 2}, None),
    ("Walks on to the second forge.", [[_less("Rations (1 day)")]], {}, "Rations (1 day)"),
    # An item that has got a name of its own: by that name, and by its id.
    ("Drinks Brunna\u2019s thanks.", [[_less("Brunna's Thanks")]], {"Brunna's Thanks": 0}, None),
    ("Drinks the potion of healing (item:4).", [[_less(POTION, nql_id="item:4")]], {"Brunna's Thanks": 0}, None),
    ("Drinks the potion of healing (item:4).", [[_less("Brunna's Thanks")]], {"Brunna's Thanks": 0}, None),
    ("The hammer head is called Low Song from now on.",
     [[{"item_name": "Hammer Head", "quantity": 0},
       {"item_name": "Low Song", "item_type": "miscellaneous", "quantity": 1, "description": "It hums."}]],
     {"Hammer Head": 0, "Low Song": 1}, None),
    # What stays or comes is never asked about.
    ("Lights up the stair.", [[{"item_name": "Torch", "equipped": False}, ONE_MORE]], {POTION: 3}, None),
])
def test_only_what_the_change_names_leaves_the_sheet(tmp_path, monkeypatch, changes, tries, kept, left_out):
    """In an adventure nobody ships: a removal takes no item the change does not name, and the rest of the change and
    of the reply goes on. Only the log says so."""
    import main
    from core.ai import action_handler
    from core.managers import checks_runtime, checks_state, effects_runtime
    from core.nql import game_clock
    from web import shared_state

    updater = importlib.import_module("updates.update_character_info")
    who = "Tamsin Reed"
    sheet = json.loads((ROOT / "tests/fixtures/startup-authored-alden.json").read_text(encoding="utf-8"))["character"]
    row = {"item_type": "miscellaneous", "description": "From the guild.", "quantity": 1, "equipped": False}
    sheet.update(name=who, equipment=[dict(row, item_name=name, quantity=count, nql_id=f"item:{n}")
                                      for n, (name, count) in enumerate(HELD.items())])
    party = {"partyMembers": [who], "partyNPCs": [], "module": "The_Three_Cold_Forges",
             "worldConditions": dict(game_clock.START)}
    (tmp_path / "party_tracker.json").write_text(json.dumps(party))
    path = tmp_path / "tamsin_reed.json"
    path.write_text(json.dumps(sheet), encoding="utf-8")
    calls, advances, logged, shown = [], [], [], []
    log = updater.info
    monkeypatch.setattr(updater, "info", lambda text, **kw: (
        logged.append(text) if text.startswith("STOCK: ") else None, log(text, **kw)))

    def scripted(task, client, **kwargs):
        calls.append(task)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
            content=json.dumps({"equipment": tries[len(calls) - 1]})))], model="offline-script")

    monkeypatch.setattr(updater, "capture_and_fanout", scripted)
    for module in (updater, effects_runtime):
        monkeypatch.setattr(module, "get_character_path", lambda *args: str(path))
    monkeypatch.setattr(updater, "load_conversation_history", lambda: [])
    monkeypatch.setattr(updater, "USAGE_TRACKING_AVAILABLE", False)
    monkeypatch.setattr(updater.AICharacterValidator, "validate_and_correct_character_smart_with_result",
                        lambda self, candidate, **kw: SimpleNamespace(data=candidate, changed=False, success=True))
    monkeypatch.setattr(effects_runtime, "campaign_effects_migrated", lambda: True)
    monkeypatch.setattr(checks_state, "CHECKS_STATE_PATH", str(tmp_path / "modules/checks_state.json"))
    monkeypatch.setattr(shared_state, "emit_player_output", lambda row, **kw: shown.append(row) or True)
    monkeypatch.setattr(game_clock, "advance_minutes", lambda minutes, *a: advances.append(int(minutes)) or True)

    def stock(saved):
        out = {}
        for item in saved["equipment"]:
            out[item["item_name"]] = out.get(item["item_name"], 0) + item["quantity"]
        return {name: count for name, count in out.items() if count}

    left = {name: count for name, count in {**HELD, **kept}.items() if count}
    actions = [{"action": "updateCharacterInfo", "parameters": {"characterName": who, "changes": changes}},
               {"action": "updateTime", "parameters": {"timeEstimate": 10}}]
    # Worked out first and written later.
    carried, = action_handler.prepare_carried_changes(actions[:1], party, actions=actions)
    assert calls == ["T079"] * len(tries) and stock(carried["after"]) == left
    said = [f"STOCK: not removed from {who}'s sheet, because it is not there or the change does not name it: {left_out}"
            ] if left_out else []
    assert logged == said
    calls.clear(), logged.clear()
    # Written at once.
    main.process_ai_response(json.dumps({"narration": "Fixture.", "actions": actions}), party, {},
                             [{"role": "user", "content": "Fixture"}])
    assert calls == ["T079"] * len(tries) and advances == [10] and logged == said
    assert stock(json.loads(path.read_text(encoding="utf-8"))) == left
    assert not checks_runtime.check_results_note(1) and "emoved from" not in json.dumps(shown)
    # A change that comes from no storyteller's reply is carried out as it always was.
    if left_out == "Guild Key":
        calls.clear()
        path.write_text(json.dumps(sheet), encoding="utf-8")
        assert updater.update_character_info(who, changes, "player")
        assert stock(json.loads(path.read_text(encoding="utf-8"))) == {
            name: count for name, count in {**HELD, **kept, "Guild Key": 0}.items() if count}


@pytest.mark.parametrize("down,explicit", [("Scout Kira", False), ("Scout Kira", True), ("Sylwen", True)])
def test_short_rest_down_member_does_not_block_another(tmp_path, monkeypatch, down, explicit):
    from core.managers import checks_state, effects_runtime, rest_manager
    from core.nql import checks, genesis

    party = {"partyMembers": ["Sylwen"], "partyNPCs": [{"name": "Scout Kira"}]}
    paths, requested = {}, {}
    for name, role, die in (("Sylwen", "Rogue", 8), ("Scout Kira", "Ranger", 10)):
        sheet = {"name": name, "class": role, "level": 2, "hitPoints": 0 if name == down else 11,
                 "maxHitPoints": 17, "abilities": {"constitution": 12}, "hitDice": {f"d{die}": 2}}
        if name != down or explicit:
            requested[genesis.character_id(sheet)] = 1
        path = tmp_path / (name + ".json")
        path.write_text(json.dumps(sheet), encoding="utf-8")
        paths[name] = str(path)
    monkeypatch.setattr(effects_runtime, "_party_sheets", lambda party: ({}, paths))
    monkeypatch.setattr(effects_runtime, "process_effect_lifecycle", lambda *a, **kw: None)
    monkeypatch.setattr(rest_manager.game_clock, "declared_tick", lambda party: 100)
    monkeypatch.setattr(checks_state, "CHECKS_STATE_PATH", str(tmp_path / "checks_state.json"))
    monkeypatch.setattr(checks, "fresh_seed", lambda: (1, 2))
    result = rest_manager.execute_rest("short", party, hit_dice=requested, faces={"Sylwen": [3]})
    assert result["success"], result
    assert len(result["hit_dice_receipts"]) == 1
    for name in paths:
        saved = json.loads((tmp_path / (name + ".json")).read_text(encoding="utf-8"))
        if name == down:
            assert saved["hitPoints"] == 0 and list(saved["hitDice"].values()) == [2]
            assert (name in result["hit_dice_refused"]) == explicit
        else:
            assert result["hit_dice_receipts"][0].startswith(name)
            assert saved["hitPoints"] > 11 and list(saved["hitDice"].values()) == [1]
            if name == "Sylwen":
                assert saved["hitPoints"] == 15


# #2597: the storyteller's replies right after a finished fight, as captured (seat28 API 234: the
# foes were dead; seat24 API 242: the foes were alive and the party had fled).
AFTER_WON_FIGHT = (
    '{"narration":"The failed crossing gives the ambushers their moment. A bandit warrior and two bandits'
    " burst from the thornbushes, blades and mace flashing in the dark. Gareth's arrow snaps through the "
    'clearing, and Kira darts to your flank as the fight erupts.","actions":[{"action":"createEncounter",'
    '"parameters":{"encounterSummary":"The party\'s stealthy crossing failed, and the ambushers sprang the'
    'ir trap on the Bandit Trail. Combat has concluded: all three attackers are dead, and Hilda, Ranger G'
    'areth, and Scout Kira remain unharmed. Gareth fired three arrows and recovered one. The brush is dis'
    'turbed; the bodies and weapons remain. The party earned 50 XP each, already applied.","player":"hild'
    'a","npcs":["Ranger Gareth","Scout Kira"],"monsters":["Bandit Warrior","Bandit","Bandit"],"monsterKey'
    's":{"monster:0":"bandit_warrior","monster:1":"bandit","monster:2":"bandit"},"scene":{"participants":'
    '[{"participantKey":"player:0","participation":"active","initiativeEligible":true,"controller":"human'
    '"},{"participantKey":"npc:0","participation":"active","initiativeEligible":true,"controller":"actor_'
    'agent","side":"party"},{"participantKey":"npc:1","participation":"active","initiativeEligible":true,'
    '"controller":"actor_agent","side":"party"},{"participantKey":"monster:0","participation":"active","i'
    'nitiativeEligible":true,"controller":"actor_agent"},{"participantKey":"monster:1","participation":"a'
    'ctive","initiativeEligible":true,"controller":"actor_agent"},{"participantKey":"monster:2","particip'
    'ation":"active","initiativeEligible":true,"controller":"actor_agent"}],"relations":[{"subjectKey":"m'
    'onster:0","objectKey":"player:0","disposition":"hostile"},{"subjectKey":"monster:1","objectKey":"pla'
    'yer:0","disposition":"hostile"},{"subjectKey":"monster:2","objectKey":"player:0","disposition":"host'
    'ile"}],"objectives":[{"ownerKeys":["monster:0","monster:1","monster:2"],"kind":"defeat","targetKeys"'
    ':["player:0","npc:0","npc:1"],"status":"active"}],"disclosureGrants":[]}}}]}'
)
AFTER_FLED_FIGHT = (
    '{"narration":"The failed attempt carries you into the open before you can reach cover. Malarok turns'
    ' from the altar, the Voidstone\'s light washing across his face. \\"You creep toward my work and think'
    ' the stones will hide you? Kneel, and perhaps I will let you witness what comes next.\\" The bodyguar'
    "d steps between you and the altar as the corrupted wolf lowers its head. Kira's hand tightens on her"
    ' bow; the Withered Hart holds at the edge of the circle, silver light trembling along its antlers.",'
    '"actions":[{"action":"createEncounter","parameters":{"encounterSummary":"Sylwen\'s failed attempt to '
    'sneak toward the stone circle leaves her exposed. Malarok and his guards notice her and attack on si'
    'ght. Malarok mocks Sylwen as the fight begins. Scout Kira is with Sylwen; the Withered Hart watches '
    'from beyond the circle and does not join the fight.","player":"sylwen","npcs":["Scout Kira"],"monste'
    'rs":["Malarok the Corruptor","Elite Bandit Bodyguard","Corrupted Wolf"],"occupantIds":{"monster:0":"'
    'occ:The_Thornwood_Watch/NC05/malarok_the_corruptor","monster:1":"occ:The_Thornwood_Watch/NC05/elite_'
    'bandit_bodyguard","monster:2":"occ:The_Thornwood_Watch/NC05/corrupted_wolf","npc:0":"occ:The_Thornwo'
    'od_Watch/RO01/scout_kira"},"monsterKeys":{"monster:0":"malarok_the_corruptor","monster:1":"elite_ban'
    'dit_bodyguard","monster:2":"corrupted_wolf"},"scene":{"participants":[{"participantKey":"player:0","'
    'participation":"active","initiativeEligible":true,"controller":"human"},{"participantKey":"npc:0","p'
    'articipation":"active","initiativeEligible":true,"controller":"actor_agent","side":"party"},{"partic'
    'ipantKey":"monster:0","participation":"active","initiativeEligible":true,"controller":"actor_agent"}'
    ',{"participantKey":"monster:1","participation":"active","initiativeEligible":true,"controller":"acto'
    'r_agent"},{"participantKey":"monster:2","participation":"active","initiativeEligible":true,"controll'
    'er":"actor_agent"}],"relations":[{"subjectKey":"monster:0","objectKey":"player:0","disposition":"hos'
    'tile"},{"subjectKey":"monster:1","objectKey":"player:0","disposition":"hostile"},{"subjectKey":"mons'
    'ter:2","objectKey":"player:0","disposition":"hostile"}],"objectives":[{"ownerKeys":["monster:0","mon'
    'ster:1","monster:2"],"kind":"defeat","targetKeys":["player:0","npc:0"],"status":"active"}],"disclosu'
    'reGrants":[]}}}]}'
)
FIGHT_ENDS = "The last Bandit falls dead beneath the blow."


@pytest.fixture
def after_fight(tmp_path, monkeypatch):
    """process_ai_response with scripted actions and storyteller; the screen is what was delivered."""
    import main
    from core.ai import action_handler
    from core.managers import combat_manager, status_manager
    from core.nql import game_clock
    from web import shared_state

    party = {"partyMembers": ["Hilda"], "partyNPCs": [], "module": "The_Thornwood_Watch",
             "worldConditions": dict(game_clock.START)}
    (tmp_path / "party_tracker.json").write_text(json.dumps(party))
    ran, shown, notices, asked, status = [], [], [], [], []
    replies = []

    def process_action(action, *args, **kwargs):
        ran.append(copy.deepcopy(action))
        if action["action"] == "createEncounter":
            status_manager.status_processing_ai()
            combat_manager._display_combat_narration(FIGHT_ENDS)
            return {"status": "needs_post_combat_narration", "occupants_settled": True}
        if action["action"] == "updateCharacterInfo":  # as the engine refuses a non-recovery change (#1730)
            return {"status": "continue", "needs_update": True, "response_data": {"post_combat_refused": "loot"}}
        return {"status": "continue", "needs_update": True}

    def storyteller(history, **kwargs):
        asked.append(copy.deepcopy(history))
        return replies.pop(0)

    monkeypatch.setattr(action_handler, "process_action", process_action)
    monkeypatch.setattr(main, "get_ai_response", storyteller)
    monkeypatch.setattr(main, "_prepare_rebuilt_history_for_t067", lambda history, *a: (history, None))
    monkeypatch.setattr(main, "show_player_notice", lambda *a, **kw: notices.append(a))
    monkeypatch.setattr(shared_state, "emit_player_output", lambda row, **kw: (
        shown.append(row["content"]) if row["type"] == "narration" else notices.append(row)) or True)
    monkeypatch.setattr(status_manager.status_manager, "_status_callback",
                        lambda message, is_processing: status.append(is_processing))
    monkeypatch.setattr(main.process_ai_response, "_just_finished_combat", False, raising=False)

    def turn(first, *after, history=None):
        replies[:] = after
        for seen in (ran, shown, notices, asked, status):
            seen.clear()
        history = [{"role": "user", "content": "Fixture"}] if history is None else history
        result = main.process_ai_response(first, copy.deepcopy(party), {}, history)
        assert not replies
        return result

    def saved():
        with open(main.json_file, encoding="utf-8") as handle:
            return json.load(handle)

    return SimpleNamespace(turn=turn, saved=saved, ran=ran, shown=shown, notices=notices, asked=asked, status=status, main=main)


@pytest.mark.parametrize("captured", [AFTER_WON_FIGHT, AFTER_FLED_FIGHT], ids=["won", "fled"])
def test_automatic_reply_after_a_fight_starts_no_second_fight(after_fight, captured):
    reply = json.loads(captured)
    result = after_fight.turn(captured, captured)
    # The player's own turn started one fight; the automatic follow-up asked again and got none.
    assert [action["action"] for action in after_fight.ran] == ["createEncounter"]
    assert len(after_fight.asked) == 1
    # The screen has the finished fight's own lines, not the fight that never starts, and input is open.
    assert after_fight.shown == [FIGHT_ENDS] and not after_fight.notices
    assert after_fight.status[0] is True and after_fight.status[-1] is False
    # The main loop sends its ready signal for a saved assistant reply; the story text is not kept.
    assert result["role"] == "assistant" and json.loads(result["content"]) == {"narration": "", "actions": []}
    history = after_fight.saved()
    assert history[-1] == result and not [m for m in history if "narration" in m["content"] and m != result]
    # Once the player's next line is in, that turn can fight.
    after_fight.main._settle_before_player_turn([], SimpleNamespace(run=lambda history: None))
    after_fight.turn(captured, json.dumps({"narration": "Quiet.", "actions": []}))
    assert after_fight.ran == reply["actions"]
    assert after_fight.shown == [FIGHT_ENDS, "Quiet."]


def test_the_turn_loop_offers_the_hold_of_a_declared_feature(after_fight, monkeypatch):
    from core.ai import action_handler
    play, holds = action_handler.process_action, []
    monkeypatch.setattr(action_handler, "process_action", lambda action, *args, **kwargs: (
        holds.append((action["action"], kwargs.get("opening_hold"))) or play(action, *args, **kwargs)))
    use = {"action": "updateCharacterInfo", "parameters": {"characterName": "Hilda", "changes": "Uses Kiln Breath."}}
    for offered, hold in (("I breathe on the eel.", {"feature": True}), (None, None)):
        holds.clear()
        fight = {"action": "createEncounter", "parameters": {"monsters": ["Reed Eel"], "openingAction": offered}}
        monkeypatch.setattr(after_fight.main, "get_ai_response", lambda *args, **kwargs: json.dumps(
            {"narration": "Quiet.", "actions": []}))
        after_fight.turn(json.dumps({"narration": "", "actions": [use, fight]}))
        assert holds[0] == ("updateCharacterInfo", hold)


def test_automatic_reply_after_a_fight_keeps_its_other_actions(after_fight):
    reply = json.loads(AFTER_WON_FIGHT)
    time = {"action": "updateTime", "parameters": {"timeEstimate": 5}}
    plot = {"action": "updatePlot", "parameters": {"plotPointId": "PP002", "newStatus": "in progress"}}
    payment = {"action": "updateCharacterInfo", "parameters": {
        "characterName": "Hilda", "changes": "Casts a spell",
        "castingResource": {"kind": "slot", "level": 1, "spell": "hunter's mark"}}}
    mixed = json.dumps(dict(reply, actions=[time, payment, *reply["actions"], plot]))
    result = after_fight.turn(AFTER_WON_FIGHT, mixed)
    assert after_fight.ran[1:] == [time, plot]
    assert after_fight.shown == [FIGHT_ENDS] and not after_fight.notices
    assert result["role"] == "assistant"
    assert json.loads(result["content"]) == {"narration": "", "actions": [time, plot]}


@pytest.mark.parametrize("ends_in", ["input_poll", "welcome_after_the_line", "announcement_after_the_line"])
def test_player_can_fight_right_after_a_fight_ended_in_the_welcome(after_fight, monkeypatch, ends_in):
    main, history = after_fight.main, [{"role": "assistant", "content": "Welcome back."}]
    quiet = json.dumps({"narration": "Quiet.", "actions": []})
    flags = []

    def pump(when):
        def run(*args, **kwargs):
            if ends_in == when:
                after_fight.turn(AFTER_WON_FIGHT, quiet)
                flags.append(main.process_ai_response._just_finished_combat)
        return run

    # The real ordinary read (the web's, with its poll) and the real step between the line and its turn.
    from core.managers import checks_runtime, status_manager
    monkeypatch.setattr(main.sys, "stdin", SimpleNamespace(queue=None))
    monkeypatch.setattr(checks_runtime, "read_player_line", lambda read, prompt: (
        status_manager.run_input_poll_hook(), "I draw my sword and attack.")[1])
    monkeypatch.setattr(main, "_input_live_history", history)
    monkeypatch.setattr(main, "service_welcome_lifecycle", pump("input_poll"))
    monkeypatch.setattr(main, "finalize_welcome_before_player_turn", pump("welcome_after_the_line"))
    monkeypatch.setattr(main, "service_build_due", lambda live, turn_start=False: (
        pump("announcement_after_the_line")() if turn_start else None))
    boundary = SimpleNamespace(run=lambda live: False)
    assert main._read_ordinary_game_line(None, "> ", boundary, history) == "I draw my sword and attack."
    assert main._settle_before_player_turn(history, boundary) is history
    assert flags == [True]  # the fight before the player's turn did end, and left its mark
    after_fight.turn(AFTER_WON_FIGHT, quiet)
    assert after_fight.ran == json.loads(AFTER_WON_FIGHT)["actions"]
    assert after_fight.shown == [FIGHT_ENDS, "Quiet."]


@pytest.mark.parametrize("path", ["refused_update", "xp_echo"])
def test_dropped_fight_stays_out_of_history_beside_a_dropped_change(after_fight, monkeypatch, path):
    from core.nql import event_xp

    main, reply = after_fight.main, json.loads(AFTER_WON_FIGHT)
    encounter = {"encounterId": "TW02-E1", "combatState": {"completion": {"appliedRewards": {"Hilda": 50}}}}
    monkeypatch.setattr(main, "_agentic_post_combat_encounter", lambda party: (
        encounter if main.process_ai_response._just_finished_combat else None))
    if path == "refused_update":
        change = {"action": "updateCharacterInfo", "parameters": {"characterName": "Hilda", "changes": "Takes a mace"}}
    else:
        change = {"action": "awardExperience", "parameters": {"characterName": "Hilda", "amount": 50}}
        # Every awardExperience is refused before this filter today; lifted here to reach it.
        monkeypatch.setattr(event_xp, "problem", lambda actions, origin: None)
        monkeypatch.setattr(main, "_agentic_post_combat_xp_echo", lambda action, receipt: action == change)
    time = {"action": "updateTime", "parameters": {"timeEstimate": 5}}
    result = after_fight.turn(AFTER_WON_FIGHT, json.dumps(dict(reply, actions=[change, *reply["actions"], time])))
    assert [action["action"] for action in after_fight.ran].count("createEncounter") == 1
    assert after_fight.ran[-1] == time and after_fight.shown == [FIGHT_ENDS]
    assert json.loads(result["content"]) == {"narration": "", "actions": [time]}
    history = after_fight.saved()
    assert history[-1] == result and [m for m in history if m.get("post_combat_drop")]
    assert "createEncounter" not in json.dumps(history) and "burst from the thornbushes" not in json.dumps(history)


@pytest.mark.parametrize("case", ["settled", "earlier_turn", "damage_untold"])
def test_request_after_a_fight_drops_only_the_settled_check_note(after_fight, tmp_path, monkeypatch, case):
    from core.managers import checks_runtime, checks_state

    monkeypatch.setattr(checks_state, "CHECKS_STATE_PATH", str(tmp_path / "checks_state.json"))
    line = ("Hilda Stealth check: the game rolled 10; 10 +1 = 11 vs DC 13: fails by 2 "
            "[crossing the bandit trail quietly]")
    checks_state.write_checks_state(dict(checks_state.load_checks_state(), results=[line]))
    note = checks_runtime.check_results_note(0 if case == "earlier_turn" else 1)
    assert note.startswith("\nCHECK RESULTS (") and note.endswith(line + "\n")
    if case == "damage_untold":
        state = checks_state.load_checks_state()
        state["delivered"]["damageRows"] = [{"checkId": "c", "result": 1, "effect": "4 damage"}]
        checks_state.write_checks_state(state)
    told = "Dungeon Master Note: Current location: Bandit Trail (TW02)."
    history = [{"role": "assistant", "content": "Kira slips ahead."},
               {"role": "user", "content": told + note + " Player: roll"},
               {"role": "user", "content": "[COMBAT CONCLUDED - HISTORICAL RECORD]"}]
    quiet = json.dumps({"narration": "Quiet.", "actions": []})
    after_fight.turn(AFTER_WON_FIGHT, quiet, history=history)
    sent, = after_fight.asked
    assert sent[1]["content"] == told + ("" if case == "settled" else note) + " Player: roll"
    assert [sent[0], *sent[2:]] == [history[0], history[2]]
    # Only the request leaves it out: the history the game keeps still has the turn as it was.
    assert history[1]["content"] == told + note + " Player: roll"
    assert history[-1] == {"role": "assistant", "content": quiet}


SOLD = {"narration": "Smith Oda counts your nine javelins and pays you.", "actions": [
    {"action": "updateCharacterInfo", "parameters": {"characterName": "Mara", "changes": "Sold 9 javelins for 2 gold"}}]}
KEPT = "What already happened in your game is kept. Just continue when you're ready."


@pytest.fixture
def smithy(tmp_path, monkeypatch):
    """The first of three smithies in an adventure nobody has written. The sheet change and its refusal are the
    game's own; `delta` is what the sheet's model reads out of the storyteller's words."""
    import main
    from core.managers import effects_runtime
    from core.nql import game_clock
    from updates import update_character_info as updater
    from web import shared_state

    for name in ("schemas", "data", "prompts", "bin"):
        if not (tmp_path / name).exists():
            (tmp_path / name).symlink_to(ROOT / name)
    (tmp_path / "modules/conversation_history").mkdir(parents=True, exist_ok=True)
    path = tmp_path / "characters/mara.json"
    path.parent.mkdir(exist_ok=True)
    sheet = json.loads((ROOT / "tests/fixtures/startup-authored-alden.json").read_text(encoding="utf-8"))["character"]
    sheet.update(name="Mara", currency=dict(gold=1, silver=0, copper=0),
                 ammunition=[dict(name="Arrow", quantity=3, description="x")],
                 equipment=[dict(item_name="Javelin", item_type="weapon", description="x", quantity=1, equipped=False)])
    path.write_text(json.dumps(sheet))
    party = {"partyMembers": ["Mara"], "partyNPCs": [], "module": "Three_Cold_Forges",
             "worldConditions": dict(game_clock.START, currentLocationId="V01", currentLocation="Ashhand Smithy")}
    (tmp_path / "party_tracker.json").write_text(json.dumps(party))
    monkeypatch.chdir(tmp_path)
    game = SimpleNamespace(main=main, asked=[], shown=[], replies=[], delta={}, party=party,
                           sheet=lambda: json.loads(path.read_text()), before=sheet)
    for owner in (updater, effects_runtime):
        monkeypatch.setattr(owner, "get_character_path", lambda *args: str(path))
    monkeypatch.setattr(effects_runtime, "campaign_effects_migrated", lambda: True)
    monkeypatch.setattr(updater, "load_conversation_history", lambda: [])
    monkeypatch.setattr(updater, "USAGE_TRACKING_AVAILABLE", False)
    monkeypatch.setattr(updater, "capture_and_fanout", lambda *args, **kwargs: SimpleNamespace(choices=[SimpleNamespace(
        message=SimpleNamespace(content=json.dumps(game.delta)))], model="offline-script"))
    monkeypatch.setattr(updater.AICharacterValidator, "validate_and_correct_character_smart_with_result",
                        lambda self, candidate, **kwargs: SimpleNamespace(data=candidate, changed=False, success=True))
    monkeypatch.setattr(shared_state, "emit_player_output", lambda row, **kw: game.shown.append(row["content"]) or True)
    monkeypatch.setattr(main, "show_player_notice", lambda text, **kw: game.shown.append(text))
    monkeypatch.setattr(main, "_prepare_rebuilt_history_for_t067", lambda history, *a: (history, None))
    monkeypatch.setattr(main, "rebuild_conversation_for_current_party", lambda history, return_party=False: (history, party))

    def storyteller(history, **kwargs):
        game.asked.append(copy.deepcopy(history))
        return json.dumps(game.replies.pop(0) if len(game.replies) > 1 else game.replies[0])

    def turn(first, *after):
        game.replies[:], line = after, "I sell 9 javelins."
        result = main.process_ai_response(json.dumps(first), party, {}, [{"role": "user", "content": "Player: " + line}],
                                          player_input=line)
        if isinstance(result, dict) and result.get("status") == "review_exhausted":
            main._show_committed_followup_failure(result)
        return result

    monkeypatch.setattr(main, "get_ai_response", storyteller)
    game.turn = turn
    return game


@pytest.mark.parametrize("delta, line", [
    ({"equipment": [{"item_name": "Javelin", "quantityDelta": -9}], "currencyDelta": {"gold": 2}},
     "Javelin: Mara has only 1, so nothing was taken from the pack."),
    ({"ammunition": [{"name": "Arrow", "quantityDelta": -9}]},
     "Arrow: Mara has only 3, so nothing was taken from the pack."),
    ({"currencyDelta": {"gold": -5}}, "Mara doesn't have enough coins for that."),
    ({"spellSlotDelta": {"level1": -1}}, "That change to the character sheet was not made. " + KEPT),
])
def test_a_storyteller_who_repeats_a_refused_step_is_asked_again_once(smithy, delta, line):
    """The server's walk: "I sell 9 javelins" with one in the pack was asked again until the game was restarted, and
    each time the player read of the sale."""
    smithy.delta = delta
    smithy.turn(SOLD, SOLD)
    assert len(smithy.asked) == 1 and smithy.shown == [SOLD["narration"], line]
    assert smithy.sheet() == smithy.before
    # The history keeps both replies, the second without the words nobody read, and ends on the refusal.
    history = json.loads(Path(smithy.main.json_file).read_text(encoding="utf-8"))
    told = [json.loads(m["content"]) for m in history if m["role"] == "assistant"]
    assert told == [SOLD, dict(SOLD, narration="")]
    assert history[-1]["role"] == "user" and "already been shown" not in history[-1]["content"]


@pytest.mark.parametrize("sells", [False, True])
def test_a_storyteller_who_corrects_a_refused_step_is_told_as_before(smithy, monkeypatch, sells):
    from core.ai import action_handler

    smithy.delta = {"equipment": [{"item_name": "Javelin", "quantityDelta": -9}]}
    right = {"narration": "Oda takes the one you have.", "actions": []}
    if sells:  # the words come once the engine took the step
        right["actions"] = [{"action": "updateCharacterInfo", "parameters": {"characterName": "Mara", "changes": "Sold 1"}}]
        real = action_handler.process_action

        def process(action, *args, **kwargs):
            if action == right["actions"][0]:
                assert smithy.shown == [SOLD["narration"]]
                smithy.delta = {"equipment": [{"item_name": "Javelin", "quantityDelta": -1}], "currencyDelta": {"silver": 5}}
            return real(action, *args, **kwargs)
        monkeypatch.setattr(action_handler, "process_action", process)
    result = smithy.turn(SOLD, right)
    assert smithy.shown == [SOLD["narration"], right["narration"]] and json.loads(result["content"]) == right
    assert "already been shown to the player" in smithy.asked[0][-1]["content"]
    assert smithy.sheet()["currency"]["silver"] == (5 if sells else 0)


@pytest.mark.parametrize("sells", [False, True])
def test_the_words_of_a_step_that_counts_are_told_when_a_later_one_is_refused(smithy, monkeypatch, sells):
    """The one javelin is sold, nine arrows are not there: the player reads of the sale, then what was not done. Time
    that passed is no such step: the words would tell of a sale that never was."""
    from core.ai import action_handler
    from core.nql import game_clock

    monkeypatch.setattr(game_clock, "advance_minutes", lambda minutes, *a: True)
    real, deltas = action_handler.process_action, {
        "Sold 9 javelins for 2 gold": {"equipment": [{"item_name": "Javelin", "quantityDelta": -9}]},
        "Sold 1 javelin": {"equipment": [{"item_name": "Javelin", "quantityDelta": -1}], "currencyDelta": {"silver": 5}},
        "Sold 9 arrows": {"ammunition": [{"name": "Arrow", "quantityDelta": -9}]},
    }

    def process(action, *args, **kwargs):
        smithy.delta = deltas.get(action["parameters"].get("changes"), {})
        return real(action, *args, **kwargs)
    monkeypatch.setattr(action_handler, "process_action", process)

    def sale(changes):
        return {"action": "updateCharacterInfo", "parameters": {"characterName": "Mara", "changes": changes}}
    again = {"narration": "Oda takes the one you have and gives you five silver.", "actions": [
        sale("Sold 1 javelin") if sells else {"action": "updateTime", "parameters": {"timeEstimate": "5"}},
        sale("Sold 9 arrows")]}
    smithy.turn(SOLD, again)
    line = "Arrow: Mara has only 3, so nothing was taken from the pack."
    assert len(smithy.asked) == 1
    assert smithy.shown == [SOLD["narration"], *([again["narration"]] if sells else []), line]
    assert smithy.sheet()["currency"]["silver"] == (5 if sells else 0)
    assert smithy.sheet()["ammunition"] == smithy.before["ammunition"]
    history = json.loads(Path(smithy.main.json_file).read_text(encoding="utf-8"))
    told = [json.loads(m["content"]) for m in history if m["role"] == "assistant"]
    assert told == [SOLD, again if sells else dict(again, narration="")]
    assert history[-1]["role"] == "user" and ("already been shown" in history[-1]["content"]) is sells


@pytest.mark.parametrize("name, typed, line", [
    ("updatePlot", None, "That change to the quest log was not made. " + KEPT),
    ("storageInteraction", None, "Nothing was put away or taken out by that. " + KEPT),
    ("moveOccupant", None, "The last step of that did not happen. " + KEPT),
    ("rest", None, "That rest did not happen. " + KEPT),
    ("rest", {"code": "hit_dice_kept"}, "The rest counts, but not every Hit Die could be spent. " + KEPT),
    ("transferItem", {"code": "not_carrying", "character": "Mara"}, "Mara isn't carrying that."),
    ("transitionLocation", None, "You have not left this place. " + KEPT),
])
def test_every_kind_of_refused_step_ends_the_turn_the_second_time(smithy, monkeypatch, name, typed, line):
    from core.ai import action_handler

    ran = []

    def refuse(action, party, location, history, **kwargs):
        ran.append(action["action"])
        if action["action"] == "updateTime":
            return {"status": "continue", "needs_update": False}
        history.append({"role": "user", "content": "Refused."})
        smithy.main.save_conversation_history(history)
        return {"status": "needs_response", "needs_update": True, "response_data": {"refusal": typed} if typed else {}}

    monkeypatch.setattr(action_handler, "process_action", refuse)
    monkeypatch.setattr(smithy.main, "_process_fresh_dm_response", lambda reply, party, location, history, **kwargs: (
        kwargs.pop("require_full_review", None), smithy.main.process_ai_response(reply, party, location, history, **kwargs))[1])
    travels = name == "transitionLocation"
    step = {"action": name, "parameters": {"newLocation": "V02"} if travels else {}}
    first = {"narration": "First.", "actions": [step]}
    again = {"narration": "Second.", "actions": [step] if travels else [{"action": "updateTime", "parameters": {}}, step]}
    smithy.turn(first, again)
    assert len(smithy.asked) == 1 and ran == [name] + ([] if travels else ["updateTime"]) + [name]
    assert smithy.shown == ([] if travels else ["First."]) + [line]


@pytest.mark.parametrize("status", ["error", "exit", "needs_post_combat_narration"])
def test_the_words_held_after_a_refusal_come_before_whatever_ends_the_reply(smithy, monkeypatch, status):
    from core.ai import action_handler

    results = [{"status": "needs_response"}, {"status": status}]
    monkeypatch.setattr(action_handler, "process_action", lambda action, party, location, history, **kwargs: (
        history.append({"role": "user", "content": "Refused."}), results.pop(0))[1])
    step = {"action": "updatePlot", "parameters": {}}
    smithy.turn({"narration": "First.", "actions": [step]}, {"narration": "Second.", "actions": [step]},
                {"narration": "Third.", "actions": []})
    assert smithy.shown[:2] == ["First.", "Second."]
    assert smithy.shown[2:] == {"error": smithy.shown[2:3], "exit": [], "needs_post_combat_narration": ["Third."]}[status]


@pytest.fixture
def planner_packet(monkeypatch):
    """Capture the final planner packet after the regular spell index is built."""
    from core.ai import combat_agent as agent

    monkeypatch.chdir(ROOT)
    index = agent.load_srd_reference_index()
    first = index.entries[BINDING[0]["spell"]]["name"]
    pool = {"current": 1, "max": 1}
    hero = {"name": "Tess", "feats": [{"name": NAME, "grantedSpells": copy.deepcopy(BINDING),
                                      "usage": dict(pool)}],
            "spellcasting": {"preparedSpells": [first], "spellSlots": {"level1": dict(pool)}}}
    friend = dict(copy.deepcopy(hero), name="Glen")
    actors = [{"name": "Tess", "type": "player", "combatantId": "p"},
              {"name": "Glen", "type": "npc", "combatantId": "a"}]
    enc = {"creatures": actors, "combatState": {"revision": 2, "round": 1}}
    sheets = {"Tess": hero, "Glen": friend}
    captured = []

    def capture(task, fn, *, messages, **kwargs):
        assert task == "T096"
        captured.append(messages)
        ids = json.loads(messages[1]["content"])["requiredActorIds"]
        answer = json.dumps({"stateVersion": 2, "intents": [{"actorId": a} for a in ids]})
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=answer))])

    monkeypatch.setattr(agent, "capture_and_fanout", capture)

    def send(ids=("p",), correction=None, controller="human"):
        enc["combatState"]["controllers"] = {"p": {"controller": controller}}
        original = copy.deepcopy(sheets)
        refs = agent.build_contextual_spell_payload(sheets, ["Glen", "Tess"])
        agent.request_intent_batch(enc, sheets, {"actorIds": list(ids)}, "I wait.", refs, correction)
        assert original == sheets
        return captured.pop()

    return hero, send, index


@pytest.mark.parametrize("free,slot,expected", [
    (1, 0, "no slot remains but the free use is available. When the player asks to cast it, "
           "spend one featureUse with the feat's exact name and no spellSlot."),
    (0, 1, "the free use is spent but a level 1 slot is available. When the player asks to cast it, "
           "spend one level 1 spellSlot and no featureUse."),
    (1, 1, "a free use and a level 1 slot are available. When the player asks to cast it, "
           "use the free cast first. Spend one featureUse with the feat's exact name and no spellSlot."),
    (0, 0, "no slot or free use remains. If the player requests it, ask for another choice."),
])
def test_grant_payment_is_one_last_planner_message(planner_packet, free, slot, expected):
    hero, send, _ = planner_packet
    hero["feats"][0]["usage"]["current"] = free
    hero["spellcasting"]["spellSlots"]["level1"]["current"] = slot
    messages = send(("a", "p"), correction={"actorId": "p"})
    assert [m["role"] for m in messages] == ["system", "user", "system"]
    assert messages[-1]["content"] == (
        "Engine note: For the player's prepared spell in spellActionIndex[1], granted by feats[0], " + expected)
    assert len(send(("a",))) == 2
    assert len(send(controller="actor_agent")) == 2


def test_multiple_grants_use_the_packet_indices_and_fitting_slots(planner_packet):
    hero, send, index = planner_packet
    key = next(k for k, entry in index.entries.items() if entry["level"] == 2)
    hero["spellcasting"]["preparedSpells"].insert(0, index.entries[key]["name"])
    hero["feats"].append({"name": "Harbor gift", "grantedSpells": [{"spell": key, "resource": "Harbor gift"}],
                          "usage": {"current": 0, "max": 1}})
    messages = send()
    assert len(messages) == 3
    first, second = messages[-1]["content"].split("\n")
    assert first == ("Engine note: For the player's prepared spell in spellActionIndex[1], granted by feats[1], "
                     "no slot or free use remains. If the player requests it, ask for another choice.")
    assert second.startswith("Engine note: For the player's prepared spell in spellActionIndex[2], "
                             "granted by feats[0], a free use and a level 1 slot are available.")
    hero["spellcasting"]["spellSlots"]["level3"] = {"current": 1, "max": 2}
    lines = send()[-1]["content"].split("\n")
    assert "a level 3 slot is available" in lines[0] and "spend one level 3 spellSlot" in lines[0]
    assert lines[1] == second


def test_two_spells_sharing_one_grant_point_to_one_counter(planner_packet):
    hero, send, index = planner_packet
    key = next(k for k, entry in index.entries.items() if entry["level"] == 1 and k != BINDING[0]["spell"])
    hero["spellcasting"]["preparedSpells"].append(index.entries[key]["name"])
    feat = hero["feats"][0]
    feat["grantedSpells"].append({"spell": key, "resource": feat["name"]})
    messages = send()
    assert len(messages) == 3
    lines = messages[2]["content"].split("\n")
    assert len(lines) == 2
    assert lines[0].replace("spellActionIndex[1]", "spellActionIndex[2]") == lines[1]
    assert all("granted by feats[0], a free use" in line for line in lines)
    feat["usage"]["current"] = 0
    assert send()[2]["content"].count("granted by feats[0], the free use is spent") == 2


@pytest.mark.parametrize("case", ["unprepared", "known only", "unbound", "wrong pool", "missing count", "boolean",
                                  "no slots record", "invalid slots", "duplicate", "shadowed", "unavailable",
                                  "unmetered class feature", "unmetered feat"])
def test_grant_note_fails_to_the_original_packet(planner_packet, monkeypatch, case):
    from core.ai import combat_agent as agent

    hero, send, _ = planner_packet
    feat = hero["feats"][0]
    casting = hero["spellcasting"]
    if case == "unprepared":
        casting["spells"] = {"level1": casting.pop("preparedSpells")}
    elif case == "known only":
        casting["spells"] = {"level1": casting["preparedSpells"]}
        casting["preparedSpells"] = []
    elif case == "shadowed":
        hero["classFeatures"] = [{"name": NAME, "usage": {"current": 0, "max": 1}}]
    elif case == "unmetered class feature":
        hero["classFeatures"] = [{"name": NAME}]
    elif case == "unmetered feat":
        hero["feats"].insert(0, {"name": NAME})
    elif case == "unbound":
        del feat["grantedSpells"]
    elif case == "wrong pool":
        feat["grantedSpells"][0]["resource"] = "Elsewhere"
    elif case == "missing count":
        del feat["usage"]["current"]
    elif case == "boolean":
        feat["usage"]["current"] = True
    elif case == "no slots record":
        del casting["spellSlots"]
    elif case == "invalid slots":
        casting["spellSlots"] = []
    elif case == "duplicate":
        hero["feats"].append(copy.deepcopy(feat))
    elif case == "unavailable":
        def unavailable(*args):
            raise OSError("unavailable")

        monkeypatch.setattr(agent, "_grant_payment_note", unavailable)
    messages = send()
    assert len(messages) == 2
    monkeypatch.setattr(agent, "_grant_payment_note", lambda *args: None)
    assert messages == send()


@pytest.mark.parametrize("cls,order,total", [
    ("Bard", None, 3), ("Cleric", None, 4), ("Druid", None, 3),
    ("Sorcerer", None, 5), ("Warlock", None, 3), ("Wizard", None, 4),
    ("Druid", "Primal Order: Magician", 4), ("Cleric", "Divine Order: Thaumaturge", 5),
])
def test_cantrip_additions_not_total(cls, order, total):
    from core.managers.level_up_session import LevelUpSession, tables

    session = LevelUpSession("Orin", 3, 4)
    options = sorted({e["name"] for e in session._spells.values()
                      if e["level"] == 0 and cls in e["classes"]})
    known = options[:total - 1]
    session._sheet = dict(level=3, character_type="player", **{"class": cls},
                          classFeatures=[{"name": order}] if order else [],
                          spellcasting={"spells": {"cantrips": known}})
    session._settled = tables.settle(session._sheet, 4)
    packet = session._packet()
    assert packet["settled_by_the_rules"]["cantrips_known"] == tables.spell_counts(cls.lower(), 4)["cantrips"]
    points = {p["id"]: p for p in packet["choice_points"]}
    assert points["cantrips"]["count"] == 1
    assert all(f"{n} (0)" not in points["cantrips"]["options"] for n in known)
    if "prepared_spells" in points:
        assert points["prepared_spells"]["count"] == tables.spell_counts(cls.lower(), 4)["prepared"]
    if cls == "Druid":
        assert points["wild_shape_known_forms"]["count"] == 2
    if cls == "Wizard":
        assert points["spellbook"]["count"] == 2
    for bad in (options[-2:], known[:1]):
        assert session._take_choices({"cantrips": bad})[1] == ["cantrips"]
        assert "cantrips" not in session._choices
    assert session._take_choices({"cantrips": options[-1:]}) == ([], [])
    assert session._choices["cantrips"] == options[-1:]


@pytest.mark.parametrize("held", [0, 1, 2, 3, 6])
@pytest.mark.parametrize("character_type", ["player", "npc"])
def test_level_up_cantrip_gain_ignores_the_combined_sheet(held, character_type):
    from core.leveling import tables

    known = ["Light", "Fire Bolt", "Mending", "Mage Hand", "Message", "Friends"][:held]
    sheet = {"class": "Bard", "level": 3, "character_type": character_type,
             "spellcasting": {"spells": {"cantrips": known}}}
    before = copy.deepcopy(sheet)
    level = tables.settle(sheet, 4)
    assert [p["count"] for p in level.choice_points if p["id"] == "cantrips"] == [1]
    assert sheet == before
    sheet["level"] = 4
    assert not any(p["id"] == "cantrips" for p in tables.settle(sheet, 5).choice_points)


@pytest.mark.parametrize("actor", ["player", "npc"])
@pytest.mark.parametrize("held", ["Armor of Shadows", "Agonizing Blast, Armor of Shadows",
                                  "Armor of Shadows, Armor of Shadows"])
def test_level_up_excludes_owned_invocations_without_rewriting_old_choices(actor, held):
    from core.managers.level_up_session import LevelUpSession, tables

    session = LevelUpSession("Orin", 1, 2)
    session._sheet = {"class": "Warlock", "level": 1, "character_type": actor,
                      "classFeatures": [{"name": "Eldritch Invocations: " + held},
                                        {"name": "Other: Misty Visions", "description": "Devil's Sight"}]}
    before = copy.deepcopy(session._sheet)
    session._settled = tables.settle(session._sheet, 2)
    cid = "eldritch_invocations"
    point = next(p for p in session._packet()["choice_points"] if p["id"] == cid)
    assert "Armor of Shadows" not in point["options"]
    assert {"Agonizing Blast", "Misty Visions", "Devil's Sight"} <= set(point["options"])
    errors, refused = session._take_choices({cid: ["Agonizing Blast", "Armor of Shadows"]})
    assert refused == [cid] and "not one of the options" in errors[0]
    assert cid not in session._choices
    assert session._take_choices({cid: ["Agonizing Blast", "Misty Visions"]}) == ([], [])
    assert session._sheet == before


@pytest.mark.parametrize("level,kind", [(4, "asi_or_feat"), (7, "fighting_style")])
def test_level_up_uses_both_feat_records(level, kind):
    from core.leveling import choices, tables

    sheet = {"class": "Fighter", "subclass": "Champion", "level": level - 1,
             "feats": [{"name": "Alert"}, {"name": "Skilled"}],
             "classFeatures": [{"name": "Fighting Style: Defense"}]}
    point = next(p for p in tables.settle(sheet, level).choice_points if p["kind"] == kind)
    assert "Defense" not in point["options"]
    assert not choices.check_pick(point, "Defense", sheet, "fighter", level)[0]
    if level == 4:
        assert "Alert" not in point["options"]
        assert "Skilled" in point["options"]
    else:
        assert "Archery" in point["options"]


@pytest.mark.parametrize("cls,level,field,record,owned,other", [
    ("Paladin", 8, "classFeatures", "Fighting Style (Archery)", "Archery", "Defense"),
    ("Paladin", 8, "feats", "Fighting Style: Archery", "Archery", "Defense"),
    ("Fighter", 7, "classFeatures", "Fighting Style (Defense)", "Defense", "Archery"),
])
def test_level_up_reserves_legacy_styles_before_commit(cls, level, field, record, owned, other):
    from core.managers.level_up_session import LevelUpSession, tables

    session = LevelUpSession("Orin", level - 1, level)
    sheet = {"class": cls, "level": level - 1, "character_type": "player",
             "classFeatures": [{"name": "Fighting Style"}], "feats": []}
    if cls == "Fighter":
        sheet["subclass"] = "Champion"
    sheet[field].append({"name": record})
    before = copy.deepcopy(sheet)
    session._sheet = sheet
    session._settled = tables.settle(sheet, level)
    kind = "fighting_style" if level == 7 else "asi_or_feat"
    point = next(p for p in session._packet()["choice_points"] if p["kind"] == kind)
    assert owned not in point["options"] and other in point["options"]
    cid = point["id"]
    for name in (owned, other):
        value = name if level == 7 else {"feat": name}
        assert session._take_choices({cid: value})[1] == ([cid] if name == owned else [])
        assert (cid in session._choices) == (name == other)
    assert sheet == before
