"""R2: the typed SRD activation of class features (data/srd/progression.json
feature_activation) and the Bonus Actions built from it. Offline, data only."""
from core.combat.bonus_actions import R0_FEATURES, bonus_action_names, bonus_action_problem
from core.leveling.tables import tables

ACTIVATIONS = {"bonusAction", "action", "magicAction", "reaction", "noAction", "passive"}
GENERIC = {"Ability Score Improvement", "Epic Boon", "Fighter Subclass", "Rogue Subclass", "Subclass feature"}


def _table_features(cls):
    rows = tables()["classes"][cls]
    variants = {name: base for base, entry in rows["feature_activation"].items()
                for name in entry.get("table_names") or []}
    return {variants.get(name, name) for level in rows["features_by_level"].values() for name in level} - GENERIC


def test_every_fighter_and_rogue_feature_has_one_typed_activation():
    for cls in ("fighter", "rogue"):
        records = tables()["classes"][cls]["feature_activation"]
        assert set(records) == _table_features(cls)
        for name, entry in records.items():
            assert entry["activation"] in ACTIVATIONS, name
            assert entry["evidence"] and all(e.isascii() and e.strip() for e in entry["evidence"]), name
            assert type(entry["source"]["page"]) is int and entry["source"]["section"].startswith("Classes > "), name


def test_bonus_action_records_quote_the_srd():
    fighter = tables()["classes"]["fighter"]["feature_activation"]
    rogue = tables()["classes"]["rogue"]["feature_activation"]
    assert {n for n, e in fighter.items() if e["activation"] == "bonusAction"} == {"Second Wind"}
    assert {n for n, e in rogue.items() if e["activation"] == "bonusAction"} == {"Cunning Action", "Steady Aim"}
    assert "As a Bonus Action" in fighter["Second Wind"]["evidence"][0]
    assert fighter["Second Wind"]["source"]["page"] == 48
    assert "as a Bonus Action: Dash, Disengage, or Hide" in rogue["Cunning Action"]["evidence"][0]
    assert rogue["Cunning Action"]["source"]["page"] == 62


def test_other_classes_carry_no_activation_yet():
    for cls, rows in tables()["classes"].items():
        assert ("feature_activation" in rows) == (cls in ("fighter", "rogue")), cls


def test_bonus_action_names_follow_class_and_level():
    assert bonus_action_names({"class": "Fighter", "level": 1}) == ["Second Wind"]
    assert bonus_action_names({"class": "Rogue", "level": 1}) == []
    assert bonus_action_names({"class": "Rogue", "level": 2}) == ["Cunning Action"]
    # Steady Aim (Rogue 3) is a Bonus Action in the SRD but not resolved in r0.
    assert bonus_action_names({"class": "Rogue", "level": 3}) == ["Cunning Action"]
    assert bonus_action_names({"class": "Wizard", "level": 5}) == []
    assert bonus_action_names({"class": "Fighter"}) == []
    assert bonus_action_names(None) == []
    assert R0_FEATURES == ("Second Wind", "Cunning Action")


def test_bonus_action_problem():
    fighter = {"class": "Fighter", "level": 1}
    rogue = {"class": "Rogue", "level": 2}
    heal = {"featureName": "Second Wind", "targets": [{"combatantId": "a", "hpDelta": 4, "rolled": 3}]}
    assert bonus_action_problem(fighter, heal) is None
    assert "'Second Wind'" in bonus_action_problem(fighter, {"featureName": "Action Surge"})
    assert "one object" in bonus_action_problem(fighter, [heal, heal])
    assert "heals its user" in bonus_action_problem(fighter, {"featureName": "Second Wind"})
    assert bonus_action_problem(rogue, {"featureName": "Cunning Action", "option": "hide"}) is None
    assert "'disengage'" in bonus_action_problem(rogue, {"featureName": "Cunning Action"})
    assert "'Cunning Action'" in bonus_action_problem(rogue, heal)


def test_second_wind_face_alone_is_enough_and_the_use_is_spent_once():
    from core.combat.bonus_actions import bonus_subintent, drop_bonus_spend
    fighter = {"class": "Fighter", "level": 1}
    live = {"featureName": "Second Wind", "targets": [{"combatantId": "p", "hpDelta": 0, "rolled": 6}]}
    assert bonus_action_problem(fighter, live) is None
    sub = bonus_subintent({"actorId": "p"}, live, "Brannoc Vale")
    assert sub["targets"] == [{"combatantId": "p", "hpDelta": 6, "rolled": 6}]
    assert "heals its user" in bonus_action_problem(
        fighter, {"featureName": "Second Wind", "targets": [{"combatantId": "p", "hpDelta": 0, "rolled": 0}]})
    spend = {"owner": "Brannoc Vale", "kind": "featureUse", "name": "Second Wind", "delta": -1}
    intent = {"resources": [dict(spend), {"owner": "Brannoc Vale", "kind": "ammunition", "name": "Bolt", "delta": -1}]}
    assert drop_bonus_spend(intent, {"resources": [dict(spend, after=0)]}, "Brannoc Vale") == [spend]
    assert intent["resources"] == [{"owner": "Brannoc Vale", "kind": "ammunition", "name": "Bolt", "delta": -1}]


def test_sneak_attack_uses_the_rogue_table_and_the_granted_weapon():
    from core.combat.resolver import sneak_attack_rider
    from core.nql.startup_rows import attack_rows

    sheet = {"class": "Rogue", "level": 1, "name": "Kai", "abilities": {"strength": 16},
             "classFeatures": [{"name": "Sneak Attack"}]}

    def options(slug):
        sheet["equipment"] = [{"item_name": slug, "catalog_id": "itemdef:srd/" + slug,
                               "nql_id": "item:test:1", "equipped": True, "quantity": 1, "item_type": "weapon"}]
        return attack_rows(sheet, "Combat")[0]

    for slug in ("longsword", "handaxe"):
        assert all(sneak_attack_rider(sheet, row, "advantage") is None for row in options(slug))
    dagger = next(row for row in options("dagger") if row.get("thrown"))
    assert sneak_attack_rider(sheet, dagger, "advantage")["die"] == "1d6"
    bow = next(row for row in options("light-crossbow") if row.get("type") == "ranged")
    assert sneak_attack_rider(sheet, bow, "advantage")["die"] == "1d6"
    sword = next(row for row in options("shortsword") if row["name"] == "Shortsword (Strength)")
    for level, die in ((1, "1d6"), (2, "1d6"), (3, "2d6"), (20, "10d6")):
        assert sneak_attack_rider(dict(sheet, level=level), sword, "advantage")["die"] == die
    for change in ({"class": "Fighter"}, {"classFeatures": [{"name": "Rage"}]},
                   {"level": "1"}, {"classes": ["Rogue", "Wizard"]}, {"equipment": []}):
        assert sneak_attack_rider({**sheet, **change}, sword, "advantage") is None
    assert sneak_attack_rider(sheet, dict(sword, damageType="fire"), "advantage") is None
    assert sneak_attack_rider(sheet, sword, "disadvantage") is None
    del sheet["level"]
    assert sneak_attack_rider(sheet, sword, "advantage") is None


# Rage: the engine owns what a class feature's use puts on its user (data/srd_feature_effects.json).
NOW = 1492 * 365 * 86400


def _grukk(level=1, **changes):
    from core.nql.startup_rows import attack_rows

    sheet = {"name": "Grukk", "class": "Barbarian", "level": level, "hitPoints": 15, "maxHitPoints": 15,
             "armorClass": 13, "speed": 30, "abilities": {"strength": 17, "dexterity": 11, "constitution": 16},
             "classFeatures": [{"name": "Rage", "usage": {"current": 2, "max": 2}}], "temporaryEffects": [],
             "equipment": [{"item_name": slug, "catalog_id": "itemdef:srd/" + slug, "nql_id": "item:test:%s" % slug,
                            "equipped": slug == "greataxe", "quantity": 1, "item_type": "weapon"}
                           for slug in ("greataxe", "handaxe", "shortbow")]}
    sheet["attacksAndSpellcasting"] = attack_rows(sheet, "Combat")[0]
    return dict(sheet, **changes)


def _raging(sheet, **effect):
    record = {"name": "Rage", "description": "x", "authoredBy": "classifier", "effectId": "FX-1",
              "durationKind": "rounds", "roundsRemaining": 100, "tickTrigger": "end_of_round", "modifiers": [],
              "engineOwned": True}
    return dict(sheet, temporaryEffects=[dict(record, **effect)])


def test_rage_adds_its_damage_to_strength_attacks_only():
    from core.effects.effective import row_damage_bonus

    for level, bonus in ((1, 2), (8, 2), (9, 3), (16, 4)):
        sheet = _grukk(level)
        rows = sheet["attacksAndSpellcasting"]
        assert {row_damage_bonus(sheet, row) for row in rows} == {0}
        # A saved record without modifiers and one with a model's number read the same.
        for modifiers in ([], [{"stat": "damageRolls", "value": 7}]):
            got = {row["name"]: row_damage_bonus(_raging(sheet, modifiers=modifiers), row) for row in rows}
            assert got.pop("Shortbow (ranged, Dexterity)") == 0
            assert {"Greataxe (Strength)", "Handaxe (thrown, Strength)", "Unarmed Strike"} <= set(got)
            assert set(got.values()) == {bonus}


def test_rage_halves_the_three_weapon_damage_types_and_no_other():
    from core.combat.resolver import _typed_damage
    from core.nql.attacks import treat

    sheet = _raging(_grukk())
    for kind, amount, taken in (("bludgeoning", 15, 7), ("piercing", 6, 3), ("slashing", 8, 4), ("necrotic", 14, 14)):
        assert _typed_damage(sheet, kind, amount)[0] == taken
        assert treat(amount=amount, damage_type=kind, target_sheet=sheet, target_hp=15, target_max_hp=15).damage == taken
        assert _typed_damage(_grukk(), kind, amount)[0] == amount


def test_any_effect_gives_the_resistance_it_carries_as_data_and_never_from_its_words():
    import pytest
    from core.combat.resolver import _typed_damage
    from core.effects.model import normalize_effect

    ward = {"name": "Blade Ward", "description": "Resistance to slashing damage."}
    assert _typed_damage(_raging(_grukk(), **ward), "slashing", 8)[0] == 8
    assert _typed_damage(_raging(_grukk(), damageResistances=["slashing"], **ward), "slashing", 8)[0] == 4
    # The name alone gives nothing: a wizard's or a monster's "Rage" is not the feature.
    assert _typed_damage(_raging(_grukk(classFeatures=[])), "slashing", 8)[0] == 8
    with pytest.raises(ValueError, match="damage types"):
        normalize_effect(dict(ward, damageResistances=["sharp"]), default_author="engine")


def test_rage_gives_advantage_on_strength_checks_and_saves():
    from core.nql.checks import net_mode

    sheet = _raging(_grukk())
    for stat in ("save:strength", "check:strength", "skill:athletics"):
        rolled = net_mode(sheet, stat)
        assert (rolled.mode, rolled.sources) == ("advantage", ["Rage"])
        assert net_mode(_grukk(), stat).mode == "normal"
    from core.nql.stats import refresh

    assert refresh(sheet) is None and sheet["rollModes"] == {
        "Strength checks": "advantage (Rage)", "Strength save": "advantage (Rage)", "Athletics checks": "advantage (Rage)"}
    assert net_mode(sheet, "save:dexterity").mode == net_mode(sheet, "check:dexterity").mode == "normal"


def test_the_use_and_the_effect_are_one_start():
    from core.effects.features import start

    spend = {"featureUseDelta": {"Rage": -1}}
    named = [{"op": "add", "effect": {"name": "rage", "modifiers": [{"stat": "damageRolls", "value": 9}]}}]
    for updates, operations in ((spend, []), ({}, named), (spend, named), ({"featureUseDelta": {"Rage": -2}}, named)):
        got, ops, refused = start(_grukk(), updates, operations, lambda: NOW)
        assert got == spend and refused is None and len(ops) == 1
        effect = ops[0]["effect"]
        assert effect["authoredBy"] == "engine" and effect["featureRule"]["damageBonus"] == 2
        assert effect["damageResistances"] == ["bludgeoning", "piercing", "slashing"] and effect["modifiers"] == []
        # Said again while it runs: no second use, no new clock.
        assert start(_raging(_grukk()), updates, operations, lambda: NOW) == ({}, [], None)
    # An old sheet without a use pool still gets the effect; there is nothing to spend.
    assert start(_grukk(classFeatures=[{"name": "Rage"}]), {}, named, lambda: NOW)[0] == {}
    other = {"featureUseDelta": {"Second Wind": -1}, "hitPoints": 9}
    assert start(_grukk(), other, [], None) == (other, [], None)
    plate = [{"item_name": "Chain Mail", "armor_category": "heavy", "equipped": True}]
    assert start(_grukk(equipment=plate), spend, [], None)[2] == "Rage cannot start in Heavy armor"


def test_rage_ends_with_its_user_and_a_replay_agrees():
    from core.combat.resolver import apply_resolution, resolution_from_event

    encounter = {"encounterId": "E", "combatState": {"revision": 1, "round": 2}, "creatures": [
        {"combatantId": "p", "name": "Grukk", "type": "player", "faction": "party", "status": "alive",
         "currentHitPoints": 15, "maxHitPoints": 15, "armorClass": 13},
        {"combatantId": "b", "name": "Bandit", "type": "enemy", "faction": "hostile", "status": "alive",
         "currentHitPoints": 11, "maxHitPoints": 11, "armorClass": 12}]}
    for left, lasting in ((5, ["Rage"]), (0, [])):
        event = {"eventId": "e", "actorId": "b", "stateVersion": 1, "intent": {"action": "attack"}, "rolls": [],
                 "resources": [], "outcome": {"kind": "attack", "targets": [
                     {"combatantId": "p", "hpBefore": 15, "hpAfter": left,
                      "statusAfter": "alive" if left else "unconscious"}]}}
        enc, sheets = encounter, {"Grukk": _raging(_grukk())}
        for _ in range(2):
            enc, sheets = apply_resolution(enc, sheets, resolution_from_event(enc, sheets, event))
            assert sheets["Grukk"]["hitPoints"] == left
            assert [e["name"] for e in sheets["Grukk"]["temporaryEffects"]] == lasting


def test_a_raging_heros_swing_and_a_blow_against_them_through_the_resolver():
    from core.combat.resolver import DeterministicRollSource, resolve_intent

    mace = {"name": "Mace", "type": "melee", "attackBonus": 4, "damageDice": "1d6", "damageBonus": 2,
            "damageType": "bludgeoning"}
    encounter = {"encounterId": "E", "combatState": {"revision": 1, "round": 2}, "creatures": [
        {"combatantId": "p", "name": "Grukk", "type": "player", "faction": "party", "status": "alive",
         "currentHitPoints": 15, "maxHitPoints": 15, "armorClass": 13},
        {"combatantId": "b", "name": "Bandit", "type": "enemy", "faction": "hostile", "status": "alive",
         "currentHitPoints": 30, "maxHitPoints": 30, "armorClass": 12, "actions": [mace]}]}

    def dealt(sheet, actor, target, row, pools):
        sheets = {"Grukk": sheet, "Bandit": {"name": "Bandit", "actions": [mace]}}
        intent = {"actorId": actor, "targetId": target, "action": "attack", "ability": row}
        if actor == "p":
            names = [entry["name"] for entry in sheet["attacksAndSpellcasting"]]
            intent["abilityRow"] = {"family": "attacksAndSpellcasting", "index": names.index(row), "combatantId": "p"}
        result = resolve_intent(encounter, sheets, intent, DeterministicRollSource(pools), "e")
        return result["event"]["outcome"]["damage"]

    blow = ("b", "p", "Mace", {"d20": [15], "d6": [6]})
    swing = ("p", "b", "Greataxe (Strength)", {"d20": [15], "d12": [8]})
    assert (dealt(_grukk(), *blow), dealt(_raging(_grukk()), *blow)) == (8, 4)
    assert (dealt(_grukk(), *swing), dealt(_raging(_grukk()), *swing)) == (11, 13)
