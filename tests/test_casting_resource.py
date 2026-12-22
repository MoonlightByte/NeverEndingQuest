"""D-1323-1: offline casting payment and archived origin grants.

Provider calls are scripted; networking and operator credentials are forbidden
by the existing wizard fixture. Resource subtraction uses the real NQL binary.
"""
import copy
import importlib
import json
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
    assert calls == ["T079"]
    if case == "independent_complete":
        assert saved["condition_affected"] == ["prone"] and saved["condition"] == "prone"
        assert saved["hitPoints"] == 1
        return
    assert saved["hitPoints"] == 1 and saved["status"] == "alive"
    assert "unconscious" not in saved["condition_affected"] and saved["condition"] == "none"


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
