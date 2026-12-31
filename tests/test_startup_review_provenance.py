"""Offline startup replay: real schema/NQL, scripted model verdicts, no networking.

The synthetic authored fixture is the 2026-10-03 17:21:20.595263 response from
desktop-game-001. Only the fictional wire object is retained, not its capture,
request history, credentials, world settings or provider metadata.
"""
import copy
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import sys
import types

import pytest

ROOT = Path(os.environ.get("NEQ_STARTUP_TEST_ROOT", Path(__file__).resolve().parents[1]))
FIXTURE = Path(__file__).parent / "fixtures" / "startup-authored-alden.json"
CAPTURED_STYLE_NOTE = ("Fighting Style: Defense set in classFeatures "
                       "(was classFeatures 'Fighting Style (Defense)')")
SECOND_WIND_NOTE = "Second Wind usage None -> 2/2 shortRest (a Short Rest regains 1) (SRD level 1)"


def _style_entries(sheet):
    return [f["name"] for f in sheet.get("classFeatures") or [] if f["name"].startswith("Fighting Style")]


def _usage(sheet, name):
    return next(f for f in sheet["classFeatures"] if f["name"] == name).get("usage")


@pytest.fixture
def wizard(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Network and operator credential access forbidden")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(ROOT))
    for name in list(os.environ):
        if any(word in name.upper() for word in ("API_KEY", "TOKEN", "SECRET")):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NEQ_MULTI_MODEL_CAPTURE", "0")
    monkeypatch.setenv("NQL_APPLY_BINARY", str(ROOT / "bin" /
                       ("nql-apply.exe" if os.name == "nt" else "nql-apply")))
    keyring = types.ModuleType("keyring")
    keyring.get_keyring = lambda: keyring
    keyring.get_password = forbidden
    keyring.set_password = forbidden
    keyring.delete_password = forbidden
    monkeypatch.setitem(sys.modules, "keyring", keyring)
    spec = importlib.util.spec_from_file_location("config", ROOT / "config_template.py")
    config = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "config", config)
    spec.loader.exec_module(config)
    config.OPENAI_API_KEY = "offline-provenance-no-network"
    config.GEMINI_API_KEY = ""
    shutil.copytree(ROOT / "schemas", tmp_path / "schemas")
    (tmp_path / "prompts" / "leveling").mkdir(parents=True)
    shutil.copy2(ROOT / "prompts" / "leveling" / "leveling_info.txt",
                 tmp_path / "prompts" / "leveling" / "leveling_info.txt")
    from utils import startup_wizard
    import model_config
    # These rows drive the whole-reference path (#1278), kept as the rollback profile (D-CREATE-COST-4).
    monkeypatch.setattr(model_config, "STARTUP_REVIEW_MODE", "whole")
    monkeypatch.setattr(startup_wizard.api_client, "create_completion", forbidden)
    monkeypatch.setattr(startup_wizard, "capture_and_fanout", forbidden)
    return startup_wizard


@pytest.fixture
def authored():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_captured_author_replays_through_real_normalization(wizard, authored):
    original = copy.deepcopy(authored)
    assert authored["character"]["equipment_effects"] == []
    assert "savingThrowBonuses" not in authored["character"]
    candidate, provenance = wizard._prepare_startup_proposal(authored)
    assert authored == original
    # #569: the captured "Fighting Style (Defense)" is committed as level-up
    # writes it, so the engine grants Defense's +1 (Chain Mail 16 + 1; the gear is
    # Fighter package A, the authored Shield is not granted).
    assert candidate["character"]["armorClass"] == 17
    assert _style_entries(candidate["character"]) == ["Fighting Style: Defense"]
    assert candidate["character"]["maxHitPoints"] == 12
    assert candidate["character"]["equipment_effects"]
    assert candidate["character"]["savingThrowBonuses"]["constitution"] == 4
    engine = provenance["engine_projection"]
    assert engine["applied"] is True
    assert engine["armorClass"] == 17
    assert engine["equipment_effects"]["entries"] == candidate["character"]["equipment_effects"]
    from core.nql import stats
    totals = stats.totals(engine["status"])
    assert totals["save:constitution"] == candidate["character"]["savingThrowBonuses"]["constitution"]
    # The page of a companion gets the same finished totals (#2577).
    from web.npc_projection import npc_sheet_projection
    assert npc_sheet_projection(candidate["character"])["savingThrowBonuses"] == candidate["character"]["savingThrowBonuses"]
    # #704: the captured Second Wind "usage": null gets its level-1 pool.
    assert _usage(candidate["character"], "Second Wind") == {"current": 2, "max": 2, "refreshOn": "shortRest",
                                                              "shortRestRegain": 1}
    notes = provenance["mechanics_notes"]
    assert notes[:2] == [CAPTURED_STYLE_NOTE, SECOND_WIND_NOTE] and len(notes) == 3
    assert notes[2].startswith("armorClass 18 -> 17 (engine defense:")
    # Repeated projection, including a sheet already carrying identical totals.
    repeated, repeated_provenance = wizard._prepare_startup_proposal(authored)
    stable, stable_provenance = wizard._prepare_startup_proposal(candidate)
    assert repeated == stable == candidate
    assert repeated_provenance["engine_projection"] == engine
    assert stable_provenance["engine_projection"] == engine
    assert authored == original


@pytest.mark.parametrize("failure", ["unavailable", "gaps"])
def test_failed_or_incomplete_projection_has_no_engine_certificate(wizard, authored, monkeypatch, failure):
    from core.nql import armor_class
    # No engine total to fall back on: the authored one must already be right
    # (Chain Mail 16 + Shield 2 + Defense 1) for the ordinary-armor check.
    authored["character"]["armorClass"] = 19
    projection = armor_class.Projection(
        copy.deepcopy(authored["character"]), failure == "gaps",
        reason="offline unavailable" if failure == "unavailable" else "",
        gaps=["unknown armor"] if failure == "gaps" else [])
    monkeypatch.setattr(armor_class, "project", lambda sheet: projection)
    candidate, provenance = wizard._prepare_startup_proposal(authored)
    assert provenance["engine_projection"]["applied"] is False
    assert "status" not in provenance["engine_projection"]
    assert "equipment_effects" not in provenance["engine_projection"]
    assert candidate["character"]["equipment_effects"] == []
    assert "savingThrowBonuses" not in candidate["character"]


def test_narrow_engine_certificate_does_not_claim_other_effects(wizard, authored):
    effect = {"name": "Unverified damage boost", "type": "bonus", "target": "damage",
              "value": 99, "description": "Unverified", "source": "author"}
    authored["character"]["equipment_effects"] = [effect]
    candidate, provenance = wizard._prepare_startup_proposal(authored)
    # Authored gear is set aside at creation, its effects with it (W8).
    assert effect not in candidate["character"]["equipment_effects"]
    assert effect not in provenance["engine_projection"]["equipment_effects"]["entries"]
    assert provenance["engine_projection"]["equipment_effects"]["selector"] == {"target": "AC"}


def test_authored_hit_points_are_set_exactly_before_projection(wizard, authored):
    # #570: an authored maximum above the derivation is not kept. #696: the
    # projection status the reviewer sees carries the committed maximum.
    authored["character"]["hitPoints"] = authored["character"]["maxHitPoints"] = 13
    candidate, provenance = wizard._prepare_startup_proposal(authored)
    assert candidate["character"]["maxHitPoints"] == candidate["character"]["hitPoints"] == 12
    assert authored["character"]["maxHitPoints"] == 13
    assert provenance["hit_points"]["expected_maximum"] == 12
    assert provenance["hit_points"]["policy"].startswith("Set exactly")
    assert any(note.startswith("maxHitPoints 13 -> 12") for note in provenance["mechanics_notes"])
    assert any(note.startswith("hitPoints 13 -> 12") for note in provenance["mechanics_notes"])
    hp = provenance["engine_projection"]["status"]["resources"]["hp"]
    assert hp["maximum"] == hp["current"] == candidate["character"]["maxHitPoints"]


@pytest.mark.parametrize("cls, con, race, feats, expected", [
    ("Wizard", 8, "Human", [], 5),                               # 6 - 1
    ("Cleric", 12, "Dwarf", [], 10),                             # 8 + 1 + Dwarven Toughness 1
    ("Barbarian", 10, "Human", [], 12),
    ("Fighter", 14, "Human", ["Tough"], 12),                      # SRD 5.2.1 has no Tough feat
    ("Sorcerer", 1, "Human", [], 1),                              # 6 - 5
])
def test_level_one_hit_points_come_from_progression(wizard, authored, cls, con, race, feats, expected):
    sheet = copy.deepcopy(authored["character"])
    sheet["class"], sheet["race"] = cls, race
    sheet["abilities"]["constitution"] = con
    sheet["feats"] = [{"name": name, "description": "typed"} for name in feats]
    maximum, terms = wizard.expected_starting_hit_points(sheet)
    assert maximum == expected
    from core.leveling import tables
    die = tables.tables()["classes"][cls.casefold()]["hp_at_first_level_base"]
    assert terms[0] == f"{cls} d{die} maximum {die}"
    assert not any(term.startswith("Tough feat") for term in terms)


def test_only_level_one_sheets_are_derived(wizard, authored):
    sheet = copy.deepcopy(authored["character"])
    sheet["level"] = 2
    sheet["hitPoints"] = sheet["maxHitPoints"] = 21
    assert wizard.expected_starting_hit_points(sheet) == (None, [])
    provenance = {}
    result, notes = wizard.startup_mechanics(sheet, provenance=provenance)
    assert result["maxHitPoints"] == result["hitPoints"] == 21
    assert "hit_points" not in provenance
    assert not any("HitPoints" in note for note in notes)


def test_existing_hero_is_never_rederived(wizard, authored, monkeypatch, tmp_path):
    # A saved hero chosen at startup keeps its sheet: no startup_mechanics run.
    hero = copy.deepcopy(authored["character"])
    hero["hitPoints"] = hero["maxHitPoints"] = 15
    path = tmp_path / "saved-hero.json"
    path.write_text(json.dumps(hero), encoding="utf-8")
    monkeypatch.setattr(wizard, "startup_mechanics", lambda *a, **k: pytest.fail("existing hero re-derived"))
    monkeypatch.setattr(wizard, "_set_startup_progress", lambda *a, **k: None)
    commits = []
    monkeypatch.setattr(wizard, "_commit_startup_build",
                        lambda conversation, module, character, **k: commits.append(copy.deepcopy(character)))
    assert wizard._use_existing_startup_character([], "Test_Module", {"path": str(path)}) == hero["name"]
    assert commits == [hero]


@pytest.mark.parametrize("variant, was", [
    ("captured", "classFeatures 'Fighting Style (Defense)'"),
    ("canonical", None),
    ("feat_name", "feats 'Defense'"),
    ("feat_labelled", "feats 'Fighting Style: Defense'"),
    ("double_write", "classFeatures 'Fighting Style (Defense)', feats 'Defense'"),
])
def test_chosen_fighting_style_is_committed_as_level_up_writes_it(wizard, authored, variant, was):
    # #569: the engine grants Defense's +1 only for "Fighting Style: Defense". The
    # entries recording the style are replaced by that one entry, never kept beside it.
    sheet = authored["character"]
    assert sheet["classFeatures"][0]["name"] == "Fighting Style (Defense)"
    if variant == "canonical":
        sheet["classFeatures"][0]["name"] = "Fighting Style: Defense"
    elif variant in ("feat_name", "feat_labelled"):
        moved = sheet["classFeatures"].pop(0)
        moved["name"] = "Defense" if variant == "feat_name" else "Fighting Style: Defense"
        sheet["feats"] = [moved]
    elif variant == "double_write":
        sheet["feats"] = [{"name": "Defense", "description": "Fighting Style feat.", "source": "Fighter level 1"}]
    candidate, provenance = wizard._prepare_startup_proposal(authored)
    committed = candidate["character"]
    assert _style_entries(committed) == ["Fighting Style: Defense"]
    assert "Second Wind" in [f["name"] for f in committed["classFeatures"]]
    assert committed.get("feats", []) == []
    assert committed["armorClass"] == provenance["engine_projection"]["armorClass"] == 17
    assert provenance["fighting_style"]["style"] == "Defense"
    style_notes = [note for note in provenance["mechanics_notes"] if note.startswith("Fighting Style")]
    assert style_notes == ([] if was is None else [f"Fighting Style: Defense set in classFeatures (was {was})"])


def test_archery_is_committed_without_an_armor_class_bonus(wizard, authored):
    authored["character"]["classFeatures"][0]["name"] = "Fighting Style (Archery)"
    candidate, provenance = wizard._prepare_startup_proposal(authored)
    committed = candidate["character"]
    assert _style_entries(committed) == ["Fighting Style: Archery"]
    assert committed["classFeatures"][0]["description"].startswith("You gain a +2 bonus to attack rolls")
    assert committed["armorClass"] == 16


def test_ineligible_style_is_left_and_noted(wizard, authored):
    # Paladins gain Fighting Style at level 2.
    sheet = authored["character"]
    sheet["class"] = "Paladin"
    _as_origin(authored, "Paladin", "A", [{"slot": "paladin.A.holy_symbol", "catalog_id": "itemdef:srd/holy-symbol-amulet"}],
               ["itemdef:srd/chain-mail", "itemdef:srd/shield"])
    authored_features = [f["name"] for f in sheet["classFeatures"]]
    candidate, provenance = wizard._prepare_startup_proposal(authored)
    committed = candidate["character"]
    assert [f["name"] for f in committed["classFeatures"]] == authored_features
    assert committed.get("feats", []) == []
    assert committed["armorClass"] == 18
    assert [n for n in provenance["mechanics_notes"] if "Fighting Style" in n] == [
        "Fighting Style Defense is listed, but Paladin level 1 has no Fighting Style feature; "
        "left as written, not applied"]
    assert provenance["fighting_style"]["style"] is None
    assert provenance["fighting_style"]["left_as_written"]


@pytest.mark.parametrize("variant", ["unknown", "two_styles", "reworded", "missing"])
def test_style_not_recorded_as_level_up_writes_it_is_sent_back(wizard, authored, variant):
    # #855: a class that has gained a Fighting Style records it as level-up writes
    # it, the only name the engine grants; otherwise the author gets the exact form
    # back as a correction, never a commit without the style.
    sheet = authored["character"]
    if variant == "unknown":
        sheet["classFeatures"][0]["name"] = "Fighting Style (Protection)"
    elif variant == "two_styles":
        sheet["feats"] = [{"name": "Archery", "description": "Fighting Style feat.", "source": "Fighter level 1"}]
    elif variant == "reworded":
        # The ordinary-armor check follows the engine, which grants nothing for this name.
        sheet["classFeatures"][0]["name"] = "Defense Fighting Style"
    else:
        sheet["classFeatures"].pop(0)
    with pytest.raises(ValueError) as refused:
        wizard._prepare_startup_proposal(authored)
    message = str(refused.value)
    assert message.startswith("Fighter level 1 has 1 Fighting Style and the sheet records 0.")
    assert 'named exactly "Fighting Style: <name>"' in message
    assert "one of: Archery, Defense, Great Weapon Fighting, Two-Weapon Fighting." in message


@pytest.mark.parametrize("race, traits, intent, bonus", [
    ("Dwarf", ["Dwarven Toughness"], None, 1),
    ("Dwarf", [], None, 1),
    ("Dwarf", ["Dwarven Toughness", "Dwarven Toughness"], None, 1),
    # A supplied sheet (no intent) is keyed on its race by exact canonical name only (EXC-COST5-1); a trait
    # name is display text and never grants (B1, nql-c0 S2).
    ("Hill Dwarf", ["Dwarven Toughness"], None, 0),
    ("dwarf", [], None, 0),
    ("Human", ["Dwarven Toughness"], None, 0),
    # The interview passes its typed intent, and race text is never read.
    ("Hill Dwarf", [], {"species_key": "dwarf", "choices": {}}, 1),
    ("Dwarf", [], {"species_key": "human", "choices": {}}, 0),
    ("Dwarf", [], {}, 0),
])
def test_dwarven_toughness_comes_from_the_species(wizard, authored, race, traits, intent, bonus):
    # #855: keyed on the typed species against progression.json hp_bonuses, once.
    sheet = copy.deepcopy(authored["character"])
    sheet["class"], sheet["race"] = "Cleric", race
    sheet["abilities"]["constitution"] = 12
    sheet["racialTraits"] = [{"name": name, "description": "typed"} for name in traits]
    maximum, terms = wizard.expected_starting_hit_points(sheet, intent)
    assert maximum == 8 + 1 + bonus
    assert ("Dwarven Toughness (+1)" in terms) == bool(bonus)


def test_sheet_text_keeps_other_scripts_and_strips_emoji(wizard):
    # #855: only emoji are stripped; Han, kana and Hangul names are kept.
    for text in ("\u674e\u660e", "\u3055\u304f\u3089", "\uc9c0\uc6b0", "\u0418\u0432\u0430\u043d", "Ji-woo"):
        assert wizard.sanitize_character_data(text) == text
    for emoji in ("\U0001F600", "\u2B50", "\U0001F004", "\U0001F170", "\U0001F201", "\u24C2", "\u2694",
                  "\u25B6", "\u2934"):
        assert wizard.sanitize_character_data("Kira" + emoji) == "Kira"


def test_saved_old_shape_style_projects_as_before(wizard, authored):
    # Existing heroes are untouched: genesis matching stays exact, so a saved
    # "Fighting Style (Defense)" sheet projects as it did before #569.
    from core.nql import armor_class
    hero = copy.deepcopy(authored["character"])
    before = copy.deepcopy(hero)
    projection = armor_class.project(hero)
    assert hero == before
    assert projection.applied and projection.armor_class == 18

# ---- #704: use pools and spell slots from the class tables -------------------
# Expected values are the SRD 5.2.1 class tables, written out by hand.

def _pool(current, maximum, refresh, regain=None):
    usage = {"current": current, "max": maximum, "refreshOn": refresh}
    if regain is not None:
        usage["shortRestRegain"] = regain
    return usage


def _as_origin(proposal, cls, package="B", slot_picks=(), equipped=()):
    """The typed class key and package the game writes the class and gear from."""
    proposal["origin"]["class_key"] = cls.casefold()
    proposal["starting_equipment"].update(class_package=package, slot_picks=list(slot_picks), equipped=list(equipped))
    return proposal


def _as_class(sheet, cls, features, **abilities):
    sheet["class"] = cls
    sheet["abilities"].update(abilities)
    if features is not None:
        sheet["classFeatures"] = [{"name": name, "description": "typed", "source": f"{cls} level 1",
                                   "usage": usage} for name, usage in features]
    return sheet


@pytest.mark.parametrize("cls, abilities, pools, slots", [
    ("Fighter", {}, {"Second Wind": _pool(2, 2, "shortRest", 1)}, {}),
    ("Barbarian", {}, {"Rage": _pool(2, 2, "shortRest", 1)}, {}),
    ("Bard", {"charisma": 8}, {"Bardic Inspiration": _pool(1, 1, "longRest")}, {"level1": 2}),
    ("Bard", {"charisma": 16}, {"Bardic Inspiration": _pool(3, 3, "longRest")}, {"level1": 2}),
    ("Paladin", {}, {"Lay On Hands": _pool(5, 5, "longRest")}, {"level1": 2}),
    ("Ranger", {}, {"Favored Enemy": _pool(2, 2, "longRest")}, {"level1": 2}),
    ("Sorcerer", {}, {"Innate Sorcery": _pool(2, 2, "longRest")}, {"level1": 2}),
    ("Wizard", {}, {"Arcane Recovery": _pool(1, 1, "longRest")}, {"level1": 2}),
    ("Warlock", {}, {}, {"level1": 1}),
])
def test_level_one_pools_and_slots_come_from_the_tables(wizard, authored, cls, abilities, pools, slots):
    sheet = authored["character"]
    if cls == "Fighter":
        sheet["abilities"].update(abilities)
    else:
        _as_class(sheet, cls, [(name, None) for name in pools], **abilities)
        _as_origin(authored, cls)
    candidate, provenance = wizard._prepare_startup_proposal(authored)
    committed = candidate["character"]
    assert {name: _usage(committed, name) for name in pools} == pools
    assert {k: v for k, v in committed["spellcasting"]["spellSlots"].items() if v["max"]} == {
        level: {"current": n, "max": n} for level, n in slots.items()}
    assert provenance["use_pools"]["pools"] == pools
    assert provenance["use_pools"]["slots"] == slots
    assert provenance["use_pools"]["missing_features"] == []
    # The engine projection the reviewer sees declares the same pools and slots.
    resources = provenance["engine_projection"]["status"]["resources"]
    for level, n in slots.items():
        assert resources[f"slot:{level[5:]}"]["maximum"] == n
    # Projecting the committed sheet again changes nothing.
    again, _ = wizard._prepare_startup_proposal(candidate)
    assert again == candidate


def test_missing_pool_feature_is_noted_not_invented(wizard, authored):
    _as_class(authored["character"], "Barbarian", [("Unarmored Defense", None)])
    _as_origin(authored, "Barbarian")
    candidate, provenance = wizard._prepare_startup_proposal(authored)
    assert [f["name"] for f in candidate["character"]["classFeatures"]] == ["Unarmored Defense"]
    assert provenance["use_pools"]["missing_features"] == ["Rage"]
    assert ("Rage: no classFeatures entry of that name; its level-1 use pool (2/2 shortRest "
            "(a Short Rest regains 1)) is not set") in provenance["mechanics_notes"]


def test_pools_and_slots_are_set_only_on_level_one_sheets(wizard, authored):
    sheet = _as_class(copy.deepcopy(authored["character"]), "Wizard", [("Arcane Recovery", None)])
    sheet["level"] = 2
    before = copy.deepcopy(sheet)
    provenance = {}
    result, notes = wizard.startup_mechanics(sheet, provenance=provenance)
    assert "use_pools" not in provenance
    assert _usage(result, "Arcane Recovery") is None
    assert result["spellcasting"]["spellSlots"] == before["spellcasting"]["spellSlots"]


def _level_up(sheet, new_level, monkeypatch, tmp_path, choices=None):
    """Commit one level-up through the real session commit, with the tables'
    settled facts, the given choices and no agent; returns the sheet the session
    would write."""
    from core.leveling import tables
    from core.managers import level_up_session
    import updates.update_character_info as character_info
    written = []
    monkeypatch.setattr(character_info, "commit_character_sheet",
                        lambda path, after, **kwargs: written.append(copy.deepcopy(after)))
    monkeypatch.setattr(character_info, "create_character_backup", lambda path: None)
    session = level_up_session.LevelUpSession(sheet["name"], sheet["level"], new_level)
    session._sheet = sheet
    session._path = str(tmp_path / f"{sheet['name'].lower()}.json")
    session._settled = tables.settle(sheet, new_level)
    session._choices = dict(choices or {})
    turn = session._commit("")
    assert len(written) == 1, turn
    return written[0]


_BARD_SPELLS = ["Healing Word", "Dissonant Whispers", "Faerie Fire", "Comprehend Languages"]
_NOT_YET = "Nothing is on your sheet yet. Say yes, or tell me what you want instead."


def _caster(authored, cls, level, prepared, character_type="player"):
    from core.leveling import tables
    sheet = _as_class(copy.deepcopy(authored["character"]), cls, [], charisma=16, wisdom=14)
    sheet.update(character_type=character_type, type=character_type, level=level, feats=[],
                 experience_points=tables.xp_threshold(level + 1))
    sheet["spellcasting"] = {"ability": "charisma", "spellSaveDC": 13, "spellAttackBonus": 5,
                             "spells": {"cantrips": ["Light"], "level1": list(prepared)},
                             "preparedSpells": list(prepared),
                             "spellSlots": {k: {"current": v, "max": v}
                                            for k, v in tables.slot_maxima(cls.lower(), level).items() if v}}
    return sheet


def _guided(sheet, new_level, monkeypatch, tmp_path):
    """The real level-up session on this sheet with a scripted guide. Returns (session, say, requests,
    written): say(line, answer, ...) is one player line and what the guide answers to it."""
    from core.leveling import tables
    from core.managers import level_up_session
    import updates.update_character_info as character_info
    requests, written, script = [], [], []

    def guide(task_id, *args, **kwargs):
        requests.append(copy.deepcopy(kwargs["messages"]))
        answer = script.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=types.SimpleNamespace(
            content=json.dumps(answer)))])
    monkeypatch.setattr(level_up_session, "capture_and_fanout", guide)
    monkeypatch.setattr(character_info, "create_character_backup", lambda path: None)
    monkeypatch.setattr(character_info, "commit_character_sheet",
                        lambda path, after, **kwargs: written.append(copy.deepcopy(after)) or True)
    session = level_up_session.LevelUpSession(sheet["name"], sheet["level"], new_level)
    session._sheet = sheet
    session._path = str(tmp_path / "hero.json")
    session._settled = tables.settle(sheet, new_level)
    session.is_player = sheet["character_type"] == "player"

    def say(line, *answers):
        script[:], asked = answers, len(requests)
        turn = session.handle_input(line)
        assert len(requests) - asked == len(answers), requests[-1][-1]
        return turn
    return session, say, requests, written


def _answer(narration="Done.", done=True, **choices):
    return {"narration": narration, "choices": choices, "done": done}


_REST = {"hit_points": {"method": "fixed"}, "expertise": ["Perception", "Athletics"]}


@pytest.mark.parametrize("refused, why, kept", [
    # The two answers of 2026-12-22 in which the guide chose for the player and closed the level-up.
    (_BARD_SPELLS + ["Suggestion"], "'Suggestion' is level 2; you can prepare up to level 1", "Cure Wounds"),
    (_BARD_SPELLS + ["Healing Word"], "a spell is listed twice", "Detect Magic"),
])
def test_a_refused_pick_is_never_replaced_without_the_players_answer(wizard, authored, monkeypatch, tmp_path,
                                                                     refused, why, kept):
    sheet = _caster(authored, "Bard", 1, _BARD_SPELLS)
    session, say, requests, written = _guided(sheet, 2, monkeypatch, tmp_path)
    turn = say("Those five, and I am ready.", _answer(prepared_spells=refused, **_REST),
               _answer("I replaced it.", prepared_spells=_BARD_SPELLS + [kept]))
    assert requests[1][-1]["content"] == (
        f"The rules refused part of your last answer: prepared_spells: {why}. Nothing is on the sheet yet. Tell the "
        "player and ask for their choice; choose yourself only if they left it to you.")
    assert turn.kind == "interview" and written == [] and not session.is_complete
    assert turn.narration == f"I replaced it. Prepared spells: {', '.join(_BARD_SPELLS + [kept])}. {_NOT_YET}"
    turn = say("yes", _answer("Well done."))
    assert json.loads(requests[2][-2]["content"])["narration"].endswith(_NOT_YET)  # the guide knows what "yes" answers
    assert turn.kind == "complete" and [sheet["level"] for sheet in written] == [2]
    assert kept in written[0]["spellcasting"]["preparedSpells"]


def test_a_level_up_that_cannot_be_settled_ends_with_nothing_written(wizard, authored, monkeypatch, tmp_path):
    session, say, requests, written = _guided(_caster(authored, "Bard", 1, _BARD_SPELLS), 2, monkeypatch, tmp_path)
    bad, good = _answer(prepared_spells=["Fireball"], **_REST), _answer(prepared_spells=_BARD_SPELLS + ["Bane"])
    assert say("go on", bad, good).kind == "interview"
    assert say("yes", bad, bad, bad).narration.startswith("I could not settle your choices from that")
    turn = say("yes", bad, good)
    assert turn.kind == "not_applied" and session.is_complete and written == []
    assert turn.narration == ("Your level-up has not been applied: I could not settle your choices. Nothing changed; "
                              "ask to level up again later.")
    # A turn in which the guide asks and the player answers is talk: it starts the count again.
    session, say, requests, written = _guided(_caster(authored, "Bard", 1, _BARD_SPELLS), 2, monkeypatch, tmp_path)
    for _ in range(3):
        assert say("go on", bad, good).kind == "interview"
        assert say("wait", _answer("What then?", done=False)).narration == "What then?"
    assert say("not now", {"abort": True, "narration": "As you wish."}).kind == "not_applied" and written == []


def test_a_companion_still_settles_a_refused_pick_by_itself(wizard, authored, monkeypatch, tmp_path):
    sheet = _caster(authored, "Bard", 1, _BARD_SPELLS, "npc")
    session, say, requests, written = _guided(sheet, 2, monkeypatch, tmp_path)
    turn = say("", _answer(prepared_spells=["Fireball"], expertise=_REST["expertise"]),
               _answer(prepared_spells=_BARD_SPELLS + ["Bane"]))
    assert requests[1][-1]["content"] == ("The rules refused part of your last answer: prepared_spells: 'Fireball' is "
                                          "not a bard spell. Answer again with valid choices.")
    assert turn.kind == "complete" and len(written) == 1


def _with_familiar(sheet, prepared=True):
    """Magic Initiate as character creation writes it; the bard cannot pick Find Familiar as a bard."""
    name = "Magic Initiate (Wizard)"
    sheet["feats"] = [{"name": name, "description": "typed", "source": "Sage background (SRD 5.2.1)",
                       "grantedSpells": [{"spell": "find_familiar", "resource": name}]}]
    sheet["spellcasting"]["spells"]["level1"].append("Find Familiar")
    if prepared:
        sheet["spellcasting"]["preparedSpells"].append("Find Familiar")
    return sheet


def _packet_character(messages):
    return json.loads(messages[1]["content"].split("\n", 1)[1])["character"]


def test_a_feats_spell_does_not_count_and_stays_prepared(wizard, authored, monkeypatch, tmp_path):
    sheet = _with_familiar(_caster(authored, "Bard", 1, _BARD_SPELLS))
    session, say, requests, written = _guided(sheet, 2, monkeypatch, tmp_path)
    five = _BARD_SPELLS + ["Detect Magic"]
    turn = say("Detect Magic too, keep the rest.", _answer(prepared_spells=["find familiar"] + five, **_REST))
    shown = _packet_character(requests[0])
    assert shown["prepared_spells"] == shown["known_spells"]["level1"] == _BARD_SPELLS
    assert shown["always_prepared"] == "Find Familiar is always prepared and does not count."
    assert turn.kind == "complete" and "Find Familiar" not in turn.narration
    assert written[0]["spellcasting"]["preparedSpells"] == five + ["Find Familiar"]
    # Without such a spell the guide's packet is as before.
    session, say, requests, written = _guided(_caster(authored, "Bard", 1, _BARD_SPELLS), 2, monkeypatch, tmp_path)
    say("go on", _answer("Which one?", done=False))
    assert "always_prepared" not in _packet_character(requests[0])
    assert _packet_character(requests[0])["prepared_spells"] == _BARD_SPELLS


@pytest.mark.parametrize("level, choices, count", [
    (2, dict(prepared_spells=_BARD_SPELLS + ["Bane", "Invisibility"]), 6),
    (11, dict(ability_score_improvement={"asi": {"charisma": 2}}), 4),  # level 12 opens no spell choice
])
def test_a_spell_lost_at_an_earlier_level_up_comes_back(wizard, authored, monkeypatch, tmp_path, level, choices, count):
    sheet = _with_familiar(_caster(authored, "Bard", level, _BARD_SPELLS), prepared=False)
    session, say, requests, written = _guided(sheet, level + 1, monkeypatch, tmp_path)
    session._choices = dict(choices, hit_points={"method": "fixed"})
    turn = session._commit("")
    assert written[0]["spellcasting"]["preparedSpells"][-1] == "Find Familiar"
    assert len(written[0]["spellcasting"]["preparedSpells"]) == count + 1
    assert turn.narration.endswith(" Your feat also gives you Find Familiar: it is always prepared and is not one of "
                                   "the spells you pick.")


def test_a_companions_class_spell_does_not_count(wizard, authored, monkeypatch, tmp_path):
    sheet = _caster(authored, "Ranger", 1, ["Hunter\u2019s Mark", "Cure Wounds", "Goodberry"], "npc")
    session, say, requests, written = _guided(sheet, 2, monkeypatch, tmp_path)
    turn = say("", _answer(prepared_spells=["Hunter's Mark", "Cure Wounds", "Goodberry", "Alarm"],
                           fighting_style="Archery", expertise=["Survival"], languages=["Elvish", "Giant"]))
    assert _packet_character(requests[0])["always_prepared"] == "Hunter's Mark is always prepared and does not count."
    assert turn.kind == "complete"
    assert written[0]["spellcasting"]["preparedSpells"] == ["Cure Wounds", "Goodberry", "Alarm", "Hunter\u2019s Mark"]


def _paladin(authored, level, prepared, character_type="player"):
    sheet = _caster(authored, "Paladin", level, prepared, character_type)
    sheet["classFeatures"] = [{"name": "Paladin's Smite", "description": "typed", "source": "Paladin level 2",
                               "usage": _pool(1, 1, "longRest")}] if level > 1 else []
    return sheet


def _smites(sheet):
    casting = sheet["spellcasting"]
    listed = [name for names in casting["spells"].values() for name in names]
    return [[name for name in names if name in ("Divine Smite", "Find Steed")]
            for names in (casting["preparedSpells"], listed)]


def test_a_paladin_has_divine_smite_from_level_2_and_find_steed_from_level_5(wizard, authored, monkeypatch, tmp_path):
    # SRD 5.2.1 p. 54 and 55: always prepared, beside the spells the player picks.
    sheet = _paladin(authored, 1, ["Bless", "Cure Wounds"])
    session, say, requests, written = _guided(sheet, 2, monkeypatch, tmp_path)
    turn = say("Heroism, and Defense.", _answer(prepared_spells=["Bless", "Cure Wounds", "Heroism"],
                                                fighting_style="Defense", hit_points={"method": "fixed"}))
    assert _packet_character(requests[0])["always_prepared"] == "Divine Smite is always prepared and does not count."
    options = next(point["options"] for point in json.loads(requests[0][1]["content"].split("\n", 1)[1])["choice_points"]
                   if point["id"] == "prepared_spells")
    assert not any("Divine Smite" in option for option in options)
    assert turn.kind == "complete" and _smites(written[0]) == [["Divine Smite"]] * 2
    assert written[0]["spellcasting"]["preparedSpells"] == ["Bless", "Cure Wounds", "Heroism", "Divine Smite"]
    assert turn.narration.endswith(" You prepared Bless, Cure Wounds and Heroism. Your class also gives you Divine "
                                   "Smite: it is always prepared and is not one of the spells you pick.")
    for level, spells in ((4, ["Divine Smite"]), (5, ["Divine Smite", "Find Steed"])):
        sheet = _paladin(authored, level - 1, ["Bless", "Divine Smite"])
        assert _smites(_level_up(sheet, level, monkeypatch, tmp_path)) == [spells] * 2


@pytest.mark.parametrize("role", ["player", "npc"])
def test_an_old_paladin_gets_divine_smite_at_the_next_level_up(wizard, authored, monkeypatch, tmp_path, role):
    sheet = _paladin(authored, 2, ["Bless", "Cure Wounds", "Heroism"], role)
    session, say, requests, written = _guided(sheet, 3, monkeypatch, tmp_path)
    session._choices = {"prepared_spells": ["Bless", "Cure Wounds", "Heroism", "Command"], "subclass": "Oath of Devotion"}
    turn = session._commit("")
    assert _smites(written[0]) == [["Divine Smite"]] * 2 and len(written[0]["spellcasting"]["preparedSpells"]) == 5
    told = {"player": " Your class also gives you Divine Smite: it is always prepared and is not one of the spells you pick.",
            "npc": " %s's class also gives Divine Smite: it is always prepared and is not one of the spells %s picks." % (
                (session.character_name,) * 2)}
    assert turn.narration.endswith(told[role])


def test_a_new_hero_has_only_the_always_prepared_spells_of_level_1():
    from core.nql import creation_build, creation_scope
    for cls, spell in (("paladin", None), ("ranger", "Hunter\u2019s Mark"), ("druid", "Speak with Animals")):
        rows = creation_scope.creation_scope({"class_key": cls})["class"]["always_prepared"]
        assert [row["granted_by"]["level"] for row in rows] == ([1] if spell else [])
        data = creation_scope._Data()
        data.choices = dict(data.choices, always_prepared=[
            row for row in data.choices["always_prepared"] if row["granted_by"]["level"] == 1])
        intent = _complete_free_picks(cls)
        sheet, _ = creation_build.build_level_one_sheet(intent, None, preview=True)
        assert sheet == creation_build.build_level_one_sheet(intent, None, data, preview=True)[0]
        assert _smites(sheet) == [[], []] and (spell is None or spell in sheet["spellcasting"]["preparedSpells"])


@pytest.mark.parametrize("role", ["player", "npc"])
@pytest.mark.parametrize("stored, kept", [
    ({"d10": 1}, {"d10": 2}), ({"d10": 0}, {"d10": 1}),
    ({"d10": 5}, {"d10": 2}),       # never above the new level
    ({"d8": 1}, {"d8": 1}),         # another die's count is not this class's
    ({}, {}), (None, None),         # no stored count: the hero starts full
])
def test_a_level_up_brings_its_hit_die(wizard, authored, monkeypatch, tmp_path, role, stored, kept):
    from core.nql import genesis
    sheet = _as_class(copy.deepcopy(authored["character"]), "Fighter", [("Second Wind", None)])
    sheet.update(character_type=role, type=role)
    if stored is not None:
        sheet["hitDice"] = stored
    after = _level_up(sheet, 2, monkeypatch, tmp_path)
    assert after["level"] == 2 and after.get("hitDice") == kept
    if stored in ({}, None):
        assert ("hitdice:d10", 2, 2) in genesis.pool_resources(after, [])


@pytest.mark.parametrize("cls, level, choices, features, armor, before, after", [
    ("Paladin", 1, {"fighting_style": "Defense"}, [], True, 16, 17),
    ("Fighter", 1, {}, [("Fighting Style: Defense", None)], True, 17, 17),
    ("Sorcerer", 2, {"subclass": "Draconic Sorcery"}, [], False, 12, 15),
    ("Rogue", 3, {"ability_score_improvement": {"asi": {"dexterity": 2}}}, [], False, 12, 13),
    ("Monk", 3, {"ability_score_improvement": {"asi": {"wisdom": 2}}}, [("Unarmored Defense", None)], False, 14, 15),
])
def test_a_level_up_writes_the_armor_class_in_the_same_commit(wizard, authored, monkeypatch, tmp_path, cls, level,
                                                              choices, features, armor, before, after):
    # The play of 2026-12-22: a Paladin picked Defense and the sheet said 18 for an hour, 19 after a purchase.
    from core.nql import armor_class
    sheet = _as_class(copy.deepcopy(authored["character"]), cls, features, dexterity=14, wisdom=14, charisma=16)
    sheet.update(level=level, proficiencies={"armor": ["Heavy armor"], "weapons": [], "tools": []},
                 equipment=[dict(row, equipped=armor) for row in sheet["equipment"] if row["item_name"] == "Chain Mail"])
    sheet = armor_class.project(sheet).sheet
    assert sheet["armorClass"] == before
    leveled = _level_up(sheet, level + 1, monkeypatch, tmp_path, choices)
    assert leveled["armorClass"] == after == armor_class.project(leveled).sheet["armorClass"]


@pytest.mark.parametrize("named, fact", [
    (["Find Familiar"], "Find Familiar is always prepared and does not count"),
    ([], "1 more to choose"),
])
def test_the_exact_number_of_spells_is_asked(wizard, authored, monkeypatch, tmp_path, named, fact):
    # The play of 2026-12-22: four bard spells and the feat's were taken for five, and one pick was lost.
    sheet = _with_familiar(_caster(authored, "Bard", 1, _BARD_SPELLS))
    session, say, requests, written = _guided(sheet, 2, monkeypatch, tmp_path)
    turn = say("I keep my spells.", _answer(prepared_spells=_BARD_SPELLS + named, **_REST),
               _answer("Which one more?", done=False, prepared_spells=_BARD_SPELLS))
    assert requests[1][-1]["content"] == (
        f"The rules refused part of your last answer: prepared_spells: 4 of 5 chosen; {fact}. Nothing is on the sheet "
        "yet. Tell the player and ask for their choice; choose yourself only if they left it to you.")
    assert turn.kind == "interview" and turn.narration == "Which one more?" and written == []
    turn = say("Detect Magic.", _answer(prepared_spells=_BARD_SPELLS + ["Detect Magic"]))
    assert turn.kind == "complete"
    assert written[0]["spellcasting"]["preparedSpells"] == _BARD_SPELLS + ["Detect Magic", "Find Familiar"]


def test_the_player_reads_a_proposed_pick_in_plain_words():
    from core.managers.level_up_session import _plain_pick
    assert [_plain_pick(cid, value) for cid, value in [
        ("ability_score_improvement", {"asi": {"wisdom": 1, "charisma": 1}}),
        ("ability_score_improvement", {"feat": "Resilient", "asi": {"wisdom": 1}}),
        ("ability_score_improvement", {"feat": "Alert", "asi": "none"}),
        ("hit_points", {"method": "fixed"}), ("hit_points", {"method": "roll", "roll": 7}),
        ("subclass", "College of Lore"), ("expertise", ["Perception", "Athletics"]),
        ("fighting_style_owed", "Archery"), ("prepared_spells", [])]] == [
        "Ability score improvement: Wisdom +1, Charisma +1.", "Ability score improvement: Resilient, Wisdom +1.",
        "Ability score improvement: Alert.", "Hit points: fixed.", "Hit points: roll 7.",
        "Subclass: College of Lore.", "Expertise: Perception, Athletics.", "Fighting style: Archery.",
        "Prepared spells: none."]


def _ending(sheet, monkeypatch, tmp_path, **choices):
    """What the player reads when the real session has written this level-up, and the session's log."""
    from core.managers import level_up_session
    log = []
    monkeypatch.setattr(level_up_session, "info", lambda message, **kwargs: log.append(message))
    session, _, _, written = _guided(sheet, sheet["level"] + 1, monkeypatch, tmp_path)
    session._choices = dict(choices)
    turn = session._commit("")
    assert turn.kind == "complete" and len(written) == 1
    return turn.narration, log


@pytest.mark.parametrize("role, who, has, whose", [("player", "You", "have", "Your"),
                                                   ("npc", "Alden", "has", "Alden's")])
def test_a_level_up_ends_in_plain_words(wizard, authored, monkeypatch, tmp_path, role, who, has, whose):
    # The live check of v1.2.49 ended in raw lists: eldritch invocations: ["Agonizing Blast", "Armor of Shadows"].
    sheet = _caster(authored, "Warlock", 1, ["Hex", "Charm Person"], role)
    sheet.update(name="Alden", hitPoints=10, maxHitPoints=10)
    sheet["abilities"]["constitution"] = 14
    told, log = _ending(sheet, monkeypatch, tmp_path, eldritch_invocations=["Agonizing Blast", "Armor of Shadows"],
                        prepared_spells=["Hex", "Charm Person", "hellish rebuke"])
    assert told == (
        f"Alden is now level 2. {who} {has} 17 hit points now, 7 more than before (5 for the level and 2 for "
        f"Constitution). {whose} proficiency bonus is +2. {who} {has} 1 of 2 level 1 spell slots ready. {who} gained "
        f"Magical Cunning. {who} learned the invocations Agonizing Blast and Armor of Shadows. {who} prepared Hex, "
        "Charm Person and Hellish Rebuke.")
    assert any("not typed: species grants at level 2" in line for line in log)  # for the log, not for the player


@pytest.mark.parametrize("level, subclass", [(1, None), (4, "Evoker")])
def test_a_wizards_new_spells_stand_in_the_book_and_not_among_the_class_features(wizard, authored, monkeypatch, tmp_path,
                                                                                 level, subclass):
    # The page listed "Spellcasting: Alarm, Burning Hands" as a class feature after a wizard's level-up.
    sheet = _caster(authored, "Wizard", level, ["Charm Person", "Sleep"])
    sheet.update(name="Alden", hitPoints=8, maxHitPoints=8, classFeatures=[{"name": "Spellcasting", "description": "x"}])
    if subclass:
        sheet["subclass"] = subclass
    session, _, _, written = _guided(sheet, level + 1, monkeypatch, tmp_path)
    session._choices = {"spellbook": ["Alarm", "Burning Hands"], "hit_points": {"method": "fixed"}}
    if subclass:
        session._choices.update(evocation_savant=["Fireball"])
    turn = session._commit("")
    assert turn.kind == "complete" and "You added Alarm and Burning Hands to the spellbook." in turn.narration
    after, = written
    assert {"Alarm", "Burning Hands"} <= set(after["spellcasting"]["spells"]["level1"])
    names = [f["name"] for f in after["classFeatures"]]
    assert [name for name in names if name.startswith("Spellcasting")] == ["Spellcasting"]
    # A subclass feature keeps its record: nothing else on the sheet says that this spell came with it.
    assert ("Evocation Savant: Fireball" in names) == bool(subclass)


def test_the_end_of_a_level_up_tells_what_the_sheet_gained(wizard, authored, monkeypatch, tmp_path):
    sheet = _as_class(copy.deepcopy(authored["character"]), "Barbarian", [("Rage", _pool(2, 2, "shortRest"))])
    sheet.update(name="Alden", level=2, hitPoints=3, maxHitPoints=20)
    sheet["abilities"]["constitution"] = 8
    told, _ = _ending(sheet, monkeypatch, tmp_path, hit_points={"method": "roll", "roll": 1},
                      subclass="Path of the Berserker", primal_knowledge=["Nature"])
    assert told == (
        "Alden is now level 3. You have 4 of 21 hit points now, 1 more than before (1 from the roll, -1 for Constitution "
        "and 1 because a level gives at least 1). Your proficiency bonus is +2. You chose the subclass Path of the "
        "Berserker. You gained Frenzy and Primal Knowledge. Your Rage maximum is 3 now, up from 2. You gained "
        "proficiency in Nature.")
    # A higher Constitution, a new armor class, a feat and a style that an old sheet kept among its feats.
    sheet = _as_class(copy.deepcopy(authored["character"]), "Fighter", [], strength=15)
    sheet.update(name="Alden", level=3, hitPoints=30, maxHitPoints=30, subclass="Champion",
                 feats=[{"name": "Defense", "description": "typed", "source": "Fighter level 1"}])
    sheet["abilities"]["constitution"] = 14
    told, log = _ending(sheet, monkeypatch, tmp_path, weapon_mastery=["Longsword"],
                        ability_score_improvement={"asi": {"constitution": 2}})
    assert "(6 for the level, 3 for Constitution and 3 for the higher Constitution on earlier levels)" in told
    assert "Your armor class is 19 now, up from 18." in told
    assert "Your Constitution is 16 now, up from 14. You chose Longsword for Weapon Mastery." in told
    assert told.endswith(" The sheet now records the fighting style Defense.") and "classFeatures" not in told
    assert any("set in classFeatures (was feats 'Defense')" in line for line in log)
    sheet["feats"] = []
    told, _ = _ending(sheet, monkeypatch, tmp_path, weapon_mastery=["Longsword"],
                      ability_score_improvement={"feat": "Grappler", "asi": {"strength": 1}})
    assert " You gained the feat Grappler. Your Strength is 16 now, up from 15. You chose Longsword" in told
    # No part for a Constitution that adds nothing, and a name that holds an "and" itself does not run into the last one.
    sheet = _caster(authored, "Cleric", 1, ["Bless", "Command", "Cure Wounds"])
    sheet.update(hitPoints=8, maxHitPoints=8)
    sheet["abilities"]["constitution"] = 11
    told, _ = _ending(sheet, monkeypatch, tmp_path, hit_points={"method": "fixed"},
                      prepared_spells=["Bless", "Command", "Cure Wounds", "Detect Evil and Good"])
    assert "You have 13 hit points now, 5 more than before (5 for the level)." in told
    assert " You prepared Bless, Command, Cure Wounds, and Detect Evil and Good." in told


def test_a_player_who_wants_fewer_spells_can_still_finish(wizard, authored, monkeypatch, tmp_path):
    session, say, requests, written = _guided(_caster(authored, "Bard", 1, _BARD_SPELLS), 2, monkeypatch, tmp_path)
    four = _answer("Four it is.", prepared_spells=_BARD_SPELLS, **_REST)
    turn = say("Only these four.", four, four)
    assert turn.kind == "interview" and written == []
    assert turn.narration == f"Four it is. Prepared spells: {', '.join(_BARD_SPELLS)}. 4 of 5 chosen. {_NOT_YET}"
    assert say("yes", four).kind == "complete"  # the same four, now the player's own answer
    assert written[0]["spellcasting"]["preparedSpells"] == _BARD_SPELLS
    # The same four in small letters and another order are no new list.
    session, say, requests, written = _guided(_caster(authored, "Bard", 1, _BARD_SPELLS), 2, monkeypatch, tmp_path)
    say("Only these four.", four, four)
    assert say("yes", _answer(prepared_spells=[name.lower() for name in reversed(_BARD_SPELLS)])).kind == "complete"
    # Told once, the guide asked; a player who still wants four is not sent round in a circle.
    session, say, requests, written = _guided(_caster(authored, "Bard", 1, _BARD_SPELLS), 2, monkeypatch, tmp_path)
    four = _answer("Four it is.", prepared_spells=_BARD_SPELLS, **_REST)
    say("I keep my four.", four, _answer("Which one more?", done=False, prepared_spells=_BARD_SPELLS))
    turn = say("Only these four.", four)
    assert turn.narration == f"Four it is. Prepared spells: {', '.join(_BARD_SPELLS)}. 4 of 5 chosen. {_NOT_YET}"
    assert written == [] and say("yes", _answer("Well done.")).kind == "complete"
    assert written[0]["spellcasting"]["preparedSpells"] == _BARD_SPELLS
    # With another choice still open, the short list is not taken for settled.
    session, say, requests, written = _guided(_caster(authored, "Bard", 1, _BARD_SPELLS), 2, monkeypatch, tmp_path)
    four = _answer("Four it is.", prepared_spells=_BARD_SPELLS, hit_points={"method": "fixed"})
    say("Only these four.", four, four, _answer("Which skills?", done=False))
    # Only a choice is open and no pick was refused: the guide may choose, so the ending is the usual one.
    assert requests[2][-1]["content"] == ("The rules refused part of your last answer: not done: these choices are still "
                                          "open: expertise, prepared_spells. Answer again with valid choices.")
    assert "prepared_spells" not in session._choices


@pytest.mark.parametrize("later", [
    [_answer("Alden grows.", prepared_spells=_BARD_SPELLS)],                    # the same list again
    [RuntimeError("no provider"), RuntimeError("no provider")],                # nobody answers any more
    [_answer(prepared_spells=["Fireball"]), _answer(prepared_spells=["Fireball"])],
    [401],                                                                     # the account is refused
])
def test_a_companions_short_list_never_cancels_the_level_up(wizard, authored, monkeypatch, tmp_path, later):
    from utils.capture.live_provider_call import LiveProviderCompletedError
    session, say, requests, written = _guided(_caster(authored, "Bard", 1, _BARD_SPELLS, "npc"), 2, monkeypatch, tmp_path)
    later = [LiveProviderCompletedError("T121", {"http_status": a}) if a == 401 else a for a in later]
    turn = say("", _answer("Alden grows.", prepared_spells=_BARD_SPELLS, expertise=_REST["expertise"]), *later)
    assert requests[1][-1]["content"] == ("The rules refused part of your last answer: prepared_spells: 4 of 5 chosen; "
                                          "1 more to choose. Answer again with valid choices.")
    assert turn.kind == "complete" and turn.narration.startswith("Alden grows.")
    assert [(after["level"], after["spellcasting"]["preparedSpells"]) for after in written] == [(2, _BARD_SPELLS)]


_OPEN = {"player": _REST, "npc": {"expertise": _REST["expertise"]}}


@pytest.mark.parametrize("character_type", ["player", "npc"])
def test_a_short_list_keeps_the_feats_spell(wizard, authored, monkeypatch, tmp_path, character_type):
    # The four spells and the feat's are already on the sheet, so the finished list equals the stored one.
    sheet = _with_familiar(_caster(authored, "Bard", 1, _BARD_SPELLS, character_type))
    session, say, requests, written = _guided(sheet, 2, monkeypatch, tmp_path)
    four = _answer("These four.", prepared_spells=_BARD_SPELLS, **_OPEN[character_type])
    say("Only these four.", four, four)
    if character_type == "player":
        assert written == [] and say("yes", _answer("Well done.")).kind == "complete"
    assert [after["spellcasting"]["preparedSpells"] for after in written] == [_BARD_SPELLS + ["Find Familiar"]]


@pytest.mark.parametrize("character_type", ["player", "npc"])
def test_an_answer_with_only_the_feats_spell_is_no_list(wizard, authored, monkeypatch, tmp_path, character_type):
    sheet = _with_familiar(_caster(authored, "Bard", 1, _BARD_SPELLS, character_type))
    session, say, requests, written = _guided(sheet, 2, monkeypatch, tmp_path)
    none = _answer("Ready.", prepared_spells=["Find Familiar"], **_OPEN[character_type])
    turn = say("I am ready.", none, none)
    assert "prepared_spells: 0 of 5 chosen; Find Familiar is always prepared" in requests[1][-1]["content"]
    if character_type == "player":
        assert turn.narration == f"Ready. Prepared spells: none. 0 of 5 chosen. {_NOT_YET}" and written == []
        say("yes", _answer("Well done."))
    # What was shown is what is written: the old list does not come back unsaid.
    assert [after["spellcasting"]["preparedSpells"] for after in written] == [["Find Familiar"]]


def test_an_account_refusal_is_told_when_a_companions_other_choice_is_open(wizard, authored, monkeypatch, tmp_path):
    from utils.capture.live_provider_call import LiveProviderCompletedError
    session, say, requests, written = _guided(_caster(authored, "Bard", 1, _BARD_SPELLS, "npc"), 2, monkeypatch, tmp_path)
    turn = say("", _answer("Alden grows.", prepared_spells=_BARD_SPELLS),
               LiveProviderCompletedError("T121", {"http_status": 401}))
    assert turn.kind == "not_applied" and turn.narration and session.provider_refused and written == []


@pytest.mark.parametrize("character_type", ["player", "npc"])
def test_the_guide_reads_last_that_only_the_players_spells_count(wizard, authored, monkeypatch, tmp_path, character_type):
    session, say, requests, written = _guided(_caster(authored, "Bard", 1, _BARD_SPELLS, character_type), 2,
                                              monkeypatch, tmp_path)
    if character_type == "player":
        say("These four.", _answer("One more?", done=False))
    else:
        say("", _answer("Alden grows.", prepared_spells=_BARD_SPELLS + ["Bane"], expertise=_REST["expertise"]))
    points = json.loads(requests[0][1]["content"].split("\n", 1)[1])["choice_points"]
    # A companion has no player to ask, so its guide fills the list itself.
    assert [point["id"] for point in points if "hand_in" in point] == (
        ["prepared_spells"] if character_type == "player" else [])
    if character_type == "player":
        name, words = list(next(point for point in points if point["id"] == "prepared_spells").items())[-1]
        assert name == "hand_in" and words.startswith("Give only the spells that the player named, kept or left to you")


def test_a_companions_full_list_after_a_short_one_is_kept(wizard, authored, monkeypatch, tmp_path):
    session, say, requests, written = _guided(_caster(authored, "Bard", 1, _BARD_SPELLS, "npc"), 2, monkeypatch, tmp_path)
    five = _BARD_SPELLS + ["Bane"]
    say("", _answer(prepared_spells=_BARD_SPELLS, expertise=_REST["expertise"]),
        _answer(prepared_spells=five, expertise=["Baking"]), RuntimeError("no provider"))
    assert written[0]["spellcasting"]["preparedSpells"] == five


@pytest.mark.parametrize("cls, level, picks, expected", [
    ("bard", 5, None, []),
    ("ranger", 2, None, [("Hunter\u2019s Mark", "class")]),
    ("bard", 2, {"species_key": "gnome", "choices": {"species.gnome.gnomish-lineage": ["Forest Gnome"]}},
     [("Speak with Animals", "species")]),
    ("bard", 2, {"species_key": "gnome", "choices": {"species.gnome.gnomish-lineage": ["Rock Gnome"]}}, []),
    ("bard", 2, {"species_key": "tiefling", "choices": {"species.tiefling.fiendish-legacy": ["Infernal"]}}, []),
    ("bard", 3, {"species_key": "tiefling", "choices": {"species.tiefling.fiendish-legacy": ["Infernal"]}},
     [("Hellish Rebuke", "species")]),
])
def test_always_prepared_spells_come_from_typed_facts(wizard, cls, level, picks, expected):
    from core.leveling import choices
    found = choices.always_prepared_spells({"feats": [{"name": "Magic Initiate", "description": "Shield"}]},
                                           cls, level, picks)
    assert [(row["name"], row["source"]) for row in found] == expected


@pytest.mark.parametrize("cls, level, abilities, before, after", [
    # Action Surge is gained; a Short Rest refills it, so it has no regain field.
    ("Fighter", 1, {}, [("Second Wind", _pool(1, 2, "shortRest", 1))],
     {"Second Wind": _pool(1, 2, "shortRest", 1), "Action Surge (one use)": _pool(1, 1, "shortRest")}),
    # Lay On Hands grows by 5 (current too); Channel Divinity regains one on a Short Rest.
    ("Paladin", 2, {}, [("Lay On Hands", _pool(4, 10, "longRest")), ("Paladin's Smite", _pool(1, 1, "longRest"))],
     {"Lay On Hands": _pool(9, 15, "longRest"), "Paladin's Smite": _pool(1, 1, "longRest"),
      "Channel Divinity": _pool(2, 2, "shortRest", 1)}),
    # Font of Inspiration: same maximum, now refilled by a Short Rest.
    ("Bard", 4, {"charisma": 16}, [("Bardic Inspiration", _pool(1, 3, "longRest"))],
     {"Bardic Inspiration": _pool(1, 3, "shortRest")}),
    ("Fighter", 10, {}, [("Second Wind", _pool(4, 4, "shortRest", 1)), ("Action Surge", _pool(1, 1, "shortRest")),
                         ("Indomitable", _pool(1, 1, "longRest"))],
     {"Second Wind": _pool(4, 4, "shortRest", 1), "Action Surge": _pool(1, 1, "shortRest"),
      "Indomitable": _pool(1, 1, "longRest")}),
    # A Rage saved with the old longRest refresh is corrected at its next level-up.
    ("Barbarian", 1, {}, [("Rage", _pool(2, 2, "longRest"))], {"Rage": _pool(2, 2, "shortRest", 1)}),
    # Charisma dropped since level 1: the maximum follows it down and current is
    # clamped, since the engine refuses a current above the maximum.
    ("Bard", 5, {"charisma": 12}, [("Bardic Inspiration", _pool(3, 3, "shortRest"))],
     {"Bardic Inspiration": _pool(1, 1, "shortRest")}),
])
def test_level_up_writes_pools_from_the_tables(wizard, authored, monkeypatch, tmp_path,
                                               cls, level, abilities, before, after):
    from core.leveling import tables
    sheet = _as_class(authored["character"], cls, before, **abilities)
    sheet["level"] = level
    sheet["experience_points"] = tables.xp_threshold(level + 1)
    leveled = _level_up(sheet, level + 1, monkeypatch, tmp_path)
    assert leveled["level"] == level + 1
    assert {name: _usage(leveled, name) for name in after} == after
    from core.nql import armor_class
    assert armor_class.project(leveled).applied  # the engine's genesis accepts every pool


@pytest.mark.parametrize("level, before, after", [
    (1, {"level1": {"current": 1, "max": 1}}, {"level1": {"current": 1, "max": 2}}),
    (2, {"level1": {"current": 2, "max": 2}}, {"level2": {"current": 2, "max": 2}}),
    (4, {"level2": {"current": 0, "max": 2}}, {"level3": {"current": 0, "max": 2}}),
])
def test_warlock_level_up_moves_pact_slots_as_one_set(wizard, authored, monkeypatch, tmp_path, level, before, after):
    # H4-Q4 (a): Warlock pact slots are level 1 at Warlock 1-2, level 2 at 3-4, level 3 at 5-6.
    from core.leveling import tables
    sheet = _as_class(authored["character"], "Warlock", None)
    sheet["level"] = level
    sheet["experience_points"] = tables.xp_threshold(level + 1)
    sheet["spellcasting"]["spellSlots"].update(before)
    leveled = _level_up(sheet, level + 1, monkeypatch, tmp_path)
    assert {k: v for k, v in leveled["spellcasting"]["spellSlots"].items() if v["max"] or v["current"]} == after
    from core.nql import armor_class
    assert armor_class.project(leveled).applied


# ---- #769: level-up reads and writes list-form skills ------------------------
# Startup writes skills as a list of proficient names (the schema's recommended
# form); expertise is the typed "expertise" field.

def _expertise_point(sheet, new_level):
    from core.leveling import tables
    return next(p for p in tables.settle(sheet, new_level).choice_points if p.get("kind") == "expertise")


@pytest.mark.parametrize("expertise, offered", [
    (None, ["Athletics", "Intimidation", "Perception", "Survival"]),
    (["Perception"], ["Athletics", "Intimidation", "Survival"]),
])
def test_list_form_skills_offer_expertise_in_proficient_skills(wizard, authored, expertise, offered):
    sheet = _as_class(authored["character"], "Bard", None)
    assert sheet["skills"] == ["Athletics", "Intimidation", "Perception", "Survival"]
    if expertise is not None:
        sheet["expertise"] = expertise
    assert sorted(_expertise_point(sheet, 2)["options"]) == offered


def test_list_form_expertise_round_trip_keeps_every_skill(wizard, authored, monkeypatch, tmp_path):
    from core.leveling import tables
    from core.nql import armor_class, stats
    sheet = _as_class(authored["character"], "Bard", None)
    sheet["experience_points"] = tables.xp_threshold(2)
    point = _expertise_point(sheet, 2)
    leveled = _level_up(sheet, 2, monkeypatch, tmp_path, {point["id"]: ["Perception", "Athletics"]})
    assert leveled["skills"] == ["Athletics", "Intimidation", "Perception", "Survival"]
    assert leveled["expertise"] == ["Perception", "Athletics"]
    projection = armor_class.project(leveled)
    assert projection.applied
    totals = stats.totals(projection.status)
    wisdom = tables.modifier(leveled["abilities"]["wisdom"])
    strength = tables.modifier(leveled["abilities"]["strength"])
    pb = tables.proficiency_bonus(2)
    assert totals["skill:perception"] == wisdom + 2 * pb
    assert totals["skill:athletics"] == strength + 2 * pb
    assert totals["skill:survival"] == wisdom + pb


def test_list_form_new_skill_is_appended_once(wizard, authored, monkeypatch, tmp_path):
    # The commit's write path, given picks directly (the offered options are
    # checked before the commit): a skill not yet listed is appended in its
    # display form, and a second spelling of a listed skill adds nothing.
    from core.leveling import tables
    sheet = _as_class(authored["character"], "Bard", None)
    sheet["skills"] = ["Athletics", "Sleight of Hand"]
    sheet["experience_points"] = tables.xp_threshold(2)
    point = _expertise_point(sheet, 2)
    leveled = _level_up(sheet, 2, monkeypatch, tmp_path, {point["id"]: ["sleight_of_hand", "stealth"]})
    assert leveled["skills"] == ["Athletics", "Sleight of Hand", "Stealth"]
    assert leveled["expertise"] == ["Sleight of Hand", "Stealth"]


def test_list_form_skills_survive_consecutive_level_ups(wizard, authored, monkeypatch, tmp_path):
    # Each level-up starts from the sheet the last one wrote: a level with no
    # skill choice leaves the list and expertise as they were, and the next
    # Expertise menu (Bard 9) does not offer the skills already taken.
    import copy
    from core.leveling import tables
    sheet = _as_class(authored["character"], "Bard", None)
    sheet["experience_points"] = tables.xp_threshold(2)
    point = _expertise_point(sheet, 2)
    two = _level_up(sheet, 2, monkeypatch, tmp_path, {point["id"]: ["Perception", "Athletics"]})
    two["experience_points"] = tables.xp_threshold(3)
    three = _level_up(copy.deepcopy(two), 3, monkeypatch, tmp_path)
    assert three["level"] == 3
    assert three["skills"] == ["Athletics", "Intimidation", "Perception", "Survival"]
    assert three["expertise"] == ["Perception", "Athletics"]
    three["level"], three["experience_points"] = 8, tables.xp_threshold(9)
    point = _expertise_point(three, 9)
    assert sorted(point["options"]) == ["Intimidation", "Survival"]
    nine = _level_up(three, 9, monkeypatch, tmp_path, {point["id"]: ["Intimidation", "Survival"]})
    assert nine["skills"] == ["Athletics", "Intimidation", "Perception", "Survival"]
    assert nine["expertise"] == ["Perception", "Athletics", "Intimidation", "Survival"]


def test_legacy_dict_skills_read_as_before(wizard, authored):
    from core.leveling import choices
    sheet = authored["character"]
    sheet["skills"] = {"Athletics": 5, "Perception": 5, "Survival": 3}
    sheet["proficiencyBonus"] = 2
    # Wis 13 (+1): Perception 5 = 1 + 2 x 2 is expertise; Survival 3 = 1 + 2 is proficient.
    assert choices._skill_multipliers(sheet) == {"athletics": 1, "perception": 2, "survival": 1}


def _rest(sheet, kind):
    from core.nql import resources
    outcome = resources.rest([sheet], kind)
    assert outcome.ok, outcome.reason
    return outcome.sheets[0], outcome.restored[sheet["name"]]


def test_short_rest_regains_one_second_wind_and_long_rest_refills(wizard, authored):
    sheet = authored["character"]
    next(f for f in sheet["classFeatures"] if f["name"] == "Second Wind")["usage"] = _pool(0, 2, "shortRest", 1)
    seen = []
    for kind in ("short", "short", "short"):
        sheet, restored = _rest(sheet, kind)
        seen.append((_usage(sheet, "Second Wind")["current"], restored))
    assert seen == [(1, ["Second Wind uses"]), (2, ["Second Wind uses"]), (2, [])]
    next(f for f in sheet["classFeatures"] if f["name"] == "Second Wind")["usage"]["current"] = 0
    sheet, restored = _rest(sheet, "long")
    assert _usage(sheet, "Second Wind") == _pool(2, 2, "shortRest", 1) and "Second Wind uses" in restored


def test_short_rest_refills_a_pool_without_a_regain_and_pact_slots(wizard, authored):
    sheet = _as_class(authored["character"], "Warlock", [("Magical Cunning", _pool(0, 3, "shortRest"))])
    sheet["spellcasting"]["spellSlots"]["level1"] = {"current": 0, "max": 1}
    sheet, restored = _rest(sheet, "short")
    assert _usage(sheet, "Magical Cunning") == _pool(3, 3, "shortRest")
    assert sheet["spellcasting"]["spellSlots"]["level1"] == {"current": 1, "max": 1}
    assert restored == ["level 1 spell slots", "Magical Cunning uses"]


def test_saved_hero_below_the_table_is_raised_on_its_next_write(wizard, authored):
    # H4-Q1 (A): raise only, current untouched, journaled; the next rest refills.
    from core.validation.character_validator import AICharacterValidator
    hero = _as_class(copy.deepcopy(authored["character"]), "Wizard", [("Arcane Recovery", None)])
    validator = AICharacterValidator()
    raised = validator._raise_pools_to_tables(hero)
    assert _usage(hero, "Arcane Recovery") is None  # the caller's sheet is not mutated
    assert _usage(raised, "Arcane Recovery") == _pool(0, 1, "longRest")
    assert raised["spellcasting"]["spellSlots"]["level1"] == {"current": 0, "max": 2}
    assert validator.corrections_made == ["Arcane Recovery usage added: 0/1 longRest (SRD Wizard level 1)",
                                          "spellSlots level1 max 0 -> 2 (SRD Wizard level 1)"]
    rested, _ = _rest(raised, "long")
    assert _usage(rested, "Arcane Recovery") == _pool(1, 1, "longRest")
    assert rested["spellcasting"]["spellSlots"]["level1"] == {"current": 2, "max": 2}
    assert validator._raise_pools_to_tables(rested) is rested


def test_raise_never_lowers_and_leaves_ability_pools_to_level_up(wizard, authored):
    from core.leveling import tables
    from core.validation.character_effects_validator import AICharacterEffectsValidator
    above = copy.deepcopy(authored["character"])
    next(f for f in above["classFeatures"] if f["name"] == "Second Wind")["usage"] = _pool(1, 5, "shortRest", 1)
    before = copy.deepcopy(above)
    assert tables.raise_to_tables(above) == [] and above == before
    # H4-Q2 (A): a Charisma rise does not move Bardic Inspiration until level-up.
    bard = _as_class(copy.deepcopy(authored["character"]), "Bard", [("Bardic Inspiration", _pool(1, 1, "longRest"))],
                     charisma=16)
    bard["spellcasting"]["spellSlots"]["level1"] = {"current": 2, "max": 2}
    before = copy.deepcopy(bard)
    assert tables.raise_to_tables(bard) == [] and bard == before
    # A pool feature written with a suffix is matched by the typed srd_name T125
    # gave it, as level-up matches it; its whole name alone is no pool (keyword
    # validation V4: no name is cut).
    cleric = _as_class(copy.deepcopy(authored["character"]), "Cleric",
                       [("Channel Divinity (2/rest)", _pool(1, 1, "shortRest"))])
    cleric["level"] = 2
    unnamed = copy.deepcopy(cleric)
    assert not [note for note in tables.raise_to_tables(unnamed) if note.startswith("Channel Divinity")]
    next(f for f in cleric["classFeatures"] if f["name"] == "Channel Divinity (2/rest)")["srd_name"] = "Channel Divinity"
    assert tables.raise_to_tables(cleric)[0] == "Channel Divinity (2/rest) max 1 -> 2 (SRD Cleric level 2)"
    assert _usage(cleric, "Channel Divinity (2/rest)") == _pool(1, 2, "shortRest")
    # H4-Q4 (a): a stale Warlock 3's pact slots move to level 2 as one set; they
    # are not raised beside the level 1 slots (4 slots).
    warlock = _as_class(copy.deepcopy(authored["character"]), "Warlock", None)
    warlock["level"] = 3
    warlock["spellcasting"]["spellSlots"]["level1"] = {"current": 1, "max": 2}
    assert tables.raise_to_tables(warlock) == [
        "spellSlots level1 1/2 -> 0/0 (pact slots are level2 at Warlock level 3)",
        "spellSlots level2 0/0 -> 1/2 (SRD Warlock level 3 pact slots)"]
    assert {k: v for k, v in warlock["spellcasting"]["spellSlots"].items() if v["max"]} == {
        "level2": {"current": 1, "max": 2}}
    assert tables.raise_to_tables(warlock) == []
    # The effects validator runs the same step before its AC projection.
    short = _as_class(copy.deepcopy(authored["character"]), "Sorcerer", [("Innate Sorcery", _pool(1, 1, "longRest"))])
    effects = AICharacterEffectsValidator()
    effects.corrections_made = []
    corrected = effects.calculate_equipment_effects(short)
    assert _usage(corrected, "Innate Sorcery") == _pool(1, 2, "longRest")
    assert "Innate Sorcery max 1 -> 2 (SRD Sorcerer level 1)" in effects.corrections_made
    assert "spellSlots level1 max 0 -> 2 (SRD Sorcerer level 1)" in effects.corrections_made


_NO_CLAIMS = {"asks": [], "refused": [], "offers": ["build_for_you"], "options": []}  # creation speed 1: the opening offers


def _engine_finalize(authored):
    """A captured whole-path finalize as the engine path sends it (D-CREATE-COST-5): typed intent, creative and
    starting_equipment, no sheet. Each pick is the option the captured sheet names, never one granted twice;
    the base scores are its scores less the background increase that leaves a standard array (else a point
    buy)."""
    import re
    from core.nql import creation_scope
    sheet = authored["character"]
    text = json.dumps(sheet)
    keys = {"Human": "human", "Dwarf": "dwarf"}
    origin = authored.get("origin") or {"class_key": "fighter", "background_key": "soldier"}
    intent = {"class_key": origin["class_key"], "species_key": keys[sheet["race"]],
              "background_key": origin["background_key"], "choices": {},
              "considering": {"class_keys": [], "species_keys": [], "background_keys": []}, "ability_scores": None}
    origins = json.loads((ROOT / "data" / "srd_character_origins.json").read_text(encoding="utf-8"))
    taken = set(next(b for b in origins["backgrounds"] if b["key"] == intent["background_key"])["skill_keys"])
    mastery = next((f["description"] for f in sheet.get("classFeatures") or [] if f["name"] == "Weapon Mastery"), "")
    named = re.findall(r"properties of (.+?)\.", mastery)
    # A sheet that never names its masteries (Alden) masters the weapons it attacks with.
    mastered = (re.split(r",? and |, ", named[0]) if named
                else [row["name"] for row in sheet.get("attacksAndSpellcasting") or [] if row.get("type") != "spell"])
    for _ in range(4):  # a pick opens its own sub-picks
        for cid, point in creation_scope.issued_points(intent).items():
            if cid in intent["choices"]:
                continue
            options = list(point.get("option_keys") or [])
            if cid.endswith(".ability-scores"):
                fits = []
                for option in options:
                    base = dict(sheet["abilities"])
                    raises = re.findall(r"\+(\d) (\w+)", option)
                    if raises and raises[0][1] == "each":  # "+1 each to Strength, Dexterity and Constitution"
                        raises = [("1", a) for a in re.findall(r"[A-Z]\w+", option)]
                    for amount, ability in raises:
                        base[ability.lower()] -= int(amount)
                    if sorted(base.values()) == [8, 10, 12, 13, 14, 15]:
                        fits.insert(0, (option, "standard_array", base))
                    elif all(8 <= v <= 15 for v in base.values()):
                        fits.append((option, "point_buy", base))
                intent["choices"][cid] = [fits[0][0]]
                intent["ability_scores"] = {"method": fits[0][1], "assignment": fits[0][2]}
                continue
            if point.get("free_pick") and point["name"] == "Weapon Mastery":
                padded = mastered + [w for w in ("Longsword", "Greatsword", "Javelin") if w not in mastered]
                intent["choices"][cid] = padded[:point["count"]]
                continue
            options = [o for o in options if o not in taken]
            named = [o for o in options if re.search(r"\b%s\b" % re.escape(str(o)), text)]
            intent["choices"][cid] = (named + [o for o in options if o not in named])[:point["count"]]
            taken.update(intent["choices"][cid])
    creative = {k: sheet[k] for k in ("name", "alignment", "personality_traits", "ideals", "bonds", "flaws")}
    return {"version": 1, "decision": "finalize_character", "narration": authored["narration"],
            "confirmation": dict(authored["confirmation"], player_message_index=0), "intent": intent,
            "starting_equipment": copy.deepcopy(authored["starting_equipment"]),
            "creative": dict(creative, backstory=None, appearance=None, feature_descriptions=None),
            "choice_turn": _NO_CLAIMS}


def _engine_answers(messages):
    """What the last message of a T092 request, the current note, holds of the engine's answer to the last reply."""
    return json.loads(messages[-1]["content"]).get("engine_answer") or []


def _shown_build(wizard, proposal, approval):
    """A history in which the game has shown the player this build's summary, and the player's approval of it."""
    from core.nql import creation_blocks
    conversation = []
    blocks = creation_blocks.merge(creation_blocks.empty(), creation_blocks.empty(), dict(
        proposal, creative={"name": proposal["creative"]["name"]})).standing
    assert wizard._sheet_preview([conversation], blocks, None)
    conversation.append({"role": "user", "content": approval})
    proposal["confirmation"]["player_message_index"] = len(conversation) - 1
    return conversation


def run_interview(wizard, authored, monkeypatch, *, review, stop_after_rejection=False, shown=None):
    from utils.capture.live_provider_call import LiveProviderSuperseded
    proposal = _engine_finalize(authored)
    conversation = _shown_build(wizard, copy.deepcopy(proposal) if shown is None else shown,
                                "I approve Alden's complete current build.")
    proposal["confirmation"]["player_message_index"] = len(conversation) - 1
    original = copy.deepcopy(proposal)
    commits = []
    author_requests = []
    reviewer_requests = []
    monkeypatch.setattr(wizard, "save_startup_conversation", lambda *a, **k: None)
    monkeypatch.setattr(wizard, "_commit_startup_build", lambda c, m, s, **k: commits.append(copy.deepcopy(s)))

    def model(messages, *args, **kwargs):
        if kwargs.get("startup_phase") == "startup_review":
            payload = json.loads(messages[-1]["content"])  # the review payload is the last item (D-CREATE-COST-1)
            reviewer_requests.append(copy.deepcopy(payload))
            return json.dumps(review(payload))
        author_requests.append(copy.deepcopy(messages))
        if stop_after_rejection and any("Rejected startup proposal" in m["content"] or '"rejected_proposal"' in m["content"]
                                        or '"startup_choice_refusal"' in m["content"]
                                        for m in messages if m["role"] == "system"):
            raise LiveProviderSuperseded("test-only stop after observed rejection")
        return json.dumps(proposal)

    monkeypatch.setattr(wizard, "get_ai_response", model)
    if stop_after_rejection:
        with pytest.raises(LiveProviderSuperseded):
            wizard.ai_character_interview(conversation, {"name": "The_Thornwood_Watch"})
        result = None
    else:
        result = wizard.ai_character_interview(conversation, {"name": "The_Thornwood_Watch"})
    assert proposal == original
    return result, conversation, commits, author_requests, reviewer_requests


def test_actual_interview_reviews_the_engine_built_sheet_and_publishes_it(wizard, authored, monkeypatch):
    def review(payload):
        # D-CREATE-COST-5: the author sent intent and creative; the engine built the sheet under review.
        assert "character" not in payload["authored_proposal"]
        assert payload["authored_proposal"]["creative"]["name"] == authored["character"]["name"]
        candidate = payload["proposal"]["character"]
        assert candidate["name"] == authored["character"]["name"]
        assert candidate["armorClass"] == 17 and candidate["maxHitPoints"] == 12
        assert candidate["equipment_effects"] and candidate["savingThrowBonuses"]
        assert _style_entries(candidate) == ["Fighting Style: Defense"]
        assert payload["normalization_provenance"]["engine_projection"]["applied"]
        assert payload["normalization_provenance"]["engine_build"]["untyped"] == []
        changes = payload["committed_facts"]["startup_mechanics"]["changes"]
        assert SECOND_WIND_NOTE in changes
        assert changes[-1].startswith("armorClass 11 -> 17")
        return {"version": 1, "accepted": True, "feedback": "Engine-built sheet reviewed.",
                "needs_player_clarification": False}

    result, conversation, commits, authors, reviewers = run_interview(wizard, authored, monkeypatch, review=review)
    # The first answer re-scopes once (the menu becomes the build's scope), then it is reviewed.
    assert len(authors) == 2 and len(reviewers) == len(commits) == 1
    assert result == commits[0] == reviewers[0]["proposal"]["character"]
    assert wizard._startup_progress(conversation)["phase"] == "approved"
    records = [json.loads(m["content"]) for m in conversation
               if m["role"] == "system" and m["content"].startswith("{")]
    built = next(i for i, r in enumerate(records) if r.get("task_purpose") == "startup_engine_build")
    approved = next(i for i, r in enumerate(records) if r.get("phase") == "approved")
    # The typed build record precedes the approved checkpoint, so the archive keeps it.
    assert built < approved
    built = records[built]
    assert built["untyped"] == [] and built["engine_build"] and "creative_extra" in built


@pytest.mark.parametrize("defect", ["narration", "identity"])
@pytest.mark.parametrize("needs_clarification", [False, True])
def test_negative_review_retains_authorship_and_never_commits(wizard, authored, monkeypatch, defect, needs_clarification):
    if defect == "narration":
        authored["narration"] = "You have arrived and your character was saved."
    else:
        authored["character"]["name"] = "Unapproved replacement"

    def review(payload):
        assert payload["normalization_provenance"]["engine_projection"]["applied"]
        if defect == "identity":
            # Creative fields are copied as written (amendment 1a): the reviewer sees the authored name.
            assert payload["proposal"]["character"]["name"] == "Unapproved replacement"
        return {"version": 1, "accepted": False, "feedback": "Rejected " + defect,
                "needs_player_clarification": needs_clarification}

    result, conversation, commits, authors, reviewers = run_interview(
        wizard, authored, monkeypatch, review=review, stop_after_rejection=True)
    assert result is None and commits == []
    assert len(reviewers) == 1
    correction = next(a for a in _engine_answers(authors[-1]) if "rejected_proposal" in a)
    assert correction["rejected_proposal"] == reviewers[0]["authored_proposal"]
    assert correction["canonical_candidate"] == reviewers[0]["proposal"]
    assert correction["normalization_provenance"] == reviewers[0]["normalization_provenance"]
    assert correction["needs_player_clarification"] is needs_clarification
    if needs_clarification:
        assert correction["instruction"] == "Propose a continue_interview question; do not finalize."
    assert not any(m["role"] == "assistant" for m in conversation)
    assert not any('"startup_engine_build"' in m["content"] for m in conversation)


@pytest.mark.parametrize("defect", ["approval", "index", "schema", "refusal"])
def test_invalid_consent_or_schema_cannot_reach_review(wizard, authored, monkeypatch, defect):
    def defective(proposal):
        if defect == "approval":
            proposal["confirmation"]["whole_build_approved"] = False
        elif defect == "schema":
            proposal["intent"]["ability_scores"] = None
        elif defect == "refusal":  # an engine refusal is a typed rejection of the turn (amendment 1e)
            # 30: no method's base plus any background increase gives it (#2090: such a sum is kept as its base).
            proposal["intent"]["ability_scores"]["assignment"]["strength"] = 30
        return proposal

    engine_finalize = _engine_finalize
    shown = engine_finalize(authored)
    monkeypatch.setitem(globals(), "_engine_finalize", lambda a: defective(engine_finalize(a)))
    if defect == "index":
        # run_interview uses the approval's index; intercept parsing's reference instead.
        monkeypatch.setattr(wizard, "_latest_player_index", lambda messages: 99)
    result, conversation, commits, authors, reviewers = run_interview(
        wizard, authored, monkeypatch, review=lambda p: pytest.fail("Review must not run"),
        stop_after_rejection=True, shown=shown)
    assert result is None and not commits and not reviewers
    rejection = next(a for a in _engine_answers(authors[-1]) if "Rejected startup proposal" in a
                     or a["task_purpose"] == "startup_choice_refusal")
    if defect == "refusal":  # the ability scores are one block, refused by the engine's own rule (D-CREATE-FLEX-3)
        assert [p["choice_id"] for p in rejection["problems"]] == ["ability_scores.assignment"]


def test_fenced_json_uses_real_startup_parser_without_changing_probe(wizard, authored):
    from utils.startup_contract import parse_startup_response
    assert parse_startup_response("```json\n" + json.dumps(authored) + "\n```",
                                  latest_user_index=12) == authored


def test_network_is_forbidden(wizard):
    with pytest.raises(AssertionError, match="forbidden"):
        socket.create_connection(("openrouter.ai", 443))


def test_superseded_review_cannot_publish(wizard, authored, monkeypatch):
    from utils.capture.live_provider_call import LiveProviderSuperseded
    proposal = _engine_finalize(authored)
    monkeypatch.setattr(wizard, "save_startup_conversation", lambda *a, **k: None)
    monkeypatch.setattr(wizard, "_commit_startup_build", lambda *a, **k: pytest.fail("No commit after cancellation"))

    def model(messages, *args, **kwargs):
        if kwargs.get("startup_phase") == "startup_review":
            kwargs["live_scope"].request_supersession("offline-cancellation")
            return json.dumps({"version": 1, "accepted": True, "feedback": "Reviewed.",
                               "needs_player_clarification": False})
        return json.dumps(proposal)

    monkeypatch.setattr(wizard, "get_ai_response", model)
    conversation = _shown_build(wizard, proposal, "I approve the complete build.")
    with pytest.raises(LiveProviderSuperseded):
        wizard.ai_character_interview(conversation, {"name": "The_Thornwood_Watch"})
    assert not any(m["role"] == "assistant" for m in conversation)


def test_continue_interview_never_projects_or_commits(wizard, monkeypatch):
    monkeypatch.setattr(wizard, "startup_mechanics", lambda *a, **k: pytest.fail("No projection of an interview"))
    monkeypatch.setattr(wizard, "save_startup_conversation", lambda *a, **k: None)
    monkeypatch.setattr(wizard, "_commit_startup_build", lambda *a, **k: pytest.fail("No character commit"))
    def leave(*a):  # end the interview the way Ctrl+D does; "cancel" is an answer now
        raise EOFError

    monkeypatch.setattr("builtins.input", leave)

    def model(messages, *args, **kwargs):
        if kwargs.get("startup_phase") == "startup_review":
            payload = json.loads(messages[-1]["content"])  # the review payload is the last item (D-CREATE-COST-1)
            assert payload["authored_proposal"] == payload["proposal"]
            assert payload["normalization_provenance"] == {}
            return json.dumps({"version": 1, "accepted": True, "feedback": "Valid question.",
                               "needs_player_clarification": False})
        return json.dumps({"version": 1, "decision": "continue_interview", "narration": "What is your name?",
                           "confirmation": {"whole_build_approved": False, "player_message_index": None},
                           "character": None, "origin": None, "starting_equipment": None})

    monkeypatch.setattr(wizard, "get_ai_response", model)
    with pytest.raises(wizard.StartupCancelled):
        wizard.ai_character_interview([], {"name": "The_Thornwood_Watch"})


def test_invalid_review_verdict_is_repaired_without_changing_sources(wizard, authored, monkeypatch):
    candidate, provenance = wizard._prepare_startup_proposal(authored)
    calls = []

    def model(messages, *args, **kwargs):
        calls.append(copy.deepcopy(messages))
        return json.dumps({"version": 1, "accepted": True, "feedback": "Reviewed.",
                           "needs_player_clarification": len(calls) == 1})

    monkeypatch.setattr(wizard, "get_ai_response", model)
    review = wizard._review_startup_response(
        [], candidate, {"character_saved": False}, authored_proposal=authored,
        normalization_provenance=provenance, live_scope=None)
    assert review["accepted"] is True and len(calls) == 2
    assert calls[0][1] == calls[1][1]
    assert "invalid structure" in calls[1][-1]["content"]

def test_declared_module_entry_bypasses_provider_after_main_integration(wizard, monkeypatch):
    entry = {'areaId': 'AREA01', 'locationId': 'ROOM01', 'areaName': 'Fixture',
             'locationName': 'Entry', 'weather': '', 'politicalClimate': ''}
    monkeypatch.setattr(wizard, '_declared_starting_location', lambda name: entry)
    # The fixture forbids network/provider calls; declared entries must retain
    # public main's deterministic bypass even with provenance/recovery changes.
    assert wizard.get_ai_starting_location({'moduleName': 'Fixture'}) == entry


# The engine-scoped path (D-CREATE-COST-4): the default sectioned mode, scripted T092 and section verdicts.
SCOPED_BLANK = {"class_key": None, "species_key": None, "background_key": None, "choices": {},
                "considering": {"class_keys": [], "species_keys": [], "background_keys": []}}
SCOPED_CLERIC = dict(SCOPED_BLANK, class_key="cleric", species_key="dwarf", background_key="acolyte",
                     choices={"cleric.divine-order.divine-order": ["Thaumaturge"]})
_CANTRIP = "cleric.divine-order.divine-order.thaumaturge.thaumaturge-cantrip"  # opened by that pick, so asked for
_ASKS_CANTRIP = {"asks": [_CANTRIP], "refused": [], "options": [
    {"choice_id": _CANTRIP, "option": "Guidance", "say": "Guidance: help with a check"}]}


@pytest.fixture
def scoped(wizard, monkeypatch):
    import model_config
    monkeypatch.setattr(model_config, "STARTUP_REVIEW_MODE", "engine")
    monkeypatch.setattr(wizard, "save_startup_conversation", lambda *a, **k: None)
    monkeypatch.setattr(wizard, "_review_startup_response",
                        lambda *a, **k: pytest.fail("No whole review in the engine mode"))
    return wizard


def _scoped_turn(intent, narration="Which divine order calls to her?", claims=None):
    intent = dict({"ability_scores": None}, **intent) if isinstance(intent, dict) else intent
    return json.dumps({"version": 1, "decision": "continue_interview", "narration": narration,
                       "confirmation": {"player_message_index": None, "whole_build_approved": False},
                       "starting_equipment": None, "intent": intent, "creative": None,
                       "choice_turn": claims or _NO_CLAIMS})


def _run_scoped(wizard, monkeypatch, answers, lines, conversation=None, module=None):
    """Drive ai_character_interview with scripted T092 answers and player lines; returns the history and calls."""
    calls = []

    def model(messages, *args, **kwargs):
        task = kwargs.get("task_id", "T092")
        calls.append((task, copy.deepcopy(messages)))
        return answers.pop(0)

    lines = iter(lines)

    def player(prompt=""):
        try:
            return next(lines)
        except StopIteration:
            raise EOFError

    monkeypatch.setattr(wizard, "get_ai_response", model)
    monkeypatch.setattr("builtins.input", player)
    conversation = [] if conversation is None else conversation
    with pytest.raises(wizard.StartupCancelled):
        wizard.ai_character_interview(conversation, module or {"name": "The_Thornwood_Watch"})
    return conversation, calls


_HARD_3 = ("A new hero starts at level 1, and this adventure is made for heroes of level 3 or higher, so it will be very "
           "hard for a new hero.")


def _adventure(name, *levels):
    return dict(name=name, display_name=name.replace("_", " "), description="An adventure.", play_time="Unknown",
                path="modules/" + name, level_range=dict(zip(("min", "max"), levels)))


_FORGES = {"name": "The_Three_Forges"}  # an adventure nobody has written
_NO_FUNDS = dict(disposition="completed", http_status=429, error_code="insufficient_quota", provider="openai")


def _run_failing(wizard, monkeypatch, steps, lines, conversation=None):
    """The hero talk through the real get_ai_response: a step is the envelope of a failed answer or the answer's text.
    Returns the history, the player's lines in each request and the notices."""
    from types import SimpleNamespace as Box
    from utils import player_notice
    from utils.capture.live_provider_call import LiveProviderCompletedError

    asked, told, lines = [], [], iter(lines)

    def model(task, *args, messages, **kwargs):
        asked.append([m["content"] for m in messages if m["role"] == "user"])
        step = steps.pop(0)
        if isinstance(step, dict):
            raise LiveProviderCompletedError(task, step)
        return Box(choices=[Box(message=Box(content=step), finish_reason="stop")])

    def player(prompt=""):
        try:
            return next(lines)
        except StopIteration:
            raise EOFError

    monkeypatch.setattr(wizard, "capture_and_fanout", model)
    monkeypatch.setattr(player_notice, "show_player_notice", lambda text, **kw: told.append(text))
    monkeypatch.setattr("builtins.input", player)
    conversation = [] if conversation is None else conversation
    with pytest.raises(wizard.StartupCancelled):
        wizard.ai_character_interview(conversation, _FORGES)
    return conversation, asked, told


@pytest.mark.parametrize("sent,then", [
    ("A smith's daughter, a dwarf cleric.", ["A dwarf.", "A smith's daughter, a dwarf cleric."]),
    ("A dwarf.", ["A dwarf."]),  # the same line again is not said twice
])
def test_the_line_sent_after_a_failed_answer_is_the_one_answered(scoped, monkeypatch, sent, then):
    steps = [_scoped_turn(SCOPED_BLANK, "Who are you?"), _NO_FUNDS, _scoped_turn(SCOPED_BLANK, "Tell me more.")]
    conversation, asked, told = _run_failing(scoped, monkeypatch, steps, ["A dwarf.", "", sent])
    assert not steps and asked == [[], ["A dwarf."], then] and len(told) == 1
    assert [m["content"] for m in conversation if m["role"] == "user"] == then


@pytest.mark.parametrize("cause,said", [
    ("service_error", "OpenAI is unavailable because of a problem on its side. This is not your fault."),
    ("no_connection", "Couldn't reach OpenAI. Check your internet connection."),
])
def test_an_unavailable_provider_gives_the_box_and_the_line_back_after_one_round(scoped, monkeypatch, cause, said):
    from web import shared_state

    # One round of the shared transport's own tries, as it reports it. No second round, and no wait before the box.
    outage = dict(error_code="reissue_limit", disposition="deterministic", provider="openai",
                  connection_class=cause, outage=True)
    events = []
    monkeypatch.setattr(shared_state, "emit_player_output", lambda event: events.append(event) or True)
    monkeypatch.setattr(scoped, "_publish_startup_wait", lambda *a: pytest.fail("another round begins by itself"))
    steps = [_scoped_turn(SCOPED_BLANK, "Who are you?"), outage, outage, _scoped_turn(SCOPED_BLANK, "Tell me more.")]
    _, asked, told = _run_failing(scoped, monkeypatch, steps, ["A dwarf.", "A dwarf.", "A dwarf."])
    assert not steps and asked == [[]] + [["A dwarf."]] * 3
    assert told == [said + " Your setup choices are kept. Send any message to try again."] * 2
    back = [(e["content"], e["reason"]) for e in events if e["type"] == "input_suggestion"]
    assert back == [("A dwarf.", "lost_words")] * 2


def _old_pending_interview(scoped, line):
    # The actual 1.2.74 opening from seat 56, before the first guide reply and pending player line.
    opening = ('{"task_purpose": "startup_character_interview", "selected_adventure": {"name": "Keep_of_Doom", '
               '"display_name": "Keep Of Doom", "description": "Adventure module with 5 areas", '
               '"level_range": {"min": 3, "max": 5}, "play_time": "Unknown", "path": "modules/Keep_of_Doom"}, '
               '"instruction": "Continue the actual interview or begin with an identity question. '
               'Old history is context, not proof of approval or saved state. Follow the current startup response contract."}')
    module = json.loads(opening)["selected_adventure"]
    talk = scoped.initialize_startup_conversation()
    talk.append(dict(role="user", content="2"))
    scoped._set_startup_progress(talk, phase="interview", module=module["name"])
    scoped._append_contract(talk, "Previous guide contract")
    talk.append(dict(role="system", content=opening))
    claims = dict(_NO_CLAIMS, asks=["class_key"], options=_offer("class_key", "Wizard", "Rogue"))
    talk.append(dict(role="assistant", content=_scoped_turn(SCOPED_BLANK, "Your hero?", claims)))
    scoped._set_startup_progress(talk, phase="interview", module=module["name"])
    talk.append(dict(role="user", content=line))
    return talk, module


@pytest.mark.parametrize("resent", ["I prefer scouting.", "Actually, I like magic."])
def test_old_interview_keeps_its_pending_line_through_an_outage(scoped, monkeypatch, resent):
    from web import shared_state
    from utils import player_notice
    from utils.capture.live_provider_call import LiveProviderCompletedError

    line = "I prefer scouting."
    talk, module = _old_pending_interview(scoped, line)
    before = copy.deepcopy(talk)
    calls, events = [], []

    def model(task, *args, messages, **kwargs):
        calls.append(copy.deepcopy(messages))
        if len(calls) == 1:
            raise LiveProviderCompletedError(task, dict(error_code="reissue_limit", disposition="deterministic",
                                                       provider="openai", connection_class="service_error", outage=True))
        assert len(calls) == 2
        reply = types.SimpleNamespace(content=_scoped_turn(SCOPED_BLANK, "Tell me more."))
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=reply, finish_reason="stop")])

    monkeypatch.setattr(scoped, "capture_and_fanout", model)
    monkeypatch.setattr(player_notice, "show_player_notice", lambda *a, **k: None)
    monkeypatch.setattr(shared_state, "emit_player_output", lambda event: events.append(event) or True)
    lines = [resent]

    def player(*args):
        if lines:
            return lines.pop()
        raise EOFError

    monkeypatch.setattr("builtins.input", player)
    with pytest.raises(scoped.StartupCancelled):
        scoped.ai_character_interview(talk, module)
    assert talk[:len(before)] == before
    assert len(scoped._system_records(talk, "startup_character_interview")) == 1
    assert [e["content"] for e in events if e["type"] == "input_suggestion"] == [line]
    users = lambda ms: [m["content"] for m in ms if m["role"] == "user"]
    expected = ["2", line] + ([resent] if resent != line else [])
    assert list(map(users, calls)) == [["2", line], expected]
    assert users(talk) == expected
    for messages in calls:
        note, = scoped._system_records(messages, "startup_current_note")
        assert _HARD_3 not in note.get("engine_answer", [])
        assert json.loads(messages[1]["content"])["instruction"].startswith(scoped.INTERVIEW_DIRECTION)
        assert [m for m in messages if m["role"] == "assistant"] == [scoped._reply_words("Your hero?")]


def test_old_interview_can_really_change_adventures(scoped, monkeypatch):
    talk, module = _old_pending_interview(scoped, "Can we switch to High Keep?")
    other = _adventure("High_Keep", 3, 5)
    monkeypatch.setattr(scoped, "scan_available_modules", lambda: [module, other])
    monkeypatch.setattr(scoped, "reset_foreign_save", lambda name: False)
    calls = []
    answers = iter([_change_turn("Switch.", other["name"]), _change_turn("High Keep it is!")])

    def model(messages, *args, **kwargs):
        calls.append(copy.deepcopy(messages))
        return next(answers)

    def end(*args):
        raise EOFError

    monkeypatch.setattr(scoped, "get_ai_response", model)
    monkeypatch.setattr("builtins.input", end)
    with pytest.raises(scoped.StartupCancelled):
        scoped.create_new_character(talk, module)
    assert [json.loads(m[1]["content"])["selected_adventure"] for m in calls] == [module, other]
    assert [_engine_answers(m) for m in calls] == [[], [_HARD_3]]
    assert scoped._startup_progress(talk)["module"] == other["name"]
    assert [r["selected_adventure"] for r in scoped._system_records(talk, "startup_character_interview")] == [
        module, other]


def test_reconnect_keeps_the_old_card_and_new_delivery_is_narration_only(scoped, monkeypatch):
    from collections import deque
    from queue import Queue
    from web import shared_state, web_interface as web

    old = dict(type="narration", channel="main", message_id="msg-before-upgrade",
               content="Your hero?\n\n- Wizard: what it means\n- Rogue: what it means")
    cache = Path(web.MESSAGE_CACHE_FILE)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps([old]), encoding="utf-8")
    monkeypatch.setattr(web, "message_cache", deque(maxlen=web.MESSAGE_CACHE_SIZE))
    monkeypatch.setattr(web, "_message_cache_loaded", False)
    monkeypatch.setattr(web, "game_output_queue", Queue())
    monkeypatch.setattr(shared_state, "_player_output_sink", None)
    monkeypatch.setattr(web, "desktop_mode", lambda: True)
    monkeypatch.setattr(web, "_OPERATOR_TOKEN", None)
    monkeypatch.setattr(web, "_opening_action_notice", None)
    monkeypatch.setattr(web, "_web_gameplay_paused", lambda: False)
    monkeypatch.setattr(web, "_hero_gate", types.SimpleNamespace(slots=None, join=lambda *a: None))
    delivered = []

    class Replayed(Exception):
        pass

    def emit(event, data, **kwargs):
        if event == "cached_messages":
            delivered.extend(data)
            raise Replayed

    monkeypatch.setattr(web, "emit", emit)
    with web.app.test_request_context("/"), pytest.raises(Replayed):
        web.handle_connect()
    assert delivered == [old]
    reply = _scoped_turn(SCOPED_BLANK, "Your hero?", dict(_NO_CLAIMS, options=_offer("class_key", "Wizard", "Rogue")))
    _run_scoped(scoped, monkeypatch, [reply], [])
    assert web.game_output_queue.get_nowait()["content"] == "Your hero?"
    assert [m["content"] for m in web.load_message_cache()] == [old["content"], "Your hero?"]


def test_a_line_sent_before_the_guide_could_begin_is_answered_too(scoped, monkeypatch):
    steps = [_NO_FUNDS, _scoped_turn(SCOPED_BLANK, "Who are you?")]
    picked = [dict(role="assistant", content="Welcome! 1 or 2?"), dict(role="user", content="2")]
    conversation, asked, _ = _run_failing(scoped, monkeypatch, steps, ["I am a dwarf."], picked)
    assert not steps and asked[1][-1] == "I am a dwarf." and asked[1][:-1] == asked[0]


def test_the_menu_warns_of_an_adventure_above_a_new_heros_level(wizard, monkeypatch):
    shown = []
    monkeypatch.setattr(wizard, "_present_startup_menu", lambda c, prompt, **kw: shown.append(prompt))
    monkeypatch.setattr(wizard, "_builder_option_shown", lambda: False)
    easy, hard, unknown = _adventure("Low_Road", 1, 2), _adventure("High_Keep", 3, 5), _adventure("Far_Isle")
    wizard.present_module_options([], [easy, hard, _adventure("Peak", 7, 9), unknown])
    assert "1. **Low Road** (Levels 1-2)\n   An adventure.\n\n2. **High Keep** (Levels 3-5)\n   An adventure.\n   %s\n\n3. " % (
        _HARD_3) in shown[0]
    assert shown[0].count("A new hero starts") == 2 and _HARD_3.replace("level 3", "level 7") in shown[0]
    assert shown[0].endswith("or simply say which adventure they want.")
    # No such adventure: the menu's text is as before.
    wizard.present_module_options([], [easy, unknown])
    assert "new hero" not in shown[1] and shown[1].endswith("or simply say which adventure they want.")


def test_the_level_of_a_new_hero_is_the_one_the_game_gives(wizard):
    from core.nql import creation_build
    assert creation_build.NEW_HERO_LEVEL == 1
    root = Path(__file__).resolve().parents[1] / "modules"
    for name, sentence in (("The_Thornwood_Watch", ""), ("Keep_of_Doom", _HARD_3)):
        levels = [json.loads(p.read_bytes())["recommendedLevel"] for p in (root / name / "areas").glob("*_BU.json")]
        assert wizard._too_hard_for_a_new_hero(_adventure(name, min(levels), max(levels))) == sentence
    for wrong in ({}, None, dict(min="3"), dict(min=True), dict(max=5)):
        assert wizard._too_hard_for_a_new_hero(dict(level_range=wrong)) == ""


def test_a_player_who_picked_by_number_hears_the_warning_before_the_first_question(scoped, monkeypatch):
    # The pick alone starts the interview, so the first answer has to say it: also after a refused one, and only once.
    told = _HARD_3
    nothing = {"class_key": None, "species_key": None, "background_key": None, "choices": {}, "ability_scores": None,
               "considering": {"class_keys": [], "species_keys": [], "background_keys": []}}
    picked = [dict(role="assistant", content="Welcome! 1 or 2?"), dict(role="user", content="2")]
    hard, answers = _adventure("High_Keep", 3, 5), ["not a startup response", _scoped_turn(nothing), _scoped_turn(nothing)]
    conversation, calls = _run_scoped(scoped, monkeypatch, answers, ["A bard."], list(picked), hard)
    assert not answers and [_engine_answers(m)[-1:] == [told] for _, m in calls] == [True, True, False]
    assert told not in json.dumps([_engine_answers(m) for _, m in calls[2:]])
    assert told not in [m["content"] for m in conversation]
    # Taken up again later, or an adventure for a new hero: nothing is said.
    _, again = _run_scoped(scoped, monkeypatch, [_scoped_turn(nothing)], [], conversation, hard)
    _, easy = _run_scoped(scoped, monkeypatch, [_scoped_turn(nothing)], [], list(picked), _adventure("Low_Road", 1, 2))
    assert not any("A new hero starts" in m[-1]["content"] for _, m in again + easy)


_CHANGE = (" The player can still change the adventure. Only in your reply to the message where they ask for or accept "
           "another one, set the field adventure, beside narration, to its name; what they chose for the hero stays. "
           "The others: %s.")
_LOW, _HIGH = "Low Road (Levels 1-2)", "High Keep (Levels 3-5)"


def _offer(cid, *options):
    return [{"choice_id": cid, "option": o, "say": f"{o}: what it means"} for o in options]


def _hero_turn(words, asks=(), options=(), **more):
    intent = dict(SCOPED_BLANK, class_key="fighter", species_key="human", background_key="soldier", **more)
    return _scoped_turn(intent, words, dict(_NO_CLAIMS, asks=list(asks), options=list(options)))


def _note(messages):
    return json.loads(messages[-1]["content"])


SCORES, GEAR, SIZE = "ability_scores.method", "starting_equipment.background_package", "species.human.size"


def test_only_narration_is_displayed_saved_and_replayed(scoped, monkeypatch, capsys):
    turn = _hero_turn("How do we get his scores, and how big is he?", (SCORES, SIZE), _offer(
        SCORES, "standard_array", "random") + _offer(SIZE, "Medium", "Small") + _offer(SCORES, "point_buy"))
    seen = "How do we get his scores, and how big is he?"
    conversation, calls = _run_scoped(scoped, monkeypatch, [turn, turn, _hero_turn("Good.")], ["Roll, and big."])
    assert f"\nDungeon Master: {seen}\n" in capsys.readouterr().out
    told = [json.loads(m["content"]) for m in calls[-1][1] if m["role"] == "assistant"]
    assert told == [{"decision": "continue_interview", "narration": seen}]
    saved = [json.loads(m["content"]) for m in conversation if m["role"] == "assistant"]
    assert [len(s["choice_turn"]["options"]) for s in saved] == [0, 0]
    assert saved[0]["choice_turn"]["asks"] == [SCORES, SIZE]
    assert saved[0]["narration"] == "How do we get his scores, and how big is he?"


def test_a_talk_saved_before_the_options_were_data_goes_on(scoped, monkeypatch, capsys):
    # Its replies hold the options in their words, and "listed", which nothing reads any more.
    talk, _ = _run_scoped(scoped, monkeypatch, [_hero_turn("Medium or small?\n\n- Medium\n- Small\n")] * 2, [])
    reply = next(m for m in talk if m["role"] == "assistant")
    old = json.loads(reply["content"])
    old["choice_turn"] = {"asks": [SIZE], "refused": [], "offers": [], "listed": [SIZE]}
    reply["content"] = json.dumps(old)
    talk.append({"role": "user", "content": "Medium."})
    after = _hero_turn("Medium it is.", choices={SIZE: ["Medium"]})
    late = json.loads(after)
    late["choice_turn"] = {"asks": [], "refused": [], "listed": []}  # a guide that still writes the old form
    talk, calls = _run_scoped(scoped, monkeypatch, [json.dumps(late)], [], talk)
    told = [json.loads(m["content"])["narration"] for m in calls[0][1] if m["role"] == "assistant"]
    assert told == ["Medium or small?\n\n- Medium\n- Small\n"] and len(calls) == 1
    last = json.loads([m for m in talk if m["role"] == "assistant"][-1]["content"])
    assert last["intent"]["choices"][SIZE] == ["Medium"] and last["choice_turn"]["options"] == []
    assert "listed" not in last["choice_turn"] and "Dungeon Master: Medium it is.\n" in capsys.readouterr().out


@pytest.mark.parametrize("cid, option", [(SCORES, "random"), (GEAR, "A"), (SIZE, "Medium")])
@pytest.mark.parametrize("sent", ["nothing", "no words", "half"])
def test_a_choice_never_needs_legacy_menu_rows(scoped, monkeypatch, capsys, cid, option, sent):
    entry = _offer(cid, option)[0]
    bare = {"nothing": [], "no words": [dict(entry, say=" ")], "half": [{k: entry[k] for k in ("choice_id", "option")}]}[sent]
    answers = [_hero_turn("Which?", [cid], bare)] * 2
    _, calls = _run_scoped(scoped, monkeypatch, answers, [])
    assert len(calls) == 2  # The initial scope change only.
    assert "Dungeon Master: Which?\n" in capsys.readouterr().out


def test_missing_opening_offer_still_retries_once(scoped, monkeypatch):
    no_offer = _scoped_turn(SCOPED_BLANK, claims=dict(_NO_CLAIMS, offers=[]))
    _, calls = _run_scoped(scoped, monkeypatch, [no_offer, no_offer], [])
    assert len(calls) == 2
    refusal, = _engine_answers(calls[1][1])
    assert refusal["problems"] == [{"problem": "build_offer_missing", "choice_id": "build_for_you"}]


def test_menu_from_an_old_reply_is_neither_a_choice_nor_consent(scoped, monkeypatch, capsys):
    # replay400, seat 53. Resume with an old menu, then return it again without a pick.
    options = [
        dict(choice_id="class_key", option="barbarian",
             say='Barbarian: a Strength-focused warrior with a d12 Hit Die and no spellcasting.'),
        dict(choice_id="class_key", option="bard",
             say='Bard: a Charisma-focused full caster with a d8 Hit Die.'),
        dict(choice_id="class_key", option="cleric",
             say='Cleric: a Wisdom-focused full caster with a d8 Hit Die, light and medium armor training, and shields.'),
        dict(choice_id="class_key", option="druid",
             say='Druid: a Wisdom-focused full caster with a d8 Hit Die, light armor training, and shields.'),
        dict(choice_id="class_key", option="fighter",
             say='Fighter: a Strength- or Dexterity-focused warrior with a d10 Hit Die and broad armor training.'),
        dict(choice_id="class_key", option="monk",
             say='Monk: a Dexterity- and Wisdom-focused warrior with a d8 Hit Die and no armor training.'),
        dict(choice_id="class_key", option="paladin",
             say='Paladin: a Strength- and Charisma-focused half caster with a d10 Hit Die and broad armor training.'),
        dict(choice_id="class_key", option="ranger",
             say='Ranger: a Dexterity- and Wisdom-focused half caster with a d10 Hit Die.'),
        dict(choice_id="class_key", option="rogue",
             say='Rogue: a Dexterity-focused expert with a d8 Hit Die and no spellcasting.'),
        dict(choice_id="class_key", option="sorcerer",
             say='Sorcerer: a Charisma-focused full caster with a d6 Hit Die.'),
        dict(choice_id="class_key", option="warlock",
             say='Warlock: a Charisma-focused pact caster with a d8 Hit Die.'),
        dict(choice_id="class_key", option="wizard",
             say='Wizard: an Intelligence-focused full caster with a d6 Hit Die.'),
    ]
    words = "Who would you like to play?"
    claims = dict(_NO_CLAIMS, asks=["class_key"], options=options)
    reply = _scoped_turn(SCOPED_BLANK, words, claims)
    talk, _ = _run_scoped(scoped, monkeypatch, [reply], [])
    prior = next(m for m in talk if m["role"] == "assistant")
    prior["content"] = reply
    talk.append({"role": "user", "content": "I'm still deciding."})
    before = copy.deepcopy(talk)
    talk, calls = _run_scoped(scoped, monkeypatch, [reply], [], talk)
    assert talk[:len(before)] == before and len(calls) == 1
    assert [m for m in calls[0][1] if m["role"] == "assistant"] == [scoped._reply_words(words)]
    latest, = [json.loads(m["content"]) for m in talk[len(before):] if m["role"] == "assistant"]
    assert latest["choice_turn"]["options"] == [] and not latest["intent"]["class_key"]
    assert not latest["confirmation"]["whole_build_approved"]
    progress = scoped._startup_progress(talk)
    assert progress["phase"] == "interview" and progress["candidate"] is None
    assert scoped._last_summary(talk) is None
    assert options[0]["say"] not in capsys.readouterr().out


def test_the_note_lists_the_two_open_choices_that_have_no_choice_id(scoped, monkeypatch):
    # replay73: without them the guide made up ids for them, and no option was shown.
    gear = {"starting_equipment": {"background_package": "B", "class_package": None, "slot_picks": [], "equipped": []}}
    scores = {"method": "point_buy", "assignment": None}
    chosen = json.dumps(dict(json.loads(_hero_turn("Set.", ability_scores=scores)), **gear))
    _, calls = _run_scoped(scoped, monkeypatch, [_hero_turn("Hm.")] * 2 + [chosen, _hero_turn("Good.")],
                           ["Point buy, and the gold.", "Go on."])
    opens = [{e["id"]: e for e in _note(request).get("open_choices") or []} for _, request in calls]
    assert opens[1][SCORES]["options"] == ["standard_array", "point_buy", "random"]
    assert opens[1][GEAR]["packages"]["B"] == {"items": [], "gp": 50} and "A" in opens[1][GEAR]["packages"]
    assert SIZE in opens[-1] and not {SCORES, GEAR} & set(opens[-1])


def test_handback_uses_only_the_guides_words(scoped, monkeypatch):
    reply = _hero_turn("Where were we?", [SIZE], _offer(SIZE, "Medium", "Small"))
    monkeypatch.setattr(scoped, "get_ai_response", lambda *a, **k: reply)
    assert scoped._handback_words([], None) == "Where were we?"


_OPENING_PICKS = [
    ("fighter", "human", "species.human.versatile", "Skilled", "species.human.versatile.skilled.proficiencies",
     ["Arcana", "History", "Nature"]),
    ("cleric", "dwarf", "cleric.divine-order.divine-order", "Thaumaturge",
     "cleric.divine-order.divine-order.thaumaturge.thaumaturge-cantrip", ["guidance"]),
    ("druid", "dwarf", "druid.primal-order.primal-order", "Magician",
     "druid.primal-order.primal-order.magician.magician-cantrip", ["guidance"]),
    ("fighter", "elf", "species.elf.elven-lineage", "High Elf", "species.elf.elven-lineage.spellcasting-ability",
     ["Intelligence"]),
]


@pytest.mark.parametrize("cls, species, cid, pick, opened, answer", _OPENING_PICKS)
@pytest.mark.parametrize("then", ["filled", "left again", "asked"])
def test_a_pick_that_opens_a_choice_is_not_left_there(scoped, monkeypatch, capsys, cls, species, cid, pick, opened,
                                                      answer, then):
    # replay73: "You choose the rest", the guide took Skilled, filled nothing of it and asked nothing; no sheet came.
    from core.nql import creation_scope
    named = dict(SCOPED_BLANK, class_key=cls, species_key=species, background_key="soldier")
    options = creation_scope.issued_points(dict(named, choices={cid: [pick]}))[opened]["option_keys"]
    asks = dict(_NO_CLAIMS, asks=[opened], options=_offer(opened, options[0]))
    turn = lambda words, claims=None, **choices: _scoped_turn(dict(named, choices=choices), words, claims)  # noqa: E731
    took = {cid: [pick]}
    answers = [turn("One."), turn("Two.", asks if then == "asked" else None, **took)]
    if then != "asked":
        answers.append(turn("Three.", **(dict(took, **{opened: answer}) if then == "filled" else took)))
    conversation, calls = _run_scoped(scoped, monkeypatch, answers, [])
    assert not answers and ("Dungeon Master: Two." in capsys.readouterr().out) == (then == "asked")
    last = json.loads([m for m in conversation if m["role"] == "assistant"][-1]["content"])
    assert last["intent"]["choices"].get(opened, []) == (answer if then == "filled" else [])
    if then != "asked":  # the same kind of ask as for a class: the new scope and the note, no new word
        note = _note(calls[-1][1])
        assert opened in note["blocks"]["needed"] and opened in {e["id"] for e in note["open_choices"]}
        assert "engine_answer" not in note
        assert opened in json.dumps([m for m in calls[-1][1] if '"startup_creation_scope"' in m["content"]][-1])


def test_a_choice_that_no_pick_opened_costs_no_further_ask(scoped, monkeypatch):
    hero = _hero_turn("A fighter then.", choices={SIZE: ["Medium"]})
    _, calls = _run_scoped(scoped, monkeypatch, [_hero_turn("Hm."), hero, _hero_turn("Good.")], ["Medium."])
    assert len(calls) == 3


def _change_talk(scoped, monkeypatch, start, *steps):
    """The hero talk after the pick of start. steps: (player line or None, the guide's replies to it). Returns the
    history and per T092 call the note and the request."""
    shelf = {"Low_Road": _adventure("Low_Road", 1, 2), "High_Keep": _adventure("High_Keep", 3, 5)}
    monkeypatch.setattr(scoped, "scan_available_modules", lambda: copy.deepcopy(list(shelf.values())))
    monkeypatch.setattr(scoped, "reset_foreign_save", lambda name: False)
    monkeypatch.setattr(scoped, "select_module", lambda c: pytest.fail("the talk goes on with the adventure it was given"))
    conversation = scoped.initialize_startup_conversation()
    conversation.append(dict(role="user", content="2"))
    scoped._set_startup_progress(conversation, module=start, phase="interview")
    answers, lines, calls = [r for _, replies in steps for r in replies], iter([line for line, _ in steps if line]), []

    def model(messages, *args, **kwargs):
        calls.append((json.loads(messages[-1]["content"]), copy.deepcopy(messages)))
        return answers.pop(0)

    def player(prompt=""):
        for line in lines:
            return line
        raise EOFError

    monkeypatch.setattr(scoped, "get_ai_response", model)
    monkeypatch.setattr("builtins.input", player)
    with pytest.raises(scoped.StartupCancelled):
        scoped.create_new_character(conversation, shelf[start])
    assert not answers
    return conversation, calls


def _change_turn(words, adventure=None, **picks):
    reply = json.loads(_scoped_turn(dict(SCOPED_BLANK, **picks), words))
    return json.dumps(dict(reply, **({} if adventure is None else {"adventure": adventure})))


@pytest.mark.parametrize("name", ["Low Road", "Low_Road", " low road"])
def test_the_player_can_change_the_adventure_in_the_hero_talk(scoped, monkeypatch, capsys, name):
    # replay51 Q: the guide offered the switch, and the game began in the first adventure all the same.
    half = dict(class_key="fighter", species_key="human")
    conversation, calls = _change_talk(
        scoped, monkeypatch, "High_Keep", (None, [_change_turn("High Keep, then!")]),
        ("A human fighter.", [_change_turn("Noted.", **half)] * 2),
        ("Is it too hard? Then the other one.", [_change_turn("Not heard.", name), _change_turn("Low Road it is!")]),
        ("Go on.", [_change_turn("And now?")]))
    notes = [note for note, _ in calls]
    assert [n["committed_facts"]["selected_module"] for n in notes] == ["High_Keep"] * 4 + ["Low_Road"] * 2
    # Told in every answer but the two that follow a pick of the adventure.
    ends = [n["instruction"].partition(" The player can still change")[1:] for n in notes]
    low, high = _CHANGE % _LOW, _CHANGE % _HIGH
    assert ["".join(e) for e in ends] == ["", low, low, low, "", high]
    # The same line is answered again in the new adventure, with the hero's choices.
    request = calls[4][1]
    said = [m["content"] for m in request if m["role"] == "user"]
    assert said[-1] == "Is it too hard? Then the other one." and said.count(said[-1]) == 1
    assert notes[4]["blocks"]["filled"] == notes[3]["blocks"]["filled"] == {"class_key": "fighter", "species_key": "human"}
    opened = [json.loads(m["content"])["selected_adventure"] for m in request if '"selected_adventure"' in m["content"]]
    assert [a["name"] for a in opened] == ["Low_Road"] and not any("engine_answer" in n for n in notes[4:])
    assert scoped._startup_progress(conversation)["module"] == "Low_Road"
    out = capsys.readouterr().out
    assert "Low Road it is!" in out and "Not heard." not in out
    assert not any('"adventure"' in m["content"] for m in conversation if m["role"] == "assistant")
    assert not any("Not heard." in m["content"] for m in conversation)


def test_a_change_to_a_harder_adventure_brings_its_warning(scoped, monkeypatch):
    _, calls = _change_talk(scoped, monkeypatch, "Low_Road", (None, [_change_turn("Low Road!")]),
                            ("The other one.", [_change_turn("x", "High Keep"), _change_turn("High Keep it is!")]),
                            ("Go on.", [_change_turn("And now?")]))
    assert [n.get("engine_answer") for n, _ in calls] == [None, None, [_HARD_3], None]


def test_an_adventure_that_cannot_be_taken_is_sent_back(scoped, monkeypatch):
    # An unknown name; then, in the answer to the line that has just changed it, the way back: one change per line.
    conversation, calls = _change_talk(
        scoped, monkeypatch, "High_Keep", (None, [_change_turn("Hello.", "Low Road"), _change_turn("Hello.", "High Keep")]),
        ("The other one.", [_change_turn("x", "Lower Road"), _change_turn("x", "Low Road"), _change_turn("x", "High Keep"),
                            _change_turn("Low Road it is!", "Low Road")]))
    fault = "Rejected startup proposal (not approved): adventure can only be one of: %s. "
    told = [("".join(map(str, n.get("engine_answer") or []))) for n, _ in calls]
    assert told[1].startswith(fault % "High Keep") and told[3].startswith(fault % "Low Road")
    assert told[5].startswith(fault % "Low Road") and [told[i] for i in (2, 4)] == ["", ""]
    replies = [json.loads(m["content"]) for m in conversation if m["role"] == "assistant"]
    assert [r["narration"] for r in replies] == ["Hello.", "Low Road it is!"] and not any("adventure" in r for r in replies)
    assert scoped._startup_progress(conversation)["module"] == "Low_Road"


@pytest.mark.parametrize("word", ["null", "None", " NULL ", " "])
def test_an_empty_word_for_the_adventure_changes_nothing(scoped, monkeypatch, word):
    # A model that writes the empty value as a word is not told the name of an adventure nobody asked for.
    conversation, calls = _change_talk(scoped, monkeypatch, "High_Keep", (None, [_change_turn("Hello.", word)]),
                                       ("A bard.", [_change_turn("A bard!", word)]))
    assert len(calls) == 2 and "adventure can only be one of" not in json.dumps([note for note, _ in calls])
    assert scoped._startup_progress(conversation)["module"] == "High_Keep"
    assert not any('"adventure"' in m["content"] for m in conversation if m["role"] == "assistant")


def test_an_empty_word_that_is_an_adventures_name_is_that_adventure(wizard):
    here, none = _adventure("High_Keep", 3, 5), _adventure("None", 1, 2)
    assert wizard._wanted_adventure(dict(adventure="none"), here, [none]) == none
    assert wizard._wanted_adventure(dict(adventure="none"), here, []) is None
    with pytest.raises(ValueError, match="can only be one of: None"):
        wizard._wanted_adventure(dict(adventure="nothing"), here, [none])


def _taken(wizard, wanted, here, *others):
    """The name of the adventure the talk goes on with, or what is sent back."""
    try:
        found = wizard._wanted_adventure(dict(adventure=wanted), here, list(others))
    except ValueError as fault:
        return str(fault).split(": ", 1)[1]
    return found["name"] if found else here["name"]


def test_the_label_the_note_lists_is_that_adventure(scoped, monkeypatch):
    # replay200: 6 of 32 answers that changed the adventure wrote it as the note does, with its levels.
    here, low = _adventure("High_Keep", 3, 5), _adventure("Low_Road", 1, 2)
    assert scoped._change_note([low]).endswith("The others: %s." % _LOW)
    assert _taken(scoped, _LOW, here, low) == "Low_Road" and _taken(scoped, _HIGH, here, low) == "High_Keep"
    assert _taken(scoped, _HIGH, here) == "High_Keep"  # no other can be named in this turn
    for near in ("Low Road (Levels 1-3)", "Low Road (1-2)", "The Low Road", "Low Road, please", "low road (levels 1-2)", _LOW + "."):
        assert _taken(scoped, near, here, low) == "Low Road", near
    bare = {k: v for k, v in _adventure("Dry_Well").items() if k != "level_range"}
    assert _taken(scoped, "Dry Well (Level range unknown)", here, bare) == "Dry_Well"
    conversation, calls = _change_talk(scoped, monkeypatch, "High_Keep", (None, [_change_turn("High Keep, then!", _HIGH)]),
                                       ("The other one.", [_change_turn("x", _LOW), _change_turn("Low Road it is!", _LOW)]))
    assert len(calls) == 3 and not any("can only be" in str(note.get("engine_answer")) for note, _ in calls)
    assert scoped._startup_progress(conversation)["module"] == "Low_Road"


def test_two_adventures_of_one_title_stay_apart(wizard):
    tower = lambda name, *levels: dict(_adventure(name, *levels), display_name="Tower")  # noqa: E731
    here, one, two = _adventure("High_Keep", 3, 5), tower("Tower", 1, 2), tower("Tower_2", 3, 4)
    labels = "Tower (Levels 1-2), Tower (Levels 3-4)"
    # The title alone decides nothing, also when one of the two is the adventure of the talk.
    assert _taken(wizard, "Tower", here, one, two) == _taken(wizard, "Tower", one, two) == labels
    for start in ((here, one, two), (one, two), (two, one)):
        assert _taken(wizard, "Tower (Levels 1-2)", *start) == "Tower"
        assert _taken(wizard, "Tower (Levels 3-4)", *start) == _taken(wizard, "Tower_2", *start) == "Tower_2"
    # Of the same levels as well: the name of the installed adventure.
    twin = tower("Tower_3", 3, 4)
    assert _taken(wizard, "Tower (Levels 3-4)", here, two, twin) == "Tower_2, Tower_3"
    alike = tower("Tower_4", 1, 2)  # and one of the two is named as both are titled
    assert _taken(wizard, "Tower (Levels 1-2)", here, one, alike) == "Tower, Tower_4"
    assert _taken(wizard, "Tower", here, one, alike) == "Tower" and _taken(wizard, "Tower_4", one, alike) == "Tower_4"
    assert _taken(wizard, "Tower_3", two, twin) == "Tower_3" and _taken(wizard, "Tower_2", two, twin) == "Tower_2"


def test_the_guides_form_has_the_field_its_note_asks_for():
    from utils.startup_contract import _scoped_reply_schema, startup_response_schema
    shown = startup_response_schema(scoped=True)
    assert list(shown["properties"])[:4] == ["version", "decision", "adventure", "narration"]
    assert shown["properties"]["adventure"] == {"type": ["string", "null"]} == _scoped_reply_schema()["properties"]["adventure"]
    assert "adventure" not in shown["required"] and "adventure" not in startup_response_schema()["properties"]


def test_the_plain_words_after_a_handed_back_turn_name_no_other_adventure(scoped, monkeypatch):
    broken = ["not a startup response"] * scoped.STARTUP_TURN_REJECTION_LIMIT
    _, calls = _change_talk(scoped, monkeypatch, "High_Keep", (None, [_change_turn("High Keep, then!")]),
                            ("A bard.", broken + ["Your choices are kept."]), ("Go on.", [_change_turn("And now?")]))
    told = ["The player can still change the adventure." in note["instruction"] for note, _ in calls]
    assert told == [False] + [True] * len(broken) + [False, True]
    assert "answer in plain words" in calls[len(broken) + 1][0]["instruction"]


def test_the_talk_is_saved_again_when_the_change_clears_an_old_game(scoped, monkeypatch):
    # The clean-up removes the setup file; the talk is written again before the guide is asked.
    done, conversation = [], [dict(role="user", content="The other one.")]

    def talk(conversation, module):
        done.append(module["name"])
        return {"name": "Alden"} if module["name"] == "Low_Road" else {"change_to": _adventure("Low_Road", 1, 2)}

    monkeypatch.setattr(scoped, "ai_character_interview", talk)
    monkeypatch.setattr(scoped, "reset_foreign_save", lambda name: done.append("cleared for " + name) or True)
    monkeypatch.setattr(scoped, "save_startup_conversation", lambda c, **k: done.append(c is conversation))
    assert scoped.create_new_character(conversation, _adventure("High_Keep", 3, 5)) == "Alden"
    assert done == ["High_Keep", "cleared for Low_Road", True, "Low_Road"]


def test_one_place_lists_the_adventures_and_one_makes_the_change(scoped, monkeypatch):
    # The hosted game replaces both: it lists what the player owns, and keeps the title in its tracker.
    listed, change, made = scoped._other_adventures, scoped._change_adventure, []
    monkeypatch.setattr(scoped, "_other_adventures", lambda module: [
        m for m in listed(module) + [_adventure("Dry_Well", 1, 1)] if m["name"] != "Low_Road"])
    monkeypatch.setattr(scoped, "_change_adventure", lambda c, scope, module: made.append(module["name"]) or dict(
        change(c, scope, module), display_name="The Dry Well"))
    conversation, calls = _change_talk(scoped, monkeypatch, "High_Keep", (None, [_change_turn("High Keep, then!")]), (
        "The other one.", [_change_turn("x", "Low Road"), _change_turn("x", "Dry Well"), _change_turn("The Dry Well!")]))
    notes = [note for note, _ in calls]
    assert notes[1]["instruction"].endswith("The others: Dry Well (Levels 1-1).")
    assert "adventure can only be one of: Dry Well. " in str(notes[2]["engine_answer"]) and made == ["Dry_Well"]
    opened = [json.loads(m["content"])["selected_adventure"] for m in calls[3][1] if '"selected_adventure"' in m["content"]]
    assert [a["display_name"] for a in opened] == ["The Dry Well"]
    assert scoped._startup_progress(conversation)["module"] == "Dry_Well"  # where a restart goes on


@pytest.mark.parametrize("gone", [["version"], ["refused"], ["version", "refused"]])
def test_an_answer_without_its_constant_parts_is_taken_at_once(scoped, monkeypatch, gone):
    # replay52: 5 of 12 answers that changed the adventure left out version, one of them choice_turn.refused as well.
    def turn(*args):
        reply = json.loads(_change_turn(*args))
        for name in gone:
            (reply if name == "version" else reply["choice_turn"]).pop(name)
        return json.dumps(reply)

    conversation, calls = _change_talk(scoped, monkeypatch, "High_Keep", (None, [turn("High Keep, then!")]),
                                       ("The other one.", [turn("x", "Low Road"), turn("Low Road it is!")]))
    assert len(calls) == 3 and not any("engine_answer" in note for note, _ in calls[1:])
    assert scoped._startup_progress(conversation)["module"] == "Low_Road"
    replies = [json.loads(m["content"]) for m in conversation if m["role"] == "assistant"]
    assert [(r["version"], r["choice_turn"]["refused"]) for r in replies] == [(1, []), (1, [])]


def test_only_a_missing_version_counts_as_the_one_version():
    from utils import startup_contract as contract
    take = lambda reply: contract.parse_startup_response(  # noqa: E731
        json.dumps(reply), latest_user_index=4, scoped=True, settled=contract.Settled())
    whole = json.loads(_change_turn("Hello."))
    done = dict(whole, decision="finalize_character", confirmation=dict(player_message_index=4, whole_build_approved=True))
    for reply in (whole, done):
        bare = {k: v for k, v in reply.items() if k != "version"}
        assert take(bare) == take(reply) and take(bare)["version"] == 1
        for wrong in (2, 0, "1", None, True, [1]):
            with pytest.raises(ValueError, match="version"):
                take(dict(reply, version=wrong))
    # What approves or decides is never filled in for it.
    for part in ("confirmation", "decision", "narration"):
        with pytest.raises(ValueError, match=part):
            take({k: v for k, v in done.items() if k not in ("version", part)})


def test_an_only_adventure_or_no_wish_leaves_the_request_as_it_was(scoped, monkeypatch):
    monkeypatch.setattr(scoped, "scan_available_modules", lambda: [_adventure("Low_Road", 1, 2)])
    lines = ["Hm.", "Hm."]
    answers = [_change_turn("Hello."), _change_turn("Yes?"), _change_turn("Yes?", "")]
    conversation, calls = _run_scoped(scoped, monkeypatch, answers, lines, module=_adventure("Low_Road", 1, 2))
    assert not answers and len(calls) == 3 and "change the adventure" not in json.dumps([m for _, m in calls])
    assert scoped._startup_progress(conversation)["module"] is None  # as this test began: nothing was picked or changed


def test_the_game_begins_in_the_changed_adventure(scoped, monkeypatch):
    shelf = [_adventure("Low_Road", 1, 2), _adventure("High_Keep", 3, 5)]
    conversation, seen = scoped.initialize_startup_conversation(), []
    scoped._set_startup_progress(conversation, module="High_Keep", phase="interview")
    conversation.append(dict(role="system", content=json.dumps(dict(task_purpose="startup_character_interview"))))

    def talk(conversation, module):
        seen.append(module["name"])
        if module["name"] == "High_Keep":
            return {"change_to": scoped._change_adventure(conversation, None, shelf[0])}
        return {"name": "Alden"}

    for name, stand_in in (("initialize_startup_conversation", lambda: conversation), ("ai_character_interview", talk),
                           ("initialize_game_files_from_bu", lambda: 0), ("scan_available_modules", lambda: shelf),
                           ("reset_foreign_save", lambda name: seen.append("reset " + name)),
                           ("_startup_build_ready", lambda name, sheet: seen.append("ready " + name) or True),
                           ("cleanup_startup_conversation", lambda: None)):
        monkeypatch.setattr(scoped, name, stand_in)
    assert scoped.run_startup_sequence() is True
    assert seen == ["reset High_Keep", "High_Keep", "reset Low_Road", "Low_Road", "ready Low_Road"]


def _purposes(conversation):
    out = []
    for message in conversation:
        try:
            record = json.loads(message.get("content", ""))
        except (TypeError, ValueError):
            record = None
        out.append(record.get("task_purpose") if isinstance(record, dict) else None)
    return out


def test_the_roll_is_saved_when_made_and_a_handback_never_rolls_again(scoped, monkeypatch):
    # Amendment 1f, N7: one roll per interview. The roll item is saved the moment it is made, outside the
    # turn's discardable items, so four rejections and a handback keep it and the next turn reuses it.
    saved = []
    monkeypatch.setattr(scoped, "save_startup_conversation", lambda c, **k: saved.append(copy.deepcopy(c)))
    random_intent = {"class_key": None, "species_key": None, "background_key": None, "choices": {},
                     "considering": {"class_keys": [], "species_keys": [], "background_keys": []},
                     "ability_scores": {"method": "random", "assignment": None}}
    answers = ([_scoped_turn(random_intent)] + ["not a startup response"] * scoped.STARTUP_TURN_REJECTION_LIMIT
               + ["Your roll is kept. What should I adjust?"]  # the one plain reply of a handed-back turn
               + [_scoped_turn(random_intent, "Here are your six rolled scores.")])
    conversation, calls = _run_scoped(scoped, monkeypatch, answers, ["Roll for me."])
    rolls = [json.loads(m["content"]) for m in conversation if '"startup_ability_roll"' in m.get("content", "")]
    assert len(rolls) == 1 and len(rolls[0]["rolled"]) == 6
    handback = _purposes(conversation).index("startup_turn_handback")
    assert _purposes(conversation).index("startup_ability_roll") < handback
    assert scoped._ability_roll(saved[-1]) == rolls[0]
    assert [m["role"] for m in conversation].count("assistant") == 1   # only the second turn published


def test_a_complete_intent_shows_the_engine_built_summary_once(scoped, monkeypatch, authored, capsys):
    # #2090: once nothing is needed, the author gets the engine-built summary as a typed startup_sheet_preview item
    # and is asked again in the same turn; the game prints none of it, and an unchanged build is not given again.
    finalize = _engine_finalize(authored)
    intent = finalize["intent"]

    def turn(narration):
        return json.dumps(dict(json.loads(_scoped_turn(intent, narration)), creative={"name": "Alden"},
                               starting_equipment=finalize["starting_equipment"]))

    # The first answer re-scopes once (menu to build scope), the second completes the build and is asked again; the
    # second turn's build is unchanged.
    answers = [turn("One moment."), turn("Not heard yet."), turn("Here is Alden."), turn("Anything to change?")]
    conversation, calls = _run_scoped(scoped, monkeypatch, answers, ["Show me."])
    previews = [json.loads(m["content"]) for m in conversation if '"startup_sheet_preview"' in m.get("content", "")]
    assert len(previews) == 1 and previews[0]["untyped"] == []
    summary = previews[0]["summary"]
    assert summary.startswith("Name: Alden\nHuman Fighter, Soldier background") and "- Strength 16 (+3)" in summary
    assert "itemdef:" not in summary and "fighter." not in summary
    out = capsys.readouterr().out
    assert summary not in out and "Not heard yet." not in out and "Here is Alden." in out
    assert len(calls) == 4 and not answers


def test_engine_prompt_rewrite_anchors_hold():
    # The game's T092 prompt is one plain text (#2090): no whole-sheet schema, and the parts the code adds stand whole.
    from utils import startup_prompt_builder as builder
    engine = builder.build_character_creation_system_prompt(scoped=True)
    assert engine.startswith(builder.GUIDE_WHO + builder._GUIDE_PROMPT) and "CHARACTER SCHEMA:" not in engine
    assert "The engine builds the whole character and computes every number." in engine
    assert engine.index("STARTUP RESPONSE SCHEMA:") < engine.index("LEVELING INFORMATION")
    assert "CHARACTER SCHEMA:" in builder.build_character_creation_system_prompt()


def test_engine_prompt_drift_fails_forward_and_a_finalize_still_builds(wizard, authored, monkeypatch):
    # The guide prompt reaches the author, and a finalize under it is the engine shape the game builds and commits.
    from utils import startup_prompt_builder as builder
    result, conversation, commits, authors, reviewers = run_interview(
        wizard, authored, monkeypatch, review=lambda p: {"version": 1, "accepted": True, "feedback": "",
                                                         "needs_player_clarification": False})
    assert any(m["content"].startswith(builder.GUIDE_WHO + builder._GUIDE_PROMPT)
               for m in authors[0] if m["role"] == "system")
    assert len(commits) == 1 and commits[0]["maxHitPoints"] == 12


def test_new_interview_gets_the_scoped_prompt_and_menu_not_the_reference(scoped, monkeypatch):
    conversation, calls = _run_scoped(scoped, monkeypatch, [_scoped_turn(SCOPED_BLANK)], [])
    purposes = _purposes(conversation)
    assert "startup_rules_reference" not in purposes
    assert purposes.count("startup_creation_scope") == 1 and purposes.count("startup_scope_state") >= 1
    assert [task for task, _ in calls] == ["T092"]  # D-ALLCLASS-4: one model call per interview turn, no review


def test_intent_rescopes_once_and_no_review_call_follows(scoped, monkeypatch):
    answers = [_scoped_turn(SCOPED_BLANK), _scoped_turn(SCOPED_CLERIC),
               _scoped_turn(SCOPED_CLERIC, claims=_ASKS_CANTRIP)]
    conversation, calls = _run_scoped(scoped, monkeypatch, answers, ["A dwarf cleric acolyte, please."])
    assert [task for task, _ in calls] == ["T092"] * 3  # the menu answer, then the re-ask after the re-scope
    assert "startup_engine_review" not in _purposes(conversation)
    scopes = scoped._system_records(conversation, "startup_creation_scope")
    assert len({s["scope_id"] for s in scopes}) == 2
    assert scoped._scope_states(conversation)[-1]["intent"]["class_key"] == "cleric"


def test_unanswered_required_lists_what_no_choice_id_stands_for():
    from core.nql import creation_scope
    scope = creation_scope.creation_scope({"class_key": "paladin", "species_key": "orc",
                                           "background_key": "soldier", "choices": {}})
    slots = [{"id": "starting_equipment.slot:paladin.A.holy_symbol",
              "package_choice_id": "paladin.core-paladin-traits.starting-equipment"},
             {"id": "starting_equipment.slot:soldier.A.gaming_set", "package_choice_id": None}]
    assert creation_scope.unanswered_required(scope, {}) == [
        {"id": "ability_scores.method"}, {"id": "ability_scores.assignment"},
        {"id": "starting_equipment.background_package"}] + slots
    scores = {"ability_scores": {"method": "standard_array", "assignment": {"strength": 15}}}
    assert creation_scope.unanswered_required(scope, scores) == [
        {"id": "starting_equipment.background_package"}] + slots
    equipment = {"background_package": "A", "class_package": "A", "equipped": [],
                 "slot_picks": [{"slot": "paladin.A.holy_symbol", "display_name": "Amulet"},
                                {"slot": "soldier.A.gaming_set", "display_name": "Playing Cards"}]}
    assert creation_scope.unanswered_required(scope, scores, equipment) == []


@pytest.mark.parametrize("field", ["flaws", "ideals", "name"])
@pytest.mark.parametrize("value", ["", "   "])
def test_an_empty_creative_field_is_a_schema_retry_not_a_build_refusal(wizard, authored, field, value):
    # Leg 1: every captured finalize left flaws empty. The author fills it (proposing one for approval).
    # A reply may leave it out (D-CREATE-FLEX-3); the finalize check runs on the merged build.
    from core.nql import creation_blocks
    from utils.startup_contract import check_finalize, parse_startup_response
    proposal = _engine_finalize(authored)

    def finalize(creative):
        parsed = parse_startup_response(json.dumps(dict(proposal, creative=creative)), latest_user_index=0, scoped=True)
        merged = creation_blocks.merge(creation_blocks.empty(), creation_blocks.empty(), parsed)
        check_finalize(dict(parsed, creative=merged.standing["creative"]))

    with pytest.raises(ValueError):
        finalize(dict(proposal["creative"], **{field: value}))
    finalize(dict(proposal["creative"], **{field: "Too proud to retreat"}))


@pytest.mark.parametrize("value, mode", [("engine", "engine"), ("whole", "whole"), ("sectioned", "engine"),
                                         ("bogus", "engine")])
def test_review_mode_values_and_the_stale_fallback(wizard, monkeypatch, value, mode):
    import model_config
    monkeypatch.setattr(model_config, "STARTUP_REVIEW_MODE", value)
    assert wizard._startup_review_mode() == mode


def test_the_whole_mode_reviews_the_engine_built_turn_with_t124(scoped, monkeypatch):
    import model_config
    monkeypatch.setattr(model_config, "STARTUP_REVIEW_MODE", "whole")
    reviewed = []

    def whole(request, *args, **kwargs):
        reviewed.append(scoped._startup_rules_reference_present(request))
        return {"version": 1, "accepted": True, "feedback": "", "needs_player_clarification": False}

    monkeypatch.setattr(scoped, "_review_startup_response", whole)
    monkeypatch.setattr(scoped, "build_startup_rules_reference",  # the data files are outside the test's cwd
                        lambda: {"task_purpose": scoped.STARTUP_RULES_REFERENCE_PURPOSE})
    answers = [_scoped_turn(SCOPED_BLANK), _scoped_turn(SCOPED_CLERIC),
               _scoped_turn(SCOPED_CLERIC, claims=_ASKS_CANTRIP)]
    conversation, calls = _run_scoped(scoped, monkeypatch, answers, ["A dwarf cleric acolyte."])
    assert reviewed and all(reviewed)
    assert not scoped._startup_rules_reference_present(conversation)  # the history stays on the engine path
    assert all(task == "T092" for task, _ in calls)



def test_a_class_switch_drops_the_old_picks_in_one_typed_item(scoped, monkeypatch):
    paladin = dict(SCOPED_CLERIC, class_key="paladin")
    answers = [_scoped_turn(SCOPED_BLANK), _scoped_turn(SCOPED_CLERIC), _scoped_turn(SCOPED_CLERIC),
               _scoped_turn(paladin), _scoped_turn(dict(paladin, choices={}))]
    conversation, _ = _run_scoped(scoped, monkeypatch, answers, ["A dwarf cleric acolyte.", "A paladin instead."])
    dropped = scoped._system_records(conversation, "startup_choices_dropped")
    assert [d["dropped"] for d in dropped] == [{"cleric.divine-order.divine-order": ["Thaumaturge"]}]
    assert (scoped._scope_states(conversation) or [None])[-1]["intent"]["class_key"] == "paladin"


def test_a_pick_outside_the_scope_is_refused_typed_and_never_reviewed(scoped, monkeypatch):
    bad = dict(SCOPED_CLERIC, choices={"cleric.divine-order.divine-order": ["Nope"]})
    answers = [_scoped_turn(SCOPED_BLANK), _scoped_turn(SCOPED_CLERIC), _scoped_turn(bad)] + [_scoped_turn(SCOPED_CLERIC)] * 3
    conversation, calls = _run_scoped(scoped, monkeypatch, answers, ["A dwarf cleric acolyte."])
    refused_at, refusal = next((i, a) for i, (t, m) in enumerate(calls) if t == "T092"
                               for a in _engine_answers(m) if a["task_purpose"] == "startup_choice_refusal")
    assert refusal["problems"] and refusal["open_choice_ids"] == []
    assert calls[refused_at - 1][0] == "T092"  # the refused answer had no review call
    # The refused intent never became the scope: no state in any later request carries its pick.
    for task, messages in calls[refused_at:]:
        for state in scoped._system_records(messages, "startup_scope_state"):
            assert "Nope" not in json.dumps(state["intent"])
    assert "startup_choice_refusal" not in _purposes(conversation)  # the saved history keeps only the published turn


def test_a_handback_keeps_the_blocks_and_one_scope_for_them(scoped, monkeypatch):
    # The cleric turn re-scopes, then every answer is refused by the contract until the handback. What the player
    # gave stands (D-CREATE-FLEX-3), with the one scope of it saved beside the handback.
    answers = [_scoped_turn(SCOPED_BLANK), _scoped_turn(SCOPED_CLERIC)] + ["{}"] * 12
    conversation, calls = _run_scoped(scoped, monkeypatch, answers, ["A dwarf cleric acolyte."])
    assert len(calls) >= 3 and {task for task, _ in calls} == {"T092"}
    states = scoped._system_records(conversation, "startup_scope_state")
    assert [(s.get("intent") or {}).get("class_key") for s in states] == [None, "cleric"]
    assert len(scoped._system_records(conversation, "startup_creation_scope")) == 2
    assert scoped._system_records(conversation, "startup_turn_handback")[-1]["blocks"]["intent"]["class_key"] == "cleric"


def test_scope_state_is_not_a_checkpoint_and_belongs_to_its_startup(scoped, monkeypatch):
    from utils.startup_contract import parse_startup_checkpoint
    conversation, _ = _run_scoped(scoped, monkeypatch, [_scoped_turn(SCOPED_BLANK)], [])
    without = [m for m, p in zip(conversation, _purposes(conversation)) if p != "startup_scope_state"]
    assert len(without) < len(conversation)
    assert parse_startup_checkpoint(conversation) == parse_startup_checkpoint(without)
    state = (scoped._scope_states(conversation) or [None])[-1]
    assert state is not None and state["startup_id"] is None  # written before the first checkpoint
    assert (scoped._scope_states(conversation) or [None])[-1] == state
    # A later startup in the same history never reads this one's state.
    later = dict(scoped._startup_progress(conversation), startup_id="another-startup")
    conversation.append({"role": "system", "content": json.dumps(later)})
    assert (scoped._scope_states(conversation) or [None])[-1] is None


def _bard_interview_turn(equipment):
    package = "bard.core-bard-traits.starting-equipment"
    return {"version": 1, "decision": "continue_interview", "narration": "Which two cantrips would Pip like?",
            "confirmation": {"player_message_index": 0, "whole_build_approved": False}, "creative": None,
            "starting_equipment": equipment, "choice_turn": _NO_CLAIMS,
            "intent": {"class_key": "bard", "species_key": "halfling", "background_key": "acolyte",
                       "choices": {package: ["A"]},
                       "considering": {"class_keys": [], "species_keys": [], "background_keys": []},
                       "ability_scores": None}}


def test_package_and_slot_picks_have_a_typed_place_on_interview_turns():
    # D-CREATE-COST-5 amendment 2 (dplay-AC-bard-r2): the author had nowhere typed for the lute, the holy
    # symbol's form or the Acolyte package before finalize, and tried four refused shapes: slot ids in
    # intent (not_issued), a reply without its required fields, the class package dropped from intent, and
    # an invented background package choice id. Each pick now has its place in a partial starting_equipment.
    from core.nql import creation_scope
    from utils.startup_contract import parse_startup_response
    equipment = {"background_package": "A", "class_package": None, "equipped": [],
                 "slot_picks": [{"slot": "bard.A.instrument", "display_name": "Lute"},
                                {"slot": "acolyte.A.holy_symbol", "display_name": "Amulet"}]}
    turn = _bard_interview_turn(equipment)
    parsed = parse_startup_response(json.dumps(turn), latest_user_index=0, scoped=True)
    assert parsed["starting_equipment"] == equipment
    scope = creation_scope.creation_scope(turn["intent"])
    left = [entry["id"] for entry in creation_scope.unanswered_required(scope, turn["intent"], equipment)]
    assert not [entry for entry in left if entry.startswith("starting_equipment.")]
    # The four shapes stay what they were: none is needed now.
    assert parse_startup_response(json.dumps(_bard_interview_turn(None)), latest_user_index=0, scoped=True)
    missing_fields = {k: v for k, v in turn.items() if k not in ("intent", "confirmation")}
    with pytest.raises(ValueError):
        parse_startup_response(json.dumps(missing_fields), latest_user_index=0, scoped=True)
    assert set(creation_scope.issued_points(turn["intent"])).isdisjoint(
        {"bard.A.instrument", "acolyte.A.holy_symbol", "background.acolyte.equipment",
         "background.acolyte.starting-equipment"})
    from utils.startup_prompt_builder import build_character_creation_system_prompt
    text = " ".join(build_character_creation_system_prompt(scoped=True).split())
    assert "Record package and slot picks in starting_equipment as the player gives them." in text


def test_finalize_needs_every_package_and_slot_pick(wizard, authored):
    # Amendment 2: the engine never fills a pick; a finalize without a needed slot is a typed rejection.
    from core.nql import creation_scope
    proposal = _engine_finalize(authored)
    proposal["starting_equipment"].update(background_package="A", slot_picks=[])
    scope = creation_scope.creation_scope(proposal["intent"])
    assert [e for e in creation_scope.unanswered_required(scope, proposal["intent"], proposal["starting_equipment"])
            if e["id"].startswith("starting_equipment.slot:")]
    with pytest.raises(ValueError, match="every package and slot pick"):
        wizard._prepare_startup_proposal(proposal)


def test_an_approval_after_the_sheet_preview_must_finalize():
    # All-class A1 (dplay-AC-ranger): after "Yes, that's her. Let's start." the author kept asking approval
    # for ideal, bond and flaw text it had just written; T128 demanded finalize 8 times before a handback.
    from utils.startup_prompt_builder import build_character_creation_system_prompt
    engine = " ".join(build_character_creation_system_prompt(scoped=True).split())
    assert ("When the player approves the whole build, finalize, writing the creative fields not yet "
            "recorded; do not ask approval for details you add at finalize.") in engine
    assert "do not ask approval for details you add at finalize" not in build_character_creation_system_prompt()



def test_the_engine_author_offers_only_the_scope_options():
    # D-ALLCLASS-6 P1 (dplay-AC-difficult turn 13): Athletics was offered to a Soldier fighter.
    import hashlib
    from utils.startup_prompt_builder import build_character_creation_system_prompt
    prompt = build_character_creation_system_prompt(scoped=True)
    assert ("Offer only a choice's option_keys from the scope; a skill the background grants is never "
            "offered.") in " ".join(prompt.split())
    assert "a skill the background grants" not in build_character_creation_system_prompt()
    assert hashlib.sha256(prompt.encode()).hexdigest()[:12] == "c81433fdf139"


@pytest.mark.parametrize("decision, items, digest", [
    ("continue_interview", ("arcane-focus-staff",),
     "f645182086a3a95adfb7300debda6b958aed87ef3422fb1835ba73a03c01ac61"),
    ("finalize_character", ("arcane-focus-staff",),
     "26466e073b1ac2a9f41bb4b2c75ec53e59f97b829b5c0a7bb55dedc2d9e6c73e"),
    ("continue_interview", ("holy-symbol-emblem", "holy-symbol-amulet"),
     "83edd8212eb99b5d5123ae1f34ee5dc7bd8208c6e9da842b692189408ecd6fb9"),
    ("finalize_character", ("holy-symbol-emblem", "holy-symbol-amulet"),
     "3fc3f79a02d06fe2b71228198c2d925972cf35b083faaa27dc9ccf81cbe63ef2"),
])
def test_carried_equipped_guide_instruction_bytes(wizard, decision, items, digest):
    import hashlib

    message = wizard._carried_equipped_item(["itemdef:srd/" + item for item in items], decision)
    record = json.loads(message["content"])
    assert message["role"] == "system" and record["task_purpose"] == "startup_equipped_carried"
    assert hashlib.sha256(record["instruction"].encode("utf-8")).hexdigest() == digest


def test_new_player_sets_the_pace_of_the_interview():
    from utils.startup_prompt_builder import build_character_creation_system_prompt
    prompt = " ".join(build_character_creation_system_prompt(scoped=True).split())
    assert ("When the player says they are new or overwhelmed, offer again to build the hero for them. If they "
            "would rather choose, follow their pace.") in prompt
    assert "When asked to see choices, give every legal name for that topic once in narration," in prompt
    assert "new or overwhelmed" not in build_character_creation_system_prompt()


# replay400. Only the historical conversation is supplied. The wizard builds the
# instructions, legal reference and current note. Digests cover the complete wire.
@pytest.mark.parametrize("row, menu, first, line, c_digest", [
    ("FRESH",
     'Welcome to NeverEndingQuest! Your choices shape the story, and turn-based tactical combat '
     'uses dice rolls. The Thornwood Watch is a good fit for a new hero.\n\n1. The Thornwood Watch '
     '(Levels 1-2)\n\n2. Keep Of Doom (Levels 3-5) \u2014 a new hero starts at level 1, so this adventure'
     ' for heroes of level 3 or higher will be very hard.\n\n3. Create a new adventure (module '
     'builder) \u2014 coming soon.\n\nWhich adventure would you like to play? Type its number or name, or'
     ' simply tell me which adventure you want.',
     None,
     None,
     "f258b72b77848bce3c304542386fa7878a53730893cfd72db997b353e8d0d2c9"),
    ("LIST",
     'Welcome to NeverEndingQuest! Your choices shape the story, and you can take on turn-based '
     'tactical combat with dice rolling along the way. I\u2019m glad you\u2019re here.\n\n1. The Thornwood '
     'Watch (Levels 1-2)\nA good fit for a level 1-2 hero.\n\n2. Keep Of Doom (Levels 3-5)\nA new hero'
     ' starts at level 1, and this adventure is made for heroes of level 3 or higher, so it will '
     'be very hard for a new hero.\n\n3. Create a new adventure (module builder)\nBuild your own '
     'adventure. Coming soon.\n\nWhich module would you like to play? Type its number, such as 1 or '
     '2, its name, or simply say which adventure you want.',
     'Keep Of Doom it is. Your new hero will start at level 1, while this adventure is designed '
     'for levels 3\u20135, so the road ahead may be especially tough. Tell me the kind of hero you '
     'picture, or choose a class, species, and background yourself; I can build the whole hero '
     'from a few words of your idea, and you can change anything you like. What sounds fun?',
     'Could I see the available classes?',
     "ad42adf68490462cea4b5209c70e789f5b45f46aebb6fad1a2453ff015058cbd"),
    ("ORDINARY",
     'Welcome to NeverEndingQuest! Your choices shape the story, and tactical combat uses turn-'
     'based play and dice rolls. You can begin with a low-level adventure or hear about a more '
     'challenging one.\n\n1. The Thornwood Watch (Levels 1-2) \u2014 a good fit for a new hero.\n2. Keep '
     'Of Doom (Levels 3-5) \u2014 a new hero starts at level 1, so this adventure will be very hard.\n3.'
     ' Create a new adventure (module builder) \u2014 coming soon.\n\nWhich adventure would you like to '
     'play? Type its number or name, or simply tell me which adventure you want.',
     'Keep Of Doom it is. Your hero would start at level 1, while this adventure is made for '
     'levels 3\u20135, so it\u2019ll be very hard; tell me a few words about the hero you picture and I can '
     'build the whole character for you, or we can choose them together step by step.',
     "I am new to this, so let's build it together step by step. I picture a sturdy person who "
     'grew up beside a small temple, looks after people, and never steps back when someone has to '
     'stand in the door.',
     "2a84152353ce9326a630914a8d22e99c9ee086d575d08cb369746d5a3df54645"),
])
def test_interview_request_matches_replay400(scoped, monkeypatch, row, menu, first, line, c_digest):
    import hashlib

    module = dict(name="Keep_of_Doom", display_name="Keep Of Doom", description="Adventure module with 5 areas",
                  level_range={"min": 3, "max": 5}, play_time="Unknown", path="modules/Keep_of_Doom")
    others = [] if row == "FRESH" else [_adventure("The_Thornwood_Watch", 1, 2)]
    monkeypatch.setattr(scoped, "_other_adventures", lambda m: others)
    talk = [{"role": "system", "content": "{}"}]
    scoped._set_startup_progress(talk)
    talk.extend([{"role": "system", "content": "{}"}, {"role": "assistant", "content": menu},
                 {"role": "user", "content": "2"}])
    scoped._set_startup_progress(talk, phase="interview", module=module["name"])
    answers = [_scoped_turn(SCOPED_BLANK, first)] if first else []
    answers.append(_scoped_turn(SCOPED_BLANK))
    _, calls = _run_scoped(scoped, monkeypatch, answers, [line] if line else [], talk, module)
    body = dict(model="gpt-6-luna", stream=True, input=calls[-1][1], reasoning={"effort": "low"},
                text={"format": {"type": "json_object"}})
    wire = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
    assert hashlib.sha256(wire).hexdigest() == c_digest


def test_package_items_say_whether_equipped_can_name_them_and_their_aliases():
    # D-ALLCLASS-1 facts (dplay-AC-wizard): the author put "Spellbook at hand" in narration but equipped takes
    # catalog ids, and it listed the staff twice (as the focus and as a Quarterstaff); T128 rejected three times.
    # Each package item now says, from the data, whether equipped can name it, and its other names.
    from core.nql import creation_scope
    intent = {"class_key": "wizard", "species_key": "elf", "background_key": "sage",
              "choices": {"wizard.core-wizard-traits.starting-equipment": ["A"]}}
    scope = creation_scope.creation_scope(intent)
    package = next(c for c in scope["choices"] if c["id"] == "wizard.core-wizard-traits.starting-equipment")
    items = {i.get("catalog_id") or i.get("key"): i for i in package["options"]["A"]["items"]}
    assert items["spellbook"]["equippable"] is False and "aliases" not in items["spellbook"]
    staff = items["itemdef:srd/arcane-focus-staff"]
    # #2147 (D-MECH-13): a focus is carried, never worn or held, so equipped cannot name it.
    assert staff["equippable"] is False and staff["aliases"] == ["Arcane Focus (Quarterstaff)", "Quarterstaff"]
    assert items["itemdef:srd/robe"]["equippable"] is True
    # The aliases are authored in the data (choices.json), never read from evidence text (D-KW).
    import json as _json
    data = _json.dumps(_json.load(open(ROOT / "data" / "srd" / "choices.json", encoding="utf-8")))
    assert data.count('"aliases": ["Arcane Focus (Quarterstaff)", "Quarterstaff"]') == 1
    assert data.count('"aliases": ["Druidic Focus (Quarterstaff)", "Quarterstaff"]') == 1


def test_whole_mode_rules_reference_carries_no_engine_flags():
    # nql-ee on #1297: the whole-mode rules reference is main's bytes; equippable and aliases are engine scope only.
    import hashlib
    from utils.startup_prompt_builder import build_startup_rules_reference
    reference = json.dumps(build_startup_rules_reference(), sort_keys=True)
    assert "equippable" not in reference and '"aliases"' not in reference
    assert hashlib.sha256(reference.encode()).hexdigest()[:12] == "95e91f196259"


def test_background_ability_keys_are_authored_and_the_option_keys_unchanged():
    # D-KW-18: a background's three abilities are an authored list in the data, never split from the
    # "ability_scores" string at run time; the "+2 X, +1 Y" option keys stay the engine's enum.
    import json as _json
    from core.nql import creation_scope
    origins = _json.load(open(ROOT / "data" / "srd_character_origins.json", encoding="utf-8"))
    for background in origins["backgrounds"]:
        assert background["ability_keys"] == [a.strip() for a in background["ability_scores"].split(",")]
    sage = next(b for b in origins["backgrounds"] if b["key"] == "sage")
    assert creation_scope._ability_options(sage) == [
        "+2 Constitution, +1 Intelligence", "+2 Constitution, +1 Wisdom", "+2 Intelligence, +1 Constitution",
        "+2 Intelligence, +1 Wisdom", "+2 Wisdom, +1 Constitution", "+2 Wisdom, +1 Intelligence", "+1 each"]
    assert creation_scope._ability_options(dict(sage, ability_scores="Strength, Dexterity, Charisma")) == \
        creation_scope._ability_options(sage)


def test_a_refused_finalize_reprompts_the_author_with_typed_problems_and_no_review(scoped, monkeypatch):
    # D-ALLCLASS-4: the engine is the only gate. A finalize the contract refuses goes back to the author with the
    # typed problem in the same turn; no review call is made and no review record is written.
    finalize = json.loads(_scoped_turn(SCOPED_CLERIC))
    finalize.update(decision="finalize_character", starting_equipment=None,
                    confirmation={"player_message_index": 1, "whole_build_approved": True})
    answers = [_scoped_turn(SCOPED_BLANK), _scoped_turn(SCOPED_CLERIC), json.dumps(finalize),
               _scoped_turn(SCOPED_CLERIC, claims=_ASKS_CANTRIP)]
    conversation, calls = _run_scoped(scoped, monkeypatch, answers, ["A dwarf cleric acolyte. Finish her."])
    assert {task for task, _ in calls} == {"T092"} and len(calls) == 4
    retry = calls[3][1]
    refusal = [a for a in _engine_answers(retry) if str(a).startswith("Rejected startup proposal (not approved):")]
    assert refusal and "finalize" in refusal[-1].lower()
    assert "startup_engine_review" not in _purposes(conversation)


def _complete_order_intent(cls, order, option):
    from core.nql import creation_scope
    intent = {"class_key": cls, "species_key": "human", "background_key": "sage", "choices": {order: [option]},
              "considering": {"class_keys": [], "species_keys": [], "background_keys": []},
              "ability_scores": {"method": "standard_array", "assignment": {
                  "strength": 15, "dexterity": 14, "constitution": 13, "intelligence": 12, "wisdom": 10,
                  "charisma": 8}}}
    for _ in range(12):
        open_ids = creation_scope.open_choice_ids(intent)
        if not open_ids:
            break
        points = creation_scope.issued_points(intent)
        for cid in open_ids:
            intent["choices"][cid] = list((points[cid].get("option_keys") or [])[:points[cid].get("count") or 1])
    assert not creation_scope.open_choice_ids(intent)
    return intent


def _complete_free_picks(cls):
    """A complete intent for a class with free picks too (a Paladin's Weapon Mastery names weapons)."""
    from core.nql import creation_scope
    intent = {"class_key": cls, "species_key": "human", "background_key": "sage", "choices": {},
              "considering": {"class_keys": [], "species_keys": [], "background_keys": []},
              "ability_scores": {"method": "standard_array", "assignment": {
                  "strength": 15, "dexterity": 14, "constitution": 13, "intelligence": 12, "wisdom": 10,
                  "charisma": 8}}}
    data = creation_scope._Data()
    for _ in range(12):
        points = creation_scope.issued_points(intent)
        for cid in creation_scope.open_choice_ids(intent):
            taken = {pick for picks in intent["choices"].values() for pick in picks}
            options = points[cid].get("option_keys") or creation_scope._mastery_weapons(cid, intent, data)
            intent["choices"][cid] = [o for o in options if o not in taken][:points[cid].get("count") or 1]
    assert not creation_scope.open_choice_ids(intent) and not creation_scope.choice_problems(intent)
    return intent


@pytest.mark.parametrize("cls, order, option, armor, weapon", [
    ("druid", "druid.primal-order.primal-order", "Warden", "Medium", "Martial"),
    ("cleric", "cleric.divine-order.divine-order", "Protector", "Heavy", "Martial"),
])
def test_the_engine_build_carries_the_order_grants_so_preview_equals_saved(cls, order, option, armor, weapon):
    # All-class D1 (dplay-AC-druid turn 9): the preview showed Light armor and Simple weapons for a Warden; the
    # order's grants were written only by the save repair. The build now runs the same pass: the preview has
    # them, and the repair adds nothing to a finalized sheet.
    import copy
    from core.nql import creation_build
    from core.leveling import choices
    intent = _complete_order_intent(cls, order, option)
    preview, _ = creation_build.build_level_one_sheet(intent, None, preview=True)
    assert armor in preview["proficiencies"]["armor"] and weapon in preview["proficiencies"]["weapons"]
    creative = {field: "x" for field in creation_build.CREATIVE_FIELDS}
    creative.update(name="Order Test", alignment="neutral")
    final, built = creation_build.build_level_one_sheet(intent, creative)
    repaired = copy.deepcopy(final)
    assert all(entry["added"] == [] for entry in choices.apply_order_grants(repaired)) and repaired == final
    assert any(t["source"].startswith("choices.order_grants.") for t in built["engine_build"])


def test_the_background_menu_carries_typed_tools_and_equipment():
    # dplay-AC-difficult turn 6: the guide said the backgrounds' tool and equipment "haven't been provided yet".
    from core.nql import creation_scope
    menu = {b["background_key"]: b for b in creation_scope.creation_scope({})["menu"]["backgrounds"]}
    assert menu["criminal"]["tools"] == {"granted": ["Thieves' Tools"]}
    assert menu["soldier"]["tools"]["choose"]["option_source"] == "tools:category=Gaming Set"
    criminal_a = menu["criminal"]["equipment"]["A"]
    assert {"name": "Thieves' Tools", "quantity": 1} in criminal_a["items"] and criminal_a["gp"] == 16
    assert menu["soldier"]["equipment"]["B"] == {"items": [], "gp": 50}


def test_a_class_skill_pick_types_the_background_granted_skills_it_excludes():
    # dplay-AC-difficult turn 13: Athletics was offered to a Soldier fighter; the engine refused the pick.
    from core.nql import creation_scope
    scope = creation_scope.creation_scope({"class_key": "fighter", "species_key": "goliath",
                                           "background_key": "soldier", "choices": {}})
    skill = next(c for c in scope["choices"] if c.get("kind") == "skill")
    assert skill["excluded_granted"] == ["Athletics", "Intimidation"]
    assert not set(skill["excluded_granted"]) & set(skill["option_keys"])


def test_the_summary_lists_a_species_trait_with_a_picked_option_once():
    # dplay-AC-difficult turn 18: "Giant Ancestry" showed twice. The sheet keeps both entries.
    from core.nql import creation_build
    intent = _complete_order_intent("cleric", "cleric.divine-order.divine-order", "Protector")
    intent["species_key"] = "goliath"
    intent["choices"] = {k: v for k, v in intent["choices"].items() if not k.startswith("species.human.")}
    intent["choices"]["species.goliath.giant-ancestry"] = ["Stone's Endurance"]
    sheet, built = creation_build.build_level_one_sheet(intent, None, preview=True)
    assert built["folded_traits"] == ["Giant Ancestry"]
    summary = creation_build.render_sheet_summary(sheet, built)
    assert "- Giant Ancestry: Stone's Endurance" in summary and "- Giant Ancestry\n" not in summary
    assert {"Giant Ancestry", "Giant Ancestry: Stone's Endurance"} <= {t["name"] for t in sheet["racialTraits"]}


def test_the_fold_keys_on_the_species_choice_authored_trait_field():
    # nql-ee on #1304: the fold reads the choice's authored "trait" field, not the choice name.
    import json
    with open("data/srd_character_origins.json") as f:
        species = {s["key"]: s for s in json.load(f)["species"]}
    choice = next(c for c in species["goliath"]["grants"]["choices"] if not c.get("kind"))
    assert choice["trait"] == "Giant Ancestry"


def test_the_preview_summary_shows_hit_points_and_the_saved_line_shows_armor_class(wizard):
    # dplay-AC-difficult turn 18: the player asked for the armor class; the preview had neither number.
    from core.nql import creation_build
    startup_wizard = wizard
    intent = _complete_order_intent("cleric", "cleric.divine-order.divine-order", "Protector")
    sheet, built = creation_build.build_level_one_sheet(intent, None, preview=True)
    built["hit_points"] = startup_wizard.expected_starting_hit_points(sheet, intent)[0]
    con = sheet["abilities"]["constitution"]
    assert built["hit_points"] == 8 + (con - 10) // 2   # cleric d8 maximum + Constitution modifier
    assert "Hit points %d" % built["hit_points"] in creation_build.render_sheet_summary(sheet, built)
    assert "armor class" not in creation_build.render_sheet_summary(sheet, built)
    assert not hasattr(startup_wizard, "_saved_defense_line")  # #2090: the DM tells the saved sheet, no printed line


def _open_turn(wizard, conversation, proposal):
    """One scoped reply checked against the history, its scope already asked again for."""
    proposal = dict(proposal, confirmation={"player_message_index": None, "whole_build_approved": False})
    return wizard._scoped_turn(conversation, conversation, proposal, wizard._new_turn(conversation), True)


@pytest.mark.parametrize("intent, cid, key, expected", [
    # desktop L5 turn 5: "choose how Sage improves her abilities:" with no options in the reply.
    ({"class_key": "fighter", "species_key": "dwarf", "background_key": "sage", "choices": {}},
     "background.sage.ability-scores", "options", "+2 Constitution, +1 Intelligence"),
    # desktop L5 turn 9: "choose Pip's Rogue starting equipment:" with no packages in the reply.
    ({"class_key": "rogue", "species_key": "halfling", "background_key": "criminal", "choices": {}},
     "rogue.core-rogue-traits.starting-equipment", "packages", "A"),
])
def test_the_open_choices_record_carries_each_open_choice_with_its_options(wizard, intent, cid, key, expected):
    conversation = [{"role": "system", "content": json.dumps(creation_scope_item(intent))}]
    proposal = {"decision": "continue_interview", "intent": intent, "choice_turn": _NO_CLAIMS}
    assert _open_turn(wizard, conversation, proposal) is False
    record = json.loads(conversation[-1]["content"])
    assert record["task_purpose"] == "startup_open_choices"
    entry = next(e for e in record["open_choices"] if e["id"] == cid)
    assert expected in entry[key] and entry["name"] and entry["count"] >= 1
    assert [e["id"] for e in record["open_choices"]] == record["open_choice_ids"]


def test_the_menu_turn_carries_background_tools_and_gear():
    # desktop L5 turn 1: the guide named the four backgrounds without their tools and gear.
    from core.nql import creation_scope
    for row in creation_scope.creation_scope({})["menu"]["backgrounds"]:
        assert row["tools"] and row["equipment"]


def creation_scope_item(intent):
    from core.nql import creation_scope
    return creation_scope.creation_scope(intent)


def test_a_wizard_open_choices_record_names_spells_and_points_prepared_at_the_spellbook(wizard):
    # nql-ee on #1310: the wizard's prepared spells came with no options; they are the spellbook picks.
    intent = {"class_key": "wizard", "species_key": "elf", "background_key": "sage",
              "choices": {"wizard.spellcasting.spellbook": ["alarm", "shield"]}}
    conversation = [{"role": "system", "content": json.dumps(creation_scope_item(intent))}]
    assert _open_turn(wizard, conversation, {"decision": "continue_interview", "intent": intent,
                                             "choice_turn": _NO_CLAIMS}) is False
    record = {e["id"]: e for e in json.loads(conversation[-1]["content"])["open_choices"]}
    prepared = record["wizard.spellcasting.prepared-spells"]
    assert prepared["from_choice"] == "wizard.spellcasting.spellbook" and prepared["options"] == ["Alarm", "Shield"]
    assert "Fire Bolt" in record["wizard.spellcasting.cantrips"]["options"]
    assert all(e.get("options") or e.get("packages") or e.get("free_pick") for e in record.values())


def _t079_run(wizard, authored, monkeypatch, tmp_path, answers, changes):
    """One updateCharacterInfo through the real T079 loop with canned answers; returns the task ids called
    and the classifier calls."""
    import types as _types
    import updates.update_character_info as character_info
    from core.managers import effects_runtime
    sheet = copy.deepcopy(authored["character"])
    path = tmp_path / "hero.json"
    path.write_text(json.dumps(sheet), encoding="utf-8")
    calls, classified = [], []

    def provider(task_id, *args, **kwargs):
        calls.append(task_id)
        content = json.dumps(answers[min(len(calls), len(answers)) - 1])
        return _types.SimpleNamespace(choices=[_types.SimpleNamespace(message=_types.SimpleNamespace(content=content))])

    def classify(*args, **kwargs):
        classified.append(args[0])
        return {"operation": "none"}
    monkeypatch.setattr(character_info, "capture_and_fanout", provider)
    monkeypatch.setattr(character_info, "get_character_path", lambda name, role=None: str(path))
    monkeypatch.setattr(character_info, "detect_character_role", lambda name: "player")
    monkeypatch.setattr(effects_runtime, "classify_effect", classify)
    lazy = effects_runtime._lazy_classifier(sheet["name"], changes, sheet, 0)
    character_info._update_character_info_unlocked(sheet["name"], changes, "player", managed_effect_operation=lazy,
                                                   prepare_only=True)
    return calls, classified


def test_a_no_change_update_is_one_t079_call_and_no_classifier(wizard, authored, monkeypatch, tmp_path):
    # D-COST-6 (#193): the first {} is accepted; no confirmation re-ask and no lazy T078.
    calls, classified = _t079_run(wizard, authored, monkeypatch, tmp_path, [{}], "She admires the sunset.")
    assert calls == ["T079"] and classified == []


def test_a_flagged_effect_change_still_classifies(wizard, authored, monkeypatch, tmp_path):
    # D-COST-6: an answer that flags an effect change still runs the classifier once. D-COST-8: this is the
    # "separate" rollback mode; merged mode reads the effect object from T079 itself.
    import model_config
    monkeypatch.setattr(model_config, "EFFECTS_CLASSIFIER_MODE", "separate")
    calls, classified = _t079_run(wizard, authored, monkeypatch, tmp_path, [{"effectChange": True}],
                                  "She is blessed for one minute.")
    assert calls[0] == "T079" and len(classified) == 1


def test_an_accepted_miscellaneous_row_is_not_retyped(wizard):
    # D-COST-7 (#193): a new row typed miscellaneous (a valid schema value) no longer reaches T052.
    from core.validation.character_validator import AICharacterValidator
    validator = AICharacterValidator.__new__(AICharacterValidator)
    before = {"equipment": []}
    after = {"equipment": [{"item_name": "Lucky Pebble", "item_type": "miscellaneous", "quantity": 1},
                           {"item_name": "Odd Gadget", "item_type": "gizmo", "quantity": 1}]}
    validator._focus_names = {"Lucky Pebble", "Odd Gadget"}
    rows = [r["item_name"] for r in validator.extract_inventory_data(after)["equipment"]]
    assert rows == ["Odd Gadget"]


def test_a_level_up_calls_only_t121_and_the_retired_ids_are_gone(wizard, authored, monkeypatch, tmp_path):
    # D-COST-2 (#193): the retired level-up interview (T047), validator (T048) and domain authors and
    # reviewers (T115-T120) are deleted; the table-driven session's T121 is the one level-up call.
    import re
    import model_registry
    from core.leveling import tables
    from core.managers import level_up_session
    from utils.capture import live_provider_call
    retired = {"T047", "T048", "T115", "T116", "T117", "T118", "T119", "T120"}
    calls = []

    def record(task_id, *args, **kwargs):
        calls.append(task_id)
        raise RuntimeError("no provider in this row")
    monkeypatch.setattr(level_up_session, "capture_and_fanout", record)
    sheet = _as_class(copy.deepcopy(authored["character"]), "Fighter", [("Second Wind", None)])
    session = level_up_session.LevelUpSession(sheet["name"], 1, 2)
    session._sheet = sheet
    session._path = str(tmp_path / "fighter.json")
    session._settled = tables.settle(sheet, 2)
    try:
        session._ask_agent([])
    except RuntimeError:
        pass
    assert calls == ["T121"]
    assert not retired & set(model_registry.REGISTERED_TASK_IDS)
    assert live_provider_call._LEVEL_UP_TASK_IDS == frozenset({"T121"})
    pattern = re.compile(r"\bT(047|048|11[5-9]|120)\b")
    hits = []
    for path in list(ROOT.glob("*.py")) + list(ROOT.glob("core/**/*.py")) + list(ROOT.glob("utils/**/*.py")) \
            + list(ROOT.glob("updates/**/*.py")) + list(ROOT.glob("prompts/**/*.txt")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line) and not (path.name == "model_registry.py" and "it replaces" in line):
                hits.append("%s:%d" % (path.relative_to(ROOT), number))
    assert hits == []


_NOW = 1492 * 365 * 86400  # any valid game-seconds scalar
_BLESS = {"operation": "add", "remove": {"effectId": "", "name": ""}, "effect": {
    "name": "Bless", "description": "Adds 1d4 to attack rolls and saving throws.", "source": "Cleric",
    "modifiers": [{"stat": "attackRolls", "die": "1d4"}, {"stat": "savingThrows", "die": "1d4"}],
    "conditions": [], "incapacitates": False, "durationKind": "minutes", "durationValue": 1,
    "restKind": "none", "concentration": True, "caster": "Cleric", "onApply": [], "onRemove": []}}


def _t079_effects(wizard, authored, monkeypatch, tmp_path, answers, changes, mode="merged", classify_as=None):
    """The real T079 loop with declarative effects on, canned T079 answers and a counted T078; returns the
    task ids, the T078 calls, the lazy classifier and the first request's messages."""
    import types as _types
    import model_config
    import updates.update_character_info as character_info
    from core.managers import effects_runtime, effects_state
    monkeypatch.setattr(model_config, "EFFECTS_CLASSIFIER_MODE", mode)
    monkeypatch.setattr(effects_state, "campaign_effects_migrated", lambda: True)
    sheet = copy.deepcopy(authored["character"])
    path = tmp_path / "hero.json"
    path.write_text(json.dumps(sheet), encoding="utf-8")
    calls, classified, requests = [], [], []

    def provider(task_id, *args, **kwargs):
        calls.append(task_id)
        requests.append(copy.deepcopy(kwargs.get("messages")))
        content = json.dumps(answers[min(len(calls), len(answers)) - 1])
        return _types.SimpleNamespace(choices=[_types.SimpleNamespace(message=_types.SimpleNamespace(content=content))])

    def classify(name, change, sheet_view, now):
        classified.append(name)
        from core.ai import effects_agent
        return effects_agent.classification_from_object(classify_as or {"operation": "none", "effect": {},
                                                                         "remove": {}}, name, change, now)
    monkeypatch.setattr(character_info, "capture_and_fanout", provider)
    monkeypatch.setattr(character_info, "get_character_path", lambda name, role=None: str(path))
    monkeypatch.setattr(character_info, "detect_character_role", lambda name: "player")
    monkeypatch.setattr(effects_runtime, "classify_effect", classify)
    from core.effects.clock import scalar_from_calendar
    (tmp_path / "party_tracker.json").write_text(json.dumps({"module": "Keep", "worldConditions": {}}), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    lazy = effects_runtime._lazy_classifier(sheet["name"], changes, sheet, scalar_from_calendar({}))
    character_info._update_character_info_unlocked(sheet["name"], changes, "player", managed_effect_operation=lazy,
                                                   prepare_only=True)
    return calls, classified, lazy, requests


@pytest.mark.parametrize("obj, problem", [
    (dict(_BLESS, extra=1), "requires exactly operation, effect, and remove"),
    ({"operation": "remove", "effect": {"name": "Bless"}, "remove": {"effectId": "e1", "name": "Bless"}},
     "remove result has an invalid shape"),
    ({**_BLESS, "effect": {**_BLESS["effect"], "caster": ""}}, "concentration effect requires a caster"),
    ({**_BLESS, "effect": {**_BLESS["effect"], "durationKind": "weeks"}}, "durationKind is invalid"),
])
def test_the_effect_object_is_held_to_t078s_exact_contract(obj, problem):
    # D-COST-8 (#193): T079's effectChange object and T078's answer pass the same check, with the same message.
    from core.ai import effects_agent
    for check in (lambda: effects_agent._parse(json.dumps(obj)),
                  lambda: effects_agent.classification_from_object(obj, "Hero", "x", _NOW)):
        with pytest.raises(effects_agent.EffectsAgentContractError, match=problem):
            check()
    for good in (_BLESS, {"operation": "none", "effect": {}, "remove": {}}):
        assert effects_agent.classification_from_object(good, "Hero", "x", _NOW)["operation"] == good["operation"]


def test_a_merged_effect_is_one_t079_call_and_equals_the_separate_record(wizard, authored, monkeypatch, tmp_path):
    # D-COST-8: T079 returns the classification; 0 T078 calls; the engine record equals today's T079 + T078.
    calls, classified, lazy, _ = _t079_effects(wizard, authored, monkeypatch, tmp_path,
                                               [{"effectChange": _BLESS}], "The cleric blesses her.")
    assert calls == ["T079"] and classified == []
    merged = copy.deepcopy(lazy.operation)
    calls2, classified2, lazy2, _ = _t079_effects(wizard, authored, monkeypatch, tmp_path,
                                                  [{"effectChange": True}], "The cleric blesses her.",
                                                  mode="separate", classify_as=_BLESS)
    assert calls2 == ["T079"] and len(classified2) == 1
    def without_ids(operation):  # effectId and concentrationId are minted per record
        return [{**op, "effect": {k: v for k, v in op["effect"].items() if k not in ("effectId", "concentrationId")}}
                for op in operation]
    assert without_ids(merged) == without_ids(lazy2.operation) and merged[0]["op"] == "add" and merged[0]["effect"]["name"] == "Bless"


def test_a_delta_and_an_effect_in_one_answer_apply_together(wizard, authored, monkeypatch, tmp_path):
    calls, classified, lazy, _ = _t079_effects(wizard, authored, monkeypatch, tmp_path,
                                               [{"hpDelta": -2, "effectChange": _BLESS}], "Hurt, then blessed.")
    assert calls == ["T079"] and classified == [] and lazy.operation[0]["op"] == "add"


def test_a_spent_rage_starts_the_engines_effect_whatever_t079_wrote(wizard, authored, monkeypatch, tmp_path):
    # The use alone, the use with an effect that has no numbers, and the effect alone give one record and one use.
    import updates.update_character_info as character_info
    from core.effects import features
    hero = _as_class(copy.deepcopy(authored["character"]), "Barbarian",
                     [("Rage", _pool(2, 2, "shortRest", 1))])
    prepared, real = [], character_info.prepare_character_delta

    def prepare(*args, **kwargs):
        prepared.append(real(*args, **kwargs))
        return prepared[-1]
    monkeypatch.setattr(character_info, "prepare_character_delta", prepare)
    rage = {**_BLESS, "effect": {**_BLESS["effect"], "name": "Rage", "description": "Rage", "source": "Barbarian",
                                 "modifiers": [], "durationValue": 10, "concentration": False, "caster": ""}}
    spend = {"featureUseDelta": {"Rage": -1}}

    def run(answer):
        return _t079_effects(wizard, {**authored, "character": hero}, monkeypatch, tmp_path, [answer], "Uses one Rage use.")
    if any(item.get("armor_category") == "heavy" and item.get("equipped") for item in hero["equipment"]):
        with pytest.raises(character_info.EngineRefusedChange, match="Rage cannot start in Heavy armor"):
            run(spend)
        assert prepared == []
    hero["equipment"] = [item for item in hero["equipment"] if item.get("armor_category") != "heavy"]
    for answer in (spend, {**spend, "effectChange": rage}, {"effectChange": rage}):
        assert run(answer)[0] == ["T079"]
        _, sheet, checks = prepared[-1]
        assert checks["schema_valid"], checks["error_message"]
        effect, = [e for e in sheet["temporaryEffects"] if e["name"] == "Rage"]
        assert effect["authoredBy"] == "engine" and effect["damageResistances"] == ["bludgeoning", "piercing", "slashing"]
        usage, = [f["usage"] for f in sheet["classFeatures"] if f["name"] == "Rage"]
        assert usage["current"] == 1
        assert features.start(sheet, dict(spend), [], None) == ({}, [], None)


def test_an_effect_contract_error_is_corrected_inside_t079(wizard, authored, monkeypatch, tmp_path):
    bad = {**_BLESS, "effect": {**_BLESS["effect"], "durationKind": "weeks"}}
    calls, classified, lazy, requests = _t079_effects(
        wizard, authored, monkeypatch, tmp_path, [{"effectChange": bad}, {"effectChange": _BLESS}], "Blessed.")
    assert calls == ["T079", "T079"] and classified == [] and lazy.operation[0]["op"] == "add"
    from core.ai.effects_agent import CONTRACT_CORRECTION
    assert requests[1][-1]["content"].endswith(
        CONTRACT_CORRECTION % "T078 durationKind is invalid" + " Return the complete delta again.")


def test_a_boolean_effect_change_is_refused_in_merged_mode(wizard, authored, monkeypatch, tmp_path):
    calls, classified, lazy, requests = _t079_effects(
        wizard, authored, monkeypatch, tmp_path, [{"effectChange": True}, {"effectChange": _BLESS}], "Blessed.")
    assert calls == ["T079", "T079"] and classified == [] and "not True" in requests[1][-1]["content"]


def test_none_and_omitted_change_nothing_and_remove_needs_an_exact_id(wizard, authored, monkeypatch, tmp_path):
    for answer in ({"hpDelta": -1}, {"hpDelta": -1, "effectChange": {"operation": "none", "effect": {},
                                                                      "remove": {}}}):
        calls, classified, lazy, _ = _t079_effects(wizard, authored, monkeypatch, tmp_path, [answer], "A scratch.")
        assert calls == ["T079"] and classified == [] and not lazy.operation


def test_the_merged_t079_prompt_carries_t078s_rules_verbatim(wizard, authored, monkeypatch, tmp_path):
    import hashlib
    from core.ai import effects_agent
    rules = effects_agent.EFFECT_CONTRACT_RULES
    assert hashlib.sha256(effects_agent._system_prompt().encode()).hexdigest()[:12] == "741ca35fb348"
    *_, merged = _t079_effects(wizard, authored, monkeypatch, tmp_path, [{}], "Nothing.")
    *_, separate = _t079_effects(wizard, authored, monkeypatch, tmp_path, [{}], "Nothing.", mode="separate")
    merged_system, separate_system = merged[0][0]["content"], separate[0][0]["content"]
    assert rules in merged_system and rules not in separate_system
    assert "currentEffectiveSheet means the Current" in merged_system and "An omitted effectChange means no" in merged_system
    assert "operation none is also accepted" not in merged_system
    assert '"effectChange": true in your delta' in separate_system
    # The T079 prompt pins: separate (the rollback) is main's prompt byte for byte; merged adds the block.
    assert hashlib.sha256(separate_system.encode()).hexdigest()[:12] == "79c47f1c2cb7"
    assert hashlib.sha256(merged_system.encode()).hexdigest()[:12] == "d9934011f215"


def _spell_rows(sheet):
    """The spells the fight planner is given for this sheet; the storyteller's spell guidance names the same."""
    from core.ai.combat_agent import build_contextual_spell_payload
    from core.ai.srd_reference import sheet_spell_guidance
    rows = [row["name"] for row in build_contextual_spell_payload({"A": sheet}, ["A"])["spellActionIndex"]]
    told = [line[2:].split(" (concentration")[0] for line in sheet_spell_guidance("A", sheet).splitlines()[1:]]
    assert told == rows
    return rows


def test_the_reviewer_hears_that_a_chosen_skill_may_be_an_ability(monkeypatch):
    import main
    from core.ai import srd_reference, srd_spell_effect_rules as rules
    from core.effects.model import engine_stats
    says = srd_reference._CHOICE_NOTE
    sheet = {"name": "Tansy", "spellcasting": {"spells": {
        "cantrips": ["Guidance", "Resistance"], "level1": ["Bless", "Cure Wounds"]}}}
    told = srd_reference.sheet_spell_guidance("Tansy", sheet)
    assert says not in told  # the storyteller's block stays as it was

    def reviewed(status="available", party=("Tansy",)):
        return main._validator_spell_guidance(
            [{"status": status, "name": "Tansy", "sheet": sheet}], {"partyMembers": list(party)})
    before, after = told.splitlines(), reviewed().strip().splitlines()
    assert [new[len(old):] for old, new in zip(before, after)] == ["", says, "", "", ""] and len(before) == len(after)
    assert all(new.startswith(old) for old, new in zip(before, after))
    # What the sentence says is what the engine does: the bare check and every skill of the ability.
    assert {"check:wisdom", "skill:medicine", "skill:perception"} <= set(engine_stats("abilityCheck.wisdom"))
    # It hangs on the typed rule, not on a spell's name.
    typed = json.loads(json.dumps(rules.load_spell_effect_rules()))
    typed["rules"]["cure_wounds"] = typed["rules"].pop("guidance")
    monkeypatch.setattr(rules, "load_spell_effect_rules", lambda: typed)
    assert [line.split(" (")[0] for line in reviewed().splitlines() if says in line] == ["- Cure Wounds"]
    # Without the typed file the review goes on with the SRD words alone.
    monkeypatch.setattr(rules, "load_spell_effect_rules", lambda: (_ for _ in ()).throw(OSError("gone")))
    assert reviewed().strip() == told


@pytest.mark.parametrize("role", ["player", "npc"])
def test_a_spell_picked_at_a_level_up_reaches_the_planner_and_the_storyteller(wizard, authored, monkeypatch, tmp_path, role):
    known = ["Charm Person", "Sleep"]
    sheet = _caster(authored, "Sorcerer", 1, known, role)
    second = _level_up(sheet, 2, monkeypatch, tmp_path, {"prepared_spells": known + ["Shield", "Thunderwave"]})
    assert _spell_rows(second) == ["Light"] + known + ["Shield", "Thunderwave"]
    # A pick that the next level-up replaces is gone again: only what is prepared joins the lists.
    third = _level_up(second, 3, monkeypatch, tmp_path, {
        "prepared_spells": known + ["Shield", "Hold Person", "Mirror Image", "Web"], "subclass": "Draconic Sorcery"})
    assert _spell_rows(third) == ["Light"] + known + ["Shield", "Hold Person", "Mirror Image", "Web"]


@pytest.mark.parametrize("role", ["player", "npc"])
def test_the_storytellers_sheet_shows_the_prepared_list_under_the_spells(wizard, authored, monkeypatch, tmp_path, role):
    from core.ai.conversation_utils import update_character_data
    known = ["Charm Person", "Sleep"]
    sheet = _level_up(_caster(authored, "Sorcerer", 1, known, role), 2, monkeypatch, tmp_path,
                      {"prepared_spells": known + ["Shield", "Thunderwave"]})
    monkeypatch.chdir(tmp_path)
    Path("characters").mkdir(exist_ok=True)
    name = sheet["name"]
    party = {"module": "Old_World", "partyMembers": [name] if role == "player" else [],
             "partyNPCs": [{"name": name, "role": "Ally"}] if role == "npc" else [], "worldConditions": {}}

    def block(prepared):
        if prepared is None:
            sheet["spellcasting"].pop("preparedSpells", None)
        else:
            sheet["spellcasting"]["preparedSpells"] = prepared
        Path("characters", name.lower().replace(" ", "_") + ".json").write_text(json.dumps(sheet), encoding="utf-8")
        start = "Here's the updated character data for" if role == "player" else "Here's the NPC data for"
        (text,) = [m["content"] for m in update_character_data([], party) if m["content"].startswith(start)]
        return text.split("\n")

    lines = block(sheet["spellcasting"]["preparedSpells"])
    at = next(i for i, line in enumerate(lines) if line.startswith("SPELLS: "))
    assert "Shield" not in lines[at]
    # The key in brackets is the one a castingResource names.
    assert lines[at + 1] == ("PREPARED: Charm Person [charm_person], Sleep [sleep], Shield [shield], "
                             "Thunderwave [thunderwave]")
    # Nothing prepared: no line, and the rest of the sheet as before.
    for nothing in ([], None):
        assert block(nothing) == lines[:at + 1] + lines[at + 2:]


def test_a_picked_spell_keeps_its_own_duration_in_a_fight(wizard, authored, monkeypatch, tmp_path):
    from core.ai.combat_agent import build_contextual_spell_payload
    from core.managers.combat_orchestrator import _apply_trusted_spell_durations
    sheet = _level_up(_caster(authored, "Paladin", 1, ["Bless", "Cure Wounds"]), 2, monkeypatch, tmp_path,
                      {"prepared_spells": ["Bless", "Cure Wounds", "Shield of Faith"], "fighting_style": "Defense"})
    ward = {"op": "add", "combatantId": "p", "effect": {"name": "Shield of Faith", "description": "+2 AC"}}
    batch = {"intents": [{"actorId": "p", "action": "cast", "ability": "Shield of Faith", "effects": [ward]}]}
    timed = _apply_trusted_spell_durations(batch, build_contextual_spell_payload({"A": sheet}, ["A"]), 10 ** 9)
    assert timed["intents"][0]["effects"][0]["effect"]["duration"] == "Concentration, up to 10 minutes"


@pytest.mark.parametrize("prepared", [["Sleep"], ["sleep", "Charm Person"], [], None, "Shield"])
def test_a_prepared_list_that_adds_nothing_changes_no_spell_row(authored, prepared):
    # A wizard's book is longer than the prepared list; the rows are the book's, as before.
    from core.ai.srd_reference import SRDContextMatcher
    book = _caster(authored, "Wizard", 1, ["Charm Person", "Sleep", "Shield"])
    book["spellcasting"].pop("preparedSpells")
    rows = SRDContextMatcher().legal_spell_index([("A", book), ("B", book)])
    book["spellcasting"]["preparedSpells"] = prepared
    assert SRDContextMatcher().legal_spell_index([("A", book), ("B", book)]) == rows and len(rows) == 8


def _tide_reader():
    cls = {"class_key": "tide_reader", "name": "Tide Reader", "spell_slots_at_level_1": {"level1": 2}}
    background = {"key": "mariner", "feat": "Tide Gift", "feat_ref": {"feat_key": "tide_gift"}}
    scope = {"task_purpose": "startup_creation_scope", "class": cls, "background": background}
    filled = {"class_key": "tide_reader", "background_key": "mariner"}
    sheet = {"level": 1, "class": "Tide Reader", "feats": [{"name": "Tide Gift"}],
             "spellcasting": {"spells": {"level1": ["Foam"], "cantrips": ["Ripple"]}, "preparedSpells": ["Foam"]}}
    return scope, filled, sheet


@pytest.mark.parametrize("case", ["plain", "grant", "two_grants", "no_slots", "half", "cantrips",
                                  "one", "three", "float", "missing", "unknown_usage", "missing_pick",
                                  "wrong_resource", "unprepared", "wrong_class", "missing_scope"])
def test_casting_explanation_from_typed_preview(wizard, monkeypatch, case):
    from core.nql import resources
    scope, filled, sheet = _tide_reader()
    cls = scope["class"]
    if case in ("grant", "two_grants", "unknown_usage", "missing_pick", "wrong_resource", "unprepared"):
        monkeypatch.setitem(resources.SPELL_KEYS_BY_NAME, "Foam", "foam")
        monkeypatch.setitem(resources.SPELL_LEVELS, "foam", 1)
        if case != "unknown_usage":
            monkeypatch.setitem(resources.FEAT_USES, "tide gift", {"max": 1, "refreshOn": "longRest"})
        if case != "missing_pick":
            filled["feat.tide-gift.surf.level-1-spell"] = ["foam"]
        sheet["feats"][0]["grantedSpells"] = [{"spell": "foam", "resource": "Tide Gift"}]
        if case == "two_grants":
            sheet["feats"][0]["grantedSpells"].append({"spell": "ebb", "resource": "Tide Gift"})
        if case == "wrong_resource":
            sheet["feats"][0]["grantedSpells"][0]["resource"] = "Other"
        if case == "unprepared":
            sheet["spellcasting"]["preparedSpells"] = []
    elif case == "half":
        cls["caster_kind"] = "half"
        cls.pop("spell_slots_at_level_1")
    elif case == "cantrips":
        sheet["spellcasting"]["spells"]["level1"] = []
    elif case == "missing":
        cls["spell_slots_at_level_1"] = {}
    elif case == "missing_scope":
        scope = None
    elif case == "wrong_class":
        sheet["class"] = "Other"
    elif case != "plain":
        cls["spell_slots_at_level_1"]["level1"] = {"no_slots": 0, "one": 1, "three": 3, "float": 2.0}[case]
    note = wizard._casting_note(scope, filled, sheet)
    if case not in ("grant", "plain"):
        assert note is None
        return
    extra = (" Tide Gift also gives one free casting of Foam per long rest without spending a slot."
             " After that free casting, you can still cast Foam by spending one of the same two slots."
             if case == "grant" else "")
    assert note == ("The listed level 1 spells share two slots. Each ordinary casting spends one slot." + extra +
                    " Cantrips cost no slots. Tell the new player all of this briefly in your own words after the spell"
                    " list, without repeating the list. Then ask for approval.")


@pytest.mark.parametrize("case", ["first", "resumed", "old_shown", "old_missing", "changed", "facts", "no_preview"])
def test_casting_explanation_only_on_full_preview(scoped, monkeypatch, case):
    scope, filled, sheet = _tide_reader()
    if case == "old_missing":
        scope["class"].pop("spell_slots_at_level_1")
    preview = {"task_purpose": scoped.SHEET_PREVIEW_PURPOSE, "summary": "Card", "instruction": "Present."}
    if case == "changed":
        preview.update(changed=["New"], no_longer=["Old"])
    context = [{"role": "system", "content": json.dumps(scope)}]
    if case != "no_preview":
        context.append({"role": "system", "content": json.dumps(preview)})
    if case in ("resumed", "old_shown", "old_missing"):
        context = json.loads(json.dumps(context))
    before = copy.deepcopy(context)
    monkeypatch.setattr(scoped, "_open_choices_listed", lambda blocks: [])
    monkeypatch.setattr(scoped.creation_blocks, "needed", lambda blocks: [])
    monkeypatch.setattr(scoped, "_build_summary", lambda *args: ("Card", {}, sheet))
    tail = {"blocks": {"filled": filled, "needed": []}}
    if case == "facts":
        tail["facts"] = []
    messages = scoped._author_request(context, {}, {"standing": {"creative": {}}},
                                      len(context) if case == "old_shown" else 1, tail)
    expected = [] if case in ("old_shown", "no_preview") else ["Present."]
    if case in ("first", "resumed"):
        expected.append(scoped._casting_note(scope, filled, sheet))
    assert _engine_answers(messages) == expected
    assert context == before
