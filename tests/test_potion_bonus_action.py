"""#1331 approved P/R rows: typed fixtures, real local engine, no provider calls."""
from copy import deepcopy
import json
from pathlib import Path
import re
import socket

import pytest

from core.ai import srd_spell_attacks
from core.combat.bonus_actions import bonus_action_problem
from core.combat.pipeline import CombatIntentError, _record_character_state_after, resolve_claimed_window
from core.combat import resolver as r
from core.nql import item_use


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def no_network(*args, **kwargs):
        raise AssertionError("offline rows cannot call a provider")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(item_use.checks, "fresh_seed", lambda: (1, 2))


def world(quantity=1):
    sheet = {"name": "Mira", "class": "Wizard", "level": 1, "hitPoints": 4, "maxHitPoints": 8,
             "armorClass": 12, "speed": 30, "abilities": {"dexterity": 14, "intelligence": 17},
             "spellcasting": {"ability": "intelligence", "spellAttackBonus": 5,
                 "spells": {"cantrips": ["Ray of Frost"], "level1": ["Magic Missile"]},
                 "spellSlots": {"level1": {"current": 1, "max": 2}}},
             "equipment": [{"item_name": "Potion of Healing", "catalog_id": "itemdef:srd/potion-of-healing",
                            "nql_id": "item:potion:mira", "quantity": quantity}]}
    encounter = {"encounterId": "E", "combatState": {"revision": 1, "round": 1}, "creatures": [
        {"combatantId": "p", "name": "Mira", "type": "player", "faction": "party", "status": "alive",
         "currentHitPoints": 4, "maxHitPoints": 8, "armorClass": 12},
        {"combatantId": "g", "name": "Gorvek", "type": "enemy", "faction": "hostile", "status": "alive",
         "currentHitPoints": 27, "maxHitPoints": 27, "armorClass": 15}]}
    return encounter, {"Mira": sheet, "Gorvek": {"name": "Gorvek", "speed": 30}}


def cast():
    return {"actorId": "p", "stateVersion": 1, "mode": "adjudicated", "action": "cast",
            "ability": "Ray of Frost", "targetId": "g", "targets": [], "resources": [],
            "bonusAction": {"item": {"nqlId": "item:potion:mira"}, "targetId": "p"}}


def phase(encounter, characters, intent, face, damage=None):
    spell = r.player_spell_attack_entry(encounter, characters, intent)
    assert spell is not None
    record = r.open_player_spell_attack(encounter, characters, intent, spell)
    record["faces"]["attack"] = [face]
    entry = r.weapon_attack_sheet_entry(encounter, characters, record)
    hit, critical, *_ = r.player_weapon_attack_score(encounter, characters, record, entry)
    record.update(critical=critical, ready=True)
    if damage is not None:
        record["faces"]["damage"] = damage
    return record, entry, hit


def window(encounter, characters, intent, record=None):
    pending = {"baseRevision": 1, "round": 1, "turnId": "turn", "actorIds": ["p"]}
    if record:
        pending["weaponAttack"] = record
    return resolve_claimed_window(encounter, characters, pending,
                                  {"stateVersion": 1, "intents": [intent]}, r.DeterministicRollSource({}))


def test_p1_p3a_heal_before_cantrip_and_durable_replay():
    encounter, characters = world()
    intent = cast()
    record, _, hit = phase(encounter, characters, intent, 6)
    assert not hit
    result = window(encounter, characters, intent, record)
    event = result[0][0]
    bonus = event["bonusAction"]
    assert bonus["resources"][0]["before"] == 1 and bonus["resources"][0]["after"] == 0
    roll = bonus["rolls"][0]
    assert roll["faces"] == [1, 1] and roll["bonus"] == 2 and roll["engine_drawn"]
    assert bonus["outcome"]["targets"][0]["hpAfter"] == 8
    after, sheets = r.apply_resolution(encounter, characters, r.resolution_from_event(encounter, characters, event))
    assert sheets["Mira"]["hitPoints"] == 8 and sheets["Mira"]["equipment"][0]["quantity"] == 0
    assert sheets["Mira"]["equipment"][0]["nql_id"] == "item:potion:mira"
    assert len(sheets["Mira"]["equipment"]) == 1
    assert item_use.available(sheets["Mira"]) == []
    assert after["creatures"][1]["currentHitPoints"] == 27
    again, sheets2 = r.apply_resolution(after, sheets, r.resolution_from_event(after, sheets, event))
    assert sheets2 == sheets and again == after


def test_p2_no_stock_refuses_without_staging():
    encounter, characters = world(0)
    before = deepcopy((encounter, characters))
    with pytest.raises(CombatIntentError, match="Nothing was spent") as error:
        window(encounter, characters, cast())
    assert error.value.feedback["playerResourceRefusal"][0]["before"] == 0
    assert (encounter, characters) == before


def test_p3b_ally_heal_and_owner_spend():
    encounter, characters = world()
    ally = deepcopy(characters["Mira"])
    ally.update(name="Ally", hitPoints=2, equipment=[])
    characters["Ally"] = ally
    encounter["creatures"].append({"combatantId": "a", "name": "Ally", "type": "npc", "faction": "party",
                                  "currentHitPoints": 2, "maxHitPoints": 8, "status": "alive"})
    intent = cast()
    intent.update(action="dodge", ability="Dodge", targets=[])
    intent["bonusAction"]["targetId"] = "a"
    result = window(encounter, characters, intent)
    event = result[0][0]
    _, sheets = r.apply_resolution(encounter, characters, r.resolution_from_event(encounter, characters, event))
    assert sheets["Ally"]["hitPoints"] == 6 and sheets["Mira"]["hitPoints"] == 4
    assert sheets["Mira"]["equipment"][0]["quantity"] == 0


def test_planner_request_ends_with_the_potion_handover_sentence(monkeypatch):
    from types import SimpleNamespace
    from core.ai import combat_agent
    sent = []

    def capture(callsite, _call, **request):
        sent.append((callsite, request["messages"]))
        reply = {"stateVersion": 1, "intents": [{"actorId": "p"}]}
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(reply)))])

    monkeypatch.setattr(combat_agent, "capture_and_fanout", capture)
    encounter, characters = world()
    combat_agent.request_intent_batch(encounter, characters, {"actorIds": ["p"]}, "I give Kira my healing potion.")
    (callsite, messages), = sent
    sentence = ("Giving, feeding or pouring a healing potion from the actor's bonusActionItems to an ally at 0 HP "
                "within reach is this turn's bonusAction item with that ally as targetId. Do not ask the player "
                "how it is handed over.")
    assert callsite == "T096" and [m["role"] for m in messages] == ["system", "user"]
    assert messages[0]["content"].endswith("use empty arrays.\n" + sentence)
    assert messages[0]["content"].count(sentence) == 1 and sentence not in messages[1]["content"]


@pytest.mark.parametrize("maximum", [11, 4, 2])
def test_defend_and_give_potion_to_downed_companion(maximum):
    encounter, characters = world(quantity=2)
    target_id = "cmb-npc-scout-kira-1"
    ref = "item:buy:potion-of-healing:1"
    characters["Mira"]["equipment"][0]["nql_id"] = ref
    characters["Scout Kira"] = dict(characters["Mira"], name="Scout Kira", hitPoints=0,
                                    maxHitPoints=maximum, status="unconscious", equipment=[],
                                    condition="unconscious", condition_affected=["unconscious", "poisoned"])
    encounter["creatures"].append({"combatantId": target_id, "name": "Scout Kira", "type": "npc",
                                   "faction": "party", "currentHitPoints": 0, "maxHitPoints": maximum,
                                   "status": "unconscious", "conditions": ["unconscious", "poisoned"]})
    intent = {"actorId": "p", "stateVersion": 1, "mode": "adjudicated", "action": "defend",
              "ability": "Defend", "targets": [], "resources": [],
              "bonusAction": {"item": {"nqlId": ref}, "targetId": target_id}}
    events, after, sheets = window(encounter, characters, intent)
    event, = events
    bonus = event["bonusAction"]
    roll, = bonus["rolls"]
    hp = min(4, maximum)
    assert roll["requested"] == 4 and int(roll["actual"]) == hp
    assert bonus["resources"][0]["after"] == 1
    assert bonus["outcome"]["targets"] == [{"combatantId": target_id, "hpBefore": 0,
                                             "hpAfter": hp, "statusAfter": "alive"}]
    assert characters["Mira"]["equipment"][0]["quantity"] == 2
    assert characters["Scout Kira"]["hitPoints"] == 0
    replay, copies = encounter, characters
    for _ in range(2):
        resolution = r.resolution_from_event(replay, copies, json.loads(json.dumps(event)))
        replay, copies = r.apply_resolution(replay, copies, resolution)
        for state, party in ((after, sheets), (replay, copies)):
            assert party["Mira"]["equipment"][0]["quantity"] == 1
            assert party["Mira"]["hitPoints"] == 4
            kira = party["Scout Kira"]
            assert kira["hitPoints"] == hp and kira["status"] == "alive"
            assert kira["condition_affected"] == ["poisoned"] and kira["condition"] == "poisoned"
            row = state["creatures"][-1]
            assert row["currentHitPoints"] == hp and row["status"] == "alive"
            assert row["conditions"] == ["poisoned"]


@pytest.mark.parametrize("status", ["missing", "dead", "defeated", "unconscious"])
def test_p3c_invalid_target_no_mutation(status):
    encounter, characters = world()
    intent = cast()
    intent["bonusAction"]["targetId"] = "missing" if status == "missing" else "g"
    if status != "missing":
        encounter["creatures"][1].update(status=status, currentHitPoints=0)
    before = deepcopy((encounter, characters))
    with pytest.raises(CombatIntentError, match="present, living"):
        window(encounter, characters, intent)
    assert (encounter, characters) == before


@pytest.mark.parametrize("status", ["dead", "defeated"])
def test_downed_row_cannot_revive_a_dead_sheet(status):
    encounter, characters = world()
    encounter["creatures"][1].update(type="npc", faction="party", currentHitPoints=0, status="unconscious")
    characters["Gorvek"].update(hitPoints=0, status=status)
    intent = cast()
    intent["bonusAction"]["targetId"] = "g"
    before = deepcopy((encounter, characters))
    with pytest.raises(CombatIntentError, match="present, living"):
        window(encounter, characters, intent)
    assert (encounter, characters) == before


def test_p4_p7_second_bonus_and_name_reference_refused():
    encounter, characters = world()
    bonus = cast()["bonusAction"]
    assert "one Bonus Action" in bonus_action_problem(characters["Mira"], dict(bonus, featureName="Second Wind"), encounter=encounter)
    assert "never a name" in bonus_action_problem(characters["Mira"], dict(bonus, item="Potion of Healing"), encounter=encounter)


def test_p6_potion_and_leveled_spell_both_resolve():
    encounter, characters = world()
    intent = cast()
    intent.update(ability="Magic Missile", targets=[{"combatantId": "g", "hpDelta": -6}],
                  resources=[{"owner": "Mira", "kind": "spellSlot", "name": "level1", "delta": -1}])
    event = window(encounter, characters, intent)[0][0]
    after, sheets = r.apply_resolution(encounter, characters, r.resolution_from_event(encounter, characters, event))
    assert sheets["Mira"]["hitPoints"] == 8 and sheets["Mira"]["equipment"][0]["quantity"] == 0
    assert sheets["Mira"]["spellcasting"]["spellSlots"]["level1"]["current"] == 0
    assert after["creatures"][1]["currentHitPoints"] == 21


def test_r1_recorded_attack_miss_has_no_damage_or_rider():
    encounter, characters = world()
    intent = cast()
    record, entry, hit = phase(encounter, characters, intent, 6)
    assert r.player_weapon_attack_dice(record, entry) == (1, 20) and not hit
    result = r.resolve_player_spell_attack(encounter, characters, intent, record, "E-R1-turn-A1", r.DeterministicRollSource({}))
    assert not result["violations"] and not result["effectOps"]
    assert result["event"]["outcome"]["damage"] == 0
    assert result["event"]["outcome"]["spellAttack"]["engine"] is True


@pytest.mark.parametrize("model_name", ["Ray of Frost", "Frost slow"])
def test_r2_r4_rider_once_and_expires_in_ongoing_encounter(model_name):
    encounter, characters = world()
    intent = cast()
    intent["effects"] = [{"op": "add", "combatantId": "g", "applyOn": "hit",
                          "effect": {"name": model_name, "modifiers": [{"stat": "speed", "value": -20}]}}]
    record, entry, hit = phase(encounter, characters, intent, 15, 5)
    assert hit and len(intent["effects"]) == 1
    record["phase"] = "damage"
    assert r.player_weapon_attack_dice(record, entry) == (1, 8)
    result = r.resolve_player_spell_attack(encounter, characters, intent, record, "E-R1-turn-A1", r.DeterministicRollSource({}))
    assert not result["violations"]
    after, sheets = r.apply_resolution(encounter, characters, result)
    target = after["creatures"][1]
    assert target["currentHitPoints"] == 22 and len(target["activeEffects"]) == 1
    effect = target["activeEffects"][0]
    assert effect["modifiers"] == [{"stat": "speed", "value": -10}]
    assert effect["roundsRemaining"] == 1
    assert r._effective_combatant_sheet(after, sheets, target)["speed"] == 20
    assert not r.plan_effect_ticks(sheets, "end_of_round", after, created_in_round=1)
    ticks = r.plan_effect_ticks(sheets, "end_of_round", after, created_in_round=2)
    expired = r.apply_encounter_effect_ticks(after, ticks)
    assert expired["creatures"][1]["activeEffects"] == []
    assert expired["creatures"][1]["currentHitPoints"] == 22
    assert r._effective_combatant_sheet(expired, sheets, expired["creatures"][1])["speed"] == 30
    assert not r.plan_effect_ticks(sheets, "end_of_round", expired, created_in_round=3)


@pytest.mark.parametrize("face,critical,hit", [(20, True, True), (1, False, False)])
def test_r3_critical_and_natural_one(face, critical, hit):
    encounter, characters = world()
    record, entry, actual = phase(encounter, characters, cast(), face)
    assert actual == hit and record["critical"] == critical
    record["phase"] = "damage"
    assert r.player_weapon_attack_dice(record, entry) == (2 if critical else 1, 8)


def test_r5_excluded_and_g1_citations():
    unrecorded = srd_spell_attacks.load_spell_attacks()["_metadata"]["notRecorded"]
    assert set(unrecorded) == {"Acid Arrow", "Chromatic Orb", "Ice Knife", "Scorching Ray", "Sorcerous Burst", "Vampiric Touch"}
    for name in unrecorded:
        assert srd_spell_attacks.lookup(name)[0] == "unrecorded"
    entry = srd_spell_attacks.lookup("Ray of Frost")[1]
    assert entry["source"] == "SRD 5.2.1 p.157" and entry["_srd_attribution"]
    use = item_use.use_data(world()[1]["Mira"]["equipment"][0])
    assert use["source"] == "SRD 5.2.1 p.95" and use["_srd_attribution"]
    assert "reach_ft" not in use
    assert use["heal"] == {"count": 2, "sides": 4, "bonus": 2}


def test_r6_untyped_rider_duration_refused(tmp_path, monkeypatch):
    data = deepcopy(srd_spell_attacks.load_spell_attacks())
    del data["attacks"]["ray_of_frost"]["onHit"][0]["effect"]["roundsRemaining"]
    path = tmp_path / "attacks.json"
    path.write_text(json.dumps(data))
    monkeypatch.setattr(srd_spell_attacks, "ATTACKS_PATH", path)
    srd_spell_attacks.load_spell_attacks.cache_clear()
    with pytest.raises(srd_spell_attacks.SpellAttackDataError, match="typed round duration"):
        srd_spell_attacks.load_spell_attacks()
    srd_spell_attacks.load_spell_attacks.cache_clear()


def test_r3_cover_and_character_level_scaling():
    encounter, characters = world()
    assert phase(encounter, characters, cast(), 10)[2]
    encounter["creatures"][1]["armorClass"] = 17
    assert not phase(encounter, characters, cast(), 10)[2]
    for level, count in [(1, 1), (5, 2), (11, 3), (17, 4)]:
        characters["Mira"]["level"] = level
        entry = r.player_spell_attack_entry(encounter, characters, cast())
        assert entry["damageDice"] == "%dd8" % count


# potion1 (owner 2026-12-18): starting-kit potions in combat, and the
# out-of-combat useItem the engine rolls before the storyteller narrates.
POTION = "itemdef:srd/potion-of-healing"
# The typed-potion combat rows below hashed on b70b37f0 (before potion1).
TYPED_COMBAT_DIGEST = "9349132ac2d4a8c2635d7c465eabca497b0f0ef354cbe9d6eed5c676cced6203"


def typed_combat_digest():
    import hashlib
    out = []
    for variant in ("self", "ally", "missile"):
        encounter, characters = world()
        intent = cast()
        if variant == "ally":
            ally = deepcopy(characters["Mira"])
            ally.update(name="Ally", hitPoints=2, equipment=[])
            characters["Ally"] = ally
            encounter["creatures"].append({"combatantId": "a", "name": "Ally", "type": "npc", "faction": "party",
                                          "currentHitPoints": 2, "maxHitPoints": 8, "status": "alive"})
            intent.update(action="dodge", ability="Dodge", targets=[])
            intent["bonusAction"]["targetId"] = "a"
        if variant == "missile":
            intent.update(ability="Magic Missile", targets=[{"combatantId": "g", "hpDelta": -6}],
                          resources=[{"owner": "Mira", "kind": "spellSlot", "name": "level1", "delta": -1}])
        record = phase(encounter, characters, intent, 6)[0] if variant == "self" else None
        event = window(encounter, characters, intent, record)[0][0]
        after, sheets = r.apply_resolution(encounter, characters, r.resolution_from_event(encounter, characters, event))
        out.append([event, after, sheets, item_use.available(characters["Mira"])])
    return hashlib.sha256(json.dumps(out, sort_keys=True).encode()).hexdigest()


def test_potion1_typed_potion_combat_is_byte_identical():
    assert typed_combat_digest() == TYPED_COMBAT_DIGEST


def test_potion1_starting_kit_potion_heals_in_combat_and_keeps_its_link():
    encounter, characters = world()
    characters["Mira"]["equipment"] = [{"item_name": "Potion of Healing", "item_type": "consumable", "quantity": 1}]
    listed = item_use.available(characters["Mira"])
    assert [entry["item"] for entry in listed] == [{"catalog_id": POTION}]
    intent = cast()
    intent.update(action="dodge", ability="Dodge", targets=[])
    intent["bonusAction"] = {"item": listed[0]["item"], "targetId": "p"}
    event = window(encounter, characters, intent)[0][0]
    assert event["bonusAction"]["outcome"]["targets"][0]["hpAfter"] == 8
    _, sheets = r.apply_resolution(encounter, characters, r.resolution_from_event(encounter, characters, event))
    row = sheets["Mira"]["equipment"][0]
    assert sheets["Mira"]["hitPoints"] == 8 and row["quantity"] == 0 and row["catalog_id"] == POTION


@pytest.mark.parametrize("row,linked", [
    ({"item_name": "Potion of Healing"}, POTION),
    ({"item_name": " potion of healing "}, POTION),
    ({"item_name": "Potion of Healing (red)"}, None),
    ({"item_name": "Healing Potion", "description": "Potion of Healing"}, None),
    ({"item_name": "Potion of Greater Healing"}, "itemdef:srd/potion-of-greater-healing"),
    ({"item_name": "Potion of Supreme Healing"}, "itemdef:srd/potion-of-supreme-healing"),
    ({"item_name": "Potion of Greatest Healing"}, None),
    ({"item_name": "Antitoxin"}, None),
    ({"item_name": "Potion of Healing", "catalog_id": "itemdef:srd/antitoxin"}, None),
])
def test_potion1_catalog_link_is_an_exact_key_lookup(row, linked):
    assert item_use.catalog_link(row) == linked


def test_potion1_starting_kit_potion_typed_at_creation():
    from core.nql import startup_rows
    hero = {"equipment": [{"item_name": "Potion of Healing", "item_type": "consumable", "quantity": 2},
                          {"item_name": "Rations", "item_type": "consumable", "quantity": 3}]}
    notes, _ = startup_rows.type_catalog_rows(hero)
    assert hero["equipment"][0]["catalog_id"] == POTION and "catalog_id" not in hero["equipment"][1]
    assert "Potion of Healing: " + POTION in notes


def hero(name="Sable", hp=5, quantity=1, **extra):
    sheet = {"name": name, "hitPoints": hp, "maxHitPoints": 20, "status": "alive" if hp else "unconscious",
             "condition": "none" if hp else "unconscious", "condition_affected": [] if hp else ["unconscious"],
             "equipment": [{"item_name": "Potion of Healing", "item_type": "consumable", "quantity": quantity}]}
    sheet.update(extra)
    return sheet


def test_potion1_score_rolls_caps_spends_and_links():
    from core.managers import item_use_runtime as u
    first = u.score_sheets(hero(), hero(), "Potion of Healing", (1, 2))
    again = u.score_sheets(hero(), hero(), "potion of healing", (1, 2))
    assert first["result"] == again["result"]
    result = first["result"]
    assert result["rolled"] == 4 and result["regained"] == 4 and result["hitPointsAfter"] == 9
    assert result["left"] == 0 and result["dice"] == "2d4+2"
    row = first["target"]["equipment"][0]
    assert row["quantity"] == 0 and row["catalog_id"] == POTION and first["target"]["hitPoints"] == 9
    full = u.score_sheets(hero(hp=20), hero(hp=20), "Potion of Healing", (1, 2))
    assert full["result"]["regained"] == 0 and full["result"]["left"] == 0 and full["target"]["hitPoints"] == 20


def test_potion1_score_downed_ally_and_refusals():
    from core.managers import item_use_runtime as u
    given = u.score_sheets(hero(), hero("Kira", hp=0, equipment=[]), "Potion of Healing", (1, 2))
    target = given["target"]
    assert target["hitPoints"] == 4 and target["status"] == "alive" and "unconscious" not in target["condition_affected"]
    assert given["owner"]["hitPoints"] == 5 and given["owner"]["equipment"][0]["quantity"] == 0
    down = hero(hp=0)
    assert u.score_sheets(down, down, "Potion of Healing")["code"] == u.OWNER_DOWN
    assert u.score_sheets(hero(quantity=0), hero(quantity=0), "Potion of Healing")["code"] == u.NONE_LEFT
    assert u.score_sheets(hero(), hero(), "Healing Potion")["code"] == u.NO_ROW
    odd = hero(equipment=[{"item_name": "Witch-hazel Poultice", "item_type": "consumable", "quantity": 1}])
    refused = u.score_sheets(odd, odd, "Witch-hazel Poultice")
    assert refused["code"] == u.NO_USE and refused["reason"] == ("Witch-hazel Poultice has no heal dice shown and the "
                                                                 "useItem set none")


def test_potion1_apply_use_writes_once_and_replays(tmp_path, monkeypatch):
    from core.managers import item_use_runtime as u
    paths = {"sable": tmp_path / "sable.json", "kira": tmp_path / "kira.json"}
    paths["sable"].write_text(json.dumps(hero()))
    paths["kira"].write_text(json.dumps(hero("Kira", hp=0, equipment=[])))
    monkeypatch.setattr(u, "_resolve", lambda name: str(paths[name.lower()]))
    scored = u.score("Sable", "Kira", "Potion of Healing", (1, 2))["result"]
    done = u.apply_use("Sable", "Kira", "Potion of Healing", scored, "dm:turn:0:useItem")
    assert done["success"] and done["result"]["hitPointsAfter"] == 4
    assert "Kira, given it by Sable, used one Potion of Healing" in done["message"]
    again = u.apply_use("Sable", "Kira", "Potion of Healing", scored, "dm:turn:0:useItem")
    assert again["success"] and again["result"] == done["result"]
    owner, target = (json.loads(paths[n].read_text()) for n in ("sable", "kira"))
    assert owner["equipment"][0]["quantity"] == 0 and owner["equipment"][0]["catalog_id"] == POTION
    assert owner["hitPoints"] == 5 and target["hitPoints"] == 4 and target["status"] == "alive"
    assert [len(s["itemUses"]) for s in (owner, target)] == [1, 1]
    refused = u.apply_use("Sable", "Sable", "Potion of Healing", None, "dm:turn:1:useItem")
    assert not refused["success"] and "no Potion of Healing left" in refused["error"]


def test_each_reply_of_a_turn_may_have_its_own_potion(tmp_path, monkeypatch):
    """A turn may have several replies, and both may begin with a potion: one number, two deeds."""
    from core.managers import item_use_runtime as u
    cordial = {"item_name": "Rye Cordial", "item_type": "consumable", "quantity": 1, "effect": "heals 2d4"}
    paths = {name: tmp_path / (name + ".json") for name in ("sable", "bram", "kira")}
    monkeypatch.setattr(u, "_resolve", lambda name: str(paths[name.lower()]))
    number = "dm:turn:0:useItem"
    for sheet in (hero(equipment=[dict(hero()["equipment"][0], quantity=3), cordial]), hero("Bram"), hero("Kira", hp=0, equipment=[])):
        paths[sheet["name"].lower()].write_text(json.dumps(sheet))

    def use(owner, target, item, seed, heal=None):
        scored = u.score(owner, target, item, seed, heal)
        assert scored["ok"], scored
        return u.apply_use(owner, target, item, scored["result"], number, heal)

    read = lambda name: json.loads(paths[name].read_text())  # noqa: E731
    first = use("Sable", "Kira", "Potion of Healing", (1, 2))
    other = use("Sable", "Kira", "Rye Cordial", (3, 4), "2d4")
    third = use("Sable", "Sable", "Potion of Healing", (5, 6))
    given = use("Bram", "Kira", "Potion of Healing", (7, 8))
    gained = [done["result"]["rolled"] for done in (first, other, given)]
    assert read("kira")["hitPoints"] == sum(gained) and [r["quantity"] for r in read("sable")["equipment"]] == [1, 0]
    assert [r["request"] for r in read("sable")["itemUses"]] == [number, number + "#2", number + "#3"]
    assert [r["message"] for r in read("kira")["itemUses"]] == [first["message"], other["message"], given["message"]]
    # Each of them sent again changes nothing.
    before = {name: read(name) for name in paths}
    for args, done in ((("Sable", "Kira", "Potion of Healing"), first), (("Sable", "Kira", "Rye Cordial"), other),
                       (("Sable", "Sable", "Healing Potion"), third), (("Bram", "Kira", "Potion of Healing"), given)):
        assert u.apply_use(*args, done["result"], number)["message"] == done["message"]
    assert u.apply_use("Sable", "Kira", "Potion of Healing", None, number)["message"] == first["message"]  # not scored
    assert {name: read(name) for name in paths} == before


def test_a_friend_may_drink_their_own_potion_after_a_gift(tmp_path, monkeypatch):
    """Sable gives Kira a potion; in the next reply Kira drinks her own. Her sheet has the receipt of the gift."""
    from core.managers import item_use_runtime as u
    paths = {name: tmp_path / (name + ".json") for name in ("sable", "bram", "kira")}
    monkeypatch.setattr(u, "_resolve", lambda name: str(paths[name.lower()]) if name else None)
    read = lambda name: json.loads(paths[name].read_text())  # noqa: E731
    left = lambda name: read(name)["equipment"][0]["quantity"]  # noqa: E731
    number = "dm:turn:0:useItem"

    def begin():
        for name in paths:
            paths[name].write_text(json.dumps(hero(name.title(), maxHitPoints=60)))
        return left("kira")

    def use(owner, seed):
        scored = u.score(owner, "Kira", "Potion of Healing", seed)
        assert scored["ok"], scored
        return u.apply_use(owner, "Kira", "Potion of Healing", scored["result"], number)

    for givers in (("Sable", "Kira", "Bram"), ("Kira", "Sable", "Bram")):
        had = begin()
        done = [use(who, (n, 7)) for n, who in enumerate(givers, 1)]
        assert all(d["success"] for d in done) and [left(name) for name in paths] == [had - 1] * 3
        assert read("kira")["hitPoints"] == 5 + sum(d["result"]["rolled"] for d in done)
        assert [r["owner"] for r in read("kira")["itemUses"]] == list(givers)
        # Each of them sent again changes nothing.
        before = {name: read(name) for name in paths}
        for who, d in zip(givers, done):
            assert u.apply_use(who, "Kira", "Potion of Healing", d["result"], number)["message"] == d["message"]
        assert {name: read(name) for name in paths} == before
    # The gift was taken from Sable's pack, and the healing not written: it is made good once, also after Kira's own.
    for own_first in (False, True):
        had = begin()
        if own_first:
            use("Kira", (3, 7))
        write, now = u._write, read("kira")
        with monkeypatch.context() as torn:
            torn.setattr(u, "_write", lambda path, sheet: "torn" if path == str(paths["kira"]) else write(path, sheet))
            assert not use("Sable", (1, 7))["success"]
        assert left("sable") == had - 1 and read("kira") == now
        gift = read("sable")["itemUses"][-1]
        for _ in range(2):
            assert u.apply_use("Sable", "Kira", "Potion of Healing", gift["result"], number)["success"]
            assert read("kira")["hitPoints"] == now["hitPoints"] + gift["result"]["rolled"] and left("sable") == had - 1


def item_check(monkeypatch, outcomes):
    """main._item_use_check, read from main.py's source (main is not imported)."""
    import ast
    import types
    from core.managers import item_use_runtime as u
    source = Path(__file__).resolve().parents[1].joinpath("main.py").read_text(encoding="utf-8")
    node = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "_item_use_check")
    env = {"json": json, "info": lambda *a, **k: None,
           "action_handler": types.SimpleNamespace(ACTION_USE_ITEM="useItem")}
    exec(compile(ast.Module(body=[node], type_ignores=[]), "main.py", "exec"), env)
    calls = []
    monkeypatch.setattr(u, "score", lambda *args, **kw: calls.append((args, kw)) or outcomes.pop(0))
    return env["_item_use_check"], calls


def use(item="Potion of Healing"):
    return {"action": "useItem", "parameters": {"characterName": "Sable", "targetName": "Sable", "itemName": item}}


def test_potion1_check_scores_once_then_passes(monkeypatch):
    result = {"item": "Potion of Healing", "regained": 6, "rolled": 6, "dice": "2d4+2", "diceSource": "catalog",
              "hitPointsBefore": 5, "hitPointsAfter": 11, "maxHitPoints": 20, "left": 0, "seed": [1, 2]}
    check, calls = item_check(monkeypatch, [{"ok": True, "result": result}])
    scores = {}
    draft = [use(), {"action": "updateTime", "parameters": {"timeEstimate": 1}}]
    note, changed = check(draft, scores, False)
    assert changed and "regained 6 hit points (now 11 of 20)" in note
    assert note.endswith("Keep that useItem action and say in the narration that Sable regains 6 hit points.")
    redraft = [use()]
    redraft[0]["parameters"]["engineResult"] = {"regained": 99}
    note, changed = check(redraft, scores, False)
    assert note is None and changed and redraft[0]["parameters"]["engineResult"] == result
    assert len(calls) == 1


def test_potion1_unknown_item_costs_one_draft_at_most(monkeypatch):
    refusal = {"ok": False, "code": "no_use", "reason": "Odd Draught has no healing dice of its own and the "
               "useItem set none"}
    check, calls = item_check(monkeypatch, [dict(refusal), dict(refusal)])
    scores = {}
    note, _ = check([use("Odd Draught")], scores, False)
    assert "set heal to the dice you judge it gives (NdM or NdM+K, N 1 to 10, M one of 4, 6, 8, 10, 12, " \
           "K 0 to 20)" in note and "never ask the player for a number" in note
    redraft = [use("Odd Draught"), {"action": "updateTime", "parameters": {"timeEstimate": 1}}]
    note, changed = check(redraft, scores, False)
    assert note is None and changed and [a["action"] for a in redraft] == ["updateTime"]
    last = [use("Odd Draught")]
    note, changed = check(last, {}, True)
    assert note is None and changed and last == []
    assert len(calls) == 2


# heal-items1: the SRD tiers, module-authored heal, storyteller dice (trial).
TIERS = {"itemdef:srd/potion-of-greater-healing": (4, 4, 4), "itemdef:srd/potion-of-superior-healing": (8, 4, 8),
         "itemdef:srd/potion-of-supreme-healing": (10, 4, 20)}


def test_heal_items1_srd_tiers_have_typed_dice_and_attribution():
    from core.nql import item_catalog
    for catalog_id, (count, sides, bonus) in TIERS.items():
        found = item_catalog.entry(catalog_id)
        assert found["use"]["heal"] == {"count": count, "sides": sides, "bonus": bonus}
        assert found["use"]["activation"] == "bonus_action" and found["consumable"] is True
        assert found["use"]["_srd_attribution"] == "Portions derived from SRD 5.2.1, CC BY 4.0"
        assert "price" not in found and found["rarity"]
    sheet = hero(equipment=[{"item_name": "Potion of Superior Healing", "quantity": 1}])
    assert [e["item"] for e in item_use.available(sheet)] == [{"catalog_id": "itemdef:srd/potion-of-superior-healing"}]


@pytest.mark.parametrize("text,dice", [
    ("1d8", {"count": 1, "sides": 8, "bonus": 0}), ("2d4+2", {"count": 2, "sides": 4, "bonus": 2}),
    ("10d12+20", {"count": 10, "sides": 12, "bonus": 20}), ("11d4", None), ("0d4", None), ("2d5", None),
    ("2d20", None), ("2d4+21", None), ("2d4-1", None), ("d8", None), ("2d4 + 2", None), (" 2d4", None),
    ("2D4", None), (3, None), (None, None), ({"count": 2, "sides": 4, "bonus": 2}, None),
])
def test_heal_items1_storyteller_dice_bounds(text, dice):
    from core.nql import item_catalog
    assert item_catalog.parse_dice(text) == dice


def module_doc(**heal):
    item = {"itemKey": "tonic", "name": "Marsh Tonic", "description": "", "kind": "consumable", "magical": False,
            "consumable": True, "equipment": None}
    item.update(heal)
    return {"format": "neq-module-items", "version": 1, "namespace": "testmod", "items": [item]}


def test_heal_items1_module_heal_is_typed_and_bounded():
    from core.nql import item_catalog
    from core.validation.module_items import flat_item_definition
    ok = item_catalog._module_entries(module_doc(heal={"count": 2, "sides": 6, "bonus": 1}), "x", None)
    assert ok[0] == "ok" and ok[2][0]["use"] == {"activation": "bonus_action", "source": "module",
                                                  "heal": {"count": 2, "sides": 6, "bonus": 1}}
    assert "use" not in item_catalog._module_entries(module_doc(heal=None), "x", None)[2][0]
    for bad in ({"count": 12, "sides": 6, "bonus": 1}, {"count": 2, "sides": 6}, {"count": "2", "sides": 6, "bonus": 1}):
        assert item_catalog._module_entries(module_doc(heal=bad), "x", None)[2] == []
    assert item_catalog._module_entries(module_doc(heal={"count": 1, "sides": 4, "bonus": 0}, kind="miscellaneous",
                                                   consumable=False), "x", None)[2] == []
    assert flat_item_definition(module_doc(heal={"count": 2, "sides": 6, "bonus": 1})["items"][0])
    assert flat_item_definition(module_doc(heal=None)["items"][0])
    assert not flat_item_definition(module_doc(heal={"count": 2, "sides": 6, "bonus": "1"})["items"][0])


def test_heal_items1_creator_schema_offers_nullable_heal():
    from core.generators.module_generator import location_loot_schema
    definition = location_loot_schema()["itemDefinitions"]["items"]
    assert "heal" in definition["required"] and definition["properties"]["heal"]["type"] == ["object", "null"]


SHIPPED = {"itemdef:module/keep_of_doom/potion_of_greater_healing": (4, 4, 4),
           "itemdef:module/keep_of_doom/antique_silver_flask": (2, 4, 2),
           "itemdef:module/thornwood_watch/harts_tears_vial": (4, 4, 4)}


def test_heal_items1_shipped_items_and_old_world_copy(tmp_path, monkeypatch):
    from core.nql import item_catalog
    for catalog_id, (count, sides, bonus) in SHIPPED.items():
        assert item_catalog.entry(catalog_id)["use"]["heal"] == {"count": count, "sides": sides, "bonus": bonus}
    install = Path(item_catalog._INSTALL_ROOT) / "modules" / "Keep_of_Doom" / "module_items.json"
    old = json.loads(install.read_text(encoding="utf-8"))
    for item in old["items"]:
        item.pop("heal", None)
    (tmp_path / "modules" / "Keep_of_Doom").mkdir(parents=True)
    (tmp_path / "modules" / "Keep_of_Doom" / "module_items.json").write_text(json.dumps(old))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(item_catalog, "_MODULE_FILES", {})
    monkeypatch.setattr(item_catalog, "_BRIDGE_FILES", {})
    flask = item_catalog.entry("itemdef:module/keep_of_doom/antique_silver_flask")
    assert flask["use"]["heal"] == {"count": 2, "sides": 4, "bonus": 2} and flask["name"] == "Antique silver flask"
    assert not item_catalog.entry("itemdef:module/keep_of_doom/elens_journal").get("use")
    assert list((tmp_path / "modules" / "Keep_of_Doom").iterdir()) == [
        tmp_path / "modules" / "Keep_of_Doom" / "module_items.json"]


def test_heal_items1_module_item_scores_with_its_authored_dice():
    from core.managers import item_use_runtime as u
    row = {"item_name": "Vial of Hart's tears", "catalog_id": "itemdef:module/thornwood_watch/harts_tears_vial",
           "quantity": 2}
    sheet = hero(hp=3, equipment=[row])
    scored = u.score_sheets(sheet, sheet, "Vial of Hart's tears", (1, 2), heal="1d4")
    result = scored["result"]
    assert result["dice"] == "4d4+4" and result["diceSource"] == "module" and result["left"] == 1
    assert result["regained"] == result["rolled"] and scored["target"]["hitPoints"] == 3 + result["rolled"]
    assert "heal" not in scored["target"]["equipment"][0]
    assert [e["item"] for e in item_use.available(sheet)] == [{"catalog_id": row["catalog_id"]}]


def test_heal_items1_storyteller_dice_roll_spend_and_stay_on_the_item():
    from core.managers import item_use_runtime as u
    sheet = hero(hp=9, equipment=[{"item_name": "Witch-hazel Poultice", "item_type": "consumable", "quantity": 2}])
    bad = u.score_sheets(sheet, sheet, "Witch-hazel Poultice", (1, 2), heal="12d4")
    assert bad["code"] == u.NO_USE and "'12d4' are not NdM or NdM+K" in bad["reason"] and "hit points" not in bad["reason"]
    first = u.score_sheets(sheet, sheet, "Witch-hazel Poultice", (1, 2), heal="1d8+1")
    result = first["result"]
    assert result["dice"] == "1d8+1" and result["diceSource"] == "storyteller" and result["left"] == 1
    kept = first["owner"]["equipment"][0]
    assert kept["heal"] == {"count": 1, "sides": 8, "bonus": 1} and first["owner"]["hitPoints"] == 9 + result["rolled"]
    again = u.score_sheets(first["owner"], first["owner"], "Witch-hazel Poultice", (3, 4), heal="10d12+20")
    assert again["result"]["dice"] == "1d8+1" and again["result"]["diceSource"] == "storyteller"
    full = hero(hp=20, equipment=[{"item_name": "Witch-hazel Poultice", "consumable": True, "quantity": 1}])
    last = u.score_sheets(full, full, "Witch-hazel Poultice", (1, 2), heal="1d8+1")
    spent = last["result"]
    assert spent["regained"] == 0 and spent["left"] == 0 and spent["hitPointsAfter"] == 20
    # heal-items2: the last one spent leaves no set dice; a restock is judged fresh.
    assert "heal" not in last["owner"]["equipment"][0]
    potion = u.score_sheets(hero(), hero(), "Potion of Healing", (1, 2), heal="10d12+20")["result"]
    assert potion["dice"] == "2d4+2" and potion["diceSource"] == "catalog"


def test_heal_items1_check_asks_for_dice_then_scores_them(monkeypatch):
    refusal = {"ok": False, "code": "no_use", "reason": "Witch-hazel Poultice has no heal dice shown and the useItem "
               "set none"}
    result = {"item": "Witch-hazel Poultice", "regained": 5, "rolled": 5, "dice": "1d8+1", "diceSource": "storyteller",
              "hitPointsBefore": 9, "hitPointsAfter": 14, "maxHitPoints": 20, "left": 1, "seed": [1, 2]}
    check, calls = item_check(monkeypatch, [dict(refusal), {"ok": True, "result": result}])
    scores = {}
    note, _ = check([use("Witch-hazel Poultice")], scores, False)
    assert note.startswith("Witch-hazel Poultice has no heal dice shown") and "set heal to the dice" in note
    redraft = [use("Witch-hazel Poultice")]
    redraft[0]["parameters"]["heal"] = "1d8+1"
    note, changed = check(redraft, scores, False)
    assert changed and "regained 5 hit points (now 14 of 20)" in note
    assert redraft[0]["parameters"]["heal"] == "1d8+1" and redraft[0]["parameters"]["engineResult"] == result
    final = [use("Witch-hazel Poultice")]
    note, changed = check(final, scores, False)
    assert note is None and final[0]["parameters"]["heal"] == "1d8+1"
    assert [c[1]["heal"] for c in calls] == [None, "1d8+1"]


def test_heal_items1_authored_dice_drop_a_storyteller_heal(monkeypatch):
    result = {"item": "Potion of Healing", "regained": 6, "rolled": 6, "dice": "2d4+2", "diceSource": "catalog",
              "hitPointsBefore": 5, "hitPointsAfter": 11, "maxHitPoints": 20, "left": 0, "seed": [1, 2]}
    check, _ = item_check(monkeypatch, [{"ok": True, "result": result}])
    draft = [use()]
    draft[0]["parameters"]["heal"] = "10d12+20"
    check(draft, {}, False)
    assert "heal" not in draft[0]["parameters"]


def test_heal_items2_sheet_views_show_typed_heal_dice():
    from core.ai.character_sheet_compressor import format_flatlist
    from core.validation.compact_evidence import item_line
    rows = [{"item_name": "Potion of Greater Healing", "quantity": 2},
            {"item_name": "Antique silver flask", "quantity": 1,
             "catalog_id": "itemdef:module/keep_of_doom/antique_silver_flask"},
            {"item_name": "Witch-hazel Poultice", "item_type": "consumable", "quantity": 1,
             "heal": {"count": 1, "sides": 8, "bonus": 1}},
            {"item_name": "Rope, hempen (50 feet)", "quantity": 1},
            {"item_name": "Odd Draught", "item_type": "consumable", "quantity": 1,
             "heal": {"count": 40, "sides": 8, "bonus": 1}}]
    flat = format_flatlist(hero(equipment=rows))
    equip = next(line for line in flat.splitlines() if line.startswith("EQUIP="))
    assert "Potion of Greater Healing x2 [heal 4d4+4]" in equip and "Antique silver flask [heal 2d4+2]" in equip
    assert "Witch-hazel Poultice [heal 1d8+1]" in equip and equip.count("[heal") == 3
    assert [item_use.heal_text(r) for r in rows] == ["4d4+4", "2d4+2", "1d8+1", None, None]
    assert "heal=2d4+2" in item_line(rows[1]) and "heal=" not in item_line(rows[3])


def test_the_reviewer_reads_what_is_in_a_pack():
    """A rope in an explorer's pack is on the sheet; no other plain thing is described."""
    from core.validation.compact_evidence import LEGEND, item_line
    row = {"item_name": "Explorer's Pack", "item_type": "equipment", "item_subtype": "other", "quantity": 1,
           "catalog_id": "itemdef:srd/explorers-pack", "description": "Backpack, Rope and Waterskin."}
    assert item_line(row).endswith(": Backpack, Rope and Waterskin.") and "items, and for packs. SLOTS" in LEGEND
    for other in ("itemdef:srd/backpack", "itemdef:module/keep_of_doom/smugglers-pack", None):
        assert "Backpack, Rope" not in item_line({**row, "catalog_id": other})


def test_heal_items2_set_dice_need_a_typed_consumable_with_some_left():
    from core.managers import item_use_runtime as u
    from core.nql import item_catalog
    sword = {"item_name": "Greatsword", "item_type": "weapon", "quantity": 1, "equipped": True}
    sheet = hero(equipment=[sword])
    refused = u.score_sheets(sheet, sheet, "Greatsword", (1, 2), heal="10d12+20")
    assert refused["code"] == u.NOT_CONSUMABLE and "(catalog kind weapon)" in refused["reason"]
    # A stored-dice weapon row (from the heal-items1 trial) is not a use and not a bonus action.
    stored = dict(sword, nql_id="item:sword", heal={"count": 10, "sides": 12, "bonus": 20})
    assert item_use.use_data(stored) is None and item_use.available(hero(equipment=[stored])) == []
    assert item_use.heal_text(stored) is None
    # A spent consumable row with dice left over from an old save is judged fresh.
    spent = {"item_name": "Witch-hazel Poultice", "item_type": "consumable", "quantity": 0,
             "heal": {"count": 1, "sides": 8, "bonus": 1}}
    assert item_use.use_data(spent) is None
    # A stored-dice consumable with an nql_id is a combat bonus action (intended: the same item, same dice).
    tonic = dict(spent, quantity=1, nql_id="item:tonic")
    assert item_use.available(hero(equipment=[tonic]))[0]["use"]["source"] == "storyteller"
    for catalog_id in TIERS:
        assert "p.236" in item_catalog.entry(catalog_id)["use"]["source"]
        assert item_catalog.entry(catalog_id)["source"]["page"] == 236


@pytest.mark.parametrize("row,why", [
    ({"item_name": "Greatsword", "item_type": "consumable", "consumable": True}, "catalog kind weapon"),
    ({"item_name": "Relic Blade", "item_type": "consumable", "consumable": True, "damage": "1d8 slashing"}, "damage"),
    ({"item_name": "Ward Plate", "item_type": "consumable", "consumable": True, "ac_base": 14}, "ac_base"),
    ({"item_name": "Odd Cleaver", "item_type": "consumable", "consumable": True}, "attack entry"),
    ({"item_name": "Shield", "item_type": "consumable"}, "catalog kind armor"),
])
def test_heal_items3_retyped_weapon_or_armour_takes_no_set_dice(row, why):
    from core.managers import item_use_runtime as u
    row = dict(row, quantity=1)
    sheet = hero(equipment=[row], attacksAndSpellcasting=[{"name": "Odd Cleaver", "damageDice": "1d12"}])
    refused = u.score_sheets(sheet, sheet, row["item_name"], (1, 2), heal="10d12+20")
    assert refused["code"] == u.NOT_CONSUMABLE and "(%s)" % why in refused["reason"]
    assert item_use.arms_data(row, sheet) == why
    if why != "attack entry":
        stored = dict(row, nql_id="item:x", heal={"count": 10, "sides": 12, "bonus": 20})
        assert item_use.use_data(stored) is None and item_use.available(hero(equipment=[stored])) == []
    poultice = {"item_name": "Witch-hazel Poultice", "item_type": "consumable", "quantity": 1}
    assert item_use.arms_data(poultice, sheet) is None
    assert u.score_sheets(hero(equipment=[poultice]), hero(equipment=[poultice]), "Witch-hazel Poultice", (1, 2),
                          heal="1d4")["ok"]


POULTICE = {"item_name": "Witch-hazel Poultice", "item_type": "consumable", "quantity": 0,
            "description": "A herbal poultice."}


def test_spent_item1_spent_rows_leave_the_views_and_charged_rows_stay():
    from core.ai.character_sheet_compressor import format_flatlist
    wand = {"item_name": "Wand of Sparks", "quantity": 0, "charges": {"current": 0, "max": 3}}
    rows = [dict(POULTICE), wand, {"item_name": "Rope, hempen (50 feet)"},
            {"item_name": "Torch", "quantity": 2}, "Old Note"]
    assert [item_use.held(r) for r in rows] == [False, True, True, True, True]
    assert item_use.held(dict(POULTICE, quantity=-1)) is False and item_use.held(dict(POULTICE, quantity=1))
    equip = next(line for line in format_flatlist(hero(equipment=rows[:4])).splitlines() if line.startswith("EQUIP="))
    assert "Witch-hazel" not in equip and "Wand of Sparks" in equip and "Torch x2" in equip


def test_spent_item1_player_panel_leaves_out_a_spent_row_and_keeps_the_saved_sheet():
    import ast
    source = Path(__file__).resolve().parents[1].joinpath("web", "web_interface.py").read_text(encoding="utf-8")
    node = next(n for n in ast.parse(source).body
                if isinstance(n, ast.FunctionDef) and n.name == "_effective_character_for_ui")
    env = {}
    exec(compile(ast.Module(body=[node], type_ignores=[]), "web_interface.py", "exec"), env)
    # An old save that already holds a spent row is hidden, never rewritten.
    saved = hero(equipment=[dict(POULTICE), {"item_name": "Torch", "item_type": "gear", "quantity": 2}])
    before = deepcopy(saved)
    shown = env["_effective_character_for_ui"](saved)
    assert [r["item_name"] for r in shown["equipment"]] == ["Torch"] and saved == before


def test_spent_item1_use_item_and_combat_spends_keep_the_row_without_set_dice():
    from core.ai.character_sheet_compressor import format_flatlist
    from core.managers import item_use_runtime as u
    sheet = hero(hp=9, equipment=[dict(POULTICE, quantity=1)])
    spent = u.score_sheets(sheet, sheet, "Witch-hazel Poultice", (1, 2), heal="1d4")["owner"]
    assert spent["equipment"][0]["quantity"] == 0 and "heal" not in spent["equipment"][0]
    assert "Witch-hazel" not in format_flatlist(spent)
    encounter, characters = world()
    characters["Mira"]["equipment"][0] = {"item_name": "Witch-hazel Poultice", "item_type": "consumable",
                                          "nql_id": "item:potion:mira", "quantity": 1,
                                          "heal": {"count": 1, "sides": 4, "bonus": 0}}
    event = window(encounter, characters, cast())[0][0]
    _, sheets = r.apply_resolution(encounter, characters, r.resolution_from_event(encounter, characters, event))
    row = sheets["Mira"]["equipment"][0]
    assert row["quantity"] == 0 and row["nql_id"] == "item:potion:mira" and "heal" not in row


@pytest.mark.parametrize("change", [{"quantity": 1}, {"quantityDelta": 1}])
def test_spent_item1_restocking_a_spent_row_is_a_fresh_item(change):
    from updates.update_character_info import prepare_character_delta
    # The equipment path only: the sheet schema without its required list, so this
    # short sheet is not judged on fields it leaves out.
    root = Path(__file__).resolve().parents[1]
    schema = json.loads(root.joinpath("schemas", "char_schema.json").read_text(encoding="utf-8"))
    schema.pop("required", None)
    sheet = hero(hp=20, equipment=[{"item_name": "Torch", "item_type": "miscellaneous", "quantity": 1,
                                    "description": "A torch."},
                                   dict(POULTICE, heal={"count": 1, "sides": 4, "bonus": 0})])
    entry = dict({"item_name": "Witch-hazel Poultice"}, **change)
    _, data, checks = prepare_character_delta(deepcopy(sheet), {"equipment": [entry]}, "player", schema, "Sable",
                                              model_authored=True)
    assert checks["error_message"] is None
    row = next(e for e in data["equipment"] if e["item_name"] == "Witch-hazel Poultice")
    assert row["quantity"] == 1 and "heal" not in row
    # Any other equipment change still clears a spent row (#1197).
    _, cleared, checks = prepare_character_delta(deepcopy(sheet), {"equipment": [{"item_name": "Torch",
                                                 "quantityDelta": 1}]}, "player", schema, "Sable", model_authored=True)
    assert checks["error_message"] is None
    assert [(e["item_name"], e["quantity"]) for e in cleared["equipment"]] == [("Torch", 2)]


def test_spent_item1_n2_bought_and_given_items_restock_the_spent_row(tmp_path, monkeypatch):
    from core.managers import item_acquisition
    from core.managers import item_use_runtime as u
    from core.nql import genesis, item_catalog, transfer

    def holder(name, quantity, **extra):
        return dict({"name": name, "hitPoints": 5, "maxHitPoints": 20, "equipment": [
            {"item_name": "Potion of Healing", "item_type": "consumable", "catalog_id": POTION,
             "quantity": quantity}]}, **extra)
    # transferItem: the arriving potion folds into the receiver's spent row.
    given = transfer.transact(holder("Kira", 1), holder("Sable", 0), "Potion of Healing", 1)
    assert given.ok and [(e["item_name"], e["quantity"]) for e in given.receiver["equipment"]] == [
        ("Potion of Healing", 1)]
    # Typed loot and purchases share _stack_row: a magical consumable's one spent
    # row is restocked and the matching held row tops up.
    flask = item_catalog.entry("itemdef:module/keep_of_doom/antique_silver_flask")
    for entry in (item_catalog.entry(POTION), flask):
        spent = {"name": "Sable", "equipment": [{"item_name": entry["name"], "catalog_id": entry["id"],
                                                 "quantity": 0}]}
        genesis.assign_ids(spent)
        assert item_acquisition._stack_row(spent, entry, None) is spent["equipment"][0]
        spent["equipment"][0]["quantity"] = 1
        assert item_acquisition._stack_row(spent, entry, None) is spent["equipment"][0]
    # A purchase through the real engine: one row, and it can be drunk by name.
    monkeypatch.chdir(tmp_path)
    (tmp_path / "characters").mkdir()
    (tmp_path / "characters" / "sable.json").write_text(json.dumps(holder(
        "Sable", 0, currency={"gold": 100, "silver": 0, "copper": 0})))
    (tmp_path / "party_tracker.json").write_text(json.dumps({"module": "Keep_of_Doom", "partyMembers": ["Sable"],
                                                             "partyNPCs": [], "worldConditions": {}}))
    assert item_acquisition.execute_acquisition("Sable", "Potion of Healing", 1)["success"]
    bought = json.loads((tmp_path / "characters" / "sable.json").read_text())
    assert [(e["item_name"], e["quantity"]) for e in bought["equipment"]] == [("Potion of Healing", 1)]
    assert u.score_sheets(bought, bought, "Potion of Healing", (1, 2))["ok"]


def test_spent_item2_old_save_spent_row_beside_a_held_one_resolves_to_the_held_row(tmp_path, monkeypatch):
    from core.managers import item_acquisition
    from core.managers import item_use_runtime as u
    spent = {"item_name": "Potion of Healing", "item_type": "consumable", "catalog_id": POTION, "quantity": 0,
             "nql_id": "item:potion:old"}
    bought = dict(spent, quantity=1, nql_id="item:potion:new")
    # useItem by name: the spent row of the same name does not count.
    sheet = hero(equipment=[dict(spent), dict(bought)])
    scored = u.score_sheets(sheet, sheet, "Potion of Healing", (1, 2))
    assert scored["ok"] and [r["quantity"] for r in scored["owner"]["equipment"]] == [0, 0]
    assert scored["owner"]["equipment"][1]["nql_id"] == "item:potion:new"
    # By id (the combat bonus action and the use check): the same rule.
    assert item_use.resolve_row(sheet, {"catalog_id": POTION})[1]["nql_id"] == "item:potion:new"
    assert item_use.resolve_row(hero(equipment=[dict(bought), dict(bought, nql_id="x")]), {"catalog_id": POTION}) is None
    assert item_use.resolve_row(hero(equipment=[dict(spent), dict(spent, nql_id="x")]), {"catalog_id": POTION}) is None
    encounter, characters = world()
    characters["Mira"]["equipment"] = [dict(spent, nql_id="item:potion:mira-old"),
                                       dict(bought, nql_id="item:potion:mira")]
    intent = cast()
    intent["bonusAction"]["item"] = {"catalog_id": POTION}
    event = window(encounter, characters, intent)[0][0]
    _, sheets = r.apply_resolution(encounter, characters, r.resolution_from_event(encounter, characters, event))
    assert [e["quantity"] for e in sheets["Mira"]["equipment"]] == [0, 0] and sheets["Mira"]["hitPoints"] == 8
    # A malformed row below 0 is spent: a purchase takes a new row (the engine
    # world leaves the malformed row out, #1490) and the name resolves to it.
    monkeypatch.chdir(tmp_path)
    (tmp_path / "characters").mkdir()
    (tmp_path / "characters" / "sable.json").write_text(json.dumps(hero(
        equipment=[dict(spent, quantity=-1)], currency={"gold": 100, "silver": 0, "copper": 0})))
    (tmp_path / "party_tracker.json").write_text(json.dumps({"module": "Keep_of_Doom", "partyMembers": ["Sable"],
                                                             "partyNPCs": [], "worldConditions": {}}))
    assert item_acquisition.execute_acquisition("Sable", "Potion of Healing", 1)["success"]
    after = json.loads((tmp_path / "characters" / "sable.json").read_text())
    assert [e["quantity"] for e in after["equipment"]] == [-1, 1]
    assert u.score_sheets(after, after, "Potion of Healing", (1, 2))["ok"]


@pytest.mark.parametrize("change", [{"quantity": 1}, {"quantityDelta": 1}])
def test_spent_item2_a_row_below_zero_restocks_as_spent(change):
    from updates.update_character_info import prepare_character_delta
    schema = json.loads(Path(__file__).resolve().parents[1].joinpath("schemas", "char_schema.json").read_text(
        encoding="utf-8"))
    schema.pop("required", None)
    sheet = hero(hp=20, equipment=[dict(POULTICE, quantity=-1)])
    entry = dict({"item_name": "Witch-hazel Poultice"}, **change)
    _, data, checks = prepare_character_delta(deepcopy(sheet), {"equipment": [entry]}, "player", schema, "Sable",
                                              model_authored=True)
    assert checks["error_message"] is None
    assert [(e["item_name"], e["quantity"]) for e in data["equipment"]] == [("Witch-hazel Poultice", 1)]


def test_catalog_consumable_top_up_and_legacy_stacks(tmp_path, monkeypatch):
    from core.managers import item_acquisition as buy, item_use_runtime as use
    from core.nql import item_catalog

    monkeypatch.chdir(tmp_path)
    path = tmp_path / "characters" / "sable.json"
    path.parent.mkdir()
    path.write_text(json.dumps(hero(equipment=[], currency={"gold": 150, "silver": 0, "copper": 0})))
    (tmp_path / "party_tracker.json").write_text(json.dumps({"module": "Keep_of_Doom", "partyMembers": ["Sable"],
                                                             "partyNPCs": [], "worldConditions": {}}))
    for n in (1, 2):
        assert buy.execute_acquisition("Sable", "Potion of Healing", 1)["success"]
        sheet = json.loads(path.read_text())
        assert [r["quantity"] for r in sheet["equipment"]] == [n]
        row = sheet["equipment"][0]
        if n == 1:
            first_id = row["nql_id"]
        assert row["nql_id"] == first_id
    assert use.score_sheets(sheet, sheet, row["item_name"], (1, 2))["owner"]["equipment"][0]["quantity"] == 1
    entry = item_catalog.entry(POTION)
    old = dict(row, nql_id="item:potion:old", quantity=1)
    sheet["equipment"].append(old)
    assert buy._stack_row(sheet, entry, None) is row
    assert buy._stack_row(hero(equipment=[dict(old, quantity=0), row]), entry, None) is row
    result = use.score_sheets(sheet, sheet, row["item_name"], (1, 2))
    assert [r["quantity"] for r in result["owner"]["equipment"]] == [1, 1]
    for change in [dict(charges={"current": 1}), dict(equipped=True), dict(heal={"sides": 8}),
                   dict(item_subtype="oil"), dict(effects=["other"])]:
        other = dict(old, **change)
        assert buy._stack_row(hero(equipment=[other]), entry, None) is None
        pair = hero(equipment=[row, other])
        assert use.score_sheets(pair, pair, row["item_name"])["code"] == use.NO_ROW


@pytest.mark.parametrize("reverse", [False, True])
def test_held_sheet_delta_and_hand_over(tmp_path, monkeypatch, reverse):
    from core.combat.handover import stage_hand_over, HandOverRefused
    from updates.update_character_info import prepare_character_delta

    monkeypatch.chdir(tmp_path)
    encounter, characters = world()
    actor = encounter["creatures"][0]
    encounter["creatures"].append(dict(actor, combatantId="s", name="Sable", type="npc"))
    characters["Sable"] = hero(equipment=[])
    sheet = characters["Mira"] = hero("Mira", equipment=characters["Mira"]["equipment"])
    row = sheet["equipment"][0]
    row.update(quantity=2, item_type="consumable", description="Potion.")
    spent = dict(row, nql_id="item:potion:old", quantity=0)
    sheet["equipment"].insert(int(reverse), spent)
    schema = json.loads((Path(__file__).resolve().parents[1] / "schemas/char_schema.json").read_text())
    schema.pop("required", None)
    change = {"equipment": [{"item_name": "potion of healing", "quantityDelta": -1}]}
    _, after, checks = prepare_character_delta(deepcopy(sheet), change, "player", schema, "Mira", model_authored=True)
    assert checks["error_message"] is None
    assert [(r["nql_id"], r["quantity"]) for r in after["equipment"] if r["quantity"]] == [(row["nql_id"], 1)]
    hand = {"item": {"catalog_id": POTION}, "toId": "s"}
    _, moved = stage_hand_over(encounter, characters, actor, hand, "test", set(characters))
    assert sum(r["quantity"] for r in moved["Mira"]["equipment"]) == 1
    assert moved["Sable"]["equipment"][0]["quantity"] == 1
    spent.update(quantity=1, heal={"sides": 8})
    with pytest.raises(HandOverRefused):
        stage_hand_over(encounter, characters, actor, hand, "test", set(characters))


@pytest.mark.parametrize("counts", [(1, 1), (1, 2), (2, 1)])
def test_separate_catalog_rows_receipt_totals(tmp_path, monkeypatch, counts):
    from core.managers import item_acquisition as buy, item_use_runtime as use
    from core.validation.compact_evidence import compact_sheet

    monkeypatch.chdir(tmp_path)
    path = tmp_path / "characters" / "sable.json"
    path.parent.mkdir()
    path.write_text(json.dumps(hero(equipment=[], currency={"gold": 200, "silver": 0, "copper": 0})))
    (tmp_path / "party_tracker.json").write_text(json.dumps({"module": "Keep_of_Doom", "partyMembers": ["Sable"],
                                                             "partyNPCs": [], "worldConditions": {}}))
    name = "Potion of Healing"
    # Reproduce the old purchase policy. Both grants and their ids come from the engine.
    with monkeypatch.context() as old:
        old.setattr(buy, "_stack_row", lambda *args: None)
        for i, quantity in enumerate(counts):
            assert buy.execute_acquisition("Sable", name, quantity, request_id=f"old:{i}")["success"]
    original = path.read_bytes()
    sheet = json.loads(original)
    ids = [r["nql_id"] for r in sheet["equipment"]]
    assert len(set(ids)) == 2
    assert [a["item"] for a in item_use.available(sheet)] == [{"nqlId": i} for i in ids]
    assert item_use.resolve_row(sheet, {"catalog_id": POTION}) is None
    monkeypatch.setattr(use, "_resolve", lambda who: str(path))
    left = sum(counts) - 1
    scored = use.score("Sable", "Sable", name, (1, 2))["result"]
    assert scored["left"] == left
    done = use.apply_use("Sable", "Sable", name, scored, "drink")
    after = json.loads(path.read_bytes())
    assert [r["nql_id"] for r in after["equipment"]] == ids
    assert [r["quantity"] for r in after["equipment"]] == [counts[0] - 1, counts[1]]
    receipt = after["itemUses"][-1]
    assert receipt["result"]["left"] == left and receipt["message"] == done["message"]
    assert done["message"].endswith(f"Sable has {left} left.")
    assert use.apply_use("Sable", "Sable", name, request_id="again")["result"]["left"] == left - 1

    path.write_bytes(original)
    grant = buy.execute_acquisition("Sable", name, 1, request_id="third")
    after = json.loads(path.read_bytes())
    assert [r["nql_id"] for r in after["equipment"]] == ids
    assert [r["quantity"] for r in after["equipment"]] == [counts[0] + 1, counts[1]]
    assert f"(now {sum(counts) + 1})" in grant["message"]
    assert "ACQUIRED=" + grant["message"] in compact_sheet(after).splitlines()


NO_COINS = {"gold": 0, "silver": 0, "copper": 0}


@pytest.fixture
def looting(tmp_path, monkeypatch):
    """Sable in Keep of Doom, in a room whose loot is ``room``."""
    from types import SimpleNamespace
    import main  # noqa: F401  before the patch below: what it loads copies current_location_data, and would keep the stand-in
    from core.managers import current_location, item_acquisition as buy

    monkeypatch.chdir(tmp_path)
    items = Path("modules/Keep_of_Doom/module_items.json")
    items.parent.mkdir(parents=True)
    items.write_bytes((Path(__file__).resolve().parents[1] / items).read_bytes())
    path = tmp_path / "characters" / "sable.json"
    path.parent.mkdir()
    path.write_text(json.dumps(hero(equipment=[], currency={"gold": 17, "silver": 0, "copper": 0})))
    party = {"module": "Keep_of_Doom", "partyMembers": ["Sable"], "partyNPCs": [],
             "worldConditions": {"currentLocationId": "G01"}}
    Path("party_tracker.json").write_text(json.dumps(party))
    room = {"locationId": "G01", "lootItems": []}
    game = SimpleNamespace(buy=buy, party=party, room=room, read=lambda: json.loads(path.read_text()))
    monkeypatch.setattr(current_location, "current_location_data", lambda *a, **k: game.room)
    game.take = lambda catalog_id, name="", quantity=1, price=NO_COINS, request="r": buy.execute_acquisition(
        "Sable", name, quantity, price, request, party, "consumable", catalog_id=catalog_id)
    game.check = lambda catalog_id, name="", quantity=1, price=NO_COINS: buy.catalog_check(
        name, quantity, price, "consumable", catalog_id=catalog_id, party=party, wait=lambda: None)
    return game


@pytest.mark.parametrize("catalog_id", ["itemdef:srd/potion_of_healing", POTION])
def test_a_standard_item_named_by_its_id_is_taken_as_that_item(looting, catalog_id):
    """Seat 37: a gift written with an underscore was sent back, came again without its type, and was given twice."""
    assert "error" not in looting.check(catalog_id)
    done = looting.take(catalog_id)
    assert done["success"] and done["catalog_id"] == POTION
    by_id, = looting.read()["acquisitions"]
    assert "source" not in by_id  # no room's loot is counted by it
    assert looting.take(catalog_id)["replay"] and len(looting.read()["equipment"]) == 1
    assert looting.take(None, "Potion of Healing", request="by name")["success"]
    by_name = looting.read()["acquisitions"][1]
    assert set(by_id) == set(by_name) and by_id["catalogId"] == by_name["catalogId"] == POTION
    assert by_id["message"] == "Sable acquired 1 Potion of Healing (paid nothing; purse now 17 gold 0 silver 0 copper)"


def test_each_reply_of_a_turn_may_take_its_own_thing(looting):
    """A reply takes a potion, its next action is refused, and the corrected reply begins with the dagger: the number
    is the potion's, and the dagger must not vanish behind the potion's receipt."""
    game, number = looting, "dm:turn:0:acquireItem"
    path = Path("characters/sable.json")
    held = lambda: {r["item_name"]: r["quantity"] for r in game.read()["equipment"]}  # noqa: E731
    take = lambda name, quantity=1: game.buy.execute_acquisition("Sable", name, quantity, NO_COINS, number, game.party)  # noqa: E731
    potion, saved = take("Potion of Healing"), path.read_bytes()
    dagger = take("Dagger")
    assert dagger["success"] and "acquired 1 Dagger" in dagger["message"] and "replay" not in dagger
    assert held() == {"Potion of Healing": 1, "Dagger": 1}
    more = take("Potion of Healing", 2)  # as many again would be a repeat; this is another take
    assert "replay" not in more and held() == {"Potion of Healing": 3, "Dagger": 1}
    assert [r["request"] for r in game.read()["acquisitions"]] == [number, number + "#2", number + "#3"]
    # A reply that is sent again gives nothing twice, whichever of them it was.
    for name, quantity, done in (("Potion of Healing", 1, potion), ("Dagger", 1, dagger), ("Potion of Healing", 2, more)):
        again = take(name, quantity)
        assert again["replay"] and done["message"].startswith(again["message"])
    assert held() == {"Potion of Healing": 3, "Dagger": 1}
    # After a load the sheet's own receipts tell: the potion is there, the dagger is not.
    path.write_bytes(saved)
    assert take("Potion of Healing")["replay"] and "replay" not in take("Dagger") and take("Dagger")["replay"]
    assert held() == {"Potion of Healing": 1, "Dagger": 1}


def test_each_reply_of_a_turn_may_spend_its_own_charge(looting):
    from core.managers import item_charges

    game, number = looting, "dm:turn:0:expendCharges"
    game.party["worldConditions"].update(year=1492, month="Springmonth", day=1, time="09:00:00")
    for name in ("Wand of Magic Missiles", "Wand of Web"):
        assert game.buy.execute_acquisition("Sable", name, 1, NO_COINS, name, game.party)["success"]
    spend = lambda name, charges=1: item_charges.execute_expend("Sable", name, charges, number, game.party)  # noqa: E731
    left = lambda: [r["charges"]["current"] for r in game.read()["equipment"]]  # noqa: E731
    assert left() == [7, 7]
    deeds = [("Wand of Magic Missiles", 1), ("Wand of Web", 1), ("Wand of Magic Missiles", 2)]
    done = [spend(*deed) for deed in deeds]
    assert left() == [4, 6] and all(d["success"] and "replay" not in d for d in done)
    assert [spend(*deed)["message"] for deed in deeds] == [d["message"] for d in done] and left() == [4, 6]


@pytest.mark.parametrize("catalog_id", ["itemdef:srd/Potion_of_Healing", "itemdef:srd/potion of healing",
                                        "itemdef:srd/potion_healing", "potion_of_healing", "Potion of Healing",
                                        "itemdef:module/keep_of_doom/potion_of_healing"])
def test_nothing_but_the_underscore_is_read_into_an_id(looting, catalog_id):
    for result in (looting.check(catalog_id), looting.take(catalog_id)):
        assert result["error"] == f"{json.dumps(catalog_id)} is not a module item here"
        assert result["code"] == "unresolved" and result["listing"] == []
    assert looting.read()["equipment"] == []


def test_a_standard_id_never_takes_what_the_room_lists_or_guesses_a_price(looting):
    greater = "itemdef:srd/potion_of_greater_healing"
    assert "error" not in looting.check(greater)
    by_name = looting.check(None, "Torch", price=None)
    assert by_name["cost"] > 0  # by name no price means the list price; by id it means free, so neither is assumed
    assert looting.check("itemdef:srd/torch", price=None)["code"] == "unresolved"
    assert looting.check("itemdef:srd/torch", price="free")["code"] == "unresolved"
    assert "error" in looting.check(greater, name="Potion of Greater Healing")
    looting.room["lootItems"] = [{"itemKey": "potion_of_greater_healing", "quantity": 1}]
    refused = looting.take(greater)
    assert not refused["success"] and [e["name"] for e in refused["listing"]] == ["Potion of Greater Healing"]
    looting.room["lootItems"] = [{"itemKey": "no such key", "quantity": 1}]  # the list did not all resolve
    assert "error" in looting.check(greater)
    looting.room = None  # the room could not be read
    assert "error" in looting.check(greater)
    assert looting.read()["equipment"] == []


def test_a_standard_id_keeps_the_rules_of_its_item(looting):
    from core.nql import item_catalog

    refused = looting.check("itemdef:srd/arrows")
    assert "lots of 20" in refused["error"] and refused["listing"] == []
    assert looting.take("itemdef:srd/arrows", quantity=20)["success"]
    assert looting.read()["ammunition"][0]["quantity"] == 20
    assert looting.take("itemdef:srd/torch", price={"gold": 99}, request="dear")["code"] == "cannot_pay"
    for entry_id, entry in item_catalog.entries().items():
        assert item_catalog.standard_entry(entry_id) is item_catalog.standard_entry(entry_id.replace("-", "_")) is entry


def test_the_draft_gives_a_standard_item_its_name_before_the_review(looting):
    """In an adventure nobody ships: a smith pays with a potion, and the chest in the forge holds his own hammer."""
    import main
    item = {"itemKey": "guild_hammer", "name": "Guild hammer", "description": "The hammer of the third forge.",
            "kind": "miscellaneous", "magical": False, "consumable": False, "equipment": None}
    items = Path("modules/The_Three_Cold_Forges/module_items.json")
    items.parent.mkdir()
    items.write_text(json.dumps({"format": "neq-module-items", "version": 1, "namespace": "the_three_cold_forges",
                                 "items": [item]}))
    looting.party["module"] = "The_Three_Cold_Forges"
    looting.room["lootItems"] = [{"itemKey": "guild_hammer", "quantity": 1}]
    hammer = "itemdef:module/the_three_cold_forges/guild_hammer"

    def draft(*takes):
        names = []
        actions = [{"action": "acquireItem", "parameters": {"characterName": "Sable", **take}} for take in takes]
        return main._acquire_catalog_refusal(actions, looting.party, lambda: None, names), names, [
            action["parameters"] for action in actions]

    gift = {"catalogId": "itemdef:srd/potion_of_healing", "quantity": 1, "kind": "equipment", "price": NO_COINS}
    listed = {"catalogId": hammer, "quantity": 1}
    refusal, names, (potion, taken) = draft(gift, listed)
    assert refusal is None and names == ["Potion of Healing"]
    assert potion == {"characterName": "Sable", "itemName": "Potion of Healing", "quantity": 1, "kind": "consumable",
                      "price": NO_COINS}
    assert taken == {"characterName": "Sable", **listed}  # the room's own item keeps its id
    # Bought by its new name it is the same purchase as by its id.
    assert looting.take(None, potion["itemName"], price=potion["price"])["catalog_id"] == POTION
    by_name = {"itemName": "Potion of Healing", "quantity": 1, "kind": "consumable", "price": NO_COINS}
    assert draft(by_name) == (None, [], [{"characterName": "Sable", **by_name}])
    # An id that is neither the room's nor a standard item's stays as it is and is refused, as before.
    for wrong in ("itemdef:srd/potion_healing", "itemdef:module/the_three_cold_forges/bellows", "Guild hammer"):
        refusal, names, (kept,) = draft(dict(gift, catalogId=wrong))
        assert refusal[0] == "acquireItem %s: %s is not a module item here" % ((json.dumps(wrong),) * 2)
        assert names == [] and kept["catalogId"] == wrong and "itemName" not in kept
    # So does a standard id with no price: free by its id, the list price by its name.
    unpriced = {"catalogId": POTION, "quantity": 1}
    assert draft(unpriced)[0][2] == {"code": "unresolved"} and draft(unpriced)[2] == [{"characterName": "Sable", **unpriced}]


def test_receipt_excludes_spent_incompatible_and_repeated_ids():
    from core.nql import acquisition, item_catalog

    row = dict(hero()["equipment"][0], nql_id="item:a", catalog_id=POTION)
    second = dict(row, quantity=2, nql_id="item:b")
    sheet = hero(equipment=[row, second, dict(second), dict(row, quantity=0, nql_id="item:c"),
                            dict(row, equipped=True, nql_id="item:d"), dict(row, charges={}, nql_id="item:e"),
                            dict(row, nql_id="item:f", heal={"sides": 8}), dict(row, nql_id="item:g", catalog_id="x")])
    assert acquisition.stock_total(sheet, row, item_catalog.entry(POTION)) == 3


def ambush(others=2, enemies=3, **state):
    """Enemies who act before the hero: the hero, companions with 9, 12, ... hit points, and maces."""
    names = ["Mira"] + ["Kira", "Gareth", "Aldren"][:others]
    party = [{"combatantId": name, "name": name, "type": "npc" if i else "player", "faction": "party",
              "status": "alive", "currentHitPoints": 6 + 3 * i, "maxHitPoints": 20, "armorClass": 12}
             for i, name in enumerate(names)]
    foes = [{"combatantId": "foe%d" % i, "name": "Bandit %d" % i, "type": "enemy", "faction": "hostile",
             "status": "alive", "currentHitPoints": 11, "maxHitPoints": 11, "armorClass": 12}
            for i in range(enemies)]
    order = [row["combatantId"] for row in foes + party]
    encounter = {"encounterId": "E", "creatures": party + foes, "combatState": dict(
        {"revision": 1, "round": 1, "initiativeOrder": order, "actedThisRound": [], "turnCursor": 0}, **state)}
    sheets = {row["name"]: {"name": row["name"], "hitPoints": row["currentHitPoints"], "maxHitPoints": 20,
                            "armorClass": 12} for row in party}
    sheets.update({row["name"]: {"name": row["name"], "actions": [
        {"name": "Mace", "attackBonus": 4, "damageDice": "1d6", "damageBonus": 0, "damageType": "bludgeoning",
         "type": "melee"}]} for row in foes})
    return encounter, sheets


def swings(encounter, sheets, actors, face=2, **more):
    """Who each enemy really attacks when all of them declare the hero."""
    state = encounter["combatState"]
    pending = {"baseRevision": 1, "round": state["round"], "turnId": "t", "actorIds": actors}
    batch = {"stateVersion": 1, "intents": [dict(
        {"actorId": actor, "mode": "known", "action": "attack", "ability": "Mace", "targetId": "Mira",
         "abilityRow": {"combatantId": actor, "family": "actions", "index": 0}}, **more) for actor in actors]}
    events = resolve_claimed_window(encounter, sheets, pending, batch,
                                    r.DeterministicRollSource({"d20": [face] * 9, "d6": [1] * 9}))[0]
    for event in events:
        struck = [target["combatantId"] for target in event["outcome"].get("targets") or []]
        assert struck == ([event["intent"]["targetId"]] if event["intent"]["action"] == "attack" else [])
    return [event["intent"].get("targetId", event["intent"]["action"]) for event in events], events


@pytest.mark.parametrize("face", [2, 15])
def test_only_one_enemy_attacks_the_hero_before_the_first_own_turn(face):
    encounter, sheets = ambush(enemies=5)
    targets, events = swings(encounter, sheets, ["foe%d" % i for i in range(5)], face,
                             description="The bandit swings at Mira.")
    # the least attacked companion, then the one with more hit points left
    assert targets == ["Mira", "Gareth", "Kira", "Gareth", "Kira"]
    assert events[0]["intent"]["description"] == "The bandit swings at Mira."
    assert "normalizations" not in events[0]
    for event, target in zip(events[1:], targets[1:]):
        assert "description" not in event["intent"]
        assert event["normalizations"] == [{
            "kind": "heroFirstTurnTarget", "actorId": event["actorId"], "fromTargetId": "Mira",
            "action": "retarget", "toTargetId": target}]


def test_an_attack_from_an_earlier_window_counts():
    encounter, sheets = ambush(actedThisRound=["foe0"], turnCursor=1, roundEvents={"1": [
        {"actorId": "foe0", "action": "attack", "targets": [{"combatantId": "Mira"}]},
        {"actorId": "Kira", "action": "attack", "targets": [{"combatantId": "Gareth"}]}]})
    assert swings(encounter, sheets, ["foe1", "foe2"])[0] == ["Gareth", "Kira"]


@pytest.mark.parametrize("others", [0, 2])
def test_with_nobody_else_standing_the_other_enemies_hold_back(others):
    encounter, sheets = ambush(others=others)
    for row in encounter["creatures"][1:1 + others]:
        row.update(currentHitPoints=0, status="unconscious")
    targets, events = swings(encounter, sheets, ["foe0", "foe1", "foe2"], 15, description="It swings at Mira.")
    assert targets == ["Mira", "defend", "defend"]
    for event in events[1:]:
        assert event["intent"]["description"] == "The combatant takes a defensive stance." and not event["rolls"]
        assert event["normalizations"] == [{"kind": "heroFirstTurnTarget", "actorId": event["actorId"],
                                            "fromTargetId": "Mira", "action": "defend"}]


def test_an_unusable_attack_still_goes_back_to_the_planner():
    encounter, sheets = ambush(others=0, actedThisRound=["foe0"], turnCursor=1, roundEvents={"1": [
        {"actorId": "foe0", "action": "attack", "targets": [{"combatantId": "Mira"}]}]})
    with pytest.raises(CombatIntentError):
        swings(encounter, sheets, ["foe1"], ability="Fang", abilityRow=None)


def test_enemy_targets_stay_as_declared_outside_the_ambush():
    three = ["foe0", "foe1", "foe2"]
    encounter, sheets = ambush(enemies=1)
    assert swings(encounter, sheets, ["foe0"], attacks=2)[0] == ["Mira"]  # one enemy, both blows
    encounter, sheets = ambush(round=2)
    assert swings(encounter, sheets, three)[0] == ["Mira"] * 3
    encounter, sheets = ambush(actedThisRound=["Mira"])
    assert swings(encounter, sheets, three)[0] == ["Mira"] * 3  # the hero has acted
    encounter, sheets = ambush(initiativeOrder=["Mira", "foe0", "foe1", "foe2", "Kira", "Gareth"])
    assert swings(encounter, sheets, three)[0] == ["Mira"] * 3  # the hero's turn has just passed


@pytest.fixture
def casting(tmp_path, monkeypatch):
    """The player's cast through the real turn code; only the planner's answers are scripted."""
    from core.managers import combat_orchestrator as co

    monkeypatch.chdir(tmp_path)
    encounter, sheets = world()
    sheets["Mira"]["spellcasting"]["spells"] = {
        "cantrips": ["Eldritch Blast", "Poison Spray", "Chill Touch", "Sorcerous Burst"], "level2": ["Scorching Ray"], "level1": ["Charm Person"],
        "level5": ["Animate Objects"]}
    sheets["Mira"]["spellcasting"]["spellSlots"]["level5"] = {"current": 1, "max": 1}
    encounter["combatState"] = {"pipelineMode": "agentic"}
    for row, initiative in zip(encounter["creatures"], (15, 8)):
        row.update(initiative=initiative)
    path = tmp_path / "fight.json"
    path.write_text(json.dumps(encounter))

    def play(line, *answers, level=1):
        sheets["Mira"]["level"] = level
        corrections = []

        def scripted(encounter, characters, pending, player_input, **kwargs):
            corrections.append(kwargs["correction"])
            answer = {"actorId": "p", "mode": "adjudicated", "action": "cast", "ability": "Eldritch Blast",
                      "targetId": "g", "targets": [], "resources": [], **answers[len(corrections) - 1]}
            return {"stateVersion": encounter["combatState"]["revision"],
                    "intents": [answer, {"actorId": "g", "mode": "known", "action": "defend"}]}

        try:
            co.execute_agentic_turn(str(path), ["p", "g"], {}, sheets, line, intent_provider=scripted,
                                    narrator=lambda *a, **k: {"narration": "Told.", "coveredEventIds": [e["eventId"] for e in a[1]]})
            told = "turn played"
        except co.CombatTurnPaused as pause:
            told = pause.player_message
        pending = json.loads(path.read_text())["combatState"].get("pendingTurn") or {}
        return told or pending["weaponAttack"]["prompt"], corrections, pending

    return play


@pytest.mark.parametrize("level,name,dice", [
    (1, "Eldritch Blast", (1, 10)), (4, "Eldritch Blast", (1, 10)), (5, "Eldritch Blast", None),
    (None, "Eldritch Blast", None), (1, "Poison Spray", (1, 12)), (5, "Poison Spray", (2, 12)), (17, "Poison Spray", (4, 12))])
def test_code_rolls_eldritch_blast_as_one_beam_and_poison_spray(level, name, dice):
    encounter, characters = world()
    characters["Mira"].update(level=level)
    characters["Mira"]["spellcasting"]["spells"]["cantrips"] = [name]
    intent = dict(cast(), ability=name)
    if dice is None:
        assert r.player_spell_attack_entry(encounter, characters, intent) is None
        return
    record, entry, hit = phase(encounter, characters, intent, 15, 5)
    record["phase"] = "damage"
    assert hit and r.player_weapon_attack_dice(record, entry) == dice


def test_the_planner_text_names_only_the_spells_it_named_before():
    from core.ai import combat_agent

    named = {row["name"] for row in srd_spell_attacks.load_spell_attacks()["attacks"].values()
             if row["name"] in combat_agent._spell_attack_prompt()}
    assert named == {"Fire Bolt", "Guiding Bolt", "Ray of Frost", "Spiritual Weapon"}


@pytest.mark.parametrize("ask", [None, {"kind": "roll", "phase": "attack", "die": "1d20", "spellName": "Eldritch Blast",
                                        "prompt": "Roll."}])
def test_an_eldritch_blast_answer_opens_the_d20_at_once(casting, ask):
    told, corrections, pending = casting("I cast Eldritch Blast.", {"requiresPlayerInput": ask})
    assert corrections == [None] and told.endswith("Eldritch Blast attack on Gorvek: 1d20")
    assert pending["weaponAttack"]["phase"] == "attack" and not pending["weaponAttack"].get("ready")


D20_FIRST = ("Mira's attack on Gorvek states no outcome. No attack roll has been made yet: ask for the d20 first. "
             "From the player's rolls, give targets [{combatantId, hpDelta}] (hpDelta 0 on a miss), or set "
             "requiresPlayerInput for the roll it still needs (the damage dice after a hit).")


@pytest.mark.parametrize("name,level", [("Eldritch Blast", 5), ("Sorcerous Burst", 1)])
@pytest.mark.parametrize("effects", [[], [{"op": "add", "combatantId": "g", "effect": {
    "name": "Hex", "description": "Cursed by Mira.", "concentration": True}}]])
def test_an_attack_spell_without_its_d20_goes_back_once_then_code_asks(casting, name, level, effects):
    empty = {"ability": name, "effects": effects}
    told, corrections, pending = casting("I cast it.", empty, empty, level=level)
    assert [c and (c["error"], c["details"]) for c in corrections] == [None, (D20_FIRST, {"retryable": True})]
    assert told == "Roll 1d20 for your %s attack, or I can roll it for you." % name
    ask = pending["playerExchanges"][-1]
    assert (ask["requestedRoll"], ask["requestedPhase"]) == ("1d20", "attack") and not pending.get("weaponAttack")
    # The answered d20 is never asked for again: the older check for its outcome takes over, once.
    told, corrections, _ = casting("15", empty, empty, level=level)
    assert told == "turn played" and not any(c and "No attack roll" in c["error"] for c in corrections)
    assert effects or "attack roll is answered" in corrections[1]["error"]


@pytest.mark.parametrize("answer", [
    {"ability": "Animate Objects"}, {"ability": "Charm Person"},
    {"targets": [{"combatantId": "g", "hpDelta": 0}]}, {"targetId": "p"}])
def test_other_casts_are_not_asked_for_a_d20(casting, answer):
    told, corrections, _ = casting("I cast it.", answer, level=5)
    assert told == "turn played" and corrections == [None]


def test_from_level_5_the_planner_still_asks_for_the_dice_of_more_beams(casting):
    ask = {"kind": "roll", "phase": "damage", "die": "3d10", "spellName": "Eldritch Blast", "prompt": "Roll 3d10."}
    from core.ai.srd_roll_contracts import audit_spell_roll_request

    assert casting("I cast it.", {"requiresPlayerInput": ask}, level=11)[:2] == ("Roll 3d10.", [None])
    status = [audit_spell_roll_request({"ability": "Eldritch Blast", "requiresPlayerInput": ask}, {"level": level})["status"]
              for level in (4, 5)]
    assert status == ["rules_drift_reject", "rules_drift_unchecked_ambiguous"]


@pytest.mark.parametrize("controlled", ["player", "npc"])
def test_only_the_players_cast_waits_for_a_d20(controlled):
    from core.managers import combat_orchestrator as co

    encounter, _ = world()
    encounter["creatures"][0]["type"] = controlled
    batch = {"intents": [dict(cast(), ability="Chill Touch")]}
    assert co._spell_rolls_due(batch, encounter, {}, None, ()) == ({"p": "correct"} if controlled == "player" else {})


def test_a_cast_that_cannot_be_paid_is_refused_before_any_d20(casting):
    spend = [{"owner": "Mira", "kind": "spellSlot", "name": "level2", "delta": -1}]
    told, corrections, _ = casting("I cast it.", {"ability": "Scorching Ray", "resources": spend},
                                   {"requiresPlayerInput": {"kind": "choice", "prompt": "What instead?"}}, level=5)
    assert told == "What instead?" and "level2" in corrections[1]["error"] and "d20" not in corrections[1]["error"]


def test_unreadable_roll_contracts_never_stop_a_cast(casting, monkeypatch, tmp_path):
    from core.ai import srd_roll_contracts

    monkeypatch.setattr(srd_roll_contracts, "CONTRACT_PATH", tmp_path / "gone.json")
    srd_roll_contracts.load_spell_roll_contracts.cache_clear()
    srd_spell_attacks.load_spell_attacks.cache_clear()
    try:
        told, corrections, _ = casting("I cast Eldritch Blast.", {})
    finally:
        srd_roll_contracts.load_spell_roll_contracts.cache_clear()
        srd_spell_attacks.load_spell_attacks.cache_clear()
    assert told == "turn played" and corrections == [None]


SLOT = {"owner": "Mira", "kind": "spellSlot", "name": "level1", "delta": -1}
ARROW = {"owner": "Mira", "kind": "ammunition", "name": "Arrow", "delta": -1}
DRINK = {"item": {"nqlId": "item:potion:mira"}, "targetId": "p"}
CHOICE = {"requiresPlayerInput": {"kind": "choice", "prompt": "What instead?"}}


def attack_row(index):
    return {"combatantId": "p", "family": "attacksAndSpellcasting", "index": index}


# the mark, the Action beside it, its damage die, the hit points a 5 takes off with the mark's 4
MARKS = [("Hex", {}, "1d10 for your Eldritch Blast", 9),
         ("Hunter's Mark", {"action": "attack", "ability": "Longsword", "abilityRow": attack_row(0)}, "1d8 for your Longsword", 11),
         ("Hunter's Mark", {"action": "attack", "ability": "Longbow", "abilityRow": attack_row(1), "resources": [ARROW]},
          "1d8 for your Longbow", 11)]


@pytest.fixture
def marking(tmp_path, monkeypatch):
    """Whole player turns on a fight and a sheet on disk; only the planner's answers are scripted."""
    from core.managers import combat_orchestrator as co
    from core.managers.combat_transaction import acknowledge_delivery

    monkeypatch.chdir(tmp_path)
    fight, mira = tmp_path / "fight.json", tmp_path / "mira.json"

    class Table:
        foe = "Humanoid"  # Gorvek's creature type

        def start(self, slots=(1, 2), foes=("Gorvek",), hp=27, **sheet):
            encounter, sheets = world()
            row = {"damageDice": "1d8", "damageBonus": 2, "attackBonus": 5}
            sheets["Mira"].update(
                ammunition=[{"name": "Arrow", "quantity": 20}], attacksAndSpellcasting=[
                    {"name": "Longsword", "type": "melee", "damageType": "slashing", **row},
                    {"name": "Longbow", "type": "ranged", "damageType": "piercing", **row}])
            sheets["Mira"]["spellcasting"].update(
                spellSlots={"level1": {"current": slots[0], "max": slots[1]}},
                spells={"cantrips": ["Eldritch Blast", "Sorcerous Burst"], "level1": ["Hex", "Hunter's Mark", "Guiding Bolt"]})
            sheets["Mira"].update(sheet)
            hero, foe = encounter["creatures"]
            encounter["combatState"] = {"pipelineMode": "agentic"}
            encounter["creatures"] = [dict(hero, initiative=15)] + [
                dict(foe, combatantId="g%d" % i, name=name, initiative=8 - i, currentHitPoints=hp, maxHitPoints=hp)
                for i, name in enumerate(foes)]
            fight.write_text(json.dumps(encounter))
            mira.write_text(json.dumps(sheets["Mira"]))
            return self

        def turn(self, line, *answers, spells=None):
            encounter, self.corrections, self.events = json.loads(fight.read_text()), [], None
            state = encounter["combatState"]
            if state.get("pendingDelivery"):
                acknowledge_delivery(str(fight), state["pendingDelivery"]["deliveryId"])

            def scripted(encounter, characters, pending, player_input, **kwargs):
                self.corrections.append((kwargs["correction"] or {}).get("error"))
                self.heard = player_input
                answer = {"actorId": "p", "mode": "adjudicated", "action": "cast", "ability": "Eldritch Blast",
                          "targetId": "g0", "targets": [], "resources": [], **deepcopy(answers[len(self.corrections) - 1])}
                return {"stateVersion": encounter["combatState"]["revision"], "intents": [answer] + [
                    {"actorId": i, "mode": "known", "action": "defend"} for i in pending["actorIds"][1:]]}

            sheets = {"Mira": json.loads(mira.read_text()), "Gorvek": {"name": "Gorvek", "type": self.foe},
                      "Brak": {"name": "Brak"}}
            try:
                self.events = co.execute_agentic_turn(
                    str(fight), [c["combatantId"] for c in encounter["creatures"]
                                if c["currentHitPoints"] and c["status"] == "alive"],
                    {"Mira": str(mira)}, sheets, line, spell_references=spells, intent_provider=scripted,
                    narrator=lambda *a, **k: {"narration": "Told.", "coveredEventIds": [e["eventId"] for e in a[1]]},
                )["events"]
                return "turn played"
            except co.CombatTurnPaused as pause:
                self.card = pause.card  # the dice, shown beside the words
                self.notice = pause.player_notice
                pending = json.loads(fight.read_text())["combatState"]["pendingTurn"]
                return pause.player_message or pending["weaponAttack"]["prompt"]

        def now(self):
            """(the level 1 slots left, each foe's hit points and marks)"""
            sheet, creatures = json.loads(mira.read_text()), json.loads(fight.read_text())["creatures"][1:]
            marks = [e["name"] for c in creatures for e in c.get("activeEffects", [])]
            assert marks == ([sheet["concentration"]["name"]] if sheet.get("concentration") else [])
            return (sheet["spellcasting"]["spellSlots"]["level1"]["current"],
                    *((c["currentHitPoints"], len(c.get("activeEffects", []))) for c in creatures))

        def sheet(self):
            return json.loads(mira.read_text())

        files = property(lambda self: [(p, p.read_text()) for p in (fight, mira)])

    return Table().start()


def marks(name, target="g0", **fields):
    return {"targetId": target, "bonusAction": {"featureName": name, "targetId": target, **fields}}


@pytest.mark.parametrize("name,action,die,lost", MARKS)
def test_a_mark_and_its_attack_in_one_turn(marking, name, action, die, lost):
    plan = {**action, **marks(name)}
    assert marking.turn("Both.", plan).endswith("attack on Gorvek: 1d20") and marking.corrections == [None]
    assert marking.turn("17").endswith("Roll %s and 1d6 for %s, one number for each." % (die, name))
    assert marking.now() == (1, (27, 0))  # nothing is spent while the dice are open
    assert marking.turn("5, 4") == "turn played" and marking.now() == (0, (27 - lost, 1))
    assert marking.sheet()["ammunition"][0]["quantity"] == (19 if "Longbow" in die else 20)
    event = marking.events[0]
    assert event["bonusAction"]["featureName"] == name and "effects" not in event["bonusAction"]
    assert [r["delta"] for r in event["bonusAction"]["resources"]] == [-1]
    marking.start().turn("Both.", plan)
    assert marking.turn("3") == "turn played" and marking.now() == (0, (27, 1))  # a miss: the mark stays
    marking.start().turn("Both.", plan)
    assert "and 2d6 for %s" % name in marking.turn("20")


@pytest.mark.parametrize("name,action,die,lost", MARKS)
def test_a_mark_without_a_slot_is_refused_before_any_roll(marking, name, action, die, lost):
    plan = {**action, **marks(name)}
    for second, told in ((CHOICE, "What instead?"), (plan, "You have no level 1 spell slot left (0 of 2). "
                                                           "Nothing was spent. What do you do instead?")):
        marking.start(slots=(0, 2))
        assert marking.turn("Both.", plan, second) == told and "spellSlot level1" in marking.corrections[1]
        assert marking.now() == (0, (27, 0)) and marking.sheet()["ammunition"][0]["quantity"] == 20
        assert "weaponAttack" not in json.loads(marking.files[0][1])["combatState"]["pendingTurn"]
    marking.start(slots=(0, 2))  # a planner that asks the player itself is not corrected first
    assert marking.turn("Both.", {**plan, **CHOICE}) == "What instead?" and marking.corrections == [None]


@pytest.mark.parametrize("name,action,die,lost", MARKS)
def test_a_running_mark_costs_no_second_slot(marking, name, action, die, lost):
    plan = {**action, **marks(name)}
    marking.turn("Both.", plan)
    marking.turn("3")
    for again in (plan, dict(plan, resources=plan.get("resources", []) + [SLOT]), action):  # the slots are gone: still no refusal
        assert marking.turn("Again.", again).endswith("1d20") and marking.corrections == [None]
        assert name in marking.turn("17")
        marking.turn("1, 1")
    assert marking.now()[0] == 0 and marking.now()[1][1] == 1


@pytest.mark.parametrize("name,action,die,lost", MARKS)
def test_a_mark_moves_free_from_a_fallen_creature_only(marking, name, action, die, lost):
    marking.start(foes=("Gorvek", "Brak"), hp=8)
    for answer in ("Both.", "17", "5, 4"):
        marking.turn(answer, {**action, **marks(name)})
    assert marking.now() == (0, (0, 1), (8, 0))
    marking.turn("The next one.", {**action, **marks(name, "g1")})
    assert marking.corrections == [None] and name in marking.turn("17")
    marking.turn("1, 1")
    assert marking.now() == (0, (0, 0), (8 - 2 - 2 * (lost == 11), 1))
    marking.start(slots=(2, 2), foes=("Gorvek", "Brak"))
    for target in ("g0", "g1"):  # the first still stands: a new spell, a new slot, one mark
        marking.turn("Both.", {**action, **marks(name, target)})
        marking.turn("3")
    assert marking.now() == (0, (27, 0), (27, 1))


@pytest.mark.parametrize("name,action,die,lost", MARKS)
@pytest.mark.parametrize("bonus,other", [(DRINK, "Potion of Healing"), ({"featureName": "Second Wind"}, "Second Wind")])
def test_a_second_bonus_action_is_the_players_choice(marking, name, action, die, lost, bonus, other):
    op = {"op": "add", "combatantId": "g0", "effect": {"name": name, "description": "Marked."}}
    both = {**action, "effects": [op], "resources": action.get("resources", []) + [SLOT], "bonusAction": bonus}
    fighter = {"class": "Fighter", "classFeatures": [{"name": "Second Wind", "usage": {"current": 2, "max": 2}}]}
    assert marking.start(**fighter).turn("All of it.", both) == (
        "%s and %s both need your Bonus Action, and you have one each turn. Which one do you want to use?" % (name, other))
    assert marking.corrections == [None] and marking.now() == (1, (27, 0))
    assert marking.sheet()["equipment"][0]["quantity"] == 1
    assert marking.turn("The mark.", {**action, **marks(name)}).endswith("1d20")
    marking.turn("3")
    assert marking.now() == (0, (27, 1))
    # A feature the hero does not have is sent back as before, not offered.
    marking.start().turn("All of it.", dict(both, bonusAction={"featureName": "Second Wind"}), CHOICE)
    assert "bonusActionNames (none" in marking.corrections[1]
    marking.start().turn("Both.", {**action, **marks(name)})
    marking.turn("3")  # a mark that already runs is no Bonus Action: the potion is free to use
    assert marking.turn("And drink.", dict(both, bonusAction=DRINK)).endswith("1d20")


@pytest.mark.parametrize("name,action,die,lost", MARKS)
def test_a_load_between_the_d20_and_the_damage_keeps_the_slot_right(marking, name, action, die, lost):
    marking.turn("Both.", {**action, **marks(name)})
    marking.turn("17")
    saved, ends = marking.files, []
    for _ in range(2):
        for path, text in saved:
            path.write_text(text)
        assert marking.now() == (1, (27, 0))
        assert marking.turn("5, 4") == "turn played"
        ends.append(marking.now())
    assert ends == [(0, (27 - lost, 1))] * 2
    committed = json.loads(marking.files[0][1])["combatState"]["pendingDelivery"]["events"][0]
    encounter, sheet = (json.loads(text) for _path, text in saved)  # a crash after the roll: the journal alone gives the same
    replayed, sheets = r.apply_resolution(encounter, {"Mira": sheet}, r.resolution_from_event(encounter, {"Mira": sheet}, committed))
    assert replayed["creatures"][1]["currentHitPoints"] == 27 - lost and len(replayed["creatures"][1]["activeEffects"]) == 1
    assert sheets["Mira"]["spellcasting"]["spellSlots"]["level1"]["current"] == 0
    assert sheets["Mira"]["concentration"]["name"] == name


@pytest.mark.parametrize("typed", [
    {"bonusAction": {"featureName": "Hex", "slotLevel": 1, "resources": [SLOT]}, "resources": [SLOT]},
    {"bonusAction": {"spellName": "hex", "cast": {"action": "cast", "resources": []}}},
    {"bonusAction": {"spell": "Hex", "targetId": "g0"}, "resources": [SLOT]},
    {"effects": [{"op": "add", "combatantId": "g0", "applyOn": "hit", "effect": {"name": "Hex"}}], "resources": [SLOT]},
    {"bonusAction": {"ability": "Hex"}, "effects": [{"op": "add", "combatantId": "p", "effect": {"name": "Hex"}}]}])
def test_every_way_to_type_a_mark_is_one_slot_and_one_mark(marking, typed):
    marking.start(slots=(2, 2)).turn("Both.", typed)
    assert "1d6 for Hex" in marking.turn("17") and marking.turn("5, 4") == "turn played"
    assert marking.now() == (1, (18, 1))


def test_a_mark_is_paid_from_what_the_sheet_has(marking):
    pact = {"spellcasting": {**marking.sheet()["spellcasting"], "spellSlots": {
        "level1": {"current": 0, "max": 0}, "level2": {"current": 2, "max": 2}}}}
    marking.start(**pact).turn("Both.", marks("Hex", slotLevel=1))
    marking.turn("3")
    assert marking.sheet()["spellcasting"]["spellSlots"]["level2"]["current"] == 1
    enemy = [{"name": "Favored Enemy", "usage": {"current": 1, "max": 2, "refreshOn": "longRest"}}]
    marking.start(classFeatures=enemy)
    for slots in (1, 0):  # the free use first, then the slot
        marking.turn("Both.", {**MARKS[1][1], **marks("Hunter's Mark")})
        marking.turn("3")
        assert marking.now() == (slots, (27, 1)) and marking.sheet()["classFeatures"][0]["usage"]["current"] == 0
        fight, text = marking.files[0]
        fight.write_text(json.dumps({**json.loads(text), "creatures": [
            {k: v for k, v in c.items() if k != "activeEffects"} for c in json.loads(text)["creatures"]]}))


FREE = {"owner": "Mira", "kind": "featureUse", "name": "Favored Enemy", "delta": -1}


@pytest.fixture
def ranger(marking):
    def start(uses=2, **slots):
        slots = {name: {"current": left, "max": 2} for name, left in (slots or {"level1": 2}).items()}
        return marking.start(classFeatures=[{"name": "Favored Enemy", "usage": {"current": uses, "max": 2}}],
                             spellcasting={**marking.sheet()["spellcasting"], "spellSlots": {"level1": {"current": 0, "max": 0}, **slots}})
    marking.ranger = start
    marking.paid = lambda: (marking.sheet()["classFeatures"][0]["usage"]["current"],
                            *(slot["current"] for slot in marking.sheet()["spellcasting"]["spellSlots"].values()))
    return marking


@pytest.mark.parametrize("name,action,die,lost", MARKS[1:])
def test_a_free_use_listed_on_the_action_pays_for_the_mark(ranger, name, action, die, lost):
    ranger.ranger()
    turn = {**action, "resources": [*action.get("resources", []), FREE], **marks(name)}
    assert ranger.turn("Mark and strike.", turn).endswith("attack on Gorvek: 1d20") and ranger.corrections == [None]
    assert "1d6 for Hunter's Mark" in ranger.turn("17") and ranger.turn("5, 4") == "turn played"
    assert ranger.paid() == (1, 2) and ranger.now() == (2, (27 - lost, 1))
    ranger.turn("Again.", turn)  # the mark is running: the use named again is not spent
    assert ranger.turn("3") == "turn played" and ranger.paid() == (1, 2)


@pytest.mark.parametrize("fields,resources,uses,left", [
    ({"slotLevel": 1}, [], 2, (1, 2, 2)), ({"resources": [SLOT]}, [], 2, (1, 2, 2)), ({}, [SLOT], 1, (0, 2, 2)),
    ({"resources": [FREE]}, [SLOT], 1, (0, 2, 2)), ({"resources": [SLOT]}, [FREE], 0, (0, 1, 2)), ({}, [SLOT], 0, (0, 1, 2)),
    ({"slotLevel": 2}, [], 2, (2, 2, 1)), ({"resources": [dict(SLOT, name="level2")]}, [], 2, (2, 2, 1)),
    ({}, [dict(SLOT, name="level2")], 2, (2, 2, 1)), ({"slotLevel": 3}, [], 2, (1, 2, 2))])
def test_the_free_use_comes_before_a_slot_unless_a_higher_level_is_named(ranger, fields, resources, uses, left):
    ranger.ranger(uses, level1=2, level2=2)
    ranger.turn("Mark and strike.", {**MARKS[1][1], "resources": resources, **marks("Hunter's Mark", **fields)})
    assert ranger.turn("3") == "turn played" and ranger.paid() == left


def test_only_the_payment_of_the_mark_leaves_the_action(ranger):
    from core.combat.bonus_actions import type_bonus_spells

    ranger.ranger()
    other = {**FREE, "name": "Tireless"}
    batch = {"intents": [{"actorId": "p", **MARKS[2][1], "resources": [ARROW, FREE, other, SLOT], **marks("Hunter's Mark")}]}
    intent = type_bonus_spells(batch, json.loads(ranger.files[0][1]), {"Mira": ranger.sheet()})["intents"][0]
    assert intent["resources"] == [ARROW, other] and intent["bonusAction"]["cast"]["resources"] == [FREE]


def test_a_free_use_that_is_gone_is_refused_with_its_reason(ranger):
    ranger.ranger(0)
    assert ranger.turn("Mark.", {**MARKS[1][1], **marks("Hunter's Mark", resources=[FREE])}, CHOICE) == "What instead?"
    assert "Favored Enemy" in ranger.corrections[1] and ranger.paid() == (0, 2)


@pytest.fixture
def warlock(marking, monkeypatch):
    from core.managers import checks_runtime, combat_orchestrator as co

    marking.shown = []
    monkeypatch.setattr(checks_runtime, "_show_check_receipt", lambda line, *a, **k: marking.shown.append(line))
    monkeypatch.setattr(co, "_roll_terms", lambda terms: [[5] * count for count, _ in terms])

    def start(cantrips, *invocations, charisma=15, **feature):
        rows = [dict({"name": "Eldritch Invocations: %s" % picks, "description": "Chosen: %s." % picks}, **feature)
                for picks in invocations]
        return marking.start(classFeatures=rows, abilities={"charisma": charisma}, spellcasting={
            **marking.sheet()["spellcasting"], "ability": "Charisma", "spells": {"cantrips": cantrips, "level1": ["Hex"]}})
    marking.warlock = start
    return marking


VESPER = ["Eldritch Blast", "Minor Illusion", "Message", "Mage Hand", "Thaumaturgy", "Fire Bolt"]
AGONIZING = "Agonizing Blast, Armor of Shadows"


@pytest.mark.parametrize("cantrips,spell,invocations,charisma,line,lost", [
    (VESPER, "Eldritch Blast", [AGONIZING, "Pact of the Chain"], 15, "1d10+2 = 5 + 2 = 7", 7),
    (["Poison Spray", "Mage Hand"], "Poison Spray", [AGONIZING], 16, "1d12+3 = 5 + 3 = 8", 8),
    (["Poison Spray", "Eldritch Blast"], "Poison Spray", [AGONIZING, "Agonizing Blast"], 16, "1d12+3 = 5 + 3 = 8", 8),
    (["Fire Bolt"], "Fire Bolt", [AGONIZING, "Pact of the Tome"], 16, "1d10+3 = 5 + 3 = 8", 8),
    (VESPER, "Eldritch Blast", [AGONIZING], 8, "1d10-1 = 5 - 1 = 4", 4),
    (VESPER, "Eldritch Blast", [AGONIZING], 10, "1d10 = 5", 5),
    (VESPER, "Fire Bolt", [AGONIZING], 15, "1d10 = 5", 5),
    (VESPER, "Eldritch Blast", ["Armor of Shadows"], 15, "1d10 = 5", 5)])
def test_agonizing_blast_adds_charisma_to_the_one_cantrip_it_fits(warlock, cantrips, spell, invocations, charisma, line, lost):
    warlock.warlock(cantrips, *invocations, charisma=charisma).turn("Blast.", {"ability": spell})
    warlock.turn("17")
    assert warlock.turn("5") == "turn played" and warlock.now()[1] == (27 - lost, 0)
    assert warlock.shown == ["%s damage on Gorvek: %s." % (spell, line)]


def test_agonizing_blast_is_added_once_on_a_critical_and_beside_hex(warlock):
    warlock.warlock(VESPER, AGONIZING).turn("Blast.", {})
    assert "2d10" in warlock.turn("20") and warlock.turn("9") == "turn played"
    assert warlock.shown == ["Eldritch Blast damage on Gorvek: 2d10+2 = 9 + 2 = 11."] and warlock.now()[1] == (16, 0)
    warlock.shown.clear()
    warlock.warlock(VESPER, AGONIZING).turn("Both.", marks("Hex"))
    warlock.turn("17")
    assert warlock.turn("5, 4") == "turn played" and warlock.now()[1] == (16, 1)
    assert warlock.shown == ["Eldritch Blast damage on Gorvek: 1d10+2 = 5 + 2 = 7; Hex 1d6 = 4 necrotic."]


@pytest.mark.parametrize("hex_too,line", [
    (False, "I rolled your d10 for Eldritch Blast damage: 5. With 2 for Agonizing Blast, that makes 7."),
    (True, "I rolled your damage dice: 5 on the d10 and 5 on the d6. With 2 for Agonizing Blast, that makes 12.")])
def test_agonizing_blast_is_named_when_the_game_rolls_the_damage(warlock, hex_too, line):
    warlock.warlock(VESPER, AGONIZING).turn("Blast.", marks("Hex") if hex_too else {})
    warlock.turn("17")
    assert warlock.turn("roll") == "turn played" and warlock.shown == [line]
    assert warlock.now()[1][0] == 27 - (12 if hex_too else 7)
    warlock.shown.clear()
    warlock.warlock(VESPER, AGONIZING).turn("Blast.", {})
    assert warlock.turn("roll") == "turn played"
    assert warlock.shown == ["I rolled your d20 to hit with your Eldritch Blast: 5."]


@pytest.mark.parametrize("cantrips,invocations,feature", [
    (["Eldritch Blast", "Poison Spray"], [AGONIZING], {}), (["Eldritch Blast", "True Strike"], [AGONIZING], {}),
    (["Eldritch Blast", "Toll the Dead"], [AGONIZING], {}), (VESPER, [AGONIZING, "Pact of the Tome"], {}),
    (VESPER, ["x"], {"name": "Eldritch Invocations", "description": "Agonizing Blast and Armor of Shadows."})])
def test_an_open_agonizing_blast_leaves_the_damage_to_the_planner(warlock, cantrips, invocations, feature):
    warlock.warlock(cantrips, *invocations, **feature)
    assert warlock.turn("Blast.", {}, {}) == "Roll 1d20 for your Eldritch Blast attack, or I can roll it for you."
    ask = {"requiresPlayerInput": {"kind": "roll", "phase": "damage", "die": "1d10", "spellName": "Eldritch Blast",
                                   "prompt": "Roll 1d10."}}
    assert warlock.turn("17", ask) == "Roll 1d10."
    assert warlock.turn("5", {"targets": [{"combatantId": "g0", "hpDelta": -7}]}) == "turn played"
    assert warlock.now()[1] == (20, 0)
    if "Fire Bolt" in cantrips:  # the planner was told that code rolls this one, so code still does
        assert warlock.warlock(cantrips, *invocations, **feature).turn("Fire.", {"ability": "Fire Bolt"}).endswith(
            "Fire Bolt attack on Gorvek: 1d20")


def test_a_mark_beside_an_action_that_is_no_attack(marking):
    assert marking.turn("I curse it and duck.", {**marks("Hex"), "action": "dodge", "ability": None}) == "turn played"
    assert marking.now() == (0, (27, 1))


def test_a_mark_keeps_its_hour_and_adds_nothing_to_damage_the_planner_stated(marking):
    encounter, sheets = world()
    batch = {"intents": [{"actorId": "p", "action": "cast", "ability": "Sorcerous Burst", **marks("Hex", "g")}]}
    sheets["Mira"]["spellcasting"]["spells"]["level1"].append("Hex")
    from core.combat.bonus_actions import type_bonus_spells
    from core.managers.combat_orchestrator import _apply_trusted_spell_durations

    timed = _apply_trusted_spell_durations(type_bonus_spells(batch, encounter, sheets), {
        "spellActionIndex": [{"name": "Hex", "duration": "Concentration, up to 1 hour"}]}, now_scalar=10 ** 9)
    effect = timed["intents"][0]["bonusAction"]["cast"]["effects"][0]["effect"]
    assert (effect["durationKind"], effect["duration"]) == ("rounds", "Concentration, up to 1 hour")
    # A spell the planner rules: it asked for the dice and states the damage, so the mark's die waits for the next hit.
    ask = [{"requiresPlayerInput": {"kind": "roll", "phase": phase, "die": die, "prompt": phase}}
           for phase, die in (("attack", "1d20"), ("damage", "1d8"))]
    stated = {"targets": [{"combatantId": "g0", "hpDelta": -6}]}
    told = [marking.turn(line, {"ability": "Sorcerous Burst", **marks("Hex"), **answer})
            for line, answer in zip(("Both.", "17", "6"), (*ask, stated))]
    assert told == ["attack", "damage", "turn played"] and marking.now() == (0, (21, 1))


@pytest.mark.parametrize("answer,sheet", [
    ({"ability": "Guiding Bolt", "resources": [SLOT], **marks("Hex")}, {}),
    ({"bonusAction": {"featureName": "Healing Word", "cast": {  # only code writes a cast
        "actorId": "p", "action": "cast", "resources": [], "targets": [{"combatantId": "p", "hpDelta": 4}]}}}, {}),
    (marks("Hex"), {"spellcasting": {"spellAttackBonus": 5, "spells": {"cantrips": ["Eldritch Blast"]}, "spellSlots": {}}})])
def test_a_mark_beside_a_levelled_spell_or_off_the_sheet_is_sent_back_as_before(marking, answer, sheet):
    marking.start(**sheet).turn("Both.", answer, CHOICE)
    assert "none: this actor has no bonus action to take" in marking.corrections[1]


def test_a_potion_beside_a_levelled_spell_is_no_choice(marking):
    hex_op = {"op": "add", "combatantId": "g0", "effect": {"name": "Hex", "description": "Cursed."}}
    both = {"ability": "Guiding Bolt", "resources": [SLOT], "effects": [hex_op], "bonusAction": DRINK}
    assert marking.turn("All of it.", both).endswith("Guiding Bolt attack on Gorvek: 1d20")


def test_only_the_players_own_mark_is_typed():
    from core.combat.bonus_actions import type_bonus_spells

    encounter, sheets = world()
    sheets["Mira"]["spellcasting"]["spells"]["level1"].append("Hex")
    batch = {"intents": [{"actorId": "p", "action": "cast", "ability": "Eldritch Blast", **marks("Hex", "g")}]}
    encounter["creatures"][0]["type"] = "npc"
    assert type_bonus_spells(deepcopy(batch), encounter, sheets) == batch


def pact(*levels):
    """Spell slots as creation writes them: all nine levels, (current, max) for the ones given."""
    held = dict(levels)
    return {"level%d" % n: dict(zip(("current", "max"), held.get(n, (0, 0)))) for n in range(1, 10)}


@pytest.fixture
def planner(monkeypatch):
    """The planner's real request for one hero's turn, and the request after a refused answer."""
    from core.ai import combat_agent

    def ask(slots, correction=None):
        encounter, sheets = world()
        sheets["Mira"]["spellcasting"].update(spellSlots=slots, spells={"cantrips": ["Eldritch Blast"], "level1": ["Hex"]})
        before, sent = deepcopy(sheets), []

        def provider(task, call, **kwargs):
            sent.append(json.loads(kwargs["messages"][-1]["content"]))
            raise SystemExit

        monkeypatch.setattr(combat_agent, "capture_and_fanout", provider)
        references = combat_agent.build_contextual_spell_payload(sheets, ["Mira"])
        with pytest.raises(SystemExit):
            combat_agent.request_intent_batch(encounter, sheets, {"actorIds": ["p"]}, "Hex.", spell_references=references)
        assert sheets == before
        hints = {row["name"]: [(h["name"], h["current"], h["max"]) for h in row["resourceHints"]]
                 for row in sent[0]["spellActionIndex"]}
        return sent[0]["sheets"]["Mira"]["spellcasting"]["spellSlots"], hints

    return ask


@pytest.mark.parametrize("left", [2, 1, 0])
def test_a_level_3_warlock_reads_no_row_for_the_slots_it_lacks_below(planner, left):
    slots = pact((2, (left, 2)))
    seen, hints = planner(slots)
    assert seen == {name: row for name, row in slots.items() if name != "level1"}
    assert hints == {"Eldritch Blast": [], "Hex": [("level2", left, 2)]}


def test_a_level_9_warlock_reads_only_its_level_5_slots(planner):
    seen, hints = planner(pact((5, (1, 2))))
    assert list(seen) == ["level5", "level6", "level7", "level8", "level9"] and hints["Hex"] == [("level5", 1, 2)]
    seen, hints = planner(pact((1, (1, 2)), (3, (2, 2))))  # with a level in another casting class
    assert list(seen)[:3] == ["level1", "level3", "level4"] and hints["Hex"] == [("level1", 1, 2), ("level3", 2, 2)]


@pytest.mark.parametrize("slots,hex_hints", [
    (pact((1, (1, 1))), [("level1", 1, 1)]), (pact((1, (0, 4)), (2, (2, 3))), [("level1", 0, 4), ("level2", 2, 3)]),
    (pact(), [("level1", 0, 0)]), ({"level1": {"current": 1, "max": 0}, "level2": {"current": 1, "max": 2}},
                                   [("level1", 1, 0), ("level2", 1, 2)]),
    ({"level1": 2, "level2": {"current": 1, "max": 2}}, [("level1", 2, None), ("level2", 1, 2)]), ({}, [])])
def test_every_other_hero_is_shown_to_the_planner_as_before(planner, slots, hex_hints):
    from core.ai.combat_agent import without_missing_slots

    seen, hints = planner(slots)
    assert json.dumps(seen) == json.dumps(slots) and hints["Hex"] == hex_hints
    sheet = {"spellcasting": {"spellSlots": slots}}
    assert without_missing_slots(sheet) is sheet


@pytest.mark.parametrize("sheet", [None, {}, {"spellcasting": None}, {"spellcasting": {"spellSlots": []}}])
def test_a_sheet_without_spell_slots_is_left_alone(sheet):
    from core.ai.combat_agent import without_missing_slots

    assert without_missing_slots(sheet) is sheet


@pytest.mark.parametrize("left", [1, 0])
def test_the_planner_refuses_a_spent_slot_only_when_the_sheet_shows_none(monkeypatch, left):
    from core.ai import combat_agent

    encounter, sheets = world()
    sheets["Mira"]["spellcasting"]["spellSlots"] = pact((1, (left, 2)))
    sent = []

    def provider(task, call, **kwargs):
        sent.extend(kwargs["messages"])
        raise SystemExit

    monkeypatch.setattr(combat_agent, "capture_and_fanout", provider)
    with pytest.raises(SystemExit):
        combat_agent.request_intent_batch(encounter, sheets, {"actorIds": ["p"]}, "I heal myself.")
    rules = " ".join(sent[0]["content"].split())
    assert rules.count(
        "When the PLAYER's sheet shows current 0 for that slot or feature use, never choose another action for them: "
        "set requiresPlayerInput {kind:'choice', prompt} saying it cannot be used (no slot of that level or no use left) "
        "and asking what they do instead.") == 1
    assert "The PLAYER's spent slot or feature use is never a reason" not in rules
    # The count that the rule points to is in the same request.
    slots = json.loads(sent[-1]["content"])["sheets"]["Mira"]["spellcasting"]["spellSlots"]
    assert (slots["level1"], slots["level2"]["current"]) == ({"current": left, "max": 2}, 0)


def test_the_storytellers_spell_list_keeps_its_rows():
    from core.ai.srd_reference import sheet_spell_guidance

    sheet = {"spellcasting": {"spells": {"level1": ["Hex"]}, "spellSlots": pact((2, (1, 2)))}}
    assert "slot keys: level1 current=0 max=0; level2 current=1 max=2" in sheet_spell_guidance("Mira", sheet)


def test_a_correction_about_hex_shows_a_level_3_warlock_only_its_slots(marking, monkeypatch):
    from core.managers import combat_orchestrator as co

    marking.start(spellcasting={**marking.sheet()["spellcasting"], "spellSlots": pact((2, (0, 2)))})
    seen = []
    real = co.execute_agentic_turn

    def watched(*args, intent_provider, **kwargs):
        def provider(*a, **k):
            seen.append(deepcopy(k["correction"]))
            return intent_provider(*a, **k)
        return real(*args, intent_provider=provider, **kwargs)

    monkeypatch.setattr(co, "execute_agentic_turn", watched)
    cast = {"ability": "Hex", "resources": [dict(SLOT, name="level2")], "effects": [
        {"op": "add", "combatantId": "g0", "effect": {"name": "Hex", "description": "Cursed.", "concentration": True}}]}
    assert marking.turn("Hex.", cast, CHOICE) == "What instead?"
    rows = [row for row in seen[1]["ruleReferences"] if row["name"] == "Hex"]
    assert [[(h["name"], h["current"], h["max"]) for h in row["resourceHints"]] for row in rows] == [[("level2", 0, 2)]]


GOES = ("For Mira, %s is a Bonus Action and goes together with a cantrip like Eldritch Blast or a weapon attack in the same turn. "
        "When the player casts %s, the attack they name beside it is the intent's action and %s is its bonusAction ")
ASKS_NOT = "Do not ask which ability Hex hinders: if the player names none, take Wisdom. "
NO_SLOT = ("Mira has no spell slot left for %s. When the player casts %s, say so and ask what they do instead "
           "(requiresPlayerInput kind 'choice'), and spend nothing. When the player does not cast %s, leave it out.")
HEX_GOES = GOES % (("Hex",) * 3) + "{spellName: Hex, targetId, slotLevel: %d}, paid with one level %d slot (%d of %d left). " + ASKS_NOT
MARK_GOES = GOES % (("Hunter's Mark",) * 3) + "{spellName: Hunter's Mark, targetId%s}, paid with %s left). "
UNLESS = "When the player does not cast %s, leave it out."
RUNS = ("Mira's Hex already runs on Gorvek. When the player casts Hex on Gorvek again, nothing new is cast: the attack they name "
        "beside it is the intent's action alone, with no bonusAction for Hex, nothing paid and no question.")
ELSEWHERE_NO_SLOT = (" Mira has no spell slot left for Hex on another creature. When the player casts Hex on another creature, say so "
                     "and ask what they do instead (requiresPlayerInput kind 'choice'), and spend nothing. ") + UNLESS % "Hex"


def note_for(marking, **sheet):
    """The note for the fight and the sheet on disk, which it does not change."""
    from core.combat.bonus_actions import mark_spell_note

    marking.start(**sheet) if sheet else None
    encounter, sheets = json.loads(marking.files[0][1]), {"Mira": marking.sheet(), "Gorvek": {}, "Brak": {}}
    before = deepcopy((encounter, sheets))
    note = mark_spell_note(encounter, sheets, [c["combatantId"] for c in encounter["creatures"]])
    assert (encounter, sheets) == before
    return note


def knows(marking, *names, **slots):
    casting = {**marking.sheet()["spellcasting"], "spells": {"cantrips": ["Eldritch Blast"], "level1": list(names)}}
    return {"spellcasting": {**casting, "spellSlots": {name: dict(zip(("current", "max"), row)) for name, row in slots.items()}}}


@pytest.mark.parametrize("slots,told,paid", [
    ({"level1": (1, 2)}, (1, 1, 1, 2), [0]), ({"level1": (0, 0), "level2": (1, 2)}, (2, 2, 1, 2), [0, 0]),
    ({"level1": (0, 4), "level2": (2, 3)}, (2, 2, 2, 3), [0, 1]), ({"level1": (3, 4), "level2": (2, 3)}, (1, 1, 3, 4), [2, 2]),
    ({"level5": (2, 2)}, (5, 5, 2, 2), [1])])
def test_the_planner_is_told_how_hex_is_cast_beside_an_attack(marking, slots, told, paid):
    assert note_for(marking, **knows(marking, "Hex", **slots)) == HEX_GOES % told + UNLESS % "Hex"
    # An answer in the form the note gives costs just what the note says.
    form = {"bonusAction": {"spellName": "Hex", "targetId": "g0", "slotLevel": told[0]}}
    assert marking.turn("Both.", form).endswith("Eldritch Blast attack on Gorvek: 1d20") and marking.corrections == [None]
    marking.turn("3")
    assert [row["current"] for row in marking.sheet()["spellcasting"]["spellSlots"].values()] == paid
    assert marking.sheet()["concentration"]["name"] == "Hex"


@pytest.mark.parametrize("uses,slots,shape,paid,after", [
    (2, {"level1": 2}, "", "a use of Favored Enemy (2 of 2", (1, 0, 2)),
    (0, {"level1": 1}, ", slotLevel: 1", "one level 1 slot (1 of 2", (0, 0, 0)),
    (1, {"level2": 0}, "", "a use of Favored Enemy (1 of 2", (0, 0, 0))])
def test_the_planner_is_told_of_the_free_hunters_mark_first(ranger, uses, slots, shape, paid, after):
    ranger.ranger(uses, **slots)
    casting = ranger.sheet()["spellcasting"]
    casting["spells"]["level1"].remove("Hex")
    features = ranger.sheet()["classFeatures"]
    told = MARK_GOES % (shape, paid) + UNLESS % "Hunter's Mark"
    assert note_for(ranger, classFeatures=features, spellcasting=casting) == told
    form = {"spellName": "Hunter's Mark", "targetId": "g0", **({"slotLevel": 1} if shape else {})}
    ranger.turn("Both.", {**MARKS[1][1], "bonusAction": form})
    assert ranger.corrections == [None]
    ranger.turn("3")
    left = ranger.paid()
    assert (left[0], left[-1]) == (after[0], after[-1])


def test_the_planner_is_told_when_no_slot_is_left_for_a_mark(marking):
    assert note_for(marking, **knows(marking, "Hex", level1=(0, 0), level2=(0, 2))) == NO_SLOT % (("Hex",) * 3)
    assert note_for(marking, **knows(marking, "Hunter's Mark", level1=(0, 2))) == NO_SLOT % (("Hunter's Mark",) * 3)
    assert note_for(marking, **knows(marking, "Hex", level1=(1, 0))) == NO_SLOT % (("Hex",) * 3)


def test_the_planner_is_told_that_a_mark_moves_free_from_a_fallen_creature(marking):
    hexer = knows(marking, "Hex", level1=(1, 2))
    marking.start(foes=("Gorvek", "Brak"), hp=8, **hexer)
    for answer in ("Both.", "17", "5, 4"):
        marking.turn(answer, marks("Hex"))
    assert marking.now() == (0, (0, 1), (8, 0))
    assert note_for(marking) == (GOES % (("Hex",) * 3)).replace("player casts Hex", "player casts or moves Hex") + (
        "{spellName: Hex, targetId}, at no cost, because it moves on from a creature that is down. ") + ASKS_NOT + UNLESS % "Hex"
    marking.turn("The next.", {"targetId": "g1", "bonusAction": {"spellName": "Hex", "targetId": "g1"}})
    assert marking.corrections == [None] and "for Hex" in marking.turn("17")
    marking.start(foes=("Gorvek", "Brak"), **hexer)
    marking.turn("Both.", marks("Hex"))
    marking.turn("3")  # the marked creature stands: another one costs a slot, and none is left
    assert note_for(marking) == RUNS + ELSEWHERE_NO_SLOT


def test_only_a_player_whose_sheet_lists_a_mark_brings_the_note(marking):
    from core.combat.bonus_actions import mark_spell_note

    assert note_for(marking, **knows(marking, "Magic Missile", level1=(1, 2))) is None
    both = note_for(marking, **knows(marking, "Hunter\u2019s Mark", "Hex", level1=(1, 2)))
    assert both.count("For Mira, ") == 2 and both.count("take Wisdom") == 1
    plain = knows(marking, "Hex", level1=(1, 2))
    plain["spellcasting"]["spells"]["cantrips"] = ["Chill Touch"]
    assert " with a cantrip or a weapon attack in " in note_for(marking, **plain)
    assert note_for(marking, spellcasting=None) is None
    encounter, sheets = world()
    sheets["Mira"]["spellcasting"]["spells"]["level1"].append("Hex")
    assert mark_spell_note(encounter, sheets, ["p"]) and not mark_spell_note(encounter, sheets, ["g", "nobody"])
    assert mark_spell_note(encounter, {}, ["p"]) is None
    encounter["creatures"][0]["type"] = "npc"
    assert mark_spell_note(encounter, sheets, ["p", "g"]) is None


RAGER = {"class": "Barbarian", "level": 1, "character_type": "player", "abilities": {"strength": 14, "constitution": 14},
         "classFeatures": [{"name": "Rage", "usage": {"current": 2, "max": 2}}]}
RAGES = {"bonusAction": {"featureName": "Rage"}}
AS_EFFECT = {"effects": [{"op": "add", "owner": "Mira", "effect": {"name": "rage", "description": "Angry.", "modifiers": [
    {"stat": "damageRolls", "value": 9}]}}]}
AS_USE = {"resources": [{"owner": "Mira", "kind": "featureUse", "name": "Rage", "delta": -1}]}


def rage_of(marking):
    sheet = marking.sheet()
    return (sheet["classFeatures"][0]["usage"]["current"],
            [(e["name"], e["roundsRemaining"]) for e in sheet.get("temporaryEffects") or []])


@pytest.mark.parametrize("typed", [RAGES, AS_EFFECT, AS_USE, {**RAGES, **AS_EFFECT, **AS_USE}])
@pytest.mark.parametrize("d20,left", [("17", 18), ("2", 27)])
def test_rage_started_in_a_fight_costs_one_use_and_counts_in_the_same_blow(marking, typed, d20, left):
    marking.start(**RAGER)
    strike = {**MARKS[1][1], **typed}

    def play(line):
        assert marking.turn(line, strike).endswith("Longsword attack on Gorvek: 1d20") and marking.corrections == [None]
        started = rage_of(marking)
        assert (marking.turn(d20) if d20 == "2" else marking.turn(d20) and marking.turn("5")) == "turn played"
        return started, rage_of(marking)

    assert play("I rage and strike.") == ((2, []), (1, [("Rage", 99)]))  # nothing is spent before the roll
    assert marking.now()[1] == (left, 0) and marking.events[0]["bonusAction"]["featureName"] == "Rage"
    assert play("I am raging and strike.") == ((1, [("Rage", 99)]), (1, [("Rage", 98)]))  # said again: no second start
    assert "bonusAction" not in marking.events[0] and not marking.events[0].get("effects")


def test_rage_that_cannot_start_is_refused_before_any_roll(marking):
    strike = {**MARKS[1][1], **RAGES}
    marking.start(**{**RAGER, "classFeatures": [{"name": "Rage", "usage": {"current": 0, "max": 2}}]})
    assert marking.turn("I rage and strike.", strike, CHOICE) == "What instead?" and "Rage" in marking.corrections[1]
    marking.start(**RAGER, equipment=[{"item_name": "Chain Mail", "armor_category": "heavy", "equipped": True}])
    assert marking.turn("I rage and strike.", strike, CHOICE) == "What instead?"
    assert "Rage cannot start in Heavy armor" in marking.corrections[1] and rage_of(marking) == (2, [])
    marking.start(**RAGER)
    assert marking.turn("I rage, drink and strike.", {**strike, **AS_EFFECT, "bonusAction": DRINK}) == (
        "Rage and Potion of Healing both need your Bonus Action, and you have one each turn. Which one do you want to use?")


FALLS = {"action": "improvise", "ability": None, "targetId": "p", "targets": [{"combatantId": "p", "hpDelta": -90}]}


@pytest.fixture(params=["page", "terminal"])
def rage_lines(request, marking, monkeypatch, capsys):
    """What the player newly reads after each call: the lines about Rage, and the receipts of damage."""
    from web import shared_state

    sent = []
    monkeypatch.setattr(shared_state, "_player_output_sink", sent.append if request.param == "page" else None)

    def read():
        printed = capsys.readouterr().out.splitlines()
        lines = [e["content"] for e in sent if e.get("type") == "system"] if request.param == "page" else printed
        sent.clear()
        return [line for line in lines if line.startswith(("Your Rage", "Longsword damage"))]
    return read


def test_the_player_reads_once_that_rage_begins_and_ends(marking, rage_lines):
    strike = {**MARKS[1][1], **RAGES}
    marking.start(**RAGER)
    marking.turn("I rage and strike.", strike)
    assert rage_lines() == []  # the d20 is open: nothing has begun
    marking.turn("17")
    marking.turn("5")
    begins, damage = rage_lines()
    assert begins == "Your Rage begins." and damage.startswith("Longsword damage on Gorvek")
    marking.turn("I am raging and strike.", strike)
    marking.turn("2")
    assert rage_lines() == []
    assert marking.turn("I leap into the pit.", FALLS) == "turn played"
    assert rage_lines() == ["Your Rage ends."] and rage_of(marking) == (1, [])


def test_a_rage_that_begins_and_ends_in_one_turn_says_both(marking, rage_lines):
    marking.start(**RAGER)
    assert marking.turn("I rage and leap into the pit.", {**FALLS, **RAGES}) == "turn played"
    assert rage_lines() == ["Your Rage begins.", "Your Rage ends."] and rage_of(marking) == (1, [])


def test_a_rage_whose_time_is_up_ends_with_its_line(marking, rage_lines):
    marking.start(**RAGER)
    marking.turn("I rage and strike.", {**MARKS[1][1], **RAGES})
    marking.turn("2")
    path = marking.files[1][0]
    sheet = marking.sheet()
    sheet["temporaryEffects"][0]["roundsRemaining"] = 1
    path.write_text(json.dumps(sheet))
    assert rage_lines() == ["Your Rage begins."]
    marking.turn("I strike.", MARKS[1][1])
    marking.turn("2")
    assert rage_lines() == ["Your Rage ends."] and rage_of(marking) == (1, [])


def test_a_companions_rage_has_no_line(marking, rage_lines):
    marking.start(**{**RAGER, "character_type": "npc"})
    path = marking.files[0][0]
    encounter = json.loads(path.read_text())
    encounter["creatures"][0]["type"] = "npc"
    path.write_text(json.dumps(encounter))
    ruled = {**MARKS[1][1], "targets": [{"combatantId": "g0", "hpDelta": -5}]}
    assert marking.turn("Go.", {**ruled, **RAGES}) == "turn played"
    assert rage_of(marking)[0] == 1 and rage_lines() == []


@pytest.mark.parametrize("stops", ["before the commit", "before the telling"])
def test_a_round_that_was_cut_off_says_it_once(marking, rage_lines, monkeypatch, stops):
    from core.managers import combat_orchestrator as co

    marking.start(**RAGER)
    marking.turn("I rage and strike.", {**MARKS[1][1], **RAGES})
    step = "apply_staged_turn" if stops == "before the commit" else "_deliver_committed_turn"

    def cut(*args, **kwargs):
        raise SystemExit

    with monkeypatch.context() as off:
        off.setattr(co, step, cut)
        with pytest.raises(SystemExit):
            marking.turn("2")
    first = rage_lines()
    marking.turn("Go on.", MARKS[1][1])
    assert first + rage_lines() == ["Your Rage begins."] and rage_of(marking)[0] == 1


def test_the_planner_is_told_of_rage_only_while_the_hero_can_start_it(marking, monkeypatch):
    from core.ai import combat_agent

    sent = []

    def provider(task, call, **kwargs):
        sent.append(json.loads(kwargs["messages"][-1]["content"]))
        raise SystemExit

    monkeypatch.setattr(combat_agent, "capture_and_fanout", provider)

    def asked(correction=None, kind="player", **sheet):
        marking.start(**{**RAGER, **sheet})
        encounter = json.loads(marking.files[0][1])
        encounter["creatures"][0]["type"] = kind
        with pytest.raises(SystemExit):
            combat_agent.request_intent_batch(encounter, {"Mira": marking.sheet()}, {"actorIds": ["p"]}, "I rage.",
                                              correction=correction)
        return sent[-1]

    told = asked()
    assert told["bonusActionNames"] == {"p": ["Rage"]} and list(told)[-1] == "bonusActionNote"
    assert told["bonusActionNote"] == (
        "Rage is a Bonus Action beside this turn's Action. When the player's words say the hero flies into a rage, add "
        "bonusAction {featureName:'Rage'} and keep the Action. Code spends the use and starts it.")
    assert list(asked({"error": "no"}))[-2:] == ["bonusActionNote", "correction"]
    running = {"name": "Rage", "description": "x", "authoredBy": "engine", "effectId": "FX-1"}
    for change in ({"classFeatures": [{"name": "Rage", "usage": {"current": 0, "max": 2}}]}, {"classFeatures": [{"name": "Rage"}]},
                   {"temporaryEffects": [running]}, {"classFeatures": []}, {"kind": "npc", "character_type": "npc"},
                   {"equipment": [{"item_name": "Chain Mail", "armor_category": "heavy", "equipped": True}]}):
        quiet = asked(**change)
        assert "bonusActionNames" not in quiet and "bonusActionNote" not in quiet, change


def test_rage_ends_the_heros_concentration(marking):
    marking.start(**RAGER)
    marking.turn("Both.", {**MARKS[1][1], **marks("Hunter's Mark")})
    marking.turn("2")
    assert marking.now()[1] == (27, 1)
    marking.turn("I rage and strike.", {**MARKS[1][1], **RAGES})
    marking.turn("2")
    assert marking.now()[1] == (27, 0) and not marking.sheet().get("concentration") and rage_of(marking)[0] == 1


def test_the_note_is_the_last_thing_the_planner_reads_before_a_correction(monkeypatch):
    from core.ai import combat_agent

    sent = []

    def provider(task, call, **kwargs):
        sent.append(json.loads(kwargs["messages"][-1]["content"]))
        raise SystemExit

    monkeypatch.setattr(combat_agent, "capture_and_fanout", provider)
    encounter, sheets = world()
    for spells, actors, correction in ((["Hex"], ["p"], None), (["Hex"], ["p"], {"error": "no"}), (["Hex"], ["g"], None),
                                       (["Magic Missile"], ["p"], None)):
        sheets["Mira"]["spellcasting"]["spells"]["level1"] = spells
        with pytest.raises(SystemExit):
            combat_agent.request_intent_batch(encounter, sheets, {"actorIds": actors}, "Hex.", correction=correction)
    assert [list(q)[-1] for q in sent[:2]] == ["bonusActionSpellNote", "correction"]
    assert list(sent[1])[-2] == "bonusActionSpellNote" and sent[0]["bonusActionSpellNote"].startswith("For Mira, Hex is ")
    assert not any("bonusActionSpellNote" in q for q in sent[2:])


@pytest.mark.parametrize("foes,left,elsewhere", [
    (("Gorvek",), 1, ""), (("Gorvek",), 2, ""), (("Gorvek", "Brak"), 1, ELSEWHERE_NO_SLOT),
    (("Gorvek", "Brak"), 2, " " + (HEX_GOES % (1, 1, 1, 2)).replace("casts Hex,", "casts Hex on another creature,") + UNLESS % "Hex")])
def test_the_planner_is_told_that_a_running_mark_is_not_cast_again(marking, foes, left, elsewhere):
    marking.start(foes=foes, **knows(marking, "Hex", level1=(left, 2)))
    marking.turn("Both.", marks("Hex"))
    marking.turn("3")
    assert note_for(marking) == RUNS + elsewhere
    before = marking.now()  # the same line again, answered as the note says
    assert marking.turn("Both.", {}).endswith("Eldritch Blast attack on Gorvek: 1d20") and marking.corrections == [None]
    assert "1d6 for Hex" in marking.turn("17")
    marking.turn("1, 1")
    assert marking.now()[0] == before[0] and marking.now()[1] == (25, 1)


def test_a_marked_creature_is_named_only_while_the_mark_is_the_heros_own(marking):
    from core.combat.bonus_actions import mark_spell_note

    marking.start(foes=("Gorvek", "Brak"), **knows(marking, "Hex", level1=(2, 2)))
    marking.turn("Both.", marks("Hex"))
    marking.turn("3")
    encounter, sheets = json.loads(marking.files[0][1]), {"Mira": marking.sheet(), "Gorvek": {}, "Brak": {}}
    assert mark_spell_note(encounter, sheets, ["p"]).startswith(RUNS)
    encounter["creatures"][2].update(type="npc", faction="party")  # nobody else to curse
    assert mark_spell_note(encounter, sheets, ["p"]) == RUNS
    for effect in encounter["creatures"][1]["activeEffects"]:
        effect["sourceCombatantId"] = "somebody"
    assert mark_spell_note(encounter, sheets, ["p"]) == HEX_GOES % (1, 1, 1, 2) + UNLESS % "Hex"


SWORD = MARKS[1][1]
GIVEN_UP = {"dropRoll": True, "requiresPlayerInput": {"kind": "choice", "prompt": "Gorvek still stands. What do you do next?"}}


def reads(monkeypatch, kind, **more):
    from core.ai import roll_answer

    monkeypatch.setattr(roll_answer, "read_roll_answer", lambda payload: {"kind": kind, "values": [], **more})


def pending_turn(marking):
    return json.loads(marking.files[0][1])["combatState"]["pendingTurn"]


@pytest.mark.parametrize("ask", [{}, {"targets": [{"combatantId": "g0"}], "requiresPlayerInput": {
    "kind": "roll", "phase": "attack", "die": "1d20", "weaponName": "Longsword", "prompt": "Roll 1d20."}}])
@pytest.mark.parametrize("line,kind", [("How badly is he hurt?", "other"), ("I cast Divine Smite", "decline"),
                                       ("Scratch that, I run.", "decline")])
def test_a_landed_hit_stands_whatever_the_reader_and_the_planner_make_of_the_line(marking, monkeypatch, ask, line, kind):
    marking.turn("I strike.", {**SWORD, **ask})
    asked = marking.turn("17", *([{**SWORD, "targets": ask["targets"], "playerRoll": {"phase": "attack", "faces": [[17]]}}] if ask else []))
    assert "Damage: 1d8" in asked and bool(pending_turn(marking)["weaponAttack"].get("boundRequest")) is bool(ask)
    reads(monkeypatch, kind)
    assert "Damage: 1d8" in marking.turn(line, GIVEN_UP) and marking.corrections == [None]
    left = pending_turn(marking)
    assert left["weaponAttack"]["hit"] and not any(e.get("withdrawn") for e in left["playerExchanges"])
    words = {"requiresPlayerInput": {"kind": "roll", "prompt": "He bleeds. Roll 1d8, or I can."}}
    assert marking.turn(line, words).startswith("He bleeds. Roll 1d8, or I can.")
    assert marking.turn("5") == "turn played" and marking.now() == (1, (20, 0))


@pytest.mark.parametrize("asked_by", ["the game", "the planner"])
def test_what_the_player_read_of_the_blow_stands_above_the_card_for_the_d20(marking, asked_by):
    sword = {**SWORD, "rollLead": "You swing. Roll to hit!", "hitLead": "It lands. Roll the damage!"}
    row, answers = {"targets": [{"combatantId": "g0"}]}, []
    if asked_by == "the planner":  # its own prompt was shown, and no lead
        answers = [{**sword, **row, "playerRoll": {"phase": "attack", "faces": [[17]]}}]
        sword = {**sword, **row, "requiresPlayerInput": {
            "kind": "roll", "phase": "attack", "die": "1d20", "weaponName": "Longsword", "prompt": "Roll 1d20."}}
    marking.turn("I strike.", sword)
    assert marking.turn("17", *answers).startswith("Longsword hit" if answers else "It lands. Roll the damage!")
    kept = [exchange.get("rollLead") for exchange in pending_turn(marking)["playerExchanges"]]
    assert kept == [None if answers else "You swing. Roll to hit!", None]


def test_the_games_own_words_above_a_card_are_no_lead_the_player_read(marking):
    marking.start(**knows(marking, "Magic Missile", level1=(1, 2)))
    assert "darts streak toward" in marking.turn("I start.", {
        "ability": "Magic Missile", "resources": [SLOT], "rollLead": "Your missiles hiss away. Roll!"})
    assert "rollLead" not in pending_turn(marking)["playerExchanges"][0]


@pytest.mark.parametrize("answers", [(), (GIVEN_UP,)])
@pytest.mark.parametrize("plan", [SWORD, {"ability": "Magic Missile", "resources": [SLOT]}])
def test_the_d20_and_dice_without_an_attack_roll_can_be_given_up(marking, monkeypatch, plan, answers):
    marking.start(**knows(marking, "Magic Missile", level1=(1, 2)))
    marking.turn("I start.", plan)
    assert pending_turn(marking)["weaponAttack"]["phase"] == ("attack" if plan is SWORD else "damage")
    reads(monkeypatch, "other" if answers else "decline")
    assert marking.turn("Scratch that.", *answers, CHOICE) == "What instead?" and len(marking.corrections) == len(answers) + 1
    left = pending_turn(marking)
    assert "weaponAttack" not in left and left["playerExchanges"][0]["withdrawn"] and marking.now() == (1, (27, 0))


def test_a_failing_reader_still_never_holds_the_player_at_a_landed_hit(marking, monkeypatch):
    marking.turn("I strike.", SWORD)
    marking.turn("17")
    reads(monkeypatch, "other", readerUnavailable="roll_answer_invalid")
    assert marking.turn("How badly is he hurt?", CHOICE) == "What instead?"
    left = pending_turn(marking)
    assert "weaponAttack" not in left and not any(e.get("withdrawn") for e in left["playerExchanges"])


def test_the_hits_of_a_two_attack_turn_stay_with_the_planner(marking, monkeypatch):
    marking.start(**{"class": "Fighter", "level": 5})
    twice = {**SWORD, "attacks": 2}
    asks = [{**twice, "requiresPlayerInput": {"kind": "roll", "phase": phase, "die": die, "prompt": "Roll %s." % die}}
            for phase, die in (("attack", "1d20"), ("damage", "1d8"))]
    assert marking.turn("I strike twice.", asks[0]) == "Roll 1d20." and marking.turn("17", asks[1]) == "Roll 1d8."
    reads(monkeypatch, "decline")
    assert marking.turn("I cast Divine Smite", asks[1]) == "Roll 1d8."
    left = pending_turn(marking)
    assert "weaponAttack" not in left and not any(e.get("withdrawn") for e in left["playerExchanges"])


SMITE = {"bonusAction": {"spellName": "Divine Smite", "targetId": "g0"}}
FREE_USE = {"owner": "Mira", "kind": "featureUse", "name": "Paladin's Smite", "delta": -1}
FOLLOWS = {**SWORD, **SMITE, "requiresPlayerInput": {"kind": "roll", "prompt": "Your smite follows. Roll, or I can."}}
FIST = {"action": "attack", "ability": "Unarmed Strike", "abilityRow": attack_row(2)}
WHICH = "%s and %s both need your Bonus Action, and you have one each turn. Which one do you want to use?"


@pytest.fixture
def paladin(marking, monkeypatch):
    """Whole turns of a Paladin; a line that is no roll is read as "other"."""
    from core.managers import checks_runtime

    marking.shown = []
    monkeypatch.setattr(checks_runtime, "_show_check_receipt", lambda line, *a, **k: marking.shown.append(line))
    reads(monkeypatch, "other")

    def start(uses=1, slots=(0, 2), second=(0, 0), foe="Humanoid", features=(), **more):
        marking.start()
        rows = [*marking.sheet()["attacksAndSpellcasting"],
                {"name": "Unarmed Strike", "type": "melee", "damageType": "bludgeoning", "damageDice": "flat",
                 "damageBonus": 3, "attackBonus": 5}]
        marking.foe = foe
        return marking.start(**{
            "class": "Paladin", "level": 2, "attacksAndSpellcasting": rows, "classFeatures": [
                {"name": "Paladin's Smite", "usage": {"current": uses, "max": 1}}, *features],
            **knows(marking, "Divine Smite", "Hunter's Mark", level1=slots, level2=second), **more})

    def left():
        """(the free use, the level 1 slots, the level 2 slots, the foe's hit points)"""
        sheet = marking.sheet()
        slots = sheet["spellcasting"]["spellSlots"]
        return (sheet["classFeatures"][0]["usage"]["current"], slots["level1"]["current"], slots["level2"]["current"],
                marking.now()[1][0])
    marking.paladin, marking.left = start, left
    return marking


@pytest.mark.parametrize("sheet,slot,d20,asks,answer,left,line", [
    ({"slots": (2, 2)}, {}, "17", "1d8 for your Longsword and 2d8", "5, 9", (0, 2, 0, 11), "1d8 = 5, +2 bonus = 7; Divine Smite 2d8 = 9 radiant."),
    ({"uses": 0, "slots": (2, 2)}, {"slotLevel": 1}, "17", "1d8 for your Longsword and 2d8", "5, 4, 5", (0, 1, 0, 11),
     "1d8 = 5, +2 bonus = 7; Divine Smite 2d8 = 9 radiant."),
    ({"uses": 0, "second": (1, 2)}, {"slotLevel": 2}, "17", "1d8 for your Longsword and 3d8", "5, 9", (0, 0, 0, 11),
     "1d8 = 5, +2 bonus = 7; Divine Smite 3d8 = 9 radiant."),
    ({"second": (1, 2)}, {"slotLevel": 2}, "17", "1d8 for your Longsword and 3d8", "5, 9", (1, 0, 0, 11),
     "1d8 = 5, +2 bonus = 7; Divine Smite 3d8 = 9 radiant."),
    ({"foe": "Undead"}, {}, "17", "1d8 for your Longsword and 3d8", "5, 9", (0, 0, 0, 11), "1d8 = 5, +2 bonus = 7; Divine Smite 3d8 = 9 radiant."),
    ({"foe": "fiend", "uses": 0, "second": (1, 2)}, {}, "17", "1d8 for your Longsword and 4d8", "5, 9", (0, 0, 0, 11),
     "1d8 = 5, +2 bonus = 7; Divine Smite 4d8 = 9 radiant."),
    ({}, {}, "20", "2d8 for your Longsword and 4d8", "5, 9", (0, 0, 0, 11), "2d8 = 5, +2 bonus = 7; Divine Smite 4d8 = 9 radiant."),
    ({"foe": "Undead"}, {}, "20", "2d8 for your Longsword and 6d8", "5, 9", (0, 0, 0, 11),
     "2d8 = 5, +2 bonus = 7; Divine Smite 6d8 = 9 radiant.")])
@pytest.mark.parametrize("said", ["with the attack", "after the hit"])
def test_divine_smite_joins_the_damage_of_a_hit(paladin, said, sheet, slot, d20, asks, answer, left, line):
    smite = {"bonusAction": {**SMITE["bonusAction"], **slot}}
    before = paladin.paladin(**sheet).left()
    paladin.turn("I strike.", {**SWORD, **(smite if said == "with the attack" else {})})
    asked = paladin.turn(d20)
    if said == "after the hit":
        assert "Divine Smite" not in asked
        asked = paladin.turn("I smite it", {**FOLLOWS, **smite})
        assert asked == "Your smite follows. Roll, or I can."
        asked = paladin.card
    assert asked.endswith("Roll %s for Divine Smite, one number for each." % asks)
    assert paladin.left() == before and paladin.corrections == [None] * (said == "after the hit")  # nothing is spent yet
    assert paladin.turn(answer) == "turn played" and paladin.left() == left
    assert paladin.shown == ["Longsword damage on Gorvek%s: %s" % (" (critical)" * (d20 == "20"), line)]
    event, = [event for event in paladin.events if event["actorId"] == "p"]
    assert event["bonusAction"]["featureName"] == "Divine Smite" and len(event["bonusAction"]["resources"]) == 1


@pytest.mark.parametrize("typed", [
    SMITE, {"bonusAction": {"featureName": "Divine Smite"}}, {"bonusAction": {"featureName": "Paladin's Smite", "targetId": "g0"}},
    {**SMITE, "resources": [FREE_USE]}, {"resources": [FREE_USE]}, {"bonusAction": {**SMITE["bonusAction"], "resources": [FREE_USE]}},
    {**SMITE, "targets": [{"combatantId": "g0"}]}, {**SMITE, "resources": [SLOT]},
    {**SMITE, "requiresPlayerInput": {"kind": "roll", "phase": "attack", "die": "1d20", "weaponName": "Longsword", "prompt": "Roll."}}])
def test_a_smite_declared_with_the_attack_is_paid_once_and_only_with_a_hit(paladin, typed):
    slot = SLOT in typed.get("resources", [])  # a slot typed for it still leaves the free use first
    for d20, left in (("2", (1, 1, 0, 27)), ("17", (0, 1, 0, 11))):
        paladin.paladin(slots=(1, 2))
        assert paladin.turn("I strike and smite if I hit.", {**SWORD, **typed}).endswith("Longsword attack on Gorvek: 1d20")
        assert paladin.corrections == [None] and paladin.left() == (1, 1, 0, 27)
        assert paladin.turn(d20) == "turn played" if d20 == "2" else paladin.turn(d20) and paladin.turn("5, 9") == "turn played"
        assert paladin.left() == left, slot
        assert ("bonusAction" in paladin.events[0]) is (d20 == "17")


@pytest.mark.parametrize("when", ["with the attack", "with the d20", "after the hit"])
def test_a_smite_joins_an_attack_whose_d20_the_planner_asked_itself(paladin, when):
    asks = {**SWORD, "targets": [{"combatantId": "g0"}], "requiresPlayerInput": {
        "kind": "roll", "phase": "attack", "die": "1d20", "weaponName": "Longsword", "prompt": "Roll 1d20."}}
    rolled = {**SWORD, "targets": asks["targets"], "playerRoll": {"phase": "attack", "faces": [[17]]}}
    for uses, left in ((1, (0, 2, 0, 11)), (0, (0, 1, 0, 11))):
        paladin.paladin(uses=uses, slots=(2, 2))
        paladin.turn("I strike.", {**asks, **(SMITE if when == "with the attack" else {})})
        paladin.turn("17", *([] if when == "with the attack" else [{**rolled, **(SMITE if when == "with the d20" else {})}]))
        assert bool(pending_turn(paladin)["weaponAttack"].get("boundRequest")) is (when != "with the attack")
        if when == "after the hit":
            paladin.turn("I smite it", FOLLOWS)
        assert paladin.card.endswith("Roll 1d8 for your Longsword and 2d8 for Divine Smite, one number for each.")
        assert paladin.left() == (uses, 2, 0, 27) and paladin.turn("5, 9") == "turn played" and paladin.left() == left


def test_a_smite_beside_the_off_hand_attack_is_the_players_choice(paladin, monkeypatch):
    from core.nql import hands

    blades = [{"item_name": name, "item_type": "weapon", "catalog_id": "itemdef:srd/%s" % name.lower(), "equipped": True,
               "quantity": 1} for name in ("Shortsword", "Scimitar")]
    rows = [{"name": blade["item_name"], "type": "melee", "damageType": "piercing", "damageDice": "1d6", "damageBonus": 2,
             "attackBonus": 5} for blade in blades]
    monkeypatch.setattr(hands, "light_melee_rows", lambda sheet: {  # as the rules engine lists them
        row["name"]: {"items": [row["name"]], "ability": "strength", "abilityModifier": 2} for row in rows})
    both = {**SWORD, "ability": "Shortsword", "bonusAction": {
        "featureName": "Off-hand Attack", "abilityRow": attack_row(1), "targetId": "g0"}}
    paladin.paladin(attacksAndSpellcasting=rows, equipment=blades)
    assert paladin.turn("Both blades.", both).endswith("1d20") and paladin.turn("17")
    assert paladin.turn("I smite it", FOLLOWS) == WHICH % ("Off-hand Attack", "Divine Smite")
    paladin.turn("The smite.", FOLLOWS)
    assert paladin.turn("5, 9") == "turn played" and paladin.left() == (0, 0, 0, 11)  # and no second swing
    paladin.paladin(attacksAndSpellcasting=rows, equipment=blades).turn("Both blades.", both)
    paladin.turn("17")
    paladin.turn("5")
    paladin.turn("17")
    assert pending_turn(paladin)["weaponAttack"]["bonusAttack"]  # the off-hand's own hit: the Bonus Action is used
    stored = pending_turn(paladin)["weaponAttack"]
    asked = paladin.turn("I smite it", FOLLOWS)
    assert "follows" not in asked and "Bonus Action" not in asked and pending_turn(paladin)["weaponAttack"] == stored


def test_a_smite_does_not_follow_an_arrow(paladin):
    paladin.paladin().turn("I shoot.", MARKS[2][1])
    paladin.turn("17")
    assert "follows" not in paladin.turn("I smite it", {**FOLLOWS, **MARKS[2][1]})
    assert "hitSpell" not in pending_turn(paladin)["weaponAttack"]


def test_a_smite_is_typed_again_without_a_second_payment(paladin):
    paladin.paladin(slots=(2, 2)).turn("I strike.", SWORD)
    paladin.turn("17")
    asked = paladin.turn("I smite it", {**FOLLOWS, "dropRoll": True})  # the hit stands, the smite counts
    assert paladin.card.endswith("and 2d8 for Divine Smite, one number for each.") and "follows" not in asked
    paladin.turn("Yes, smite!", FOLLOWS)
    assert paladin.card.count("Divine Smite") == 1
    assert paladin.turn("5, 9") == "turn played" and paladin.left() == (0, 2, 0, 11)


@pytest.mark.parametrize("stops", ["before the damage", "before the commit", "before the telling"])
@pytest.mark.parametrize("said", ["with the attack", "after the hit"])
def test_a_smite_is_paid_once_when_the_game_stops(paladin, monkeypatch, said, stops):
    from core.managers import combat_orchestrator as co

    paladin.paladin(uses=0, slots=(2, 2)).turn("I strike.", {**SWORD, **(SMITE if said == "with the attack" else {})})
    paladin.turn("17")
    if said == "after the hit":
        paladin.turn("I smite it", FOLLOWS)
    if stops == "before the damage":
        for path, text in paladin.files:  # loaded again: the same open roll, nothing paid
            path.write_text(text)
        assert paladin.left() == (0, 2, 0, 27) and paladin.turn("5, 9") == "turn played"
    else:
        def cut(*args, **kwargs):
            raise SystemExit

        with monkeypatch.context() as off:
            off.setattr(co, "apply_staged_turn" if stops == "before the commit" else "_deliver_committed_turn", cut)
            with pytest.raises(SystemExit):
                paladin.turn("5, 9")
        paladin.turn("Go on.", SWORD)
    assert paladin.left() == (0, 1, 0, 11)


@pytest.mark.parametrize("sheet,smite", [
    ({"uses": 0}, SMITE), ({}, {"bonusAction": {"spellName": "Divine Smite", "targetId": "g1"}}), ({"level": 1, "spellcasting": None}, SMITE)])
def test_a_smite_that_cannot_follow_leaves_the_hit_as_it_was(paladin, sheet, smite):
    paladin.paladin(**sheet) if "spellcasting" not in sheet else paladin.paladin()
    if "spellcasting" in sheet:
        path, text = paladin.files[1]
        path.write_text(text.replace("Divine Smite", "Bless"))
    before = paladin.left()
    paladin.turn("I strike.", SWORD)
    paladin.turn("17")
    stored = pending_turn(paladin)["weaponAttack"]
    assert "follows" not in paladin.turn("I smite it", {**FOLLOWS, **smite}) and pending_turn(paladin)["weaponAttack"] == stored
    assert paladin.turn("5") == "turn played" and paladin.left() == (*before[:3], 20)


@pytest.mark.parametrize("plan", [
    {**MARKS[2][1], **SMITE}, {**SWORD, **SMITE, "attacks": 2}, {**SWORD, "bonusAction": {"spellName": "Divine Smite", "targetId": "g1"}},
    {**SWORD, **SMITE, "targets": [{"combatantId": "g0", "hpDelta": -9}]}])
def test_a_smite_on_an_attack_the_game_does_not_roll_is_refused_as_before(paladin, plan):
    paladin.paladin(level=5)
    assert paladin.turn("I smite.", plan, CHOICE) == "What instead?" and paladin.left() == (1, 0, 0, 27)
    assert "none: this actor has no bonus action to take" in paladin.corrections[1]


def test_a_smite_nothing_is_left_for_is_refused_before_any_roll(paladin):
    paladin.paladin(uses=0)
    assert paladin.turn("I smite.", {**SWORD, **SMITE}, CHOICE) == "What instead?" and "spellSlot level1" in paladin.corrections[1]


def test_an_unarmed_strike_smites_when_it_is_declared_with_the_attack(paladin, monkeypatch):
    from core.managers import combat_orchestrator as co

    monkeypatch.setattr(co, "_roll_terms", lambda terms: [[5] * count for count, _ in terms])
    paladin.paladin().turn("I punch and smite.", {**FIST, **SMITE})
    assert paladin.turn("17") == "turn played" and paladin.left() == (0, 0, 0, 14)  # 3 and the game's 2d8 = 10
    assert paladin.shown == ["Divine Smite 2d8 = 10 radiant on Gorvek."]


RAGE = {"name": "Rage", "usage": {"current": 2, "max": 2}}


@pytest.mark.parametrize("plan,first", [
    ({**SMITE, **AS_EFFECT}, "Rage"), ({**SMITE, **AS_USE}, "Rage"), ({**RAGES, "resources": [FREE_USE]}, "Divine Smite"),
    ({**SMITE, "effects": [{"op": "add", "combatantId": "g0", "effect": {"name": "Hunter's Mark", "description": "x"}}]}, "Hunter's Mark"),
    ({"bonusAction": DRINK, "resources": [FREE_USE]}, "Divine Smite")])
def test_a_smite_beside_another_bonus_action_is_the_players_choice(paladin, plan, first):
    paladin.paladin(features=[RAGE])
    other = {"Rage": "Divine Smite", "Hunter's Mark": "Divine Smite"}.get(first) or (
        "Potion of Healing" if plan["bonusAction"] is DRINK else "Rage")
    assert paladin.turn("All of it.", {**SWORD, **plan}) == WHICH % (first, other) and paladin.left() == (1, 0, 0, 27)
    assert paladin.turn("The smite.", {**SWORD, **SMITE}).endswith("1d20") and paladin.turn("17")
    assert paladin.turn("5, 9") == "turn played" and paladin.left() == (0, 0, 0, 11)


def test_rage_typed_as_an_effect_beside_a_mark_is_the_players_choice(marking):
    marking.start(classFeatures=[RAGE], level=1, **{"class": "Barbarian"})
    before = marking.now()
    assert marking.turn("Both.", {**SWORD, **marks("Hunter's Mark"), **AS_EFFECT}) == WHICH % ("Rage", "Hunter's Mark")
    assert marking.now() == before and rage_of(marking) == (2, [])


@pytest.mark.parametrize("other,name,asks,lost", [
    (RAGES, "Rage", "to roll: 1d8, as one total", 9), (marks("Hunter's Mark"), "Hunter's Mark", "and 1d6 for Hunter's Mark, one number for each.", 11),
    ({"bonusAction": DRINK}, "Potion of Healing", "to roll: 1d8, as one total", 7)])
@pytest.mark.parametrize("wants", ["the smite", "the other"])
def test_a_smite_after_the_hit_asks_when_the_bonus_action_is_taken(paladin, other, name, asks, lost, wants):
    def rage():
        return paladin.sheet()["classFeatures"][1]["usage"]["current"]

    paladin.paladin(features=[RAGE], slots=(2, 2), abilities={"strength": 14}).turn("I strike.", {**SWORD, **other})
    paladin.turn("17")
    asked = paladin.turn("I smite it", FOLLOWS)
    assert asked == WHICH % (name, "Divine Smite") and paladin.card.endswith(asks)
    if wants == "the smite":
        assert paladin.turn("The smite.", FOLLOWS).startswith("Your smite follows.")
        assert paladin.card.endswith("Roll 1d8 for your Longsword and 2d8 for Divine Smite, one number for each.")
        assert paladin.turn("5, 9") == "turn played" and paladin.left() == (0, 2, 0, 11) and rage() == 2
        assert not paladin.sheet().get("concentration") and paladin.sheet()["equipment"][0]["quantity"] == 1
    else:
        assert paladin.turn("5, 4" if name == "Hunter's Mark" else "5") == "turn played"
        assert paladin.left() == (1, 1 if name == "Hunter's Mark" else 2, 0, 27 - lost) and rage() == (1 if name == "Rage" else 2)


def test_nobody_smites_while_raging(paladin):
    paladin.paladin(features=[RAGE]).turn("I rage and strike.", {**SWORD, **RAGES})
    paladin.turn("2")
    paladin.turn("I strike.", SWORD)
    paladin.turn("17")
    assert "follows" not in paladin.turn("I smite it", FOLLOWS) and "hitSpell" not in pending_turn(paladin)["weaponAttack"]


@pytest.mark.parametrize("retyped", [SMITE, {}, {"bonusAction": DRINK}])
@pytest.mark.parametrize("d20,answer,lost", [("17", "5, 9", 16), ("20", "5, 9", 16)])
def test_a_rolled_smite_stays_when_the_planner_must_rule_the_turn_again(paladin, monkeypatch, retyped, d20, answer, lost):
    from core.managers import combat_orchestrator as co

    paladin.paladin(uses=0, slots=(2, 2)).turn("I strike and smite.", {**SWORD, **SMITE})
    paladin.turn(d20)
    whole, calls = co.resolve_claimed_window, []

    def once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise CombatIntentError("a target is already down", "g0", {})
        return whole(*args, **kwargs)

    monkeypatch.setattr(co, "resolve_claimed_window", once)
    assert paladin.turn(answer, {**SWORD, "targets": [{"combatantId": "g0", "hpDelta": -16}], **retyped}) == "turn played"
    assert len(calls) == 2 and paladin.left() == (0, 1, 0, 27 - lost) and paladin.sheet()["equipment"][0]["quantity"] == 1
    assert "Divine Smite %dd8 = 9 radiant on Gorvek." % (4 if d20 == "20" else 2) in paladin.shown


STILL_UP = "Yes, he still stands. Go on with that roll, or change your action?"


@pytest.mark.parametrize("d20", [None, "17"])
@pytest.mark.parametrize("ask", [
    {"kind": "choice"}, {}, {"kind": "answer"}, {"kind": "choice", "prompt": "He still stands. " * 400},
    {"kind": "choice", "die": "the open one", "phase": "the open one"}])
def test_an_answer_at_the_open_card_is_shown_whatever_its_kind(paladin, d20, ask):
    """Pretag 1.2.58, SMITE: the planner answered the question with a "choice", and the player saw the old ask again."""
    paladin.paladin().turn("I strike.", SWORD)
    if d20:
        paladin.turn(d20)
    card, open_before, left = paladin.card, pending_turn(paladin)["weaponAttack"], paladin.left()
    ask = {"prompt": STILL_UP, **ask}
    if "die" in ask:
        ask.update(die=open_before["dice"], phase=open_before["phase"])
    for _ in range(2):
        assert paladin.turn("Is he still up?", {**SWORD, "requiresPlayerInput": ask}) == ask["prompt"].strip()
        after = pending_turn(paladin)["weaponAttack"]
        assert (paladin.card, paladin.left(), paladin.events) == (card, left, None)
        assert {key: after[key] for key in ("dice", "phase", "faces", "card", "targetId")} == {
            key: open_before[key] for key in ("dice", "phase", "faces", "card", "targetId")}
    if not d20:
        paladin.turn("17")
    assert paladin.turn("5") == "turn played" and paladin.now()[1][0] == 27 - 7


@pytest.mark.parametrize("d20", [None, "17"])
@pytest.mark.parametrize("ask,more", [
    ({"prompt": "  "}, {}), ({"prompt": None}, {}), ({"prompt": ["Yes."]}, {}),
    ({"die": "3d6"}, {}), ({"die": "two dice"}, {}), ({"phase": "save"}, {}),                # other dice
    ({}, {"action": "dodge"}), ({}, FIST), ({}, {"ability": "Unarmed Strike", "abilityRow": None}),  # another action
    ({}, {"abilityRow": attack_row(2)}), ({}, {"targetId": "g1"}), ({}, marks("Hunter's Mark")),
    ({}, {"targets": [{"combatantId": "g0", "hpDelta": -9}]}), ({}, {"targets": [{"combatantId": "g0", "hpDelta": 0}]}),
    ({}, {"effects": [{"op": "add", "combatantId": "g0", "effect": {"name": "Prone"}}]}),    # a finished plan
    ({}, {"resources": [SLOT]}), ({}, {"playerRoll": {"phase": "damage", "faces": [[8]]}})])
def test_an_answer_that_tells_of_something_else_leaves_the_stored_ask(paladin, d20, ask, more):
    asked = paladin.paladin(uses=0, slots=(0, 2)).turn("I strike.", SWORD)
    if d20:
        asked = paladin.turn(d20)
    card, open_before, left = paladin.card, pending_turn(paladin)["weaponAttack"], paladin.left()
    shown = paladin.turn("Hm?", {**SWORD, **more, "requiresPlayerInput": {"kind": "choice", "prompt": "He falls. What next?", **ask}})
    assert (shown, paladin.card, paladin.left(), paladin.events) == (asked, card, left, None)
    assert pending_turn(paladin)["weaponAttack"] == open_before


def test_an_answer_may_say_again_what_the_open_turn_already_holds(paladin):
    choice = {"requiresPlayerInput": {"kind": "choice", "prompt": STILL_UP}}
    # A smite declared with the attack, at the d20 and at the dice; paid once, at the end.
    paladin.paladin().turn("I smite him.", {**SWORD, **SMITE})
    for d20 in ("17", None):
        assert paladin.turn("Is he still up?", {**SWORD, **SMITE, **choice}) == STILL_UP and paladin.left() == (1, 0, 0, 27)
        if d20:
            paladin.turn(d20)
    assert paladin.turn("5, 9") == "turn played" and paladin.left() == (0, 0, 0, 11)
    # A smite that joins only now: the same words beside the new dice.
    paladin.paladin().turn("I strike.", SWORD)
    paladin.turn("17")
    assert paladin.turn("I smite it", {**SWORD, **SMITE, "resources": [FREE_USE], **choice}) == STILL_UP
    assert paladin.card.endswith("2d8 for Divine Smite, one number for each.") and paladin.left() == (1, 0, 0, 27)
    # A spell and its slot.
    bolt = {"ability": "Guiding Bolt", "resources": [SLOT]}
    paladin.start(**knows(paladin, "Guiding Bolt", level1=(1, 2))).turn("I cast it.", bolt)
    assert paladin.turn("Is he still up?", {**bolt, **choice}) == STILL_UP and paladin.now()[0] == 1
    paladin.turn("17")
    assert paladin.turn("Is he still up?", {**bolt, **choice}) == STILL_UP
    assert paladin.turn("9") == "turn played" and paladin.now()[0] == 0


@pytest.mark.parametrize("first,then", [("cast", "adjudicated"), ("adjudicated", "adjudicated"), ("adjudicated", "cast")])
def test_an_answer_at_a_spells_open_card_is_shown_under_either_label(paladin, first, then):
    bolt, choice = {"ability": "Guiding Bolt", "resources": [SLOT]}, {"requiresPlayerInput": {"kind": "choice", "prompt": STILL_UP}}
    paladin.start(**knows(paladin, "Guiding Bolt", level1=(1, 2))).turn("I cast it.", {**bolt, "action": first})
    for answer in ("17", "9"):
        card, before = paladin.card, pending_turn(paladin)["weaponAttack"]
        assert paladin.turn("Is he still up?", {**bolt, "action": then, **choice}) == STILL_UP
        assert paladin.card == card and pending_turn(paladin)["weaponAttack"]["dice"] == before["dice"]
        # Another spell is still another action.
        other = {"requiresPlayerInput": {"kind": "choice", "prompt": "The light falls on you all."}}
        assert "falls on you all" not in paladin.turn("And now?", {"ability": "Bless", "action": then, **other})
        said = paladin.turn(answer)
    assert said == "turn played" and paladin.now()[0] == 0


def test_a_bonus_action_in_an_answer_counts_only_where_the_open_turn_holds_it(paladin):
    choice = {"requiresPlayerInput": {"kind": "choice", "prompt": STILL_UP}}
    mark = {**SWORD, "bonusAction": marks("Hunter's Mark")["bonusAction"]}
    paladin.paladin(slots=(1, 2)).turn("I mark him and strike.", mark)
    before = pending_turn(paladin)["weaponAttack"]
    assert before["batch"]["intents"][0]["bonusAction"] and not before.get("hitSpell")
    assert paladin.turn("Is he still up?", {**mark, **choice}) == STILL_UP
    # Before the hit a smite cannot join: words that may tell of it are not shown, and nothing is added.
    asked = paladin.paladin().turn("I strike.", SWORD)
    before = pending_turn(paladin)["weaponAttack"]
    assert paladin.turn("I smite it", {**SWORD, **SMITE, **choice}) == asked
    assert pending_turn(paladin)["weaponAttack"] == before and paladin.left() == (1, 0, 0, 27)


def test_after_an_answer_at_the_d20_the_player_may_still_change_the_action(paladin, monkeypatch):
    paladin.paladin().turn("I strike.", SWORD)
    paladin.turn("Is he still up?", {**SWORD, "requiresPlayerInput": {"kind": "choice", "prompt": STILL_UP}})
    reads(monkeypatch, "decline")
    assert paladin.turn("Then I dodge.", {"action": "dodge", "ability": None, "targetId": None}) == "turn played"
    assert [event["intent"]["action"] for event in paladin.events][0] == "dodge" and paladin.now()[1][0] == 27


@pytest.mark.parametrize("who", ["npc", "enemy"])
def test_only_the_players_own_answer_is_shown_at_the_card(paladin, who):
    from core.managers import combat_orchestrator as co

    paladin.paladin().turn("I strike.", SWORD)
    encounter, pending = json.loads(paladin.files[0][1]), pending_turn(paladin)
    encounter["creatures"].append(dict(encounter["creatures"][1], combatantId="x", name="Orrin", type=who))
    theirs = {**SWORD, "actorId": "x", "requiresPlayerInput": {"kind": "choice", "prompt": "Orrin asks who goes first."}}
    mine = {**SWORD, "actorId": "p", "requiresPlayerInput": {"kind": "choice", "prompt": STILL_UP}}
    record = pending["weaponAttack"]
    for intents, shown in (([theirs, mine], STILL_UP), ([mine, theirs], STILL_UP), ([theirs], None)):
        assert co._open_roll_reply(
            encounter, pending, "Is he still up?", {"phase": "attack", "dice": [{"count": 1, "sides": 20}]},
            {"intent_provider": lambda *a, **k: {"intents": intents}}, follow_up=True, record=record) == shown


BEFORE = ("For Mira, Divine Smite is a Bonus Action that follows a hit with a melee weapon or an Unarmed Strike. When the player says "
          "they smite, the intent's action is the melee attack they name, or one with the weapon in hand if they name none, and Divine "
          "Smite is its bonusAction {spellName: Divine Smite, targetId%s}, paid with %s left). Ask for the attack roll alone: the game "
          "takes the payment and asks for the smite's dice only when the attack hits. When the player does not smite, leave Divine "
          "Smite out.")
AFTER = ("Mira's Longsword has just hit Gorvek, so Divine Smite can follow now, as a Bonus Action. When the player's line smites, set "
         "bonusAction {spellName: Divine Smite, targetId: g0%s} on the player's intent, paid with %s left). The hit stands: the game "
         "adds %s to this same damage roll, and requiresPlayerInput.prompt asks for that roll. When the player's line does not smite, "
         "leave Divine Smite out.")
NOTHING = ("Mira has no spell slot and no use of Paladin's Smite left for Divine Smite. When the player says they smite, the attack they "
           "name goes ahead alone: say in rollLead that nothing is left for the smite, and spend nothing. When the player does not "
           "smite, leave Divine Smite out.")
A_USE, ONE_SLOT = "a use of Paladin's Smite (1 of 1", "one level 1 slot (1 of 2"


@pytest.fixture
def planner_asked(paladin, monkeypatch):
    """The planner's request for the fight on disk, up to the provider call; ``turn`` with the real request."""
    from core.ai import combat_agent

    sent = []

    def provider(task, call, **kwargs):
        sent.append(json.loads(kwargs["messages"][-1]["content"]))
        raise SystemExit

    def asked(correction=None, **more):
        encounter = json.loads(paladin.files[0][1])
        encounter["creatures"][0].update(more)
        pending = encounter["combatState"].get("pendingTurn") or {"actorIds": ["p", "g0"]}
        monkeypatch.setattr(combat_agent, "capture_and_fanout", provider)
        with pytest.raises(SystemExit):
            combat_agent.request_intent_batch(encounter, {"Mira": paladin.sheet(), "Gorvek": {"type": paladin.foe}}, pending, "I smite.",
                                              correction=correction)
        return sent[-1]
    return asked


@pytest.mark.parametrize("sheet,note", [
    ({}, BEFORE % ("", A_USE)), ({"uses": 0, "slots": (1, 2)}, BEFORE % (", slotLevel: 1", ONE_SLOT)), ({"uses": 0}, NOTHING),
    ({"level": 5}, None), ({"slots": (0, 0), "classFeatures": [{"name": "Lay On Hands"}]}, NOTHING)])
def test_the_planner_is_told_of_divine_smite_before_the_attack(paladin, planner_asked, sheet, note):
    paladin.paladin(**sheet)
    path, text = paladin.files[1]
    path.write_text(text.replace("Hunter's Mark", "Bless"))
    told = planner_asked()
    assert told.get("bonusActionSpellNote") == note and (note is None or list(told)[-1] == "bonusActionSpellNote")
    assert list(planner_asked({"error": "no"}))[-1] == "correction"
    assert "bonusActionSpellNote" not in planner_asked(type="npc")
    assert "bonusActionSpellNote" not in planner_asked({"openRollReply": {"label": "Longsword", "phase": "attack"}})
    path.write_text(text.replace("Hunter's Mark", "Bless").replace("Divine Smite", "Aid"))
    assert "bonusActionSpellNote" not in planner_asked()


@pytest.mark.parametrize("sheet,d20,note", [
    ({}, "17", AFTER % ("", A_USE, "2d8 radiant")), ({"uses": 0, "slots": (1, 2)}, "17", AFTER % (", slotLevel: 1", ONE_SLOT, "2d8 radiant")),
    ({"foe": "Undead"}, "17", AFTER % ("", A_USE, "3d8 radiant (Gorvek is Undead)")),
    ({"foe": "Fiend"}, "20", AFTER % ("", A_USE, "6d8 radiant (Gorvek is a Fiend)")), ({"uses": 0}, "17", None),
    ({"level": 5}, "17", AFTER % ("", A_USE, "2d8 radiant"))])
def test_the_planner_is_told_of_divine_smite_after_a_hit(paladin, planner_asked, monkeypatch, sheet, d20, note):
    from core.managers import combat_orchestrator as co

    paladin.paladin(**sheet)
    path, text = paladin.files[1]
    path.write_text(text.replace("Hunter's Mark", "Bless"))
    paladin.turn("I strike.", SWORD)
    replies, whole = [], co._open_roll_reply

    def reply(encounter, pending, line, request, given, **kwargs):
        def provider(*a, correction, **k):
            replies.append(correction["openRollReply"])
            return given["intent_provider"](*a, correction=correction, **k)
        return whole(encounter, pending, line, request, dict(given, intent_provider=provider), **kwargs)

    monkeypatch.setattr(co, "_open_roll_reply", reply)
    paladin.turn("Hm?", {})
    paladin.turn(d20)
    paladin.turn("Hm?", {})
    at_the_d20, at_the_damage = replies
    assert at_the_d20["dropAllowed"] is True and ("dropAllowed" in at_the_damage) is (note is None)
    told = planner_asked({"openRollReply": at_the_damage})
    assert told.get("bonusActionSpellNote") == note and list(told)[-1] == "correction"
    if note:  # the smite is cast: it cannot follow a second time
        paladin.turn("I smite it", FOLLOWS)
        assert pending_turn(paladin)["weaponAttack"]["hitSpell"]
        assert "bonusActionSpellNote" not in planner_asked({"openRollReply": at_the_damage})


CAN_FOLLOW = '%s can still join this hit: say "I cast %s" before you roll the damage.'
SMITE_LINE = CAN_FOLLOW % ("Divine Smite", "Divine Smite")


def told_of_the_smite(paladin, *swings, line=SMITE_LINE):
    """For each swing (a d20, or a d20 and the plan) of one fight, whether the dice card says what can follow the hit."""
    told = []
    for swing in swings:
        d20, plan = swing if isinstance(swing, tuple) else (swing, SWORD)
        paladin.card = None
        paladin.turn("I strike.", plan)
        paladin.card = None
        if paladin.turn(d20) != "turn played":
            shown, asks = paladin.card, pending_turn(paladin)["weaponAttack"]["dice"].count("+") + 1
            assert paladin.turn(", ".join(["6"] * asks)) == "turn played"
        else:
            shown = None
        told.append(bool(shown) and shown.endswith(line))
        assert told[-1] or "can still join" not in str(shown)
    return told


def fight_state(paladin):
    return json.loads(paladin.files[0][1])["combatState"]


def test_each_fight_tells_once_that_a_smite_can_follow_a_hit(paladin):
    """Seat 40: twelve hits in all, and the player was never told. Four were at level 1, without the spell."""
    fights = [("17", "17", "20", "17", "17"), ("2", "17", "17"), ("17",)]
    told = [told_of_the_smite(paladin.paladin(hp=400), *fight) for fight in fights]
    assert told == [[True, False, False, False, False], [False, True, False], [True]]
    assert paladin.left()[:3] == (1, 0, 0)  # a line, not a payment
    paladin.paladin(hp=400, level=1, classFeatures=[], **knows(paladin, "Bless", "Cure Wounds", "Healing Word", level1=(2, 2)))
    assert told_of_the_smite(paladin, "17", "17", "20", "17") == [False] * 4
    assert "hitSpellTold" not in fight_state(paladin)


@pytest.mark.parametrize("sheet,swings,told", [
    ({}, [("17", {**SWORD, **SMITE}), "17"], [False, False]),  # the player knows it: cast with the attack,
    ({}, [("2", {**SWORD, **SMITE}), "17"], [False, False]),  # also when that attack missed (seat 40, screen 148)
    ({"uses": 0}, ["17"], [False]), ({"uses": 0, "slots": (1, 2)}, ["17"], [True]),
    ({"uses": 0, "second": (1, 2)}, ["20"], [True]), ({"level": 5}, ["17"], [True]),
    ({}, [("17", MARKS[2][1]), "17"], [False, True]),  # an arrow
    ({}, [("17", {**SWORD, "bonusAction": DRINK}), "17"], [False, True]),  # this turn's Bonus Action is taken
    ({"features": [RAGE]}, [("17", {**SWORD, **RAGES}), "17"], [False, False])])  # nobody casts while raging
def test_the_line_of_a_smite_is_true_whenever_it_is_said(paladin, sheet, swings, told):
    paladin.paladin(hp=400, **{"slots": (0, 2), **sheet})
    assert told_of_the_smite(paladin, *swings) == told


def test_the_line_goes_when_the_smite_is_cast_and_stays_for_a_question(paladin):
    paladin.paladin(hp=400).turn("I strike.", SWORD)
    paladin.turn("17")
    first = paladin.card
    assert first == "Longsword hit, 22 vs AC 15, on Gorvek. Damage to roll: 1d8, as one total. " + SMITE_LINE
    paladin.turn("How badly is he hurt?", {"requiresPlayerInput": {"kind": "roll", "prompt": "He bleeds. Roll 1d8."}})
    assert paladin.card == first
    paladin.turn("I cast Divine Smite", FOLLOWS)
    assert paladin.card.endswith("Roll 1d8 for your Longsword and 2d8 for Divine Smite, one number for each.")
    assert paladin.turn("5, 9") == "turn played" and told_of_the_smite(paladin, "17") == [False]


def test_the_line_names_whatever_spell_can_follow_as_the_sheet_writes_it(paladin, monkeypatch):
    from core.effects import riders

    paladin.paladin(hp=400, **knows(paladin, "DIVINE smite", level1=(1, 2)))
    assert told_of_the_smite(paladin, "17", line=CAN_FOLLOW % ("DIVINE smite", "DIVINE smite")) == [True]
    oath = dict(riders.hit_spells()["Divine Smite"], label="Oath of Embers", key="oath-of-embers", freeUse="Ember Oath")
    monkeypatch.setattr(riders, "hit_spells", lambda: {"Oath of Embers": oath})
    monkeypatch.setattr(riders, "hit_spell_named", lambda name: oath if name == "Oath of Embers" else None)
    paladin.paladin(hp=400, **knows(paladin, "Divine Smite", "Oath of Embers", level1=(1, 2)))
    assert told_of_the_smite(paladin, "17", "17", line=CAN_FOLLOW % ("Oath of Embers", "Oath of Embers")) == [True, False]


def test_a_fight_saved_before_the_line_goes_on_and_tells_it_at_the_next_hit(paladin):
    import jsonschema

    paladin.paladin(hp=400).turn("I strike.", SWORD)
    paladin.turn("17")
    path, text = paladin.files[0]
    fight = json.loads(text)
    record = fight["combatState"]["pendingTurn"]["weaponAttack"]
    with open(Path(__file__).parents[1] / "schemas/encounter_schema.json", encoding="utf-8") as handle:
        check = jsonschema.Draft7Validator(json.load(handle))
    problems = sorted(error.message for error in check.iter_errors(fight))
    assert fight["combatState"].pop("hitSpellTold") is record.pop("hitSpellTold") is True
    assert sorted(error.message for error in check.iter_errors(fight)) == problems  # the key itself is no problem
    record["cardShown"] = record["cardShown"].replace(". " + SMITE_LINE, "")
    path.write_text(json.dumps(fight))  # as the release before saved it, the damage still to roll
    paladin.turn("How badly is he hurt?", {})
    assert paladin.card == "Longsword hit, 22 vs AC 15, on Gorvek. Damage to roll: 1d8, as one total"
    assert paladin.turn("5") == "turn played" and told_of_the_smite(paladin, "17", "17") == [True, False]


@pytest.mark.parametrize("provider", ["openai", "lmstudio"])
def test_no_model_reads_the_line(paladin, monkeypatch, provider):
    """Two whole turns with the game's own requests (planner, roll reader, storyteller), with the line and without it."""
    from types import SimpleNamespace
    import model_config
    from core.ai import combat_agent, roll_answer
    from core.managers import combat_orchestrator as co

    monkeypatch.setattr(model_config, "get_provider", lambda: provider)
    plans = []

    def model(task, _call, messages, **request):
        sent.append((task, deepcopy(messages), request))
        if len(sent) > 10:
            raise GeneratorExit([task for task, *_ in sent])  # no Exception: the game would ask again and again
        asked = messages[-1]["content"]
        if task == "T096":
            plan = plans.pop(0)
            answer = {"stateVersion": json.loads(asked)["stateVersion"], "intents": [
                dict({"actorId": "p", "mode": "adjudicated", "targetId": "g0", "targets": [], "resources": []}, **deepcopy(plan)),
                {"actorId": "g0", "mode": "known", "action": "defend"}]}
        elif task == "T097":
            facts = json.loads(asked)["authoritativeFacts"]["events"]
            answer = {"narration": "Steel rings.", "coveredEventIds": [fact["eventId"] for fact in facts]}
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(answer)))])

    def read(payload):
        sent.append(("T126", deepcopy(payload), {}))
        return {"kind": "other", "values": []}

    monkeypatch.setattr(combat_agent, "capture_and_fanout", model)
    monkeypatch.setattr(roll_answer, "read_roll_answer", read)

    def play():
        paladin.paladin(hp=400)
        (fight, _), (mira, _) = paladin.files
        cards = []
        reply = {**SWORD, "requiresPlayerInput": {"kind": "roll", "prompt": "He bleeds. Roll 1d8, or I can."}}
        plans[:] = [SWORD, reply, reply, SWORD, FOLLOWS]
        for line in ("I strike.", "17", "How badly is he hurt?", "And his shield?", "6", "Again!", "17", "I cast Divine Smite", "6, 9"):
            encounter = json.loads(fight.read_text())
            delivery = encounter["combatState"].get("pendingDelivery")
            if delivery:
                from core.managers.combat_transaction import acknowledge_delivery
                acknowledge_delivery(str(fight), delivery["deliveryId"])
            sheets = {"Mira": json.loads(mira.read_text()), "Gorvek": {"name": "Gorvek", "type": "Humanoid"}}
            try:
                co.execute_agentic_turn(str(fight), ["p", "g0"], {"Mira": str(mira)}, sheets, line)
            except co.CombatTurnPaused as pause:
                cards.append(pause.card)
        assert not plans
        return cards, json.loads(fight.read_text())

    def plain(value):
        """Without the ids the game draws afresh in every run."""
        text = json.dumps(value, ensure_ascii=False)
        for index, found in enumerate(dict.fromkeys(re.findall(r"[0-9a-f]{16,}|[0-9a-f]{8}-[0-9a-f-]{27}", text))):
            text = text.replace(found, "<id %d>" % index)
        return text

    sent = []
    cards, fight = play()
    with_line = sent
    assert [SMITE_LINE in str(card) for card in cards] == [False, True, True, True, False, False, False]
    assert fight["combatState"]["hitSpellTold"] is True
    assert [task for task, *_ in with_line] == ["T096", *["T126", "T096"] * 2, "T097", "T096", "T126", "T096", "T097"]
    monkeypatch.setattr(co, "hit_spell_line", lambda *a: None)
    sent = []
    cards, _fight = play()
    assert not any(SMITE_LINE in str(card) for card in cards)
    assert plain(sent) == plain(with_line) and "can still join" not in plain(with_line)


# The player's target: checked before any die is asked, and never changed in silence.
def at(target, delta=None, **plan):
    """A plan at ``target``: its row lists ``delta``, or it lists none."""
    rows = [] if delta is None else [{"combatantId": target, "hpDelta": delta}]
    return {"targetId": target, "targets": rows, **plan}


def asks(die, phase):
    return {"requiresPlayerInput": {"kind": "roll", "phase": phase, "die": die, "weaponName": "Longsword",
                                    "prompt": "Roll %s." % die}}


STAB = {"action": "attack", "ability": "Longsword", "abilityRow": attack_row(0)}
# An attack that also puts something on its target: the planner, not code, asks its dice.
SHOVE = dict(STAB, effects=[{"op": "add", "combatantId": "g0", "effect": {
    "name": "Marked", "description": "seen", "durationRounds": 1}}])
WIS = {"save": {"type": "wisdom", "dc": 12, "halfOnSave": False}}


@pytest.fixture
def fallen(marking):
    """A fight with Gorvek out of it and the others on their feet; what the player reads is in ``lines``."""
    def start(foes=("Gorvek", "Brak"), out=("g0",), sheet=None, **row):
        marking.start(foes=foes, **(sheet or {}))
        fight, text = marking.files[0]
        encounter = json.loads(text)
        for creature in encounter["creatures"]:
            if creature["combatantId"] in out:
                creature.update({"currentHitPoints": 0, "status": "dead", **row})
        fight.write_text(json.dumps(encounter))
        return marking
    return start


def hit_points(table):
    return [c["currentHitPoints"] for c in json.loads(table.files[0][1])["creatures"][1:]]


@pytest.mark.parametrize("row,told", [
    ({}, "Gorvek is already down."), ({"status": "unconscious"}, "Gorvek is already down."),
    ({"status": "defeated"}, "Gorvek is already down."),
    ({"status": "defeated", "resolution": "fled", "currentHitPoints": 9}, "Gorvek has left the fight."),
    ({"status": "defeated", "resolution": "yielded", "currentHitPoints": 9}, "Gorvek has left the fight.")])
@pytest.mark.parametrize("plan", [
    at("g0", **STAB, **asks("1d20", "attack")), at("g0", **STAB), at("g0", -4, **STAB), at("g0"),
    at("g0", 0, ability="Charm Person", **WIS), at("g0", 0, ability="Magic Missile"),
    at("g0", -3, action="improvise", ability="Lamp oil"),
    at("g0", action="improvise", ability="Lamp oil", **asks("1d4", "damage")),
    at("g1", **STAB, bonusAction={"featureName": "Off-hand Attack", "targetId": "g0"}),
    dict(marks("Hex"), targetId="g1")])
def test_a_target_out_of_the_fight_is_asked_back_before_any_die(fallen, row, told, plan):
    table = fallen(**row)
    before, sheet = hit_points(table), table.sheet()
    assert table.turn("I finish Gorvek.", plan) == told + " Who is your target instead?"
    assert pending_turn(table)["playerExchanges"][-1]["dmRequest"] == told + " Who is your target instead?"
    assert table.corrections == [None] and hit_points(table) == before and table.sheet() == sheet
    assert "weaponAttack" not in pending_turn(table) and pending_turn(table)["stage"] == "intent_pending"
    # The turn is still the player's: the one they name now is attacked.
    assert table.turn("Brak, then.", at("g1", **STAB)) == "Longsword attack on Brak: 1d20"
    table.turn("17")
    assert table.turn("5") == "turn played" and hit_points(table) == [before[0], 27 - 7]


def test_every_name_out_of_the_fight_is_told(fallen):
    three = {"targets": [{"combatantId": "g%d" % i, "hpDelta": 0} for i in range(3)], "targetId": None,
             "ability": "Fireball", "save": {"type": "dexterity", "dc": 12, "halfOnSave": True}}
    book = {"spellcasting": {"spellSaveDC": 12, "spells": {"level3": ["Fireball"]},
                             "spellSlots": {"level%d" % n: {"current": 1, "max": 1} for n in (1, 3)}}}
    foes = ("Wolf_1", "Wolf_2", "Garrick Stoll")
    assert fallen(foes, ("g0", "g1", "g2"), book).turn("All.", three) == (
        "Wolf 1, Wolf 2 and Garrick Stoll are already down. Who is your target instead?")
    # One of them stands: the spell goes ahead as before.
    assert "Who is your target" not in fallen(foes, ("g0", "g2"), book).turn("All.", three)


@pytest.mark.parametrize("plan", [
    at("g0", 5, ability="Cure Wounds"), at("g0", 0, action="improvise", ability="Search"), at("g0", **CHOICE),
    {"action": "defend", "targetId": None}])
def test_help_a_search_and_the_planners_own_question_are_not_asked_back(fallen, plan):
    assert "Who is your target" not in fallen(status="unconscious").turn("I bend over Gorvek.", plan, plan, plan)


@pytest.mark.parametrize("answers", [
    [("14", at("g1", **SHOVE, **asks("1d8", "damage")))],
    [("14", at("g0", **SHOVE, **asks("1d8", "damage"))), ("2", at("g1", -4, **SHOVE))]])
def test_the_target_of_the_roll_is_not_changed_in_silence(marking, answers):
    marking.start(foes=("Gorvek", "Brak"))
    assert marking.turn("I stab Gorvek.", at("g0", **SHOVE, **asks("1d20", "attack"))) == "Roll 1d20."
    told = [marking.turn(*answer) for answer in answers]
    assert told[-1] == "Do you mean Gorvek or Brak?" and "Do you mean Gorvek or Brak?" not in told[:-1]
    assert hit_points(marking) == [27, 27] and marking.corrections == [None]
    # The player's word decides, either way; no second question.
    plan = at("g0", **SHOVE, **asks("1d8", "damage"))
    if len(answers) == 1:
        assert marking.turn("Gorvek.", plan) == "Roll 1d8."
    assert marking.turn("5", at("g0", -7, **SHOVE)) == "turn played" and hit_points(marking)[1] == 27


@pytest.mark.parametrize("hero,too_many", [({}, 2), ({"class": "Fighter", "level": 5}, 3)])
def test_a_corrected_plan_does_not_move_to_another_target(marking, hero, too_many):
    marking.start(foes=("Gorvek", "Brak"), **hero)
    refused = dict(at("g0", **STAB), attacks=too_many)
    assert marking.turn("I stab Gorvek.", refused, at("g1", **STAB)) == "Do you mean Gorvek or Brak?"
    assert len(marking.corrections) == 2 and hit_points(marking) == [27, 27]
    assert marking.turn("Gorvek.", at("g0", **STAB)) == "Longsword attack on Gorvek: 1d20"
    marking.start(foes=("Gorvek", "Brak"), **hero)
    assert marking.turn("I stab Gorvek.", refused, at("g0", **STAB)) == "Longsword attack on Gorvek: 1d20"


@pytest.mark.parametrize("line,answers", [("3", 1), ("Roll it for me.", 2)])
def test_the_next_attack_of_one_action_may_go_to_another(marking, line, answers):
    marking.start(foes=("Gorvek", "Brak"), level=5, **{"class": "Fighter"})
    marking.turn("Gorvek, then Brak.", at("g0", **SHOVE, attacks=2, **asks("1d20", "attack")))
    plans = [at("g0", **SHOVE, attacks=2, playerRoll={"gameRolls": True}),
             at("g1", **SHOVE, attacks=2, **asks("1d20", "attack"))][-answers:]
    assert "Do you mean" not in marking.turn(line, *plans) and len(marking.corrections) == answers


def test_a_monsters_plan_is_not_the_players_to_answer_for(fallen):
    from core.managers import combat_orchestrator as co

    encounter = json.loads(fallen().files[0][1])
    encounter["creatures"][0].update(status="unconscious", currentHitPoints=0)
    plan = {"intents": [{"actorId": "g1", "action": "attack", "targetId": "p"}]}
    assert co._check_player_target(None, encounter, {}, {"actorIds": ["g1"]}, plan, [], None) == []


@pytest.mark.parametrize("foe_hp,declared,shown", [(27, -4, 7), (27, -30, 7), (27, -7, 7), (3, -4, 7)])
def test_the_damage_on_the_screen_is_the_damage_dealt(marking, monkeypatch, foe_hp, declared, shown):
    from web import shared_state

    told = []
    monkeypatch.setattr(shared_state, "_player_output_sink", told.append)
    marking.start(hp=foe_hp)
    marking.turn("I stab Gorvek.", at("g0", **SHOVE, **asks("1d20", "attack")))
    marking.turn("14", at("g0", **SHOVE, **asks("1d8", "damage")))
    plan = at("g0", declared, playerRoll={"phase": "damage", "faces": [[5]]}, **SHOVE)
    assert marking.turn("5", plan) == "turn played" and hit_points(marking) == [max(0, foe_hp - 7)]
    assert "Longsword damage on Gorvek: %d, as ruled." % shown in [line.get("content") for line in told]


@pytest.mark.parametrize("declared", [-4, -7])
def test_the_corrected_damage_and_the_marks_own_are_told_apart(marking, monkeypatch, declared):
    from web import shared_state

    marking.turn("Hex, then the sword.", {**STAB, **marks("Hex")})
    marking.turn("14")
    assert marking.turn("1, 1") == "turn played"
    (left,), told = hit_points(marking), []
    monkeypatch.setattr(shared_state, "_player_output_sink", told.append)
    marking.turn("I stab Gorvek.", at("g0", **SHOVE, **asks("1d20", "attack")))
    marking.turn("14", at("g0", **SHOVE, **asks("1d8", "damage")))
    assert marking.turn("5, 3", at("g0", declared, playerRoll={"phase": "damage", "faces": [[5]]}, **SHOVE)) == "turn played"
    (hit,), (rider,) = (marking.events[0]["outcome"][key] for key in ("targets", "damageRiders"))
    assert hit.get("damage") == (7 if declared == -4 else None)  # kept only where code changed the number
    lines = [line.get("content") for line in told]
    assert rider["label"] == "Hex" and hit_points(marking) == [left - 7 - rider["damage"]]
    assert "Longsword damage on Gorvek: 7, as ruled." in lines and any("Hex" in str(line) for line in lines)


def _rescue_scene(hero, friend, foe, remedy, plan):
    """The hero lies at 0 HP with the remedy in their own pack; the foe and the hero's friend act."""
    ids = {hero: "cmb-player-1", friend: "cmb-npc-1", foe: "cmb-enemy-1"}
    ids.update(plan.pop("ids", {}))
    sheets = {name: {"name": name, "class": "Rogue", "level": 2, "hitPoints": hp, "maxHitPoints": top, "armorClass": 14,
                     "speed": 30, "abilities": {"dexterity": 17, "wisdom": 14}, "equipment": pack,
                     "status": "alive" if hp else "unconscious",
                     "attacksAndSpellcasting": [
                         {"name": "Shortsword", "type": "melee", "attackBonus": 5, "damageDice": "1d6", "damageBonus": 3,
                          "damageType": "piercing"},
                         {"name": "Shortbow", "type": "ranged", "attackBonus": 5, "damageDice": "1d6", "damageBonus": 3,
                          "damageType": "piercing"}], "ammunition": [{"name": "Arrows", "quantity": 10}]}
              for name, hp, top, pack in ((hero, 0, 18, [remedy]), (friend, 2, 15, []))}
    sheets[foe] = {"name": foe, "speed": 30}
    creatures = [
        {"name": hero, "type": "player", "faction": "party", "status": "unconscious", "initiative": 11,
         "currentHitPoints": 0, "maxHitPoints": 18, "armorClass": 18},
        {"name": friend, "type": "npc", "faction": "party", "status": "alive", "initiative": 6,
         "currentHitPoints": 2, "maxHitPoints": 15, "armorClass": 14},
        {"name": foe, "type": "enemy", "faction": "hostile", "status": "alive", "initiative": 12,
         "currentHitPoints": 37, "maxHitPoints": 52, "armorClass": 15}]
    return [dict(c, combatantId=ids[c["name"]]) for c in creatures], sheets, dict(plan, actorId=ids[friend])


# What the planner sent (seat 40, call 1148), and the same deed among people nobody has written yet.
RESCUES = {
    "seat 40": _rescue_scene(
        "Aldric Ember", "Scout Kira", "Malarok the Corruptor",
        {"item_name": "Potion of Healing", "nql_id": "item:buy:potion-of-healing:1",
         "catalog_id": "itemdef:srd/potion-of-healing", "item_type": "consumable", "quantity": 1, "consumable": True},
        {"ids": {"Aldric Ember": "cmb-player-aldric-ember-1", "Scout Kira": "cmb-npc-scout-kira-1",
                 "Malarok the Corruptor": "cmb-enemy-malarok-the-corruptor-1"},
         "action": "adjudicated", "mode": "adjudicated",
         "description": "Kira administers the Potion of Healing from Aldric's pack to him, then fires her shortbow at Malarok.",
         "bonusAction": {"item": {"nqlId": "item:buy:potion-of-healing:1"}, "targetId": "cmb-player-aldric-ember-1"},
         "abilityRow": {"combatantId": "cmb-npc-scout-kira-1", "family": "attacksAndSpellcasting", "index": 1},
         "ability": "Shortbow", "targetId": "cmb-enemy-malarok-the-corruptor-1",
         "resources": [{"owner": "Aldric Ember", "kind": "item", "name": "Potion of Healing", "delta": -1},
                       {"owner": "Scout Kira", "kind": "ammunition", "name": "Arrows", "delta": -1}]}),
    "invented": _rescue_scene(
        "Odo Marrin", "Tuva Reed", "Ash Warden",
        {"item_name": "Moss-Glass Tonic", "nql_id": "item:tonic", "item_type": "consumable", "quantity": 1,
         "heal": {"count": 1, "sides": 8, "bonus": 1}},
        {"action": "defend", "mode": "adjudicated", "description": "Tuva pours the tonic from Odo's belt between his lips.",
         "bonusAction": {"item": {"nqlId": "item:tonic"}, "targetId": "cmb-player-1"}})}


@pytest.fixture
def rescue(tmp_path, monkeypatch):
    """A whole round without the hero, on files; only the planner's answers for the friend are scripted."""
    from types import SimpleNamespace
    from core.managers import combat_orchestrator as co

    monkeypatch.chdir(tmp_path)
    line = "No player action this round: the player character is down and cannot act."

    def play(scene, *answers, left=1):
        creatures, sheets, plan = deepcopy(RESCUES[scene])
        hero, friend, foe = (c["name"] for c in creatures)
        sheets[hero]["equipment"][0]["quantity"] = left
        fight = tmp_path / "fight.json"
        fight.write_text(json.dumps({"encounterId": "E", "combatState": {"pipelineMode": "agentic"}, "creatures": creatures}))
        paths = {name: tmp_path / (name + ".json") for name in (hero, friend)}
        for name, path in paths.items():
            path.write_text(json.dumps(sheets[name]))
        table = SimpleNamespace(hero=hero, friend=friend, told=[], heard=[])

        def scripted(encounter, characters, pending, player_input, **kwargs):
            table.told.append(kwargs["correction"])
            table.heard.append(player_input)
            answer = answers[len(table.told) - 1]
            deeds = {creatures[2]["combatantId"]: {"actorId": creatures[2]["combatantId"], "mode": "known", "action": "defend"},
                     plan["actorId"]: dict(deepcopy(answer or plan), actorId=plan["actorId"])}
            return {"stateVersion": encounter["combatState"]["revision"], "intents": [deeds[i] for i in pending["actorIds"]]}

        table.events = co.execute_agentic_turn(
            str(fight), [c["combatantId"] for c in sorted(creatures[1:], key=lambda c: -c["initiative"])],
            {n: str(p) for n, p in paths.items()}, sheets, line,
            intent_provider=scripted, narrator=lambda *a, **k: {
                "narration": "Told.", "coveredEventIds": [e["eventId"] for e in a[1]]})["events"]
        table.fight = json.loads(fight.read_text())
        table.sheets = {name: json.loads(path.read_text()) for name, path in paths.items()}
        table.line = line
        return table

    return play


@pytest.mark.parametrize("scene", RESCUES)
def test_what_a_friend_lacks_is_told_to_the_planner_and_never_to_the_player(rescue, scene):
    """The hero lay there, "go on" was all the player wrote, and read "You have no requested item left" (seat 40)."""
    table = rescue(scene, None, {"action": "defend", "mode": "known"}, left=0)  # the plan as it was sent, then another
    remedy = RESCUES[scene][1][table.hero]["equipment"][0]["item_name"]
    first, second = table.told
    assert first is None and second["error"] == "%s has no %s left. Nothing was spent." % (table.hero, remedy)
    assert "PLAYER" not in second["instruction"] and "requiresPlayerInput" not in second["instruction"]
    assert second["error"] in second["instruction"]
    assert table.heard == [table.line] * 2  # the round's own input, both times
    assert [e["intent"]["action"] for e in table.events] == ["defend", "defend"]
    assert table.sheets[table.hero]["equipment"][0]["quantity"] == 0 and table.sheets[table.hero]["hitPoints"] == 0


@pytest.mark.parametrize("scene", RESCUES)
def test_a_friend_uses_the_remedy_from_the_pack_of_the_one_who_lies_there(rescue, scene):
    """Kira reached for the potion in Aldric's pack, as anybody would; the engine looked only in Kira's (seat 40)."""
    table = rescue(scene, None, left=2)
    assert table.told == [None]
    hero, friend = table.sheets[table.hero], table.sheets[table.friend]
    bonus = table.events[1]["bonusAction"]
    spent, = bonus["resources"]
    healed, = bonus["outcome"]["targets"]
    assert (spent["owner"], spent["before"], spent["after"]) == (table.hero, 2, 1)
    assert healed["hpBefore"] == 0 < healed["hpAfter"] == int(bonus["rolls"][0]["actual"]) == hero["hitPoints"]
    assert hero["status"] == "alive" and hero["equipment"][0]["quantity"] == 1  # once, also where the plan lists it twice
    assert table.fight["creatures"][0]["currentHitPoints"] == hero["hitPoints"]
    assert friend["equipment"] == [] and friend["hitPoints"] == 2
    assert friend["ammunition"][0]["quantity"] == (9 if scene == "seat 40" else 10)


@pytest.mark.parametrize("theirs", (0, 1))
def test_the_one_remedy_is_paid_once_whoever_the_plan_names(rescue, monkeypatch, theirs):
    """Listed again on the Action under the other's name: the friend for a potion of the hero's, the hero for one of the friend's."""
    creatures, sheets, plan = deepcopy(RESCUES["seat 40"])
    hero, friend = creatures[0]["name"], creatures[1]["name"]
    if theirs:
        sheets[friend]["equipment"] = [dict(sheets[hero]["equipment"][0], nql_id="item:own")]
        plan["bonusAction"]["item"] = {"catalog_id": "itemdef:srd/potion-of-healing"}
    else:
        plan["resources"][0]["owner"] = friend
    monkeypatch.setitem(RESCUES, "seat 40", (creatures, sheets, plan))
    table = rescue("seat 40", None)
    assert table.told == [None] and table.sheets[hero]["hitPoints"] > 0
    assert [r["quantity"] for r in table.sheets[hero]["equipment"]] == [theirs]
    assert [r["quantity"] for r in table.sheets[friend]["equipment"]] == [0] * theirs


@pytest.mark.parametrize("scene", RESCUES)
@pytest.mark.parametrize("hp", [1, 17])
def test_only_the_player_spends_what_a_hero_above_0_hp_carries(rescue, monkeypatch, scene, hp):
    """The remedy is spent before anything is told, so the player could not refuse; the planner plans again."""
    creatures, sheets, plan = deepcopy(RESCUES[scene])
    hero, friend = creatures[0]["name"], creatures[1]["name"]
    creatures[0].update(status="alive", currentHitPoints=hp, initiative=1)  # acts after the friend
    sheets[hero].update(status="alive", hitPoints=hp)
    monkeypatch.setitem(RESCUES, scene, (creatures, sheets, plan))
    table = rescue(scene, None, {"action": "defend", "mode": "known"})
    refused = ("On %s's turn %s is above 0 HP, and only the player spends what is in %s's pack. Nothing was spent."
               % (friend, hero, hero))
    first, second = table.told
    assert first is None and second["error"] == refused and refused in second["instruction"]
    assert "PLAYER" not in second["instruction"] and "requiresPlayerInput" not in second["instruction"]
    assert table.heard == [table.line] * 2  # the player is asked nothing
    assert table.sheets[hero]["equipment"][0]["quantity"] == 1 and table.sheets[hero]["hitPoints"] == hp


@pytest.mark.parametrize("owner,hp", [("player", 0), ("npc", 0), ("npc", 9)])
def test_who_may_still_reach_into_a_friends_pack(owner, hp):
    """Two remedies, two friends who both want to help: of the hero's pack only the first, who gets the hero up."""
    creatures, sheets, plan = deepcopy(RESCUES["invented"])
    creatures[0].update(type=owner, currentHitPoints=hp, status="alive" if hp else "unconscious")
    sheets["Odo Marrin"].update(hitPoints=hp, status=creatures[0]["status"])
    sheets["Odo Marrin"]["equipment"][0]["quantity"] = 2
    creatures.append(dict(creatures[1], name="Hob Tannet", combatantId="cmb-hob"))
    sheets["Hob Tannet"] = dict(sheets["Tuva Reed"], name="Hob Tannet")
    encounter = {"encounterId": "E", "combatState": {"revision": 1, "round": 1}, "creatures": creatures}

    def play(*ids):
        batch = {"stateVersion": 1, "intents": [dict(deepcopy(plan), actorId=i, stateVersion=1, targets=[], resources=[]) for i in ids]}
        return resolve_claimed_window(encounter, sheets, {"baseRevision": 1, "round": 1, "turnId": "turn", "actorIds": list(ids)},
                                      batch, r.DeterministicRollSource({}))[2]

    ids = ("cmb-npc-1", "cmb-hob")
    assert play(ids[0])["Odo Marrin"]["equipment"][0]["quantity"] == 1
    if owner == "npc":
        assert play(*ids)["Odo Marrin"]["equipment"][0]["quantity"] == 0
    else:
        with pytest.raises(CombatIntentError, match="On Hob Tannet's turn Odo Marrin is above 0 HP, and only the player spends"):
            play(*ids)
    assert sheets["Odo Marrin"]["equipment"][0]["quantity"] == 2  # the sheets given in are never written


def test_whose_remedy_a_friend_reaches_for():
    """Their own first; the pack of the ally it is used on when that is empty; no other pack, and nobody's across the lines."""
    from core.combat.bonus_actions import item_bonus_owner

    row = world()[1]["Mira"]["equipment"][0]
    names = {"p": "Mira", "a": "Ally", "b": "Bryn", "g": "Gorvek"}
    encounter = {"creatures": [{"combatantId": i, "name": n, "type": "enemy" if i == "g" else "npc", "status": "alive",
                                "faction": "hostile" if i == "g" else "party"} for i, n in names.items()]}

    def owner(actor, target, ref={"catalog_id": "itemdef:srd/potion-of-healing"}, **left):
        sheets = {n: {"name": n, "equipment": [dict(row, nql_id="item:" + i, quantity=left[i])] if i in left else []}
                  for i, n in names.items()}
        found = item_bonus_owner(encounter, sheets, next(c for c in encounter["creatures"] if c["combatantId"] == actor),
                                 {"item": ref, "targetId": target})
        return found["name"]

    assert owner("a", "p", a=1, p=1) == owner("a", "a", a=1, p=1) == owner("a", "p", a=1) == "Ally"
    assert owner("a", "p", p=1) == owner("a", "p", a=0, p=1) == owner("a", "p", {"nqlId": "item:p"}, a=1, p=1) == "Mira"
    assert owner("a", "p", b=1) == owner("a", "a", p=1) == owner("a", "p", a=0, p=0) == "Ally"
    assert owner("g", "p", p=1) == "Gorvek" and owner("p", "g", g=1) == "Mira"


LIES_THERE = ("%s lies at 0 HP with %s in the pack: %s. %s can give %s to %s as the one Bonus Action of the turn and still "
              "attack or act as usual.")
RAGE_NOTE = ("Rage is a Bonus Action beside this turn's Action. When the player's words say the hero flies into a rage, "
             "add bonusAction {featureName:'Rage'} and keep the Action. Code spends the use and starts it.")


@pytest.fixture(params=["openai", "lmstudio"])
def asked_of_the_planner(request, monkeypatch):
    """T096's request as the game builds it, up to the provider call, on a hosted and on a local model."""
    import model_config
    from core.ai import combat_agent

    def ask(creatures, sheets, actors=None, correction=None):
        sent = []

        def provider(task, call, **kwargs):
            sent.append(kwargs)
            raise SystemExit
        monkeypatch.setattr(model_config, "get_provider", lambda: request.param)
        monkeypatch.setattr(combat_agent, "capture_and_fanout", provider)
        encounter = {"encounterId": "E", "combatState": {"revision": 1, "round": 1}, "creatures": deepcopy(creatures)}
        ids = actors or [c["combatantId"] for c in creatures if c["type"] != "player" and c["currentHitPoints"]]
        with pytest.raises(SystemExit):
            combat_agent.request_intent_batch(encounter, deepcopy(sheets), {"actorIds": ids}, "Go on.", correction=correction)
        assert sent[0]["_request_provider"] == request.param
        return sent[0]["messages"][1]["content"]
    return ask


def without_the_fallen(monkeypatch):
    from core.combat import bonus_actions

    monkeypatch.setattr(bonus_actions, "with_fallen_allies_items", lambda encounter, characters, actors, listed: (listed, None))


@pytest.mark.parametrize("scene", RESCUES)
def test_the_planner_reads_what_a_friend_can_give_the_one_who_lies_there(asked_of_the_planner, monkeypatch, scene):
    """Kit 134: listed and said last, a friend gives it in 21 of 22 plans; before, in 0 of 11."""
    creatures, sheets, plan = deepcopy(RESCUES[scene])
    hero, friend, _foe = (c["name"] for c in creatures)
    text = asked_of_the_planner(creatures, sheets)
    told = json.loads(text)
    row, = told["bonusActionItems"].pop(plan["actorId"])
    assert told["bonusActionItems"] == {} and row["owner"] == hero and row["item"] == plan["bonusAction"]["item"]
    remedy = sheets[hero]["equipment"][0]["item_name"]
    assert list(told)[-1] == "bonusActionNote"
    assert told["bonusActionNote"] == LIES_THERE % (hero, "a healing remedy", remedy, friend, "it", hero)
    corrected = json.loads(asked_of_the_planner(creatures, sheets, correction={"error": "no"}))
    assert list(corrected)[-2:] == ["bonusActionNote", "correction"] and corrected["bonusActionNote"] == told["bonusActionNote"]
    without_the_fallen(monkeypatch)
    del told["bonusActionItems"], told["bonusActionNote"]
    assert asked_of_the_planner(creatures, sheets) == json.dumps(told, ensure_ascii=False)  # and nothing else differs


def _nobody_down(creatures, sheets):
    creatures[0].update(status="alive", currentHitPoints=1)


def _dead(creatures, sheets):
    creatures[0]["status"] = "dead"


def _own_remedy(creatures, sheets):
    sheets[creatures[1]["name"]]["equipment"] = [dict(sheets[creatures[0]["name"]]["equipment"][0], nql_id="item:own")]


def _none_left(creatures, sheets):
    sheets[creatures[0]["name"]]["equipment"][0]["quantity"] = 0


def _no_remedy(creatures, sheets):
    sheets[creatures[0]["name"]]["equipment"] = [{"item_name": "Rope", "nql_id": "item:rope", "quantity": 1}]


def _on_the_other_side(creatures, sheets):
    creatures[1].update(type="enemy", faction="hostile")


@pytest.mark.parametrize("changed", [_nobody_down, _dead, _own_remedy, _none_left, _no_remedy, _on_the_other_side])
def test_the_request_stays_as_it_was_when_no_friend_can_give_anything(asked_of_the_planner, monkeypatch, changed):
    creatures, sheets, _plan = deepcopy(RESCUES["seat 40"])
    changed(creatures, sheets)
    text = asked_of_the_planner(creatures, sheets)
    assert "bonusActionNote" not in text and '"owner"' not in text
    without_the_fallen(monkeypatch)
    assert asked_of_the_planner(creatures, sheets) == text


def test_what_several_friends_can_give_to_several_who_lie_there(asked_of_the_planner):
    creatures, sheets, _plan = deepcopy(RESCUES["invented"])
    tonic = sheets["Odo Marrin"]["equipment"][0]
    salve = dict(tonic, item_name="Ember Salve", nql_id="item:salve")
    sheets["Odo Marrin"]["equipment"] = [tonic, salve, dict(tonic, nql_id="item:tonic:2")]
    for name, hp, pack in (("Hob Tannet", 4, []), ("Wenna Pike", 0, [salve]), ("Sim Oake", 6, [dict(salve, nql_id="item:own")])):
        creatures.append(dict(creatures[1], name=name, combatantId="cmb-" + name[:3], currentHitPoints=hp,
                              status="alive" if hp else "unconscious"))
        sheets[name] = dict(sheets["Tuva Reed"], name=name, equipment=pack)
    told = json.loads(asked_of_the_planner(creatures, sheets))
    rows = {who: [(row["name"], row.get("owner")) for row in listed] for who, listed in told["bonusActionItems"].items()}
    lie_there = [("Moss-Glass Tonic", "Odo Marrin"), ("Ember Salve", "Odo Marrin"), ("Moss-Glass Tonic", "Odo Marrin"),
                 ("Ember Salve", "Wenna Pike")]
    assert rows == {"cmb-npc-1": lie_there, "cmb-Hob": lie_there, "cmb-Sim": [("Ember Salve", None)]}
    assert told["bonusActionNote"] == " ".join((
        LIES_THERE % ("Odo Marrin", "healing remedies", "Moss-Glass Tonic, Ember Salve", "Tuva Reed or Hob Tannet",
                      "one of them", "Odo Marrin"),
        LIES_THERE % ("Wenna Pike", "a healing remedy", "Ember Salve", "Tuva Reed or Hob Tannet", "it", "Wenna Pike")))


def test_the_heros_own_note_comes_first_and_the_hero_is_not_told(asked_of_the_planner):
    """A friend lies there; the hero, who could rage, and a second friend act."""
    creatures, sheets, _plan = deepcopy(RESCUES["invented"])
    creatures[0].update(status="alive", currentHitPoints=9)
    sheets["Odo Marrin"].update(classFeatures=[RAGE], level=1, **{"class": "Barbarian"})
    creatures[1].update(status="unconscious", currentHitPoints=0)
    sheets["Tuva Reed"]["equipment"], sheets["Odo Marrin"]["equipment"] = sheets["Odo Marrin"]["equipment"], []
    creatures.append(dict(creatures[1], name="Hob Tannet", combatantId="cmb-hob", currentHitPoints=4, status="alive"))
    sheets["Hob Tannet"] = dict(sheets["Tuva Reed"], name="Hob Tannet", equipment=[])
    told = json.loads(asked_of_the_planner(creatures, sheets, ["cmb-player-1", "cmb-enemy-1", "cmb-hob"]))
    assert list(told["bonusActionItems"]) == ["cmb-hob"]
    assert told["bonusActionNote"] == RAGE_NOTE + " " + LIES_THERE % (
        "Tuva Reed", "a healing remedy", "Moss-Glass Tonic", "Hob Tannet", "it", "Tuva Reed")


def test_the_player_is_asked_when_their_own_remedy_is_gone(marking):
    marking.start(equipment=[dict(world(0)[1]["Mira"]["equipment"][0])])
    plan = {"action": "defend", "ability": "Defend", "targetId": None,
            "bonusAction": {"item": {"nqlId": "item:potion:mira"}, "targetId": "p"}}
    assert marking.turn("I drink it.", plan, plan) == ("You have no Potion of Healing left. Nothing was spent. "
                                                       "What do you do instead?")
    assert marking.corrections == [None, "You have no Potion of Healing left. Nothing was spent."]


# Whoever lay at 0 hit points and is healed is awake (#2577, seat 43): one place in the settlement for every kind.
def _fallen(name, hp=0, **more):
    down = hp == 0
    return dict({"name": name, "class": "Fighter", "level": 3, "hitPoints": hp, "maxHitPoints": 20, "armorClass": 14,
                 "speed": 30, "abilities": dict.fromkeys(("strength", "dexterity", "constitution", "intelligence", "wisdom",
                                                          "charisma"), 12),
                 "equipment": [], "temporaryEffects": [], "status": "unconscious" if down else "alive",
                 "condition": "unconscious" if down else "none", "condition_affected": ["unconscious"] if down else []}, **more)


TABLE = {"Runa": ("player", "party"), "Ivo": ("player", "party"), "Sten": ("npc", "party"), "Hask": ("npc", "hostile")}


def _table(**sheets):
    """Two heroes, a companion, a hostile person with a sheet and one without; everybody not named stands."""
    sheets = {name: sheets.get(name) or _fallen(name, 20) for name in TABLE}
    rows = [{"combatantId": name.lower(), "name": name, "type": kind, "faction": side, "armorClass": 14, "maxHitPoints": 20,
             "currentHitPoints": sheets[name]["hitPoints"], "status": sheets[name]["status"],
             "conditions": list(sheets[name]["condition_affected"])} for name, (kind, side) in TABLE.items()]
    rows.append({"combatantId": "ulf", "name": "Ulf", "type": "enemy", "faction": "hostile", "person": True, "armorClass": 12,
                 "maxHitPoints": 20, "currentHitPoints": 0, "status": "unconscious", "conditions": [], "activeEffects": []})
    return {"encounterId": "E", "creatures": rows, "combatState": {"revision": 1, "round": 1, "appliedEventIds": []}}, sheets


def _at(who, before, after, status="alive"):
    return {"combatantId": who.lower(), "hpBefore": before, "hpAfter": after, "statusAfter": status}


def _deed(*records, bonus=None, effects=()):
    event = {"eventId": "deed", "actorId": "sten", "stateVersion": 1, "intent": {"action": "adjudicated"},
             "outcome": {"kind": "adjudicated", "targets": list(records)}, "resources": [], "rolls": [], "effects": list(effects)}
    return dict(event, bonusAction=dict(bonus, resources=[], rolls=[])) if bonus else event


def _gift(who, name="Aid"):
    """An effect that gives 5 hit points, as Aid does."""
    effect = {"effectId": "EFF-gift", "name": name, "description": "Bolstered.", "authoredBy": "engine",
              "modifiers": [{"stat": "maxHitPoints", "value": 5}] if name == "Aid" else [],
              "onApply": [{"stat": "hitPoints", "delta": 5}], "durationKind": "encounter", "duration": "encounter"}
    return {"op": "add", "effect": effect, **({"combatantId": "ulf"} if who == "Ulf" else {"owner": who})}


def _healings(who):
    """Every way back: what the settlement gets for it."""
    healed = _at(who, 0, 8)
    ways = {"a spell or a feature as the Action": _deed(healed),
            "a feature as the Bonus Action": _deed(bonus={"featureName": "Lay On Hands", "outcome": {"targets": [healed]}}),
            "a Bonus Action after the Action": _deed(bonus={"featureName": "Healing Word", "order": "afterAction",
                                                            "outcome": {"targets": [healed]}}),
            "a potion": _deed(bonus={"item": {"nqlId": "item:tonic"}, "targetId": who.lower(), "outcome": {"targets": [healed]}}),
            "hit points of an effect": _deed(effects=[_gift(who, "Mending")])}
    if who != "Ulf":
        ways["Aid"] = _deed(effects=[_gift(who)])
        ways["Aid with its target line"] = _deed(_at(who, 0, 0), effects=[_gift(who)])
    return ways


def _settled(encounter, sheets, event, who):
    """The row and the sheet after the event, and the sheet after the engine wrote it once more."""
    from core.nql import resources

    after, written = r.apply_resolution(encounter, sheets, r.resolution_from_event(encounter, sheets, event))
    row = next(c for c in after["creatures"] if c["name"] == who)
    sheet = written.get(who)
    later = resources.apply_deltas(sheet, {"hpDelta": -1}).sheet if sheet else None
    return after, written, row, later


@pytest.mark.parametrize("who, way", [(who, way) for who in [*TABLE, "Ulf"] for way in _healings(who)])
def test_whoever_is_healed_from_zero_is_awake(who, way):
    from core.managers.combat_state import is_turn_eligible

    encounter, sheets = _table(**({} if who == "Ulf" else {who: _fallen(who)}))
    after, written, row, later = _settled(encounter, sheets, _healings(who)[way], who)
    assert row["currentHitPoints"] > 0 and row["status"] == "alive" and row["conditions"] == [] and is_turn_eligible(row)
    if later is not None:
        assert (written[who]["status"], written[who]["condition"], written[who]["condition_affected"]) == ("alive", "none", [])
        assert (later["status"], later["condition_affected"]) == ("alive", [])
    # After a crash the sheets may be written and the fight not: it comes out the same.
    staged = _healings(who)[way]
    _record_character_state_after(staged, sheets, written)
    again, sheets_again, row_again, _ = _settled(encounter, written, staged, who)
    assert row_again == row and sheets_again == written


@pytest.mark.parametrize("bonus", (False, True))
def test_a_sheet_written_by_an_earlier_version_is_healed_by_the_replay(bonus):
    """Only the event's records tell it then: the second of two, by the Action or the Bonus Action."""
    encounter, sheets = _table(Runa=_fallen("Runa", 8, condition="unconscious", condition_affected=["unconscious"]))
    encounter["creatures"][0].update(currentHitPoints=0, status="unconscious")
    records = [_at("Sten", 9, 17), _at("Runa", 0, 8)]
    event = _deed(bonus={"featureName": "Healing Word", "outcome": {"targets": records}}) if bonus else _deed(*records)
    _, written, row, later = _settled(encounter, sheets, event, "Runa")
    assert (row["status"], written["Runa"]["condition_affected"], later["status"]) == ("alive", [], "alive")


def test_one_spell_wakes_two_and_leaves_every_other_condition():
    listed = ["poisoned", "prone", "unconscious"]
    encounter, sheets = _table(Runa=_fallen("Runa", condition_affected=listed), Sten=_fallen("Sten"))
    event = _deed(_at("Runa", 0, 4), _at("Sten", 0, 4), _at("Ivo", 20, 20))
    _, written, row, later = _settled(encounter, sheets, event, "Runa")
    assert row["conditions"] == written["Runa"]["condition_affected"] == ["poisoned", "prone"]
    assert later["condition_affected"] == ["poisoned", "prone"] and later["status"] == "alive"
    assert (written["Sten"]["status"], written["Sten"]["condition_affected"]) == ("alive", [])


def test_healed_and_felled_again_in_one_event_stays_down():
    encounter, sheets = _table(Runa=_fallen("Runa"))
    event = _deed(_at("Runa", 7, 0, "unconscious"), bonus={"item": {"nqlId": "item:tonic"}, "targetId": "runa",
                                                          "outcome": {"targets": [_at("Runa", 0, 7)]}})
    after, written = r.apply_resolution(encounter, sheets, r.resolution_from_event(encounter, sheets, event))
    assert (written["Runa"]["hitPoints"], written["Runa"]["status"]) == (0, "unconscious")
    assert after["creatures"][0]["status"] == "unconscious"


def test_temporary_hit_points_wake_nobody():
    encounter, sheets = _table(Runa=_fallen("Runa"))
    event = _deed(dict(_at("Runa", 0, 0, "unconscious"), tempHpBefore=0, tempHpAfter=6))
    after, written = r.apply_resolution(encounter, sheets, r.resolution_from_event(encounter, sheets, event))
    assert (written["Runa"]["temporaryHitPoints"], written["Runa"]["status"]) == (6, "unconscious")
    assert written["Runa"]["condition_affected"] == ["unconscious"] and after["creatures"][0]["status"] == "unconscious"


@pytest.mark.parametrize("status", ["dead", "defeated"])
def test_the_dead_and_the_defeated_are_not_woken(status):
    encounter, sheets = _table(Runa=_fallen("Runa", status=status))
    encounter["creatures"][0]["status"] = status
    after, written = r.apply_resolution(encounter, sheets, r.resolution_from_event(
        encounter, sheets, _deed(_at("Runa", 0, 5, status))))
    assert written["Runa"]["status"] == after["creatures"][0]["status"] == status


def test_a_sleeper_above_zero_is_not_woken_by_a_heal():
    encounter, sheets = _table(Hask=_fallen("Hask", 5, status="unconscious", condition="unconscious",
                                            condition_affected=["unconscious"]))
    _, written, row, later = _settled(encounter, sheets, _deed(_at("Hask", 5, 9, "unconscious")), "Hask")
    assert written["Hask"]["condition_affected"] == row["conditions"] == ["unconscious"] and row["status"] == "unconscious"
    assert later["status"] == "unconscious"


def test_a_sleep_effect_outlasts_the_heal():
    sleep = {"effectId": "EFF-sleep", "name": "Sleep", "description": "Asleep.", "authoredBy": "engine", "incapacitates": True,
             "conditions": ["unconscious"], "durationKind": "encounter", "duration": "encounter", "sourceEncounterId": "E"}
    encounter, sheets = _table(Runa=_fallen("Runa", temporaryEffects=[sleep]))
    _, written, row, _ = _settled(encounter, sheets, _deed(_at("Runa", 0, 8)), "Runa")
    assert written["Runa"]["condition_affected"] == row["conditions"] == ["unconscious"]
    assert row["effectIncapacitated"] is True and row["currentHitPoints"] == 8


def test_what_the_fall_ended_stays_ended():
    """Rage ends as its user falls; that write puts "unconscious" on the sheet, which held Brakk down after the heal (seat 43)."""
    from core.effects.lifecycle import apply_effect_ops

    raging = apply_effect_ops(_fallen("Runa", 20, **{"class": "Barbarian", "classFeatures": [
        {"name": "Rage", "description": "", "usage": {"current": 1, "max": 2, "refreshOn": "longRest"}}]}),
        [{"op": "add", "effect": {"effectId": "EFF-rage", "name": "Rage", "description": "Raging.", "durationKind": "encounter", "duration": "encounter"}}])
    encounter, sheets = _table(Runa=raging)
    fallen, down = r.apply_resolution(encounter, sheets, r.resolution_from_event(
        encounter, sheets, _deed(_at("Runa", 20, 0, "unconscious"))))
    assert down["Runa"]["temporaryEffects"] == [] and down["Runa"]["condition_affected"] == ["unconscious"]
    _, written, row, later = _settled(fallen, down, dict(_deed(_at("Runa", 0, 13)), eventId="heal"), "Runa")
    assert written["Runa"]["temporaryEffects"] == later["temporaryEffects"] == []
    assert (row["status"], row["conditions"], later["status"]) == ("alive", [], "alive")


@pytest.mark.parametrize("healer, foe_at, same_round", (("first", 12, True), ("first", 8, True), ("last", 12, False)))
@pytest.mark.parametrize("deed", ("spell", "potion"))
def test_the_healed_hero_is_asked_again_at_their_next_place(rescue, monkeypatch, healer, foe_at, same_round, deed):
    """Healed before their place they still act this round; healed after it, in the next. The party is not defeated.
    What lasts to the end of their turn, or of the round, is counted down when that end comes, and once."""
    from core.managers import combat_state as cs

    creatures, sheets, plan = deepcopy(RESCUES["invented"])
    hero, friend, foe = creatures
    friend["initiative"], foe["initiative"] = 14 if healer == "first" else 6, foe_at
    for owner, end in ((hero, "end_of_turn"), (friend, "end_of_round")):
        sheets[owner["name"]]["temporaryEffects"] = [{
            "effectId": "EFF-" + end, "name": "Chill", "description": "Cold.", "authoredBy": "engine", "modifiers": [],
            "durationKind": "rounds", "duration": "3 rounds", "roundsRemaining": 3, "tickTrigger": end}]
    sheets[hero["name"]].update(condition="unconscious", condition_affected=["unconscious"])
    hero["conditions"] = ["unconscious"]
    if deed == "spell":
        plan = {"action": "cast", "mode": "adjudicated", "ability": "Cure Wounds", "actorId": plan["actorId"],
                "description": "Tuva mends Odo.", "targetId": hero["combatantId"], "resources": [{
                    "owner": friend["name"], "kind": "spellSlot", "name": "level1", "delta": -1}],
                "targets": [{"combatantId": hero["combatantId"], "hpDelta": 5}]}
        sheets[friend["name"]].update({"class": "Cleric", "spellcasting": {
            "ability": "wisdom", "spells": {"level1": ["Cure Wounds"]}, "spellSlots": {"level1": {"current": 1, "max": 2}}}})
    monkeypatch.setitem(RESCUES, "invented", (creatures, sheets, plan))
    table = rescue("invented", None)
    fight = table.fight
    state = fight["combatState"]
    assert table.sheets[hero["name"]]["condition_affected"] == [] and not cs.all_party_resolved(fight)
    assert (state["round"], hero["combatantId"] in state["actedThisRound"]) == (1 if same_round else 2, False)
    left = [table.sheets[who["name"]]["temporaryEffects"][0]["roundsRemaining"] for who in (hero, friend)]
    assert left == ([3, 3] if same_round else [2, 2])
    state["pendingDelivery"] = None
    if same_round:
        assert cs.recovery_action(fight) == {"action": "continue", "actorIds": [hero["combatantId"]]}
    else:
        assert cs.recovery_action(fight)["actorIds"] == [foe["combatantId"]]
        assert cs.expected_actor_ids(fight) == [foe["combatantId"], hero["combatantId"]]


@pytest.mark.parametrize("foe_at", (12, 8))
@pytest.mark.parametrize("how, own_turn", (
    ("hands", True), ("effect", True), ("held to end_of_turn", False), ("held to end_of_round", False), ("felled again", False),
    ("felled again, another hero to come", False), ("held above 0 and freed", False)))
def test_a_round_with_a_heal_counts_every_effect_down_once(tmp_path, monkeypatch, how, own_turn, foe_at):
    """Played to the start of round 2: who still has a turn is settled once, also when a hold ends with the last ticks."""
    from core.managers import combat_orchestrator as co, combat_state as cs

    monkeypatch.chdir(tmp_path)
    creatures, sheets, _ = deepcopy(RESCUES["invented"])
    hero, friend, foe = creatures
    friend["initiative"], foe["initiative"] = 14, foe_at

    def lasting(end, rounds, **more):
        return dict({"effectId": "EFF-%s-%d" % (end, rounds), "name": "Chill", "description": "Cold.", "authoredBy": "engine",
                     "modifiers": [], "durationKind": "rounds", "duration": "some rounds", "roundsRemaining": rounds,
                     "tickTrigger": end}, **more)

    sheets[friend["name"]]["temporaryEffects"] = [lasting("end_of_round", 5)]
    sheets[hero["name"]].update(condition="unconscious", condition_affected=["unconscious"],
                                temporaryEffects=[lasting("end_of_turn", 5)])
    if how.startswith("held"):
        sheets[hero["name"]]["temporaryEffects"].append(
            lasting("end_of_round" if "freed" in how else how.split()[-1], 1, name="Hold", incapacitates=True, conditions=["paralyzed"]))
        hero["effectIncapacitated"] = True
    another = [dict(friend, name="Ivo", combatantId="cmb-player-2", type="player", initiative=3)] if "another" in how else []
    creatures += another
    for row in another:
        sheets[row["name"]] = dict(deepcopy(sheets[friend["name"]]), name=row["name"], temporaryEffects=[])
    fight = tmp_path / "fight.json"
    fight.write_text(json.dumps({"encounterId": "E", "combatState": {"pipelineMode": "agentic"}, "creatures": creatures}))
    paths = {c["name"]: tmp_path / (c["name"] + ".json") for c in [hero, friend] + another}
    for name, path in paths.items():
        path.write_text(json.dumps(sheets[name]))
    heal = {"mode": "adjudicated", "action": "adjudicated", "description": "Tuva helps Odo.",
            "targets": [{"combatantId": hero["combatantId"], "hpDelta": 5}]}
    if how == "effect":
        heal.pop("targets")
        heal["effects"] = [{"op": "add", "owner": hero["name"], "effect": {
            "name": "Mending", "description": "Mended.", "modifiers": [], "durationKind": "encounter", "duration": "encounter",
            "onApply": [{"stat": "hitPoints", "delta": 5}]}}]
    deeds = {friend["combatantId"]: heal,
             hero["combatantId"]: {"mode": "adjudicated", "action": "adjudicated", "description": "Odo gets up.", "targets": []}}
    if "freed" in how:  # as before: only who lay at 0 gets the place back
        hero.update(currentHitPoints=5, status="alive", conditions=[])
        paths[hero["name"]].write_text(json.dumps(dict(
            sheets[hero["name"]], hitPoints=5, status="alive", condition="none", condition_affected=[])))
        fight.write_text(json.dumps({"encounterId": "E", "combatState": {"pipelineMode": "agentic"}, "creatures": creatures}))
        heal["targets"] = []
        heal["effects"] = [{"op": "remove", "owner": hero["name"], "effectId": "EFF-end_of_round-1", "name": "Hold"}]
    if how.startswith("felled again"):
        deeds[foe["combatantId"]] = {"mode": "adjudicated", "action": "adjudicated", "description": "It strikes Odo.",
                                     "targets": [{"combatantId": hero["combatantId"], "hpDelta": -20}]}
    deeds.update({row["combatantId"]: deeds[hero["combatantId"]] for row in another})
    windows, told = [], []

    def scripted(encounter, characters, pending, player_input, **kwargs):
        return {"stateVersion": encounter["combatState"]["revision"], "intents": [
            dict(deeds.get(i) or {"mode": "known", "action": "defend"}, actorId=i) for i in pending["actorIds"]]}

    def narrator(*args, **kwargs):
        told.append(json.dumps([args, kwargs], default=str))
        return {"narration": "Told.", "coveredEventIds": [event["eventId"] for event in args[1]]}

    while True:
        encounter = json.loads(fight.read_text())
        cs.ensure_combat_state(encounter)
        if encounter["combatState"]["round"] == 2:
            break
        ids = cs.recovery_action(encounter)["actorIds"]
        windows.append(ids)
        co.execute_agentic_turn(str(fight), ids, {name: str(path) for name, path in paths.items()},
                                {name: json.loads(path.read_text()) for name, path in paths.items()}, "Go on.",
                                intent_provider=scripted, narrator=narrator)
        encounter = json.loads(fight.read_text())
        encounter["combatState"]["pendingDelivery"] = None
        fight.write_text(json.dumps(encounter))
    assert windows == [[friend["combatantId"], foe["combatantId"]]] + [[hero["combatantId"]]] * own_turn + [
        [row["combatantId"]] for row in another]
    after = {name: json.loads(path.read_text())["temporaryEffects"] for name, path in paths.items()}
    assert [after[who["name"]][0]["roundsRemaining"] for who in (hero, friend)] == [4, 4]
    assert not [e for e in after[hero["name"]] if e["name"] == "Hold"]
    assert "stillToAct" not in "".join(told) + fight.read_text()  # neither the narrator's nor the record's


@pytest.mark.parametrize("case", ("healed", "the row reads it", "asleep by an effect", "pending turn", "never at zero", "still down"))
def test_a_saved_fight_frees_whoever_was_healed_and_still_reads_unconscious(tmp_path, monkeypatch, case):
    """A fight saved by an earlier version, on load and at the loop top."""
    from core.managers import combat_manager as cm

    hp = 0 if case == "still down" else 13
    stuck = _fallen("Runa", hp, condition="unconscious", condition_affected=["prone", "unconscious"],
                    status="alive" if case == "healed" else "unconscious")
    if case == "asleep by an effect":
        stuck["temporaryEffects"] = [{"effectId": "EFF-s", "name": "Sleep", "conditions": ["unconscious"]}]
    encounter, sheets = _table(Runa=stuck)
    encounter["creatures"][0]["combatMinHitPoints"] = 6 if case == "never at zero" else 0
    encounter["combatState"]["pendingTurn"] = {"turnId": "t"} if case == "pending turn" else None
    paths = {name: str(tmp_path / (name + ".json")) for name in sheets}
    for name, path in paths.items():
        Path(path).write_text(json.dumps(sheets[name]))
    fight = tmp_path / "fight.json"
    fight.write_text(json.dumps(encounter))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cm, "_agentic_combat_context", lambda *args: (paths, {}))
    seen = cm._wake_healed(str(fight), None, None)
    row, sheet = json.loads(fight.read_text())["creatures"][0], json.loads(Path(paths["Runa"]).read_text())
    assert seen["creatures"][0] == row
    if case in ("healed", "the row reads it"):
        assert (sheet["status"], sheet["condition_affected"]) == (row["status"], row["conditions"]) == ("alive", ["prone"])
    else:
        assert sheet == stuck and row == encounter["creatures"][0]


@pytest.fixture
def after_a_fight(tmp_path, monkeypatch):
    """A finished fight on file that left a hero healed and "unconscious", and a sleeper outside the party."""
    from core.managers import effects_runtime

    monkeypatch.chdir(tmp_path)
    stuck = dict(status="unconscious", condition="unconscious", condition_affected=["poisoned", "unconscious"])
    fight = tmp_path / "modules" / "encounters" / "encounter_E.json"
    fight.parent.mkdir(parents=True)

    def resolve(name):
        path = tmp_path / (name + ".json")
        return name.lower(), "player", str(path), json.loads(path.read_text())

    monkeypatch.setattr(effects_runtime, "_resolve_character", resolve)

    def lay(world=None, low=0, **runa):
        encounter, sheets = _table(Runa=_fallen("Runa", 13, **dict(stuck, **runa)), Ivo=_fallen("Ivo", 6, **stuck),
                                   Sten=_fallen("Sten", 9, **stuck), Hask=_fallen("Hask", 9, **stuck))
        for row in encounter["creatures"][:4]:
            row["combatMinHitPoints"] = low
        encounter["combatState"].update(phase="completed", pendingTurn=None)
        fight.write_text(json.dumps(encounter))
        for name, sheet in sheets.items():
            (tmp_path / (name + ".json")).write_text(json.dumps(sheet))
        (tmp_path / "party_tracker.json").write_text(json.dumps({
            "partyMembers": ["Runa", "Ivo"], "partyNPCs": [{"name": "Sten"}],
            "worldConditions": dict({"activeCombatEncounter": "", "lastCompletedEncounter": "E"}, **(world or {}))}))
        return sheets

    return lay, lambda name: json.loads((tmp_path / (name + ".json")).read_text())


def test_a_start_frees_the_party_whom_the_last_fight_left_unconscious(after_a_fight):
    from core.combat.sleeper import wake_party_after_fight

    lay, read = after_a_fight
    sheets = lay()
    assert wake_party_after_fight() == ["Runa", "Ivo", "Sten"]
    for name in ("Runa", "Ivo", "Sten"):
        assert (read(name)["status"], read(name)["condition_affected"]) == ("alive", ["poisoned"])
        assert read(name)["hitPoints"] == sheets[name]["hitPoints"]
    assert read("Hask") == sheets["Hask"]  # nobody outside the party
    # The fight has told it once: whoever the story puts to sleep now stays asleep on the next load.
    asleep = dict(read("Runa"), status="unconscious", condition="unconscious", condition_affected=["unconscious"])
    Path("Runa.json").write_text(json.dumps(asleep))
    assert wake_party_after_fight() == [] and read("Runa") == asleep


@pytest.mark.parametrize("case", (
    dict(low=4), dict(world={"lastCompletedEncounter": ""}), dict(world={"activeCombatEncounter": "F"}),
    dict(world={"lastCompletedEncounter": "gone"})))
def test_a_start_without_that_evidence_wakes_nobody(after_a_fight, case):
    from core.combat.sleeper import wake_party_after_fight

    lay, read = after_a_fight
    sheets = lay(**case)
    assert wake_party_after_fight() == [] and all(read(name) == sheets[name] for name in sheets)


def test_a_fault_at_the_start_does_not_stop_the_game(after_a_fight):
    from core.combat.sleeper import wake_party_after_fight

    after_a_fight[0]()
    Path("modules/encounters/encounter_E.json").write_text("{")
    assert wake_party_after_fight() == []


def test_the_game_loop_frees_them_before_anything_is_read(after_a_fight, monkeypatch):
    import main
    from core.combat import sleeper

    class Reached(Exception):
        pass

    def reached():
        raise Reached

    monkeypatch.setattr(sleeper, "wake_party_after_fight", reached)
    after_a_fight[0]()
    with pytest.raises(Reached):
        main._main_game_loop(None, None)


@pytest.mark.parametrize("kind, effect, hp, awake", (
    ("long", None, 9, True), ("long", None, 0, True), ("long", "Sleep", 9, False), ("short", None, 9, False)))
def test_a_long_rest_wakes_whoever_has_hit_points(kind, effect, hp, awake):
    """Without any evidence of a fight; a live effect that states unconscious holds, and a Short Rest wakes nobody."""
    from core.nql import resources

    sheet = _fallen("Runa", hp, status="unconscious", condition="unconscious", condition_affected=["poisoned", "unconscious"])
    if effect:
        sheet["temporaryEffects"] = [{"effectId": "EFF-s", "name": effect, "conditions": ["unconscious"]}]
    before = deepcopy(sheet)
    outcome = resources.rest([sheet], kind)
    assert outcome.ok and sheet == before
    rested, = outcome.sheets
    assert "poisoned" in rested["condition_affected"]
    assert ("unconscious" not in rested["condition_affected"]) is awake
    if not effect:
        assert (rested["status"] == "alive") is awake


# A cast is one the caster's own sheet carries, and a levelled one is paid: before any dice, for every actor with a sheet.
def _caster(**more):
    casting = {"ability": "wisdom", "spellSaveDC": 13, "spellAttackBonus": 5,
               "spells": {"cantrips": ["Sacred Flame"], "level1": ["Bless", "Cure Wounds"]},
               "preparedSpells": ["Bless", "Cure Wounds"],
               "spellSlots": {"level1": {"current": 2, "max": 2}, "level2": {"current": 1, "max": 1}}}
    casting.update(more.pop("casting", {}))
    return {"name": "Sister Vael", "class": "Cleric", "level": 3, "spellcasting": casting, **more}


def _settled_cast(sheet, ability, human=False, asked=None, kind="npc", **intent):
    from core.combat.listed_casts import settle_cast

    fight = {"creatures": [{"combatantId": "v", "name": "Sister Vael", "type": kind}]}
    plan = {"actorId": "v", "action": "cast", "mode": "adjudicated", "ability": ability, "resources": [], **intent}
    problem = settle_cast(fight, {"Sister Vael": sheet}, plan, human, asked)
    return problem, [(row["kind"], row["name"], row["delta"]) for row in plan["resources"]]


def test_an_unlisted_spell_goes_back_with_the_ready_ones():
    problem, paid = _settled_cast(_caster(), "Healing Word", resources=[
        {"owner": "Sister Vael", "kind": "spellSlot", "name": "level1", "delta": -1}])
    assert problem[0] == (
        "Sister Vael does not have the spell Healing Word and cannot cast it; the spells ready on the sheet are: "
        "Sacred Flame, Bless, Cure Wounds; choose one of these or another listed action.")
    problem, _ = _settled_cast(_caster(), "Healing Word", human=True, requiresPlayerInput={"kind": "roll", "die": "1d4"})
    assert problem[0].endswith(
        "cast another only when it is plainly what the player meant, else return the player's intent with empty "
        "targets, resources and effects and requiresPlayerInput {kind:'choice', prompt} saying so and asking what "
        "they do instead.")


@pytest.mark.parametrize("ability,sheet,intent", [
    ("Song of the Drowned Bell", {}, {}),  # no spell of the rulebook
    ("Healing Word", {}, {"abilityRow": {"combatantId": "v", "family": "actions", "index": 0}}),
    ("Healing Word", {}, {"resources": [{"owner": "Sister Vael", "kind": "item", "name": "Scroll", "delta": -1}]}),
    ("Healing Word", {}, {"requiresPlayerInput": {"kind": "choice", "prompt": "?"}}),
    ("Magic Missile", {"equipment": [{"item_name": "Wand of Magic Missiles"}]}, {}),
    ("Guiding Bolt", {"attacksAndSpellcasting": [{"name": "Guiding Bolt"}]},
     {"resources": [{"owner": "Sister Vael", "kind": "spellSlot", "name": "level1", "delta": -1}]}),
    ("Misty Step", {"racialTraits": [{"name": "Fey Blood", "description": "Once a day you cast Misty Step."}]}, {}),
    ("Sleep", {"feats": [{"name": "Magic Initiate (Wizard)", "description": "Two cantrips and a spell."}]},
     {"resources": [{"owner": "Sister Vael", "kind": "spellSlot", "name": "level1", "delta": -1}]}),
    ("Aid", {"classFeatures": [{"name": "Life Domain Spells", "description": "Always prepared."}]},
     {"resources": [{"owner": "Sister Vael", "kind": "spellSlot", "name": "level2", "delta": -1}]}),
    ("Hunter's Mark", {"class": "Ranger"},
     {"resources": [{"owner": "Sister Vael", "kind": "spellSlot", "name": "level1", "delta": -1}]}),
])
def test_where_the_sheet_is_not_sure_the_cast_is_left_as_it_is(ability, sheet, intent):
    assert _settled_cast(_caster(**sheet), ability, **intent) == (
        None, [(row["kind"], row["name"], row["delta"]) for row in intent.get("resources", [])])


def test_a_feat_that_names_its_spells_gives_no_other():
    feat = {"name": "Magic Initiate (Wizard)", "description": "You learned Light, Mage Hand and Sleep."}
    assert _settled_cast(_caster(feats=[feat]), "Magic Missile")[0]
    assert _settled_cast(_caster(feats=[feat]), "Sleep") == (None, [])


def test_a_levelled_spell_without_a_payment_is_paid_from_the_lowest_slot_that_fits():
    slot = lambda level: (None, [("spellSlot", "level%d" % level, -1)])
    empty = {"spellSlots": {"level1": {"current": 0, "max": 2}, "level2": {"current": 1, "max": 1}}}
    assert _settled_cast(_caster(), "Cure Wounds") == slot(1)
    assert _settled_cast(_caster(), "Cure Wounds", slotLevel=2) == slot(2)
    assert _settled_cast(_caster(), "Cure Wounds", human=True, asked=2) == slot(2)
    assert _settled_cast(_caster(casting=empty), "Cure Wounds") == slot(2)
    assert _settled_cast(_caster(), "Sacred Flame") == (None, [])
    assert _settled_cast(_caster(), "Cure Wounds", requiresPlayerInput={"kind": "roll", "die": "2d8"}) == (None, [])
    # Its own prepared list, named by the feature that casts it, is no free source; a feat's spell is, while it lasts.
    told = {"classFeatures": [{"name": "Spellcasting", "description": "Cure Wounds and Bless are prepared."}]}
    assert _settled_cast(_caster(**told), "Cure Wounds") == slot(1)
    feat = {"name": "Magic Initiate (Cleric)", "grantedSpells": [{"spell": "bless"}], "usage": {"current": 1, "max": 1}}
    feat["grantedSpells"] = [{"spell": "cure_wounds"}]
    assert _settled_cast(_caster(feats=[feat]), "Cure Wounds") == (None, [])
    assert _settled_cast(_caster(feats=[dict(feat, usage={"current": 0, "max": 1})]), "Cure Wounds") == slot(1)


@pytest.mark.parametrize("left", [0, 1, 2])
@pytest.mark.parametrize("ability,asked,intent", [
    ("Spiritual Weapon", None, {"slotLevel": 2}),
    ("Spiritual Weapon", None, {}),
    ("Flame Blade", 2, {"slotLevel": 2}),  # the planner asked for the d20 itself
    ("Flame Blade", None, {}),
    ("Bless", None, {}),
])
@pytest.mark.parametrize("human,kind", [(True, "player"), (False, "npc")])
def test_a_later_strike_of_a_spell_that_lasts_is_never_paid_again(left, ability, asked, intent, human, kind):
    sheet = _caster(casting={"spells": {"level1": ["Bless"], "level2": ["Spiritual Weapon", "Flame Blade"]},
                             "preparedSpells": [], "spellSlots": {"level2": {"current": left, "max": 2}}})
    assert _settled_cast(sheet, ability, human, asked, kind, **intent) == (None, [])


def test_a_name_with_an_addition_is_the_spell_and_the_ready_list_is_whole():
    sheet = _caster(casting={"spells": {"level1": ["Cure Wounds (1st level)", "Hunters Mark"]}, "preparedSpells": []},
                    feats=[{"name": "Magic Initiate (Wizard)", "grantedSpells": [{"spell": "sleep"}]}])
    for name in ("Cure Wounds", "Hunter's Mark", "Sleep"):
        assert _settled_cast(sheet, name)[0] is None
    problem = _settled_cast(sheet, "Healing Word")[0][0]
    assert "are: Cure Wounds (1st level), Hunters Mark, Sleep;" in problem
    # A longer spell's name is not the shorter spell.
    assert _settled_cast(_caster(casting={"spells": {"level1": ["Mass Healing Word"]}, "preparedSpells": []}),
                         "Healing Word")[0]


def test_without_a_slot_it_goes_back_as_an_overspend():
    none = {"spellSlots": {"level1": {"current": 0, "max": 2}}}
    problem, paid = _settled_cast(_caster(casting=none), "Cure Wounds")
    assert problem[0] == "overspend rejected: Sister Vael spellSlot level1 (0-1)" and paid == []
    assert "playerResourceRefusal" not in problem[1]
    problem, _ = _settled_cast(_caster(casting=none), "Cure Wounds", human=True)
    assert problem[1]["playerResourceRefusal"][0]["max"] == 2


def test_the_players_unlisted_spell_goes_back_once_and_then_the_player_is_asked(marking):
    heal = {"ability": "Healing Word", "targetId": "p", "targets": [{"combatantId": "p", "hpDelta": 5}],
            "resources": [{"owner": "Mira", "kind": "spellSlot", "name": "level1", "delta": -1}]}
    before = marking.files
    asks = "That cannot be used right now. Nothing was spent. What do you do instead?"
    swing = {"action": "defend", "ability": "Defend", "targetId": None}
    for second in (dict(heal, ability="Mass Healing Word"), swing):
        assert marking.start().turn("I heal myself with Healing Word.", heal, second) == asks
        assert len(marking.corrections) == 2 and "does not have the spell Healing Word" in marking.corrections[1]
        assert marking.events is None and marking.now()[0] == 1
    assert marking.sheet() == json.loads(before[1][1])
    own = {"action": "cast", "targetId": None, "requiresPlayerInput": {
        "kind": "choice", "prompt": "You do not know Healing Word. What do you do instead?"}}
    assert marking.start().turn("I heal myself with Healing Word.", heal, own) == own["requiresPlayerInput"]["prompt"]


@pytest.mark.parametrize("casts,played", [
    (["Healing Word", "Healing Word"], "defend"),
    (["Healing Word", "Mass Healing Word"], "defend"),
    (["Healing Word", "Cure Wounds"], "cast"),
    (["Cure Wounds"], "cast"),
])
def test_a_companions_unlisted_spell_goes_back_once_and_then_they_defend(tmp_path, monkeypatch, casts, played):
    from core.managers import combat_orchestrator as co

    monkeypatch.chdir(tmp_path)
    encounter, sheets = world()
    hero, foe = encounter["creatures"]
    encounter["combatState"] = {"pipelineMode": "agentic"}
    encounter["creatures"] = [dict(hero, initiative=1), dict(foe, combatantId="g0", initiative=0), {
        "combatantId": "v", "name": "Sister Vael", "type": "npc", "faction": hero.get("faction", "party"),
        "status": "alive", "currentHitPoints": 9, "maxHitPoints": 9, "initiative": 20}]
    vael = dict(sheets["Mira"], **_caster(), hitPoints=9, maxHitPoints=9)
    files = {}
    for name, sheet in (("Mira", sheets["Mira"]), ("Sister Vael", vael)):
        files[name] = str(tmp_path / (name + ".json"))
        (tmp_path / (name + ".json")).write_text(json.dumps(sheet))
    fight, told = tmp_path / "fight.json", []
    fight.write_text(json.dumps(encounter))

    def scripted(encounter, characters, pending, player_input, **kwargs):
        told.append((kwargs["correction"] or {}).get("error"))
        return {"stateVersion": encounter["combatState"]["revision"], "intents": [
            {"actorId": actor, "mode": "known", "action": "defend"} if actor != "v" else
            {"actorId": "v", "mode": "adjudicated", "action": "cast", "ability": casts[len(told) - 1], "targetId": "p",
             "targets": [{"combatantId": "p", "hpDelta": 4}], "resources": []} for actor in pending["actorIds"]]}

    done = co.execute_agentic_turn(
        str(fight), ["v"], files, {"Mira": sheets["Mira"], "Sister Vael": vael, "Gorvek": {"name": "Gorvek"}}, "",
        intent_provider=scripted, narrator=lambda *a, **k: {
            "narration": "Told.", "coveredEventIds": [e["eventId"] for e in a[1]]})["events"]
    assert len(told) == len(casts)
    assert [e["intent"]["action"] for e in done if e["actorId"] == "v"] == [played]
    left = json.loads((tmp_path / "Sister Vael.json").read_text())["spellcasting"]["spellSlots"]["level1"]["current"]
    assert left == (1 if played == "cast" else 2)


def test_a_companions_card_says_which_spells_are_ready():
    from core.npc.voice_context import _combat_capabilities

    line = "Spells ready, these and no others: Sacred Flame, Bless, Cure Wounds. Slots left: level 1: 2 of 2, level 2: 1 of 1."
    assert _combat_capabilities(_caster())[-1] == line
    # A spell that stands only among the attacks is one they have; without a slot it says so.
    odd = _caster(attacksAndSpellcasting=[{"name": "Mace"}, {"name": "Guiding Bolt"}], casting={"spellSlots": {}})
    assert _combat_capabilities(odd)[-1] == (
        "Spells ready, these and no others: Sacred Flame, Bless, Cure Wounds, Guiding Bolt. Slots left: none.")
    # Nobody without spells is told about any.
    for casting in (None, {}, {"spells": {"cantrips": []}, "spellSlots": {"level1": {"current": 0, "max": 0}}}):
        assert not any("Spells ready" in row for row in _combat_capabilities({"name": "Finn", "spellcasting": casting}))


def _own_row_turn(tmp_path, monkeypatch, plans, face=15, kind="npc", rows=None, slots=2, twins=False, change=None, crash=None):
    """One whole turn of Orrin Vashti of the Salt Orchard, an invented caster:
    what was told back to the planner, the committed event, the slots left."""
    from core.combat import resolver
    from core.managers import combat_orchestrator as co

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(resolver, "_take_roll", lambda rolls, die, purpose, **kwargs: face if die == "d20" else 3)
    encounter, sheets = world()
    hero, foe = encounter["creatures"]
    side = hero["faction"] if kind == "npc" else foe["faction"]
    target = "g0" if kind == "npc" else "p"
    encounter["combatState"] = {"pipelineMode": "agentic"}
    orrin = {"combatantId": "o", "name": "Orrin Vashti", "type": kind, "faction": side, "status": "alive",
             "currentHitPoints": 9, "maxHitPoints": 9, "initiative": 20, "armorClass": 12}
    encounter["creatures"] = [dict(hero, initiative=1, currentHitPoints=8), dict(foe, combatantId="g0", initiative=0), orrin]
    if twins:
        encounter["creatures"].append(dict(orrin, combatantId="o2", initiative=2))
    rows = rows or [{"name": "Brine Hook", "type": "melee", "attackBonus": 4, "damageDice": "1d6", "damageBonus": 2,
                     "damageType": "piercing"},
                    {"name": "Fire Bolt", "type": "spell", "attackBonus": 5, "damageDice": "1d10", "damageBonus": 0,
                     "damageType": "fire"},
                    {"name": "Ray of Frost", "type": "spell", "attackBonus": 5, "damageDice": "1d8", "damageBonus": 0,
                     "damageType": "cold"},
                    {"name": "Guiding Bolt", "type": "spell", "attackBonus": 5, "damageDice": "4d6", "damageBonus": 0,
                     "damageType": "radiant"}]
    sheet = dict(sheets["Mira"], name="Orrin Vashti", hitPoints=9, maxHitPoints=9, equipment=[],
                 attacksAndSpellcasting=rows, spellcasting={
                     "ability": "wisdom", "spellAttackBonus": 5, "spells": {"cantrips": ["Fire Bolt"]},
                     "spellSlots": {"level1": {"current": slots, "max": 2}, "level2": {"current": slots, "max": 2}}
                     if slots is not None else {}})
    files, held = {}, {"Mira": dict(sheets["Mira"], hitPoints=8)}
    if change:
        change(encounter, sheet)
    if kind == "npc":
        held["Orrin Vashti"] = sheet
    for name, content in held.items():
        files[name] = str(tmp_path / (name + ".json"))
        (tmp_path / (name + ".json")).write_text(json.dumps(content))
    fight, told, facts = tmp_path / "fight.json", [], []
    fight.write_text(json.dumps(encounter))

    def scripted(encounter, characters, pending, player_input, **kwargs):
        told.append((kwargs["correction"] or {}).get("error"))
        plan = {"mode": "adjudicated", "targetId": target, "targets": [], "resources": [], **plans[min(len(told), len(plans)) - 1]}
        return {"stateVersion": encounter["combatState"]["revision"], "intents": [
            {"actorId": actor, **(json.loads(json.dumps(plan)) if actor == "o" else {"mode": "known", "action": "defend"})}
            for actor in pending["actorIds"]]}

    def narrator(*args, **kwargs):
        facts.append(json.dumps(args[1]))
        return {"narration": "Told.", "coveredEventIds": [event["eventId"] for event in args[1]]}

    window = ["o", "o2"] if twins else ["o"]
    if crash:  # the game dies there once, and starts again from what is on the disk
        with pytest.raises(KeyboardInterrupt):
            with monkeypatch.context() as broken:
                def dies(*_args, **_kwargs):
                    raise KeyboardInterrupt

                broken.setattr(co, crash, dies)
                co.execute_agentic_turn(str(fight), window, files, {**held, "Gorvek": {"name": "Gorvek"}}, "",
                                        intent_provider=scripted, narrator=narrator)
        held = {name: json.loads(open(path).read()) for name, path in files.items()}
        plans = [{"action": "defend"}]
    done = co.execute_agentic_turn(
        str(fight), window, files, {**held, "Orrin Vashti": held.get("Orrin Vashti", sheet), "Gorvek": {"name": "Gorvek"}}, "",
        intent_provider=scripted, narrator=narrator)["events"]
    event = next(event for event in done if event["actorId"] == "o")
    return told, event, facts[-1]


FIRE_BOLT = {"action": "cast", "ability": "Fire Bolt", "description": "The bolt roars out and no target is struck."}


@pytest.mark.parametrize("kind", ["npc", "enemy"])
@pytest.mark.parametrize("face,damage", [(15, 3), (2, 0)])
@pytest.mark.parametrize("name", ["Fire Bolt", "fire  BOLT"])
def test_a_cast_without_an_outcome_is_scored_as_the_casters_own_row(tmp_path, monkeypatch, kind, face, damage, name):
    told, event, facts = _own_row_turn(tmp_path, monkeypatch, [dict(FIRE_BOLT, ability=name)], face, kind)
    assert told == [None]
    assert (event["outcome"]["hit"], event["outcome"]["damage"], event["resources"]) == (damage > 0, damage, [])
    assert [swing["ability"] for swing in event["outcome"]["swings"]] == ["Fire Bolt"]
    assert "no target is struck" not in facts


@pytest.mark.parametrize("kind", ["npc", "enemy"])
@pytest.mark.parametrize("face", [15, 2])
@pytest.mark.parametrize("plan,level", [
    ({"action": "cast"}, 1),  # no payment: the lowest slot
    ({"action": "attack", "mode": "known", "abilityRow": 3}, 1),
    ({"action": "attack", "mode": "known", "abilityRow": 3, "stated": 2}, 2),
    ({"action": "cast", "stated": 2}, 2),
])
def test_a_levelled_row_spell_costs_its_slot_hit_or_miss(tmp_path, monkeypatch, kind, face, plan, level):
    plan = dict(plan, ability="Guiding Bolt")
    if "abilityRow" in plan:
        plan["abilityRow"] = {"combatantId": "o", "family": "attacksAndSpellcasting", "index": 3}
    if "stated" in plan:
        plan["resources"] = [{"owner": "Orrin Vashti", "kind": "spellSlot", "name": "level%d" % plan.pop("stated"), "delta": -1}]
    told, event, _facts = _own_row_turn(tmp_path, monkeypatch, [plan], face, kind)
    assert told == [None]
    assert event["outcome"]["damage"] == (12 if face == 15 else 0)
    assert [(row["name"], row["before"], row["after"]) for row in event["resources"]] == [("level%d" % level, 2, 1)]


def test_a_levelled_row_spell_without_a_slot_goes_back_once_and_then_they_defend(tmp_path, monkeypatch):
    told, event, _facts = _own_row_turn(tmp_path, monkeypatch, [{"action": "cast", "ability": "Guiding Bolt"}], slots=0)
    assert len(told) == 2 and "overspend rejected: Orrin Vashti spellSlot level1 (0-1)" in told[1]
    assert (event["intent"]["action"], event["resources"]) == ("defend", [])


@pytest.mark.parametrize("kind", ["npc", "enemy"])
@pytest.mark.parametrize("name", ["Vicious Mockery", "Sacred Flame", "Magic Missile", "Burning Hands", "Cure Wounds"])
def test_a_spell_without_an_attack_roll_is_never_rolled_as_one(tmp_path, monkeypatch, kind, name):
    rows = [{"name": name, "type": "spell", "attackBonus": 5, "damageDice": "1d6", "damageType": "force"}]
    stated = [{"owner": "Orrin Vashti", "kind": "spellSlot", "name": "level1", "delta": -1}]
    _told, event, _facts = _own_row_turn(
        tmp_path, monkeypatch, [{"action": "cast", "ability": name, "resources": stated}], kind=kind, rows=rows)
    assert (event["intent"]["action"], event["outcome"].get("swings")) == ("cast", None)


def test_a_companions_own_wonder_stays_with_the_planner(tmp_path, monkeypatch):
    rows = [{"name": "Salt Orchard's Mercy", "type": "spell", "attackBonus": 5, "damageDice": "2d6", "damageType": "necrotic"}]
    _told, event, _facts = _own_row_turn(
        tmp_path, monkeypatch, [{"action": "cast", "ability": "Salt Orchard's Mercy"}], rows=rows)
    assert (event["intent"]["action"], event["outcome"].get("swings")) == ("cast", None)


def test_a_creature_without_any_slots_has_the_spell_as_its_own_ability(tmp_path, monkeypatch):
    told, event, _facts = _own_row_turn(
        tmp_path, monkeypatch, [{"action": "cast", "ability": "Guiding Bolt"}], kind="enemy", slots=None)
    assert (told, event["outcome"]["damage"], event["resources"]) == ([None], 12, [])


def test_a_stated_slot_that_the_creature_does_not_have_is_left_out(tmp_path, monkeypatch):
    stated = [{"owner": "Orrin Vashti", "kind": "spellSlot", "name": "level1", "delta": -1}]
    told, event, _facts = _own_row_turn(
        tmp_path, monkeypatch, [{"action": "cast", "ability": "Guiding Bolt", "resources": stated}], kind="enemy", slots=None)
    assert (told, event["outcome"]["damage"], event["resources"]) == ([None], 12, [])


def test_a_weapon_never_takes_a_slot_for_nothing(tmp_path, monkeypatch):
    row = {"combatantId": "o", "family": "attacksAndSpellcasting", "index": 0}
    plan = {"action": "attack", "ability": "Brine Hook", "abilityRow": row,
            "resources": [{"owner": "Orrin Vashti", "kind": "spellSlot", "name": "level1", "delta": -1}]}
    told, event, _facts = _own_row_turn(tmp_path, monkeypatch, [plan, dict(plan, mode="known")])
    assert "states no outcome" in told[1]
    assert (event["outcome"]["hit"], event["resources"]) == (True, [])


def test_a_recorded_spell_leaves_its_effect_only_on_a_hit(tmp_path, monkeypatch):
    for face, names in ((15, ["Ray of Frost"]), (2, [])):
        _told, event, _facts = _own_row_turn(tmp_path, monkeypatch, [{"action": "cast", "ability": "Ray of Frost"}], face)
        assert [op["effect"]["name"] for op in event.get("effects") or []] == names


@pytest.mark.parametrize("rows", [
    [{"name": "Fire Bolt", "type": "spell", "attackBonus": bonus, "damageDice": "1d10", "damageType": "fire"} for bonus in (5, 7)],
    [{"name": "Brine Hook", "type": "melee", "attackBonus": 4, "damageDice": "1d6", "damageType": "piercing"}],
])
def test_two_rows_or_none_of_that_name_send_the_cast_back_once(tmp_path, monkeypatch, rows):
    def no_bonus(_encounter, sheet):
        sheet["spellcasting"].pop("spellAttackBonus")

    told, event, _facts = _own_row_turn(tmp_path, monkeypatch, [FIRE_BOLT], rows=rows, change=no_bonus)
    assert len(told) == 2 and "states no outcome" in told[1]
    assert event["intent"]["action"] == "defend"


@pytest.mark.parametrize("kind", ["npc", "enemy"])
@pytest.mark.parametrize("face,damage", [(15, 3), (2, 0)])
@pytest.mark.parametrize("stated", [-7, 0])
def test_a_stated_outcome_of_a_row_spell_gives_way_to_the_dice(tmp_path, monkeypatch, kind, face, damage, stated):
    target = "g0" if kind == "npc" else "p"
    plan = dict(FIRE_BOLT, targets=[{"combatantId": target, "hpDelta": stated}])
    told, event, facts = _own_row_turn(tmp_path, monkeypatch, [plan], face, kind)
    assert told == [None] and (event["outcome"]["hit"], event["outcome"]["damage"]) == (damage > 0, damage)
    assert "no target is struck" not in facts


def test_a_cast_that_points_at_another_row_is_not_that_rows_attack(tmp_path, monkeypatch):
    plan = dict(FIRE_BOLT, abilityRow={"combatantId": "o", "family": "attacksAndSpellcasting", "index": 0})
    _told, event, _facts = _own_row_turn(tmp_path, monkeypatch, [plan])
    assert [swing["ability"] for swing in event["outcome"]["swings"]] == ["Fire Bolt"]


def test_one_spell_is_one_attack_and_a_weapon_keeps_its_count(tmp_path, monkeypatch):
    rows = [{"name": "Multiattack", "description": "Two attacks."},
            {"name": "Brine Hook", "type": "melee", "attackBonus": 4, "damageDice": "1d6", "damageType": "piercing"},
            {"name": "Fire Bolt", "type": "spell", "attackBonus": 5, "damageDice": "1d10", "damageType": "fire"}]
    for plan, count in ((FIRE_BOLT, 1), ({"action": "attack", "ability": "Brine Hook"}, 2)):
        _told, event, _facts = _own_row_turn(tmp_path, monkeypatch, [plan], rows=rows)
        assert len(event["outcome"]["swings"]) == count


def test_two_foes_of_one_name_pay_only_for_themselves(tmp_path, monkeypatch):
    _told, event, _facts = _own_row_turn(
        tmp_path, monkeypatch, [{"action": "cast", "ability": "Guiding Bolt"}], kind="enemy", twins=True)
    assert (event["outcome"]["hit"], len(event["resources"])) == (True, 1)


HOOK = [{"name": "Brine Hook", "type": "melee", "attackBonus": 4, "damageDice": "1d6", "damageType": "piercing"}]
GLOW = {"op": "add", "combatantId": "g0", "effect": {
    "name": "Salt Glow", "description": "The next strike against it is easier.", "roundsRemaining": 1,
    "tickTrigger": "end_of_round"}}


def _listed(cantrips=("Fire Bolt",), level1=("Guiding Bolt", "Ray of Sickness", "Ice Knife"), level2=("Spiritual Weapon",), more=None, **sheet_fields):
    """The spells stand in Orrin's spell list only: no row of the attack list."""
    def change(encounter, sheet):
        sheet["spellcasting"].update(spells={"cantrips": list(cantrips), "level1": list(level1), "level2": list(level2)},
                                     preparedSpells=[])
        sheet.update(sheet_fields)
        if more:
            more(encounter, sheet)
    return change


ASKED = {"kind": "roll", "phase": "attack", "die": "1d20", "prompt": "Roll 1d20 for Orrin."}


@pytest.mark.parametrize("kind", ["npc", "enemy"])
@pytest.mark.parametrize("plan", [
    {"action": "attack", "ability": "Brine Hook"},
    {"action": "attack", "ability": "Brine Hook", "mode": "known",
     "abilityRow": {"combatantId": "o", "family": "attacksAndSpellcasting", "index": 0}},
])
def test_a_question_for_the_dice_of_anothers_weapon_falls_away(tmp_path, monkeypatch, kind, plan):
    told, event, _facts = _own_row_turn(tmp_path, monkeypatch, [dict(plan, requiresPlayerInput=ASKED)], kind=kind)
    assert told == [None]
    assert (event["outcome"]["hit"], event["outcome"]["damage"]) == (True, 5)


@pytest.mark.parametrize("asked", [{"phase": "spell_attack"}, {"phase": "Damage", "die": "4d6"}, {"phase": None},
                                   {"phase": "spell_attack", "spellName": "Guiding Bolt"}])
def test_a_question_for_a_spells_dice_falls_away_whatever_its_phase_is_called(tmp_path, monkeypatch, asked):
    plan = {"action": "cast", "ability": "Guiding Bolt", "requiresPlayerInput": {**ASKED, **asked}}
    told, event, _facts = _own_row_turn(tmp_path, monkeypatch, [plan], change=_listed())
    assert told == [None] and event["outcome"]["hit"] is True


@pytest.mark.parametrize("plan", [
    {"action": "cast", "ability": "Cure Wounds", "targetId": "p"},               # a heal: no attack to roll
    {"action": "cast", "ability": "Guiding Bolt", "targets": [{"combatantId": "g0", "hpDelta": -14}]},
    {"action": "cast", "ability": "Guiding Bolt", "requiresPlayerInput": {"kind": "choice", "prompt": "Whom?"}},
    {"action": "cast", "ability": "Guiding Bolt", "targetId": None},
    {"action": "attack", "ability": "Brine Hook", "effects": [GLOW]},
    *({"action": action, "ability": ability, "requiresPlayerInput": {**ASKED, **asked}}   # the hero's own roll
      for action, ability in (("attack", "Brine Hook"), ("cast", "Guiding Bolt"))
      for asked in ({"phase": "save", "saverId": "p", "dc": 12}, {"phase": "check"})),
])
def test_any_other_question_for_a_companion_is_sent_back(tmp_path, monkeypatch, plan):
    plan = {"requiresPlayerInput": ASKED, **plan}
    told, event, _facts = _own_row_turn(tmp_path, monkeypatch, [plan, {"action": "defend"}],
                                        change=_listed(level1=("Guiding Bolt", "Cure Wounds")))
    assert len(told) == 2 and "Orrin Vashti is not the player" in told[1]
    assert (event["intent"]["action"], event["resources"]) == ("defend", [])


def _paid(level, owner="Orrin Vashti"):
    return [{"owner": owner, "kind": "spellSlot", "name": "level%d" % level, "delta": -1}]


@pytest.mark.parametrize("face,hit", [(15, True), (2, False), (20, True)])
@pytest.mark.parametrize("plan", [
    {},
    {"mode": "known"},
    {"action": "attack"},
    {"targets": [{"combatantId": "g0"}]},
    {"effects": [GLOW]},
    {"effects": [dict(GLOW, applyOn="hit")]},
    {"effects": [dict(GLOW, applyOn="always")]},
    {"requiresPlayerInput": ASKED},  # the dice of a companion are the game's: the question falls away
    {"requiresPlayerInput": dict(ASKED, phase="damage", die="4d6"), "effects": [GLOW]},
    {"mode": "known", "requiresPlayerInput": ASKED},
])
def test_a_companions_listed_attack_spell_is_scored_at_the_first_plan(tmp_path, monkeypatch, plan, face, hit):
    plan = {"action": "cast", "ability": "Guiding Bolt", "description": "It never strikes.", **plan}
    told, event, facts = _own_row_turn(tmp_path, monkeypatch, [plan], face, rows=HOOK, change=_listed())
    done = event["outcome"]
    assert told == [None] and "It never strikes" not in facts
    assert (done["hit"], done["damage"], done["totalAttack"]) == (hit, {15: 12, 2: 0, 20: 24}[face], face + 5)
    assert [(row["name"], row["before"], row["after"]) for row in event["resources"]] == [("level1", 2, 1)]
    # What the spell leaves on whom it strikes comes with the hit only.
    assert len(event.get("effects") or []) == (1 if hit and "effects" in plan else 0)
    fact = json.loads(facts)[0]
    assert '"hit": %s' % str(hit).lower() in json.dumps(fact)


def test_the_companions_own_numbers_count(tmp_path, monkeypatch):
    def better(_encounter, sheet):
        sheet["spellcasting"]["spellAttackBonus"] = 8
        sheet["level"] = 5

    _told, event, _facts = _own_row_turn(
        tmp_path, monkeypatch, [FIRE_BOLT], 7, rows=HOOK, change=_listed(more=better))
    assert (event["outcome"]["totalAttack"], event["outcome"]["damage"], event["resources"]) == (15, 6, [])


def test_a_higher_slot_rolls_more_dice_and_is_paid_once(tmp_path, monkeypatch):
    told, event, _facts = _own_row_turn(
        tmp_path, monkeypatch, [{"action": "cast", "ability": "Guiding Bolt", "resources": _paid(2)}], rows=HOOK, change=_listed())
    assert (told, event["outcome"]["damage"]) == ([None], 15)
    assert [(row["name"], row["after"]) for row in event["resources"]] == [("level2", 1)]


def test_a_listed_spell_without_a_slot_is_never_rolled(tmp_path, monkeypatch):
    told, event, _facts = _own_row_turn(
        tmp_path, monkeypatch, [{"action": "cast", "ability": "Guiding Bolt"}], rows=HOOK, slots=0, change=_listed())
    assert len(told) == 2 and "overspend rejected" in told[1]
    assert (event["intent"]["action"], event["resources"]) == ("defend", [])


STAFF = {"name": "Reed Staff", "description": "Its bearer can cast Guiding Bolt.", "usage": {"current": 1, "max": 1}}
RUNNING = {"name": "Spiritual Weapon", "authoredBy": "engine", "effectId": "sw", "modifiers": [], "description": "It hovers."}
_NO_SLOT = {"resources": [dict(_paid(2)[0], delta=0)]}


def _mark(source, name="Guiding Bolt"):
    """The mark that an earlier casting left, on the foe."""
    return lambda encounter, _sheet: encounter["creatures"][1].update(
        activeEffects=[{**RUNNING, "name": name, "source": source}])


@pytest.mark.parametrize("slots", [2, 0])
@pytest.mark.parametrize("case,ability,plan,fields,cost", [
    # cost: the slot level taken, 0 for a free later attack, None when it goes back to the planner
    ("nobody paid", "Spiritual Weapon", {}, {}, None),
    ("a row that spends nothing", "Spiritual Weapon", _NO_SLOT, {}, None),
    ("a row that gives a slot", "Spiritual Weapon", {"resources": [dict(_paid(2)[0], delta=1)]}, {}, None),
    ("paid now", "Spiritual Weapon", {"resources": _paid(2)}, {}, 2),
    ("a later attack, as the planner declares it", "Spiritual Weapon", {"slotLevel": 2}, {}, 0),
    ("the same, with a row that gives a slot", "Spiritual Weapon",
     {"slotLevel": 2, "resources": [dict(_paid(2)[0], delta=1)]}, {}, 0),
    ("a level the caster has no slots of", "Spiritual Weapon", {"slotLevel": 9}, {}, None),
    ("a level below the spell's", "Spiritual Weapon", {"slotLevel": 1}, {}, None),
    ("the caster concentrates on it", "Spiritual Weapon", {}, {"concentration": RUNNING}, 0),
    ("the caster's effect", "Spiritual Weapon", {}, {"temporaryEffects": [dict(RUNNING, source="Orrin Vashti")]}, 0),
    ("another caster's effect", "Spiritual Weapon", {}, {"temporaryEffects": [dict(RUNNING, source="Mira")]}, None),
    ("instant", "Guiding Bolt", {}, {}, 1),
    ("instant, a level stated", "Guiding Bolt", {"slotLevel": 2}, {}, 2),
    ("instant, a row that spends nothing", "Guiding Bolt", _NO_SLOT, {}, 1),
    ("instant, the caster's own mark stands", "Guiding Bolt", {}, {"more": _mark("Orrin Vashti")}, 1),
    ("instant, the hero's mark stands", "Guiding Bolt", {}, {"more": _mark("Mira")}, 1),
    ("a feature may give it", "Guiding Bolt", {}, {"classFeatures": [STAFF]}, None),
    ("a feature, and a level stated", "Guiding Bolt", {"slotLevel": 1}, {"classFeatures": [STAFF]}, None),
    ("a feature, and the mark stands", "Guiding Bolt", {}, {"classFeatures": [STAFF], "more": _mark("Orrin Vashti")}, None),
    ("a feature whose use is not spent", "Guiding Bolt", {"resources": [
        {"owner": "Orrin Vashti", "kind": "featureUse", "name": "Reed Staff", "delta": 0}]}, {"classFeatures": [STAFF]}, None),
    ("a use not spent, of something that names no spell", "Guiding Bolt", {"resources": [
        {"owner": "Orrin Vashti", "kind": "featureUse", "name": "Reed Pipe", "delta": 0}]}, {}, None),
    ("a feature with nothing left", "Guiding Bolt", {}, {"classFeatures": [dict(STAFF, usage={"current": 0, "max": 1})]}, 1),
    ("a cantrip", "Fire Bolt", {}, {}, 0),
])
def test_a_companions_spell_is_rolled_only_when_it_is_paid_or_free(tmp_path, monkeypatch, case, ability, plan, fields, cost, slots):
    plan = {"action": "cast", "ability": ability, **plan}
    told, event, _facts = _own_row_turn(tmp_path, monkeypatch, [plan], rows=HOOK, slots=slots,
                                       change=_listed(abilities={"wisdom": 16}, **fields))
    if cost is None or (cost and not slots):
        assert (event["intent"]["action"], event["resources"], len(told)) == ("defend", [], 2)
        assert ("states no outcome" if cost is None else "overspend rejected") in told[1]
    else:
        assert told == [None] and event["outcome"]["hit"] is True
        assert [(row["name"], row["before"], row["after"]) for row in event["resources"]] == ([("level%d" % cost, 2, 1)] if cost else [])


def test_a_features_own_use_pays_for_the_spell(tmp_path, monkeypatch):
    plan = {"action": "cast", "ability": "Guiding Bolt",
            "resources": [{"owner": "Orrin Vashti", "kind": "featureUse", "name": "Reed Staff", "delta": -1}]}
    told, event, _facts = _own_row_turn(tmp_path, monkeypatch, [plan], rows=HOOK, slots=0, change=_listed(classFeatures=[STAFF]))
    assert (told, event["outcome"]["hit"]) == ([None], True)
    assert [(row["name"], row["after"]) for row in event["resources"]] == [("Reed Staff", 0)]


@pytest.mark.parametrize("human", [False, True])
@pytest.mark.parametrize("plan", [{}, {"targets": [{"combatantId": "g0", "hpDelta": -5}]}])
def test_a_standing_mark_makes_no_one_round_spell_free(human, plan):
    from core.combat.listed_casts import settle_cast

    encounter, sheets, foe = _orrins_table()
    sheet = sheets["Orrin Vashti"]["spellcasting"]
    sheet.update(spells={"level1": ["Guiding Bolt"]}, spellSlots={"level1": {"current": 1, "max": 2}})
    next(row for row in encounter["creatures"] if row["combatantId"] == foe)["activeEffects"] = [
        {**RUNNING, "name": "Guiding Bolt", "source": "Orrin Vashti"}]
    intent = {"actorId": "o", "action": "cast", "ability": "Guiding Bolt", "targetId": foe, **plan}
    assert settle_cast(encounter, sheets, intent, human) is None
    assert intent.get("resources", []) == _paid(1)
    # Nor does a slot row that spends nothing, mark or no mark.
    idle = [dict(_paid(1)[0], delta=0)]
    intent["resources"] = list(idle)
    assert settle_cast(encounter, sheets, intent, human) is None
    assert intent["resources"] == _paid(1)


@pytest.mark.parametrize("ability,level,answer", [
    ("Ice Knife", 1, -7),         # no record
    ("Ice Knife", 1, 0),
    ("Eldritch Blast", 5, -9),    # two beams from level 5
    ("Ice Knife", 1, -5.0),
])
def test_the_planner_rolls_an_attack_spell_that_the_game_cannot_score(tmp_path, monkeypatch, ability, level, answer):
    change = _listed(cantrips=("Eldritch Blast",), level=level)
    plan = {"action": "cast", "ability": ability, "targets": [{"combatantId": "g0", "hpDelta": answer}]}
    told, event, _facts = _own_row_turn(tmp_path, monkeypatch, [plan], rows=HOOK, change=change)
    assert told == [None] and event["intent"]["action"] == "cast" and "scoredBy" not in event["outcome"]
    assert event["outcome"]["targets"][0]["hpBefore"] - event["outcome"]["targets"][0]["hpAfter"] == min(
        -answer, event["outcome"]["targets"][0]["hpBefore"])


SAVE = {"type": "constitution", "dc": 13, "halfOnSave": False}


@pytest.mark.parametrize("face,damage", [(15, 3), (2, 0)])
@pytest.mark.parametrize("plan", [
    {"targets": [{"combatantId": "g0", "hpDelta": -6}]},
    {"targets": [{"combatantId": "g0", "hpDelta": 0}]},
    {"targets": [{"combatantId": "g0", "hpDelta": -5.0}], "targetId": None},
    {"targets": [{"combatantId": "g0", "hpDelta": -6}], "save": SAVE},   # the older rule of the spell
    {"save": SAVE},
    {"targets": [{"combatantId": "g0", "hpDelta": -6}], "effects": [GLOW]},
    {"targets": [{"combatantId": "g0", "hpDelta": -6}], "action": "attack"},
])
def test_what_a_plan_states_for_a_companions_attack_spell_gives_way_to_the_dice(tmp_path, monkeypatch, plan, face, damage):
    plan = {"action": "cast", "ability": "Poison Spray", "description": "It never strikes.", **plan}
    told, event, facts = _own_row_turn(tmp_path, monkeypatch, [plan], face, rows=HOOK, change=_listed(cantrips=("Poison Spray",)))
    done = event["outcome"]
    assert told == [None] and "It never strikes" not in facts
    assert (done["hit"], done["damage"], done["totalAttack"]) == (damage > 0, damage, face + 5)
    assert not [roll for roll in event["rolls"] if roll.get("purpose") == "save"]
    assert len(event.get("effects") or []) == (1 if damage and "effects" in plan else 0)


def test_a_stated_outcome_still_pays_one_slot(tmp_path, monkeypatch):
    plan = {"action": "cast", "ability": "Guiding Bolt", "targets": [{"combatantId": "g0", "hpDelta": -14}], "resources": _paid(1)}
    told, event, _facts = _own_row_turn(tmp_path, monkeypatch, [plan], rows=HOOK, change=_listed())
    assert (told, event["outcome"]["damage"]) == ([None], 12)
    assert [(row["name"], row["before"], row["after"]) for row in event["resources"]] == [("level1", 2, 1)]


@pytest.mark.parametrize("change", [
    {"ability": "Sacred Flame", "save": dict(SAVE, type="dexterity")},   # a save by its own rule
    {"ability": "Cure Wounds", "targets": [{"combatantId": "p", "hpDelta": 6}]},
    {"targets": [{"combatantId": "FOE", "hpDelta": -4}, {"combatantId": "g1", "hpDelta": -4}]},
    {"targets": [{"combatantId": "g1", "hpDelta": -4}]},                 # the plan names two different ones
    {"targetId": "b0", "targets": [{"combatantId": "b0", "hpDelta": -4}]},   # a bystander
    {"effects": [dict(GLOW, applyOn="failedSave")], "save": SAVE},
    {"actorId": "p"},                                                    # the hero's own spell
])
def test_what_the_game_cannot_score_stays_as_stated(change):
    from core.managers import combat_orchestrator as co

    encounter, sheets, foe = _orrins_table()
    plan = {"actorId": "o", "mode": "adjudicated", "action": "cast", "ability": "Fire Bolt", "targetId": foe,
            "targets": [{"combatantId": foe, "hpDelta": -7}], "resources": [], **deepcopy(change)}
    for row in plan["targets"]:
        row["combatantId"] = row["combatantId"].replace("FOE", foe)
    before = deepcopy(plan)
    co._score_own_rows({"intents": [plan]}, encounter, sheets)
    assert plan == before


@pytest.mark.parametrize("kind", ["npc", "enemy"])
@pytest.mark.parametrize("ability,level", [("Ice Knife", 1), ("Eldritch Blast", 5)])
@pytest.mark.parametrize("apply_on", [None, "always", "hit"])
def test_no_attack_spell_passes_without_a_result(tmp_path, monkeypatch, kind, ability, level, apply_on):
    target = "g0" if kind == "npc" else "p"
    glow = {**GLOW, **({"applyOn": apply_on} if apply_on else {})}
    if kind == "enemy":
        glow = {**{key: value for key, value in glow.items() if key != "combatantId"}, "owner": "Mira"}
    change = _listed(cantrips=("Eldritch Blast",), level=level)
    empty = {"action": "cast", "ability": ability, "effects": [glow]}
    ruled = {"action": "cast", "ability": ability, "targets": [{"combatantId": target, "hpDelta": -2}]}
    told, event, _facts = _own_row_turn(tmp_path, monkeypatch, [empty, ruled], kind=kind, rows=HOOK, change=change)
    assert len(told) == 2 and "states no outcome" in told[1]
    struck = event["outcome"]["targets"][0]
    assert struck["hpBefore"] - struck["hpAfter"] == 2


def test_an_attack_spell_at_a_thing_in_the_room_still_goes_through(tmp_path, monkeypatch):
    plan = {"action": "cast", "ability": "Fire Bolt", "targetId": None, "description": "The rope burns through."}
    told, event, _facts = _own_row_turn(tmp_path, monkeypatch, [plan], rows=HOOK, change=_listed())
    assert (told, event["intent"]["action"], event["outcome"]["targets"]) == ([None], "cast", [])


def test_a_spell_at_a_friend_is_never_scored_by_code(tmp_path, monkeypatch):
    plan = {"action": "cast", "ability": "Fire Bolt", "targetId": "p"}
    told, event, _facts = _own_row_turn(tmp_path, monkeypatch, [plan], rows=HOOK, change=_listed())
    assert len(told) == 2 and "states no outcome" in told[1]
    assert "spellAttack" not in event["outcome"]


# A planner may call the action of a spell "adjudicated": it is read as the cast it is, before any check.
def _heal(target, amount=6):
    return {"targets": [{"combatantId": target, "hpDelta": amount}]}


@pytest.mark.parametrize("ability,fields,slots,change,back", [
    ("Guiding Bolt", {}, 2, {}, None),                                        # no result: rolled by code, a slot added
    ("Fire Bolt", {}, 2, {}, None),
    ("Ray of Sickness", {"targets": [{"combatantId": "g0", "hpDelta": -5}]}, 2, {}, None),   # the slot is added
    ("Magic Missile", {"targets": [{"combatantId": "g0", "hpDelta": -10}], "resources": _paid(1)}, 2, {}, "does not have the spell"),
    ("Magic Missile", {"targets": [{"combatantId": "g0", "hpDelta": -10}]}, 2, {}, "does not have the spell"),
    ("Cure Wounds", _heal("p"), None, {"cantrips": (), "level1": (), "level2": ()}, "does not have the spell"),
    ("Fireball", {"targets": [{"combatantId": "g0", "hpDelta": -20}]}, None,
     {"cantrips": (), "level1": (), "level2": ()}, "does not have the spell"),
    ("Guiding Bolt", {}, 0, {}, "overspend rejected"),
])
def test_a_companions_spell_ends_alike_under_either_label(tmp_path, monkeypatch, ability, fields, slots, change, back):
    ends = []
    for label in ("cast", "adjudicated"):
        (tmp_path / label).mkdir()
        told, event, _facts = _own_row_turn(tmp_path / label, monkeypatch, [{"action": label, "ability": ability, **fields},
                                            {"action": "defend"}], rows=HOOK, slots=slots, change=_listed(**change))
        ends.append((told, event["intent"], event["outcome"], event["resources"]))
    assert ends[0] == ends[1]
    told, intent, _outcome, paid = ends[1]
    if back is None:
        assert told == [None] and intent["action"] == "cast"
        assert [(row["name"], row["after"]) for row in paid] == ([] if ability == "Fire Bolt" else [("level1", 1)])
    else:
        assert len(told) == 2 and back in told[1] and (intent["action"], paid) == ("defend", [])


@pytest.mark.parametrize("answers", [
    [{"ability": "Guiding Bolt"}],                                            # the d20 is asked for
    [{"ability": "Eldritch Blast"}],
    [{"ability": "Magic Missile", "targets": [{"combatantId": "g0", "hpDelta": -10}]}, CHOICE],   # not on the sheet
    [{"ability": "Magic Missile", "targets": [{"combatantId": "g0", "hpDelta": -10}], "resources": _paid(1, "Mira")}, CHOICE],
    [{"ability": "Cure Wounds", "targetId": "p", **_heal("p", 3)}],           # on the sheet, unpaid
    [{"ability": "Guiding Bolt", **marks("Hunter's Mark")}, CHOICE],          # two spells of level 1 in one turn
    [dict(CHOICE, ability="Cure Wounds", targetId="p")],                      # it asks the player something
])
def test_the_heros_spell_ends_alike_under_either_label(marking, answers):
    spells = {"cantrips": ["Eldritch Blast"], "level1": ["Hunter's Mark", "Guiding Bolt", "Cure Wounds"]}
    ends = []
    for label in ("cast", "adjudicated"):
        marking.start()
        path = next(path for path, _text in marking.files if path.name == "mira.json")
        sheet = marking.sheet()
        sheet["spellcasting"]["spells"] = spells
        path.write_text(json.dumps(sheet))
        said = marking.turn("I cast it.", *[{**answer, "action": label} for answer in answers])
        ends.append((said, marking.corrections, marking.now(), marking.sheet()["hitPoints"]))
    assert ends[0] == ends[1]
    if answers[0]["ability"] == "Magic Missile":
        assert "does not have the spell Magic Missile" in ends[1][1][1] and ends[1][2] == (1, (27, 0))
    elif answers[0] == {"ability": "Cure Wounds", "targetId": "p", **_heal("p", 3)}:
        assert ends[1][2][0] == 0  # the slot is taken
    elif len(answers) == 1 and "requiresPlayerInput" not in answers[0]:
        assert "d20" in ends[1][0]


SHEET_SAYS = "By your sheet, %s is ready and you have a spell slot left for it."


@pytest.mark.parametrize("plan,slots,named", [
    ({"ability": "Cure Wounds", "targetId": "p"}, {"level1": (1, 2)}, "Cure Wounds"),
    ({"ability": "Cure Wounds", "targetId": "p", "action": "adjudicated"}, {"level1": (1, 2)}, "Cure Wounds"),
    ({"ability": "cure  WOUNDS", "targetId": None}, {"level1": (1, 2)}, "Cure Wounds"),
    ({"ability": "Guiding Bolt"}, {"level1": (0, 2), "level2": (1, 1)}, "Guiding Bolt"),  # a higher slot fits
    ({"ability": "Guiding Bolt", "slotLevel": 1}, {"level1": (0, 4), "level2": (1, 2)}, None),
    ({"ability": "Scorching Ray", "slotLevel": 1}, {"level1": (1, 4), "level2": (1, 2)}, None),
    ({"ability": "Guiding Bolt"}, {"level1": ("unknown", 4), "level2": (1, 2)}, None),
    ({"ability": "Guiding Bolt"}, {"level1": (1, "unknown")}, None),
    ({"ability": "Guiding Bolt"}, {"level1": ([1], 4)}, None),
    ({"ability": "Guiding Bolt"}, {"level1": (0, 2)}, None),                    # it is true: no slot is left
    ({"ability": "Scorching Ray"}, {"level1": (2, 2), "level2": (0, 1)}, None),  # what is left does not fit
    ({"ability": "Cure Wounds", "slotLevel": 2}, {"level1": (1, 2), "level2": (1, 1)}, "Cure Wounds"),
    ({"ability": "Cure Wounds", "slotLevel": 3}, {"level1": (1, 2), "level3": (0, 1)}, None),  # the named slot is gone
    ({"ability": "Cure Wounds", "resources": [{"owner": "Mira", "kind": "spellSlot", "name": "level3", "delta": -1}]},
     {"level1": (1, 2), "level3": (0, 1)}, None),
    ({"ability": "Healing Word"}, {"level1": (1, 2)}, "Healing Word"),          # a Bonus Action
    ({"ability": "Detect Magic"}, {"level1": (1, 2)}, "Detect Magic"),          # an Action or a Ritual
    ({"ability": "Shield"}, {"level1": (1, 2)}, None),                          # a reaction
    ({"ability": "Prayer of Healing"}, {"level2": (1, 1)}, None),               # takes ten minutes
    ({"ability": "Magic Missile"}, {"level1": (1, 2)}, None),                   # not on the sheet
    ({"ability": "Eldritch Blast"}, {"level1": (1, 2)}, None),                  # needs no slot
    ({"ability": "Wave the lantern"}, {"level1": (1, 2)}, None),
    ({"ability": "Cure Wounds", "action": "defend"}, {"level1": (1, 2)}, None),  # no cast
])
def test_a_question_instead_of_a_ready_cast_goes_on_with_what_the_sheet_says(marking, plan, slots, named):
    path = next(path for path, _text in marking.files if path.name == "mira.json")
    fight = next(path for path, _text in marking.files if path.name == "fight.json")
    sheet = marking.sheet()
    sheet["spellcasting"].update(
        spells={"cantrips": ["Eldritch Blast"], "level1": ["Guiding Bolt", "Cure Wounds", "Healing Word", "Detect Magic", "Shield"],
                "level2": ["Scorching Ray", "Prayer of Healing"]},
        spellSlots={level: {"current": left, "max": most} for level, (left, most) in slots.items()})
    path.write_text(json.dumps(sheet))
    line = " " + SHEET_SAYS % named if named else ""
    # The player reads it behind the question; the record keeps the question alone.
    assert marking.turn("I cast it.", {**plan, **CHOICE}) == "What instead?" and marking.corrections == [None]
    assert marking.notice == (SHEET_SAYS % named if named else None)
    asked = json.loads(fight.read_text())["combatState"]["pendingTurn"]["playerExchanges"][-1]
    assert (asked["dmRequest"], asked.get("readySpell")) == ("What instead?", named)
    # The next request has it behind that question; a later question of another kind has none.
    assert marking.turn("I cast it again.", {"action": "defend", **CHOICE}) == "What instead?"
    assert marking.notice is None
    assert marking.heard == ("Original player action: I cast it.\nDM requested: What instead?%s\n"
                             "Player follow-up: I cast it again." % line)
    if any(type(count) is not int for pair in slots.values() for count in pair):
        # Both questions survived. Committing a turn requires a valid sheet.
        assert marking.sheet() == sheet
        return
    assert marking.turn("Then I wait.", {"action": "defend"}) == "turn played"
    assert marking.heard.endswith("again.\nDM requested: What instead?\nPlayer follow-up: Then I wait.")
    assert marking.heard.count("By your sheet") == bool(named)
    # The storyteller gets the question as before.
    assert "readySpell" not in json.dumps(json.loads(fight.read_text())["combatState"].get("pendingDelivery"))
    assert marking.sheet()["spellcasting"]["spellSlots"] == sheet["spellcasting"]["spellSlots"]


@pytest.mark.parametrize("left,after", [(0, 0), (1, 0), (1, 1), (1, "unknown")])
def test_ready_cast_uses_the_bound_slot_on_each_read(marking, left, after):
    path = next(path for path, _ in marking.files if path.name == "mira.json")
    sheet = marking.sheet()
    sheet["level"] = 3
    sheet["spellcasting"].update(spells={"level1": ["Magic Missile"]}, spellSlots={
        "level1": {"current": left, "max": 4}, "level2": {"current": 1, "max": 2}})
    path.write_text(json.dumps(sheet))
    plan = {"ability": "Magic Missile", "slotLevel": 1, **CHOICE}
    line = " " + SHEET_SAYS % "Magic Missile"
    assert marking.turn("I cast.", plan) == "What instead?"
    assert marking.notice == (SHEET_SAYS % "Magic Missile" if left else None)
    sheet["spellcasting"]["spellSlots"]["level1"]["current"] = after
    path.write_text(json.dumps(sheet))
    assert marking.turn("Again.", {"action": "defend", **CHOICE}) == "What instead?"
    assert marking.heard == ("Original player action: I cast.\nDM requested: What instead?%s\n"
                             "Player follow-up: Again." % (line if after == 1 else ""))


def test_ready_spell_notice_and_planner_require_one_human_in_this_window():
    from core.managers.combat_orchestrator import _asked_ready_spell, _composed_player_input

    encounter, sheets = world()
    encounter["creatures"].append(dict(encounter["creatures"][0], name="Finn", combatantId="f"))
    intent = {"actorId": "p", "action": "cast", "ability": "Magic Missile", **CHOICE}
    for ids, expected in [(["p", "g"], "Magic Missile"), (["p", "f"], None), (["f"], None)]:
        pending = {"actorIds": ids}
        name = _asked_ready_spell(encounter, sheets, {"intents": [intent]}, "p",
                                  intent["requiresPlayerInput"], pending=pending)
        assert name == expected
        pending["playerExchanges"] = [{"dmRequest": "Which?", "readySpell": "Magic Missile"}]
        line = _composed_player_input(pending, "", encounter=encounter, characters=sheets)
        assert line == "DM requested: Which?" + (" " + SHEET_SAYS % expected if expected else "")


def test_ready_spell_is_shown_once_but_never_saved_as_narration(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from core.managers import combat_manager as cm
    from web import shared_state

    monkeypatch.chdir(tmp_path)
    encounter, sheets = world()
    encounter["combatState"].update(pipelineMode="agentic", phase="awaiting_actor")
    encounter["creatures"][0].update(initiative=16)
    encounter["creatures"][1].update(initiative=10, monsterType="Gorvek")
    party = {"module": "Bridge", "partyMembers": ["Mira"], "worldConditions": {"activeCombatEncounter": "E"}}
    history = Path(cm.conversation_history_file)
    for path, value in [
        ("party_tracker.json", party), ("modules/encounters/encounter_E.json", encounter),
        ("characters/mira.json", sheets["Mira"]), ("modules/Bridge/monsters/gorvek.json", sheets["Gorvek"]),
        (history, [{"role": "system", "content": text} for text in
                   ("Rules", "Current Combat Encounter: E", "Mira", "Gorvek", "Location: Bridge")]),
    ]:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(value))

    class AskedAgain(Exception):
        pass

    lines = iter(["Magic Missile"])

    def answer(prompt):
        line = next(lines, None)
        if line is None:
            raise AskedAgain
        return line

    def plan(encounter, characters, pending, player_input, **kwargs):
        return {"stateVersion": encounter["combatState"]["revision"], "intents": [
            {"actorId": "p", "mode": "adjudicated", "action": "cast", "ability": "Magic Missile",
             "targetId": "g", "targets": [], "resources": [], **CHOICE},
            {"actorId": "g", "mode": "known", "action": "defend"}]}

    shown = []
    resume = json.dumps({"combat_round": 1, "narration": "Ready.", "actions": []})
    execute = cm.execute_agentic_turn
    monkeypatch.setattr(cm, "capture_and_fanout", lambda *a, **k: SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=resume))]))
    monkeypatch.setattr(cm, "execute_agentic_turn", lambda *a, **k: execute(*a, **k, intent_provider=plan))
    monkeypatch.setattr(shared_state, "_player_output_sink", shown.append)
    monkeypatch.setattr("builtins.input", answer)
    with pytest.raises(AskedAgain):
        cm.run_combat_simulation("E", party, {"name": "Bridge"})
    line = SHEET_SAYS % "Magic Missile"
    assert [(row["type"], row["content"], row.get("session_only")) for row in shown
            if row["content"] in ("What instead?", line)] == [
        ("narration", "What instead?", None), ("system", line, True)]
    assert json.loads(json.loads(history.read_text())[-1]["content"])["narration"] == "What instead?"
    assert line not in history.read_text()


def test_ready_spell_recheck_needs_the_current_player_sheet():
    from core.managers.combat_orchestrator import _composed_player_input

    encounter, sheets = world()
    ask = {"dmRequest": "Which?", "readySpell": "Magic Missile"}
    pending = {"actorIds": ["p", "g"], "playerExchanges": [ask]}

    def render():
        return _composed_player_input(pending, "", encounter=encounter, characters=sheets)

    plain = "DM requested: Which?"
    assert render() == plain + " " + SHEET_SAYS % "Magic Missile"
    pending["actorIds"] = ["g"]
    assert render() == plain
    pending["actorIds"] = ["p"]
    sheets["Mira"]["spellcasting"]["preparedSpells"] = ["Shield"]
    assert render() == plain
    sheets["Mira"]["spellcasting"]["preparedSpells"] = 42
    assert render() == plain
    assert ask["readySpell"] == "Magic Missile"


def test_only_the_planners_own_question_about_the_players_cast_gets_the_line():
    from core.managers.combat_orchestrator import _asked_ready_spell

    encounter, sheets = world()
    asked = CHOICE["requiresPlayerInput"]
    intent = {"actorId": "p", "action": "cast", "ability": "Magic Missile", "requiresPlayerInput": asked}

    def spell(request=asked, actor="p", batch=None, characters=sheets):
        return _asked_ready_spell(encounter, characters, {"intents": [intent]} if batch is None else batch, actor, request)

    assert spell() == "Magic Missile"
    # A question that code wrote, a roll, somebody else's cast, and nothing to read.
    assert spell({"kind": "choice", "prompt": "Which of the two?"}) is None and spell({"kind": "choice"}) is None
    roll = {"kind": "roll", "prompt": "Roll.", "die": "1d20"}
    assert spell(roll, batch={"intents": [dict(intent, requiresPlayerInput=roll)]}) is None
    assert spell(actor="g", batch={"intents": [dict(intent, actorId="g")]}, characters={"Gorvek": sheets["Mira"]}) is None
    assert spell(actor=None) is None and spell(batch={"intents": [None]}) is None and spell(None) is None
    assert spell(characters=None) is None and spell(characters={"Mira": {"spellcasting": None}}) is None


@pytest.mark.parametrize("slot,face,damage", [(1, 2, 6), (2, 2, 9), (1, 19, 3)])
@pytest.mark.parametrize("crash", [None, "apply_staged_turn"])
def test_companion_spell_rolls_paid_damage_before_the_existing_save(tmp_path, monkeypatch, slot, face, damage, crash):
    from core.combat.rolls import PersistedPrerollSource
    monkeypatch.setattr(PersistedPrerollSource, "companion_spell_faces", lambda self, die, n: [3] * n)
    plan = {"action": "cast", "ability": "Inflict Wounds", "description": "Five points.",
            "resources": _paid(slot), "targets": [{"combatantId": "g0", "hpDelta": -5}]}

    def dc(encounter, sheet):
        sheet["spellcasting"]["spellSaveDC"] = 13

    told, event, facts = _own_row_turn(tmp_path, monkeypatch, [plan], face=face, rows=HOOK, crash=crash,
        change=_listed(level1=("Inflict Wounds",), level=3, more=dc))
    assert told == [None] and "Five points" not in facts
    count = slot + 1
    assert [r["value"] for r in event["rolls"] if r["purpose"] == "damage"] == [3] * count
    save, = [r for r in event["rolls"] if r["purpose"] == "save"]
    assert save["faces"] == [face] and save["damageRolled"] == 3 * count
    assert event["outcome"]["targets"][0]["hpAfter"] == 27 - damage
    assert event["intent"]["targets"][0]["hpDelta"] == -3 * count


@pytest.mark.parametrize("case", ["absent", "empty", "explicit", "retry", "switch", "resume", "matching",
                                  "spellName", "spell", "ruleId", "featureName", "weaponName"])
def test_companion_spell_counts_one_settled_payment_once(tmp_path, monkeypatch, case):
    """A slot supplied for a listed cast counts just like a stated one. A
    later invalid actor or a restart must not advance either counter twice."""
    from core.managers import combat_orchestrator as co

    monkeypatch.chdir(tmp_path)
    fight, owner = tmp_path / "fight.json", "Orrin Vashti"
    encounter, sheets = world()
    hero, enemy = encounter["creatures"]
    foe = enemy["combatantId"]
    encounter["combatState"].update(pipelineMode="agentic")
    hero.update(initiative=25)
    enemy.update(currentHitPoints=65, maxHitPoints=65, initiative=5)
    encounter["creatures"].append(dict(hero, name=owner, type="npc", combatantId="o", initiative=20,
                                       currentHitPoints=9, maxHitPoints=9))
    sheets[owner] = deepcopy(sheets["Mira"])
    encounter["preroll_cache"] = {"rolls": "d8: [1,5,8,7] d20: [2,3,1,5,5,5,5,5,5,5]",
                                  "agenticRollReserve": {"saves": {foe: {"CON": [2, 3, 1, 1]}}}}
    sheets[owner].update(name=owner, hitPoints=9, maxHitPoints=9, equipment=[])
    sheets[owner]["spellcasting"].update(spellSaveDC=13, spells={"level1": ["Inflict Wounds", "Guiding Bolt"]},
                                         spellSlots={"level1": {"current": 2, "max": 2}})
    files = {name: str(tmp_path / (name + ".json")) for name in (owner, "Mira")}
    for name, path in files.items():
        Path(path).write_text(json.dumps(sheets[name]))
    fight.write_text(json.dumps(encounter))
    tries = []

    def plan(enc, *args, **kwargs):
        tries.append(kwargs.get("correction"))
        cast = dict(actorId="o", mode="adjudicated", action="cast", ability="Inflict Wounds",
                    targets=[dict(combatantId=foe, hpDelta=-7)])
        if case == "empty":
            cast["resources"] = []
        elif case == "explicit":
            cast["resources"] = _paid(1)
        elif case == "matching":
            cast.update(spellName="Inflict Wounds", ruleId="spell:inflict_wounds")
        elif case in ("spellName", "spell", "featureName", "weaponName"):
            cast[case] = "Guiding Bolt"
        elif case == "ruleId":
            cast["ruleId"] = "spell:guiding_bolt"
        wait = dict(actorId=foe, mode="known", action="defend")
        if case in ("retry", "switch"):
            # Only a refusal at the caster lets a replacement discard the cast.
            if len(tries) == 1:
                bad = wait if case == "retry" else cast
                bad.update(mode="adjudicated", targets=[dict(combatantId="missing", hpDelta=-1)])
            else:
                cast = dict(actorId="o", mode="known", action="defend")
        player = dict(actorId="p", mode="adjudicated", action="defend", targets=[])
        return dict(stateVersion=enc["combatState"]["revision"], intents=[player, cast, wait])

    def narrate(enc, events, *args, **kwargs):
        return dict(narration="Told.", coveredEventIds=[event["eventId"] for event in events])

    def play():
        return co.execute_agentic_turn(str(fight), ["p", "o", foe], files, {}, "I wait.",
                                       intent_provider=plan, narrator=narrate)

    if case == "resume":
        def stop(*args, **kwargs):
            raise KeyboardInterrupt

        with monkeypatch.context() as interrupted, pytest.raises(KeyboardInterrupt):
            interrupted.setattr(co, "apply_staged_turn", stop)
            play()
    event, = [e for e in play()["events"] if e["actorId"] == "o"]
    assert len(tries) == (2 if case in ("retry", "switch") else 1)
    state = json.loads(fight.read_text())
    spent = state["preroll_cache"]["consumed"]
    left = json.loads(Path(files[owner]).read_text())["spellcasting"]["spellSlots"]["level1"]["current"]
    if case == "switch":
        assert event["intent"]["action"] == "defend" and event["resources"] == [] and left == 2
        assert not spent.get("companionSpells") and not spent["saves"]
        assert state["creatures"][1]["currentHitPoints"] == 65
        return
    assert event["resources"] == [dict(_paid(1)[0], before=2, after=1)] and left == 1
    conflict = case in ("spellName", "spell", "ruleId", "featureName", "weaponName")
    rolled = [r["value"] for r in event["rolls"] if r["purpose"] == "damage"]
    assert rolled == ([] if conflict else [1, 4])
    assert spent.get("companionSpells", 0) == (0 if conflict else 1)
    assert spent["saves"][foe]["CON"] == 1
    assert state["creatures"][1]["currentHitPoints"] == (58 if conflict else 60)


@pytest.mark.parametrize("case", ["companion", "hero", "foe", "bystander", "two", "other target", "other spell",
                                  "row name only", "feat name only", "no dc", "not cast", "no draw", "human"])
def test_companion_spell_damage_is_only_for_one_opponent_and_a_verified_spell(case):
    encounter, sheets, foe = _orrins_table()
    sheet = sheets["Orrin Vashti"]
    sheet["spellcasting"].update(spells={"level1": ["Inflict Wounds"]}, spellSaveDC=13)
    sheet["spellcasting"]["spellSlots"] = {"level1": {"current": 2, "max": 2}}
    actor = encounter["creatures"][-1]
    if case == "human":
        actor["type"] = "player"
    if case in ("row name only", "feat name only"):
        sheet["spellcasting"]["spells"] = {}
        key = "attacksAndSpellcasting" if case == "row name only" else "feats"
        sheet[key] = [{"name": "Inflict Wounds", "type": "melee"}]
    if case == "no dc":
        del sheet["spellcasting"]["spellSaveDC"]
    if case == "foe":
        actor.update(type="enemy", faction="hostile")
    target = {"hero": "p", "foe": "p", "bystander": "b0"}.get(case, foe)
    plan = {"mode": "adjudicated", "actorId": "o", "action": "cast", "ability": "Inflict Wounds",
            "resources": _paid(1), "save": dict(SAVE), "targets": [{"combatantId": target, "hpDelta": -5}]}
    if case == "not cast":
        plan["action"] = "ability"
    if case == "other spell":
        plan["ability"] = "Orchard Spark"
    if case == "two":
        plan["targets"].append({"combatantId": "g1", "hpDelta": -5})
    if case == "other target":
        plan["targetId"] = "g1"
    pool = r.DeterministicRollSource({"d20": [1, 1], "d10": [8], "companion:d10": [] if case == "no draw" else [1, 1]})
    event = r.resolve_adjudicated(encounter, sheets, plan, pool, "test")["event"]
    assert pool.remaining("d10") == 1
    assert pool.remaining("companion:d10") == (0 if case in ("companion", "no draw") else 2)
    assert event["intent"]["targets"][0]["hpDelta"] == (-2 if case == "companion" else -5)
    assert plan["targets"][0]["hpDelta"] == -5


@pytest.mark.parametrize("case", ["no scope", "several", "no payment", "another payer", "two slots",
                                  "two rows", "empty", "missing", "unsupported", "different level"])
def test_companion_spell_requires_single_scope_and_one_verified_debit(monkeypatch, case):
    from core.ai import srd_spell_saves

    encounter, sheets, foe = _orrins_table()
    casting = sheets["Orrin Vashti"]["spellcasting"]
    casting.update(spellSaveDC=13, preparedSpells=["Inflict Wounds"],
                   spellSlots={"level1": {"current": 2, "max": 2}})
    plan = dict(mode="adjudicated", actorId="o", action="cast", ability="Inflict Wounds",
                resources=_paid(1), targets=[dict(combatantId=foe, hpDelta=-10)])
    if case in ("no scope", "several"):
        _, _, phase = srd_spell_saves.lookup(plan["ability"])
        if case == "no scope":
            monkeypatch.delitem(phase, "targetScope")
        else:
            monkeypatch.setitem(phase, "targetScope", "multiple")
    elif case == "no payment":
        plan.update(resources=[], slotLevel=1)
    elif case == "another payer":
        plan.update(resources=_paid(1, "Mira"), slotLevel=1)
    elif case == "two slots":
        plan["resources"][0]["delta"] = -2
    elif case == "two rows":
        plan["resources"] += _paid(1)
    elif case == "empty":
        casting["spellSlots"]["level1"]["current"] = 0
    elif case == "missing":
        casting["spellSlots"] = {}
    elif case == "unsupported":
        casting["spellSlots"]["level10"] = {"current": 1, "max": 1}
        plan.update(resources=_paid(10), slotLevel=10)
    elif case == "different level":
        plan.update(slotLevel=2)
    pool = r.DeterministicRollSource({"d20": [1], "companion:d10": [4] * 12})
    event = r.resolve_adjudicated(encounter, sheets, plan, pool, "test")["event"]
    assert pool.remaining("companion:d10") == 12
    assert event["intent"]["targets"] == plan["targets"]


@pytest.mark.parametrize("spell,case,face,hp", [
    ("Fireball", "effect", 1, 17), ("Fireball", "effect", 19, 22),
    ("Fireball", "scroll", 1, 17), ("Fireball", "area", 1, 17),
    ("Inflict Wounds", "effect", 1, 17), ("Inflict Wounds", "scroll", 1, 17),
])
def test_companion_spell_compound_area_and_scroll_keep_the_plan(tmp_path, monkeypatch, spell, case, face, hp):
    import random
    from core.combat.rolls import ensure_agentic_roll_reserve

    plan = dict(action="cast", ability=spell, resources=_paid(3),
                targets=[dict(combatantId="g0", hpDelta=-10)])
    if case == "effect":
        plan["effects"] = [dict(op="add", combatantId="g1", applyOn="always",
                                effect=dict(name="Fire", description="Flames spread.", roundsRemaining=1,
                                            tickTrigger="end_of_round", onApply=[dict(stat="hitPoints", delta=-3)]))]
    if case == "scroll":
        plan.update(slotLevel=10, resources=[dict(owner="Orrin Vashti", kind="item",
                                                 name="Scroll of " + spell, delta=-1)])

    def caster(encounter, sheet):
        encounter["creatures"].append(dict(encounter["creatures"][1], combatantId="g1", name="Second"))
        sheet.update(level=5, equipment=[dict(item_name="Scroll of " + spell, quantity=1)])
        sheet["spellcasting"].update(spellSaveDC=13, preparedSpells=[spell],
                                     spellSlots={"level3": {"current": 1, "max": 2}})
        state = random.getstate()
        try:
            random.seed(78)
            ensure_agentic_roll_reserve(encounter, ["o"])
        finally:
            random.setstate(state)

    told, event, _ = _own_row_turn(tmp_path, monkeypatch, [plan], face=face, rows=HOOK, change=caster)
    assert told == [None]
    assert event["outcome"]["targets"][0]["hpAfter"] == hp
    assert not any(row["purpose"] == "damage" for row in event["rolls"])
    fight = json.loads((tmp_path / "fight.json").read_text())
    second = next(c for c in fight["creatures"] if c["combatantId"] == "g1")
    assert second["currentHitPoints"] == (24 if case == "effect" else 27)
    assert not fight["preroll_cache"]["consumed"].get("companionSpells")


@pytest.mark.parametrize("cast", [True, False])
def test_companion_save_spell_leaves_the_next_bandit_and_hero_dice_in_place(cast):
    import random
    from core.combat.rolls import PersistedPrerollSource

    encounter, sheets = ambush(1, 1)
    sheets["Kira"].update({"class": "Cleric", "level": 2, "abilities": {"wisdom": 16},
                           "spellcasting": {"ability": "wisdom", "spells": {"level1": ["Inflict Wounds"]},
                                            "spellSlots": {"level1": {"current": 1, "max": 1}},
                                            "spellSaveDC": 13}})
    sheets["Bandit 0"]["actions"][0].update(damageDice="1d8")
    first = {"actorId": "Kira", "mode": "known", "action": "defend"}
    if cast:
        first.update(mode="adjudicated", action="cast", ability="Inflict Wounds", resources=_paid(1, "Kira"),
                     targets=[dict(combatantId="foe0", hpDelta=-5)])
    attack = dict(mode="known", action="attack", actorId="foe0", targetId="Mira", ability="Mace",
                  abilityRow=dict(combatantId="foe0", family="actions", index=0))
    order = ["Kira", "foe0", "Mira"]
    encounter["combatState"]["initiativeOrder"] = order
    encounter["preroll_cache"] = {"agenticRollReserve": {"saves": {"foe0": {"CON": [19]}}}}
    rolls = PersistedPrerollSource("d8: [1,5,8,7] d20: [15]", encounter)
    state = random.getstate()
    events = resolve_claimed_window(encounter, sheets, dict(baseRevision=1, round=1, turnId="t", actorIds=order[:2]),
                                    dict(stateVersion=1, intents=[first, attack]), rolls)[0]
    assert random.getstate() == state
    assert len(events[0]["rolls"]) == (3 if cast else 0)
    assert [r["value"] for r in events[1]["rolls"]] == [15, 1]
    assert events[1]["outcome"]["targets"][0]["hpAfter"] == 5
    assert rolls.take("d8") == 5
    assert rolls.consumption().get("companionSpells") == (1 if cast else None)


@pytest.mark.parametrize("face,after", [(1, 22), (19, 27)])
def test_sacred_flame_without_a_slot_preserves_the_foe_save_and_dc(face, after):
    encounter, sheets, foe = _orrins_table()
    sheets["Orrin Vashti"]["level"] = 5
    sheets["Orrin Vashti"]["spellcasting"].update(spellSaveDC=13, spells={"cantrips": ["Sacred Flame"]})
    plan = dict(mode="adjudicated", action="cast", actorId="o", ability="Sacred Flame",
                save=dict(SAVE, type="dexterity", dc=22), targets=[dict(combatantId=foe, hpDelta=-5)])
    rolls = r.DeterministicRollSource({"d8": [1], "companion:d8": [2, 6], "d20": [face, 9]})
    event = r.resolve_adjudicated(encounter, sheets, plan, rolls, "test")["event"]
    assert next(x for x in event["normalizations"] if x["kind"] == "spellSave")["applied"]["dc"] == 13
    assert [x["value"] for x in event["rolls"]] == [face]
    assert rolls.remaining("companion:d8") == 2
    assert event["outcome"]["targets"][0]["hpAfter"] == after
    assert rolls.take("d8") == 1 and rolls.take("d20") == 9


@pytest.mark.parametrize("name", ["Mace", "Supreme Healing"])
def test_companion_spell_healing_keeps_the_planned_amount_and_takes_no_dice(name):
    encounter, sheets, _ = _orrins_table()
    caster = sheets["Orrin Vashti"]
    caster.update({"class": "Bard", "level": 4, "abilities": {"charisma": 18},
                   "attacksAndSpellcasting": [{"name": name, "type": "melee"}]})
    caster["spellcasting"].update(ability="charisma", spells={"level1": ["Cure Wounds"]},
                                  spellSlots={"level1": {"current": 1, "max": 2}})
    plan = dict(mode="adjudicated", action="cast", actorId="o", ability="Cure Wounds",
                resources=_paid(1), targets=[dict(combatantId="p", hpDelta=3)])
    pool = r.DeterministicRollSource({"companion:d8": [6, 6]})
    event = r.resolve_adjudicated(encounter, sheets, plan, pool, "test")["event"]
    assert pool.remaining("companion:d8") == 2 and not event["rolls"]
    assert event["intent"]["targets"] == plan["targets"]
    target, = event["outcome"]["targets"]
    assert target["hpAfter"] == target["hpBefore"] + 3


def _read_as(sheet, intent, kind="player"):
    from core.combat.listed_casts import read_spells_as_casts

    plan = {"actorId": "v", "mode": "adjudicated", "action": "adjudicated", **intent}
    before = deepcopy(plan)
    batch = {"intents": [plan, None]}
    fight = {"creatures": [{"combatantId": "v", "name": "Sister Vael", "type": kind}]}
    assert read_spells_as_casts(batch, fight, {"Sister Vael": sheet}) is batch
    assert dict(plan, action=before["action"]) == before  # nothing else of the plan changes
    return plan["action"]


_FIGHTER = {"name": "Sister Vael", "class": "Fighter", "level": 3}
_ROW = {"combatantId": "v", "family": "attacksAndSpellcasting", "index": 0}


def _pays(kind, name, owner="Sister Vael"):
    return {"resources": [{"owner": owner, "kind": kind, "name": name, "delta": -1}]}


@pytest.mark.parametrize("read,sheet,intent", [
    ("cast", _caster(), {"ability": "Bless"}),
    ("cast", _caster(), {"spellName": "bless"}),
    ("cast", _caster(), {"ability": "Fireball"}),                            # not hers: the check of a cast says so
    ("cast", _FIGHTER, {"ability": "Fireball"}),
    ("cast", _caster(), {"ability": "Bless", "requiresPlayerInput": {"kind": "roll", "die": "1d8"}}),
    ("cast", _caster(), {"ability": "Sacred Flame", "description": "She lights the wet beacon with it."}),   # not foreseen
    # A scroll, a wand and a feature that pays: the check of a cast knows them.
    ("cast", _FIGHTER, {"ability": "Fireball", **_pays("item", "Scroll of Fireball")}),
    ("cast", _FIGHTER, {"ability": "Fireball", **_pays("charges", "Reed Wand")}),
    ("cast", _caster(), {"ability": "Hunter's Mark", **_pays("featureUse", "Favored Enemy")}),
    ("cast", _caster(), {"ability": "Divine Smite", **_pays("featureUse", "Paladin's Smite")}),
    # No spell of the rulebook, or an action that only mentions one.
    ("adjudicated", _caster(), {}),
    ("adjudicated", _caster(), {"ability": "Lay On Hands"}),
    ("adjudicated", _caster(), {"ability": "Channel Divinity", "description": "Like a Fireball."}),
    ("adjudicated", _caster(), {"ability": "Bless and run for the gate"}),
    ("adjudicated", _caster(), {"ability": ["Bless"]}),
    # A row of the attack list, and every other label.
    ("adjudicated", _caster(), {"ability": "Bless", "abilityRow": _ROW}),
    ("attack", _caster(), {"ability": "Fire Bolt", "action": "attack"}),
    ("defend", _caster(), {"ability": "Bless", "action": "defend"}),
    # A plain act that bears a spell's name.
    ("adjudicated", _FIGHTER, {"ability": "Jump"}),
    ("adjudicated", _caster(), {"ability": "Shield", "description": "She raises it over the boy."}),
    *[("adjudicated", _FIGHTER, {"ability": name})
      for name in ("Shatter", "Entangle", "Mending", "Disguise Self", "Calm Emotions")],
    ("cast", _caster(casting={"spells": {"level2": ["Shatter"]}}), {"ability": "Shatter"}),
    ("adjudicated", _caster(), {"ability": "Jump", **_pays("spellSlot", "level1", "Somebody Else")}),
    ("cast", _caster(), {"ability": "Jump", **_pays("spellSlot", "level1")}),
    ("cast", _caster(), {"ability": "Jump", "slotLevel": 1}),
    ("cast", _caster(), {"ability": "Jump", "spellName": "Jump"}),
    ("cast", _caster(casting={"spells": {"level1": ["Jump"]}}), {"ability": "Jump"}),
    # A trait gives the spell to somebody without spells and slots: left as planned.
    ("adjudicated", dict(_FIGHTER, racialTraits=[{"name": "Reed Blood", "description": "You know the Thaumaturgy cantrip."}]),
     {"ability": "Thaumaturgy"}),
    ("cast", _caster(racialTraits=[{"name": "Reed Blood", "description": "You know the Thaumaturgy cantrip."}]),
     {"ability": "Thaumaturgy"}),
    ("cast", dict(_FIGHTER, classFeatures=[{"name": "Reed Oath", "description": "You cast Bless."}]),
     {"ability": "Bless", **_pays("featureUse", "Reed Oath")}),
])
def test_which_plans_are_read_as_a_cast(read, sheet, intent):
    assert _read_as(sheet, intent) == _read_as(sheet, intent, "npc") == read
    assert _read_as(sheet, intent, "enemy") == intent.get("action", "adjudicated")


def _orrins_table(**change):
    """Orrin, an opponent, a second one, and somebody who only looks on."""
    encounter, sheets = world()
    _hero, foe = encounter["creatures"]
    orrin = {"combatantId": "o", "name": "Orrin Vashti", "type": "npc", "faction": "party", "status": "alive",
             "currentHitPoints": 9, "maxHitPoints": 9}
    encounter["creatures"] += [dict(foe, combatantId="g1", name="Second"), dict(foe, combatantId="b0", name="Salt Picker"), orrin]
    encounter["sceneFacts"] = {"contractVersion": "typed-agentic-v1", "participants": [
        {"combatantId": creature["combatantId"], "initiativeEligible": creature["combatantId"] != "b0"}
        for creature in encounter["creatures"]]}
    sheet = dict(sheets["Mira"], name="Orrin Vashti", level=1, attacksAndSpellcasting=[], spellcasting={
        "ability": "wisdom", "spellAttackBonus": 5, "spells": {"cantrips": ["Fire Bolt"]}, "spellSlots": {}}, **change)
    return encounter, dict(sheets, **{"Orrin Vashti": sheet}), foe["combatantId"]


def test_a_spell_at_a_bystander_or_the_fallen_is_never_scored_by_code():
    from core.combat.listed_casts import own_spell_attack

    encounter, sheets, foe = _orrins_table()
    plan = {"actorId": "o", "mode": "adjudicated", "action": "cast", "ability": "Fire Bolt"}
    assert own_spell_attack(encounter, sheets, dict(plan, targetId=foe))[1]["attackBonus"] == 5
    assert own_spell_attack(encounter, sheets, dict(plan, targetId="b0")) is None
    for row in encounter["creatures"]:
        row.update({"currentHitPoints": 0, "status": "dead"} if row["combatantId"] == foe else {})
    assert own_spell_attack(encounter, sheets, dict(plan, targetId=foe)) is None


@pytest.mark.parametrize("left,played", [(["g1"], "retarget"), (["g1", "b1"], "defend"), ([], "defend")])
def test_when_another_struck_the_target_down_first_the_spell_is_not_wasted(left, played):
    from core.combat.pipeline import _recover_stale_known_target

    encounter, sheets, foe = _orrins_table()
    before = json.loads(json.dumps(encounter))
    if "b1" in left:
        extra = dict(encounter["creatures"][1], combatantId="b1", name="Third")
        for fight in (encounter, before):
            fight["creatures"].append(dict(extra))
            fight["sceneFacts"]["participants"].append({"combatantId": "b1", "initiativeEligible": True})
    for row in encounter["creatures"]:
        if row["combatantId"] == foe or (row["combatantId"] == "g1" and "g1" not in left):
            row.update(currentHitPoints=0, status="dead")
    plan = {"actorId": "o", "mode": "adjudicated", "action": "cast", "ability": "Fire Bolt", "targetId": foe,
            "targets": [], "effects": [dict(GLOW, combatantId=foe, applyOn="hit")]}
    actor = next(row for row in encounter["creatures"] if row["combatantId"] == "o")
    intent, note = _recover_stale_known_target(before, encounter, sheets, actor, plan)
    assert note["action"] == played
    if played == "retarget":
        assert (intent["action"], intent["targetId"], intent["effects"][0]["combatantId"]) == ("cast", "g1", "g1")
    else:
        assert intent["action"] == "defend" and "effects" not in intent


def test_blessed_and_against_a_marked_foe_each_die_is_taken_once():
    from core.combat.listed_casts import own_spell_attack
    from core.combat.resolver import resolve_own_spell_attack

    class Dice:
        def __init__(self):
            self.taken = []

        def take(self, die):
            self.taken.append(die)
            return 20 if die == "d20" else 2

    bless = {"authoredBy": "engine", "effectId": "bless", "name": "Bless", "modifiers": [{"stat": "attackRolls", "die": "1d4"}]}
    encounter, sheets, foe = _orrins_table(temporaryEffects=[bless])
    marked = next(row for row in encounter["creatures"] if row["combatantId"] == foe)
    marked["activeEffects"] = [{"authoredBy": "engine", "effectId": "mark", "name": "Hunter's Mark", "sourceCombatantId": "o", "modifiers": [],
                                "damageRider": {"label": "Hunter's Mark", "die": "1d6", "damageType": "force"}}]
    plan = {"actorId": "o", "mode": "adjudicated", "action": "cast", "ability": "Fire Bolt", "targetId": foe}
    dice = Dice()
    event = resolve_own_spell_attack(encounter, sheets, *own_spell_attack(encounter, sheets, plan), "E1", dice)["event"]
    assert dice.taken == ["d4", "d20", "d10", "d10", "d6", "d6"]
    assert event["outcome"]["totalAttack"] == 27


@pytest.mark.parametrize("crash", ["stage_events", "apply_staged_turn"])
def test_a_restart_neither_rolls_nor_pays_the_spell_twice(tmp_path, monkeypatch, crash):
    plan = {"action": "cast", "ability": "Guiding Bolt"}
    if crash == "stage_events":
        plan["resources"] = _paid(1)
    told, event, _facts = _own_row_turn(tmp_path, monkeypatch, [plan], rows=HOOK, change=_listed(), crash=crash)
    left = json.loads((tmp_path / "Orrin Vashti.json").read_text())["spellcasting"]["spellSlots"]["level1"]["current"]
    if crash == "stage_events":  # nothing was kept, so the turn is planned again
        assert (len(told), event["intent"]["action"], left) == (2, "defend", 2)
    else:
        assert (len(told), event["outcome"]["damage"], left) == (1, 12, 1)


def test_an_unlisted_attack_spell_is_never_scored(tmp_path, monkeypatch):
    told, event, _facts = _own_row_turn(
        tmp_path, monkeypatch, [{"action": "cast", "ability": "Guiding Bolt"}], rows=HOOK, change=_listed(level1=()))
    assert len(told) == 2 and "does not have the spell" in told[1]
    assert event["intent"]["action"] == "defend"


@pytest.mark.parametrize("name,kind,damage,bonus,dice", [
    # dice: {character level or slot level: count}, sides
    ("Arcane Sword", "melee", "force", 3, ({7: 4}, 12)),
    ("Chill Touch", "melee", "necrotic", None, ({1: 1, 5: 2, 11: 3, 17: 4}, 10)),
    ("Conjure Fey", "melee", "psychic", 3, ({6: 3, 8: 5}, 12)),
    ("Flame Blade", "melee", "fire", 3, ({2: 3, 4: 5}, 6)),
    ("Produce Flame", "ranged", "fire", None, ({1: 1, 4: 1, 5: 2, 11: 3, 17: 4}, 8)),
    ("Ray of Sickness", "ranged", "poison", None, ({1: 2, 3: 4}, 8)),
    ("Shocking Grasp", "melee", "lightning", None, ({1: 1, 5: 2, 11: 3, 17: 4}, 8)),
    ("Starry Wisp", "ranged", "radiant", None, ({1: 1, 5: 2, 11: 3, 17: 4}, 8)),
])
def test_the_rulebooks_plain_attack_spells_are_rolled_by_the_game(name, kind, damage, bonus, dice):
    from core.ai.combat_agent import _spell_attack_prompt
    from core.ai.srd_reference import load_srd_reference_index

    spell = load_srd_reference_index().reference(name)["entry"]
    assert "Make a %s spell attack" % kind in spell["description"] or "make a melee spell attack" in spell["description"] \
        or "make one melee spell attack" in spell["description"]
    assert ("%dd%d" % (min(dice[0].values()), dice[1])) in spell["description"] and damage.capitalize() in spell["description"]
    assert ("plus your spellcasting ability modifier" in spell["description"]) == (bonus is not None)
    assert name not in _spell_attack_prompt()
    for level, count in dice[0].items():
        encounter, characters = world()
        characters["Mira"]["spellcasting"]["spells"] = {"known": [name]}
        intent = dict(cast(), ability=name)
        if spell["level"]:
            intent["slotLevel"] = level
        else:
            characters["Mira"]["level"] = level
        record, entry, hit = phase(encounter, characters, intent, 15, 5)
        record["phase"] = "damage"
        assert hit and r.player_weapon_attack_dice(record, entry) == (count, dice[1])
        assert (entry["type"], entry["damageType"], record["spell"].get("damageBonus")) == (kind, damage, bonus)


@pytest.mark.parametrize("face,hurt,held", [(15, 6, ["poisoned"]), (2, 0, [])])
def test_a_companions_ray_of_sickness_poisons_whom_it_hits(tmp_path, monkeypatch, face, hurt, held):
    plan = {"action": "cast", "ability": "Ray of Sickness", "effects": [dict(GLOW, applyOn="hit")]}
    told, event, _facts = _own_row_turn(tmp_path, monkeypatch, [plan], face=face, rows=HOOK, change=_listed())
    struck = event["outcome"]["targets"][0]
    assert told == [None] and struck["hpBefore"] - struck["hpAfter"] == hurt
    assert [name for op in event["effects"] for name in op["effect"]["conditions"]] == held
    assert [row["name"] for row in event["resources"]] == ["level1"]


@pytest.mark.parametrize("name,held", [("Ray of Sickness", "poisoned"), ("Conjure Fey", "frightened")])
@pytest.mark.parametrize("immune", [None, "damage", "condition"])
def test_a_hit_for_nothing_is_still_a_hit(name, held, immune):
    encounter, characters = world()
    characters["Mira"]["spellcasting"]["spells"] = {"known": [name]}
    kind = "poison" if name == "Ray of Sickness" else "psychic"
    characters["Gorvek"].update({"damage": {"damageImmunities": [kind]}, "condition": {"conditionImmunities": [held]}}.get(immune, {}))
    intent = dict(cast(), ability=name)
    del intent["bonusAction"]
    record, _entry, hit = phase(encounter, characters, intent, 15, 5)
    record["phase"] = "damage"
    result = r.resolve_player_spell_attack(encounter, characters, intent, record, "E-R1-turn-A1", r.DeterministicRollSource({}))
    assert hit and not result["violations"]
    after, sheets = r.apply_resolution(encounter, characters, result)
    foe = after["creatures"][1]
    assert foe["currentHitPoints"] == (27 if immune == "damage" else 22 if name == "Ray of Sickness" else 19)
    assert [c for effect in foe.get("activeEffects") or [] for c in effect["conditions"]] == ([] if immune == "condition" else [held])
    # It lasts through the caster's next turn and ends with that round.
    assert not r.plan_effect_ticks(sheets, "end_of_round", after, created_in_round=1)
    over = r.apply_encounter_effect_ticks(after, r.plan_effect_ticks(sheets, "end_of_round", after, created_in_round=2))
    assert not over["creatures"][1].get("activeEffects")


def _rounds(marking, name, level, *casts):
    """Whole turns in which the hero casts this spell of the list, each time a hit: after each one the slots spent of
    its level, the foe's effects (conditions, or "held" for concentration) and what the hero concentrates on."""
    slots = {"level%d" % n: {"current": 3, "max": 3} for n in range(1, 8)}
    marking.start(hp=400, spellcasting={**marking.sheet()["spellcasting"], "spells": {"level%d" % level: [name]}, "spellSlots": slots})
    told = []
    for cast_now in casts:
        plan = {"ability": name, **cast_now}
        marking.turn("I cast it.", plan)
        marking.turn("17")
        assert marking.turn("") == "turn played" and not any(marking.corrections)
        foe = json.loads(marking.files[0][1])["creatures"][1]
        told.append((3 - marking.sheet()["spellcasting"]["spellSlots"]["level%d" % level]["current"],
                     sorted(c for e in foe.get("activeEffects", []) for c in (e["conditions"] or ["held"])),
                     (marking.sheet().get("concentration") or {}).get("name")))
    return told


def _slot_of(level):
    return {"resources": [{"owner": "Mira", "kind": "spellSlot", "name": "level%d" % level, "delta": -1}]}


@pytest.mark.parametrize("first,second", [({}, {}), (_slot_of(1), {}), ({}, _slot_of(1)), (_slot_of(1), _slot_of(1))])
def test_a_second_ray_costs_its_slot_while_the_first_still_poisons(marking, first, second):
    assert _rounds(marking, "Ray of Sickness", 1, first, second) == [(1, ["poisoned"], None), (2, ["poisoned"], None)]


def _concentrates(name):
    return {"effects": [{"op": "add", "combatantId": "g0", "effect": {"name": name, "description": "It holds.", "concentration": True}}]}


@pytest.mark.parametrize("slots", [1, 2])
def test_two_bolts_with_no_turn_advance_each_need_a_slot(slots):
    """Two payment decisions beside a planner mark. This grants no second action."""
    from core.combat.listed_casts import settle_cast

    encounter, sheets = world()
    casting = sheets["Mira"]["spellcasting"]
    casting["spells"] = {"level1": ["Guiding Bolt"]}
    casting["spellSlots"]["level1"]["current"] = slots
    for attempt in (1, 2):
        intent = dict(cast(), ability="Guiding Bolt")
        del intent["bonusAction"]
        problem = settle_cast(encounter, sheets, intent, human=True)
        if attempt > slots:
            assert problem and problem[1]["castRefused"] == "noSlot" and not intent["resources"]
            return
        assert problem is None and intent["resources"] == [SLOT]
        record, _, hit = phase(encounter, sheets, intent, 15, 5)
        record["phase"] = "damage"
        result = r.resolve_player_spell_attack(
            encounter, sheets, intent, record, "E-R1-turn-A%d" % attempt, r.DeterministicRollSource({}))
        assert hit and not result["violations"]
        encounter, sheets = r.apply_resolution(encounter, sheets, result)
        assert sheets["Mira"]["spellcasting"]["spellSlots"]["level1"]["current"] == slots - attempt
        if attempt == 1:
            _mark("Mira")(encounter, sheets)


def test_two_bolts_in_separate_turns_each_spend_one_slot(marking):
    assert [spent for spent, _, _ in _rounds(marking, "Guiding Bolt", 1, {}, {})] == [1, 2]


def test_one_round_payment_preserves_other_sources_and_unknown_casts():
    sheet = _caster(casting={"spells": {"cantrips": ["Sacred Flame"], "level1": ["Detect Magic", "Guiding Bolt"]}})
    for kind in ("item", "charges", "featureUse"):
        payment = [{"kind": kind, "name": "Reed", "delta": -1, "owner": sheet["name"]}]
        assert _settled_cast(sheet, "Guiding Bolt", True, kind="player", resources=payment) == (
            None, [(kind, "Reed", -1)])
    feat = {"name": "Magic Initiate (Cleric)", "grantedSpells": [{"spell": "guiding_bolt"}],
            "usage": {"current": 1, "max": 1}}
    assert _settled_cast(dict(sheet, feats=[feat]), "Guiding Bolt", True, kind="player") == (None, [])
    for spell in ("Sacred Flame", "Detect Magic", "Embers of the Third Forge"):
        assert _settled_cast(sheet, spell, True, kind="player") == (None, [])
    assert _settled_cast(sheet, "Guiding Bolt", False) == (None, [("spellSlot", "level1", -1)])


@pytest.mark.parametrize("name", ["Guiding Bolt", "Shield"])
def test_one_round_spell_payment_waits_for_the_answer(name):
    sheet = _caster(temporaryEffects=[dict(RUNNING, name=name)], casting={
        "spells": {"level1": [name]}, "spellSlots": {"level1": {"current": 1, "max": 1}}})
    ask = {"kind": "roll", "die": "1d20"}
    assert _settled_cast(sheet, name, True, kind="player", requiresPlayerInput=ask) == (None, [])
    assert _settled_cast(sheet, name, True, kind="player") == (None, [("spellSlot", "level1", -1)])


@pytest.mark.parametrize("timing,pays", [
    ("Bonus Action", True), ("Reaction", True), ("Action or Ritual", False),
    ("Reaction, ", False), ("1 minute", False), (None, False), (["Action"], False),
])
def test_one_round_cast_requires_a_known_casting_time(monkeypatch, timing, pays):
    from core.ai.srd_reference import load_srd_reference_index

    spell = load_srd_reference_index().entries["guiding_bolt"]
    if timing is None:
        monkeypatch.delitem(spell, "casting_time")
    else:
        monkeypatch.setitem(spell, "casting_time", timing)
    sheet = _caster(temporaryEffects=[dict(RUNNING, name=spell["name"])],
                    casting={"spells": {"level1": [spell["name"]]}})
    assert _settled_cast(sheet, spell["name"], True, kind="player") == (
        None, [("spellSlot", "level1", -1)] if pays else [])


@pytest.mark.parametrize("level,slots", [(9, 1), (10, 2)])
def test_entering_the_open_circle_does_not_cast_it_again(marking, level, slots):
    name = "Teleportation Circle"
    marking.start(level=level, spellcasting={**marking.sheet()["spellcasting"], "spells": {"level5": [name]},
                                            "spellSlots": {"level5": {"current": slots, "max": slots}}})
    portal = {"op": "add", "owner": "Mira", "effect": {
        "name": name, "description": "The portal is open.", "roundsRemaining": 1}}
    finish = {"ability": name, "targetId": "p", **_slot_of(5), "effects": [portal]}
    assert marking.turn("Finish drawing the circle.", finish) == "turn played"
    assert marking.sheet()["spellcasting"]["spellSlots"]["level5"]["current"] == slots - 1
    effect, = marking.sheet()["temporaryEffects"]
    assert effect["name"] == name and effect["roundsRemaining"] == 1
    step = {"action": "adjudicated", "ability": name, "targetId": "p"}
    result = marking.turn("Step through.", step, step)
    assert marking.corrections == [None]
    assert result == "turn played"
    assert marking.sheet()["spellcasting"]["spellSlots"]["level5"]["current"] == slots - 1


def test_instantaneous_recast_beside_a_planner_rider_keeps_the_old_gap():
    """The delayed acid can still mask a fresh cast if payment is omitted."""
    from core.combat.listed_casts import settle_cast

    encounter, sheets = world()
    sheets["Mira"]["spellcasting"].update(spells={"level2": ["Acid Arrow"]},
                                         spellSlots={"level2": {"current": 1, "max": 2}})
    intent = {"actorId": "p", "action": "cast", "ability": "Acid Arrow", "targetId": "g"}
    plain = dict(intent)
    assert settle_cast(encounter, sheets, plain, human=True) is None
    assert plain["resources"] == _slot_of(2)["resources"]
    _mark("Mira", "Acid Arrow")(encounter, sheets)
    assert settle_cast(encounter, sheets, intent, human=True) is None
    assert not intent.get("resources")


@pytest.mark.parametrize("slots", [1, 2])
@pytest.mark.parametrize("name,level,die,faces,damage", [
    ("Freezing Sphere", 6, "10d6", "3 4 3 4 3 4 3 4 3 4", 35),
    ("Find Familiar", 1, None, None, 0),
    ("Acid Arrow", 2, "2d4", "2 3", 5),
])
def test_using_an_instantaneous_spells_stored_effect_spends_no_second_slot(marking, slots, name, level, die, faces, damage):
    row = "level%d" % level
    marking.start(level=11, hp=400, spellcasting={**marking.sheet()["spellcasting"], "spells": {row: [name]},
                                                 "spellSlots": {row: {"current": slots, "max": 2}}})
    acid = name == "Acid Arrow"
    where = {"combatantId": "g0"} if acid else {"owner": "Mira"}

    def effects():
        if acid:
            return json.loads(marking.files[0][1])["creatures"][1].get("activeEffects") or []
        return marking.sheet().get("temporaryEffects") or []

    def ask(phase, dice):
        return {"ability": name, "requiresPlayerInput": {
            "kind": "roll", "phase": phase, "die": dice, "spellName": name, "prompt": "Roll."}}

    plan = {"ability": name, **_slot_of(level), "effects": [
        {"op": "add", **where, "effect": {"name": name, "description": "It remains."}}]}
    if acid:
        marking.turn("Cast.", ask("spell_attack", "1d20"))
        marking.turn("17", ask("initial_damage", "4d4"))
        played = marking.turn("1 2 3 4", {**plan, "targets": [{"combatantId": "g0", "hpDelta": -10}]})
    else:
        played = marking.turn("Cast.", plan)
    assert played == "turn played" and hit_points(marking) == [390 if acid else 400]
    assert marking.sheet()["spellcasting"]["spellSlots"][row]["current"] == slots - 1
    effect, = effects()
    use = {"action": "adjudicated", "ability": name}
    remove = {"op": "remove", **where, "effectId": effect["effectId"]}
    if die:
        marking.turn("Resolve it.", {**use, **ask("later_damage" if acid else "damage", die)})
        use["targets"] = [{"combatantId": "g0", "hpDelta": -damage}]
    assert marking.turn(faces or "Dismiss the owl.", {**use, "effects": [remove]}) == "turn played"
    assert not effects() and hit_points(marking) == [(390 if acid else 400) - damage]
    assert marking.sheet()["spellcasting"]["spellSlots"][row]["current"] == slots - 1


def _cleric_slots(table, spell, second=2, third=None):
    slots = {"level2": {"current": second, "max": 2}}
    if third is not None:
        slots["level3"] = {"current": third, "max": 2}
    table.start(foes=("Fenn", "Brak"), hp=400, level=3 if third is None else 5, **{"class": "Cleric"},
                spellcasting={**table.sheet()["spellcasting"], "spells": {"level2": [spell]}, "spellSlots": slots})

    def left(level=2):
        return table.sheet()["spellcasting"]["spellSlots"]["level%d" % level]["current"]

    return left


@pytest.mark.parametrize("opening,swing,counts", [
    (True, False, [2, 1, 1]), (False, True, [2, 2, 1]), (True, True, [2, 1, 0]), (False, False, [2, 2, 2]),
])
def test_standing_weapon_keeps_the_plans_cost(marking, opening, swing, counts):
    spell = "Spiritual Weapon"
    left = _cleric_slots(marking, spell)
    actual = [left()]
    for target, paid, effect in (("g0", opening, _concentrates(spell)), ("g1", swing, {})):
        marking.turn("Strike.", {"ability": spell, "targetId": target, **effect, **(_slot_of(2) if paid else {})})
        assert marking.turn("2") == "turn played"
        actual.append(left())
    assert actual == counts


@pytest.mark.parametrize("slots", [1, 2])
def test_standing_weapon_reopened_without_concentration(marking, slots):
    spell = "Spiritual Weapon"
    left = _cleric_slots(marking, spell, slots)
    marking.turn("Cast.", {"ability": spell, **_slot_of(2)})
    assert marking.turn("2") == "turn played" and left() == slots - 1
    assert not marking.sheet().get("concentration")
    assert "paidCasts" not in json.loads(marking.files[0][1])["combatState"]
    marking.turn("Swing.", {"ability": spell})
    assert marking.turn("2") == "turn played" and left() == slots - 1


def test_standing_hold_person_keeps_the_plans_cost(marking):
    spell = "Hold Person"
    left = _cleric_slots(marking, spell)
    for target in ("g0", "g1"):
        plan = {"ability": spell, "targetId": target, **_concentrates(spell)}
        plan["effects"][0]["combatantId"] = target
        assert marking.turn("Hold.", plan) == "turn played" and left() == 2
    first, other = json.loads(marking.files[0][1])["creatures"][1:]
    assert not first.get("activeEffects") and other["activeEffects"]


@pytest.mark.parametrize("third", [2, 0, None])
def test_standing_weapon_explicit_recast_still_pays_or_is_refused(marking, third):
    spell = "Spiritual Weapon"
    left = _cleric_slots(marking, spell, second=1, third=third)
    opening = _concentrates(spell) if third is not None else {}
    marking.turn("Cast.", {"ability": spell, **_slot_of(2), **opening})
    assert marking.turn("2") == "turn played" and left() == 0
    if third is None:
        for _ in range(11):
            marking.turn("Strike.", STAB)
            marking.turn("17")
            assert marking.turn("3") == "turn played"
        assert json.loads(marking.files[0][1])["combatState"]["round"] == 13
    level = 2 if third is None else 3
    plan = {"ability": spell, "slotLevel": level, "targetId": "g1", **_slot_of(level), **_concentrates(spell)}
    plan["effects"][0]["combatantId"] = "g1"
    marking.turn("Cast anew.", plan, plan)
    if third:
        assert marking.turn("2") == "turn played" and left(3) == 1 and left() == 0
        assert marking.sheet()["concentration"]["targets"] == ["Brak"]
    else:
        assert "overspend rejected" in json.dumps(marking.corrections)
        assert marking.events is None and left(level) == 0 and hit_points(marking)[1] == 400


def test_the_concentration_that_the_plan_puts_on_the_target_stays_beside_the_recorded_effect(marking):
    name, both = "Conjure Fey", (["frightened", "held"], "Conjure Fey")
    opening = {**_slot_of(6), **_concentrates(name)}
    # The later attack is free; what it leaves takes the place of the older fright, never of the concentration.
    assert _rounds(marking, name, 6, opening, {}) == [(1, *both), (1, *both)]
    marking.turn("I wait.", {"action": "dodge", "ability": None, "targetId": None})
    foe = json.loads(marking.files[0][1])["creatures"][1]
    assert [bool(e.get("concentration")) for e in foe["activeEffects"]] == [True]  # the fright ended with its round
    # The other order, and a plan that puts none there.
    assert _rounds(marking, name, 6, _slot_of(6), {**_slot_of(6), **_concentrates(name)}) == [(1, ["frightened"], None), (2, *both)]
    # A second concentration ends the first everywhere.
    sheet = marking.sheet()["spellcasting"]
    marking.start(hp=400, spellcasting={**sheet, "spells": {"level6": [name], "level1": ["Hex"]},
                                        "spellSlots": {"level1": {"current": 1, "max": 1}, "level6": {"current": 1, "max": 1}}})
    marking.turn("I cast it.", {"ability": name, **opening})
    marking.turn("17")
    marking.turn("")
    marking.turn("I hex him.", {"ability": "Hex", **_slot_of(1), **_concentrates("Hex")})
    foe = json.loads(marking.files[0][1])["creatures"][1]
    assert [e["name"] for e in foe["activeEffects"] if e.get("concentration")] == ["Hex"] == [marking.sheet()["concentration"]["name"]]


def _one_effect(name, **fields):
    """The planner's usual form: one effect that holds the condition and the concentration together."""
    return {"op": "add", "combatantId": "g0", "effect": {
        "name": name, "description": "Frightened of the fey spirit.", "conditions": ["frightened"], "concentration": True,
        "modifiers": [{"stat": "speed", "value": -10}], "roundsRemaining": 100, "tickTrigger": "end_of_round",
        "incapacitates": True}, **fields}


def _alone(foe, name):
    """The one concentration on the foe, which does nothing of itself."""
    held = [e for e in foe["activeEffects"] if e.get("concentration")]
    assert not any(e.get("incapacitates") for e in held)
    return [(e["name"], e["description"], e["conditions"], e["modifiers"]) for e in held] == [(name, name, [], [])]


@pytest.mark.parametrize("face", ["17", "2"])
@pytest.mark.parametrize("op", [
    _one_effect("Conjure Fey"), _one_effect("Frightened"), _one_effect("Conjure Fey", applyOn="hit"),
    _one_effect("Conjure Fey", applyOn="always")])
def test_of_a_condition_with_concentration_only_the_concentration_stays_beside_the_record(marking, op, face):
    marking.start(hp=400, spellcasting={**marking.sheet()["spellcasting"], "spells": {"level6": ["Conjure Fey"]},
                                        "spellSlots": {"level6": {"current": 1, "max": 1}}})
    marking.turn("I cast it.", {"ability": "Conjure Fey", **_slot_of(6), "effects": [op]})
    marking.turn(face)
    if face == "17":
        marking.turn("")
    foe = json.loads(marking.files[0][1])["creatures"][1]
    assert _alone(foe, "Conjure Fey") and marking.sheet()["concentration"]["name"] == "Conjure Fey"
    assert [e["conditions"] for e in foe["activeEffects"] if not e.get("concentration")] == ([["frightened"]] if face == "17" else [])
    for _ in range(2):
        marking.turn("I wait.", {"action": "dodge", "ability": None, "targetId": None})
    foe = json.loads(marking.files[0][1])["creatures"][1]
    assert len(foe["activeEffects"]) == 1 and _alone(foe, "Conjure Fey")
    assert not any(marking.corrections)


@pytest.mark.parametrize("apply_on,stays", [({}, True), ({"applyOn": "always"}, True), ({"applyOn": "hit"}, False)])
def test_the_heros_own_plan_still_decides_where_the_spell_has_no_record_of_an_effect(marking, apply_on, stays):
    name = "Spiritual Weapon"
    marking.start(hp=400, spellcasting={**marking.sheet()["spellcasting"], "spells": {"level2": [name]},
                                        "spellSlots": {"level2": {"current": 1, "max": 1}}})
    marking.turn("I cast it.", {"ability": name, **_slot_of(2), "effects": [{**_concentrates(name)["effects"][0], **apply_on}]})
    marking.turn("2")
    foe = json.loads(marking.files[0][1])["creatures"][1]
    assert [e["name"] for e in foe.get("activeEffects") or []] == [name] * stays
    assert bool(marking.sheet().get("concentration")) is stays


def test_two_concentration_effects_of_one_cast_are_one_concentration(marking):
    plan = {**_slot_of(6), "effects": [_one_effect("Frightened"), *_concentrates("Conjure Fey")["effects"]]}
    assert _rounds(marking, "Conjure Fey", 6, plan, {}) == [(1, ["frightened", "held"], "Conjure Fey")] * 2


@pytest.mark.parametrize("face", ["17", "2"])
@pytest.mark.parametrize("name,level", [("Ray of Frost", 0), ("Ray of Sickness", 1)])
def test_a_ray_marked_with_concentration_ends_no_spell_that_runs(marking, name, level, face):
    spells = {"level1": ["Hex"] + [name] * level, "cantrips": [name] * (not level)}
    marking.start(hp=400, spellcasting={**marking.sheet()["spellcasting"], "spells": spells,
                                        "spellSlots": {"level1": {"current": 3, "max": 3}}})
    marking.turn("I hex him.", {"ability": "Hex", **_slot_of(1), **_concentrates("Hex")})
    marking.turn("I cast the ray.", {"ability": name, "effects": [_one_effect(name)]})
    marking.turn(face)
    if face == "17":
        marking.turn("")
    foe = json.loads(marking.files[0][1])["creatures"][1]
    assert [e["name"] for e in foe["activeEffects"] if e.get("concentration")] == ["Hex"] == [marking.sheet()["concentration"]["name"]]
    assert len(foe["activeEffects"]) == (2 if face == "17" else 1)


def test_another_spells_concentration_beside_the_ray_stays_whole():
    from core.combat import resolver

    encounter, sheets = world()
    hexed = {"op": "add", "combatantId": "g", "effect": {"name": "Hex", "description": "Cursed.", "concentration": True,
                                                          "damageRider": {"die": "1d6", "damageType": "necrotic", "on": "attack_hit", "label": "Hex"}}}
    # The other spell needs concentration by the rulebook too.
    wrong = {"op": "add", "combatantId": "g", "effect": {"name": "Fire Bolt", "description": "Singed.", "concentration": True}}
    intent = {"actorId": "p", "action": "cast", "ability": "Ray of Frost", "targetId": "g", "targets": [], "resources": [],
              "effects": [json.loads(json.dumps(hexed)), wrong]}
    for _ in range(2):  # the phase may be opened anew
        assert resolver.player_spell_attack_entry(encounter, sheets, intent) is not None
        assert intent["effects"][0] == hexed and [op["effect"]["name"] for op in intent["effects"]] == ["Hex", "Ray of Frost"]


def test_every_recorded_effect_of_a_hit_is_told_apart_from_a_spell_that_runs():
    from core.ai import srd_spell_attacks as records
    from core.effects.lifecycle import _same_live_name

    for record in records.load_spell_attacks()["attacks"].values():
        name, leaves = record["name"], bool(record.get("onHit"))
        assert records.left_by_a_hit({"name": name}) is leaves and not records.left_by_a_hit({"name": name, "concentration": True})
        left, runs = {"name": name, "authoredBy": "engine"}, {"name": name, "authoredBy": "engine", "concentration": True}
        assert _same_live_name(left, dict(left)) and _same_live_name(runs, dict(runs))
        assert _same_live_name(left, runs) is _same_live_name(runs, left) is (not leaves)
    assert not records.left_by_a_hit(None) and not records.left_by_a_hit({"name": "Salt Lance"})


@pytest.mark.parametrize("mark,free", [({}, False), ({"concentration": True}, True)])
def test_a_companions_later_attack_is_free_by_concentration_and_not_by_what_a_hit_left(tmp_path, monkeypatch, mark, free):
    left = {**RUNNING, "name": "Conjure Fey", "source": "Orrin Vashti", "sourceCombatantId": "o", **mark}
    change = _listed(level2=(), level1=("Conjure Fey",), abilities={"wisdom": 16}, more=lambda encounter, sheet: encounter["creatures"][1].update(
        activeEffects=[left]))
    told, event, _facts = _own_row_turn(tmp_path, monkeypatch, [{"action": "cast", "ability": "Conjure Fey"}], rows=HOOK, change=change)
    assert (told == [None]) is free and event["resources"] == []


@pytest.mark.parametrize("name", ["Conjure Fey", "Spiritual Weapon", "Flame Blade"])
def test_a_companions_later_attack_is_free_by_the_concentration_on_the_sheet(tmp_path, monkeypatch, name):
    """The first target fell: only the caster's own record tells that the spell runs."""
    record = {"name": name, "group": "E-R1", "targets": ["Somebody else"], "expiration": None}
    change = _listed(level2=(), level1=(name,), abilities={"wisdom": 16}, concentration=record)
    told, event, _facts = _own_row_turn(tmp_path, monkeypatch, [{"action": "cast", "ability": name}], rows=HOOK, change=change)
    assert (told, event["resources"], event["outcome"]["hit"]) == ([None], [], True)


@pytest.mark.parametrize("face", [15, 2])
@pytest.mark.parametrize("apply_on", [{}, {"applyOn": "always"}, {"applyOn": "hit"}])
@pytest.mark.parametrize("one,called", [(False, None), (True, None), (True, "Frightened")])
@pytest.mark.parametrize("name,level", [("Spiritual Weapon", 2), ("Arcane Sword", 7), ("Conjure Fey", 6), ("Flame Blade", 2)])
def test_a_companion_keeps_the_concentration_when_the_opening_attack_misses(
        tmp_path, monkeypatch, name, level, one, called, apply_on, face):
    op = _one_effect(called or name) if one else _concentrates(name)["effects"][0]

    def slot(_encounter, sheet):
        sheet["spellcasting"]["spellSlots"]["level%d" % level] = {"current": 2, "max": 2}

    # What else the plan puts on the target still needs the hit.
    plan = {"action": "cast", "ability": name, "resources": _paid(level), "effects": [{**op, **apply_on}, GLOW]}
    told, event, _facts = _own_row_turn(tmp_path, monkeypatch, [plan], face, rows=HOOK, change=_listed(
        level2=(), level1=(name,), abilities={"wisdom": 16}, more=slot))
    foe = next(row for row in json.loads((tmp_path / "fight.json").read_text())["creatures"] if row["combatantId"] == "g0")
    hit, recorded = face == 15, name == "Conjure Fey"
    assert (told, event["outcome"]["hit"]) == ([None], hit)
    assert [(row["name"], row["after"]) for row in event["resources"]] == [("level%d" % level, 1)]
    held = [e for e in foe["activeEffects"] if e.get("concentration")]
    if hit and not recorded:  # as before: the plan's own effect
        assert [(e["name"], e["conditions"]) for e in held] == [(called or name, ["frightened"] if one else [])]
    elif one or not hit:
        assert _alone(foe, name)
    # Where the spell has a record of what it leaves, that comes with the hit in place of GLOW.
    assert [e["name"] for e in foe["activeEffects"] if not e.get("concentration")] == ([name if recorded else "Salt Glow"] if hit else [])
    assert json.loads((tmp_path / "Orrin Vashti.json").read_text())["concentration"]["name"] == (called or name if hit and not recorded else name)


def test_a_concentration_on_a_spell_that_does_not_last_still_needs_the_hit(tmp_path, monkeypatch):
    mark = {**GLOW, "effect": {**GLOW["effect"], "concentration": True}}
    _told, event, _facts = _own_row_turn(
        tmp_path, monkeypatch, [{"action": "cast", "ability": "Guiding Bolt", "effects": [mark]}], 2, rows=HOOK, change=_listed())
    assert (event["outcome"]["hit"], event.get("effects") or []) == (False, [])


SPLIT = [{"combatantId": "g", "hpDelta": -4}, {"combatantId": "g2", "hpDelta": 0}]


@pytest.mark.parametrize("change,lands", [
    ({"targets": [{"combatantId": "g", "hpDelta": -7}]}, True),
    ({"targets": [{"combatantId": "g", "hpDelta": -5.0}]}, True),
    ({"targets": [{"combatantId": "g", "hpDelta": 0}]}, False),
    ({"targets": SPLIT}, True),
    ({"targets": SPLIT, "on": {"combatantId": "g2"}}, False),
    ({"targets": [{"combatantId": "g", "hpDelta": -7}], "on": {"owner": "Mira"}}, True),
    ({"targets": [{"combatantId": "g", "hpDelta": 0}], "on": {"owner": "Mira"}}, False),
    ({"targets": [{"combatantId": "g", "hpDelta": -4}, {"combatantId": "p", "hpDelta": 0}], "on": {"owner": "Mira"}}, False),
    ({"targets": [{"combatantId": "g", "hpDelta": 0}, {"combatantId": "p", "hpDelta": -1}], "on": {"owner": "Mira"}}, True),
    ({"action": "ability", "ability": "Salt Lance", "targets": [{"combatantId": "g", "hpDelta": -7}]}, True),
    # Nothing states whether it hit: sent back as before.
    ({"targets": SPLIT, "on": {"owner": "Mira"}}, None),
    ({"targets": []}, None),
    ({"targets": [{"combatantId": "g"}]}, None),
    ({"targets": [{"combatantId": "g", "hpDelta": 3}]}, None),
    ({"targets": [{"combatantId": "g", "hpDelta": -7}], "save": {"ability": "dexterity", "dc": 13}}, None),
])
def test_an_effect_on_a_hit_reads_the_outcome_that_the_plan_states(change, lands):
    encounter, characters = world()
    encounter["creatures"].append(dict(encounter["creatures"][1], combatantId="g2", name="Brakk"))
    change = dict(change)
    op = {"op": "add", "applyOn": "hit", **change.pop("on", {"combatantId": "g"}),
          "effect": {"name": "Salt Sting", "description": "The salt burns.", "roundsRemaining": 1, "tickTrigger": "end_of_round"}}
    intent = {"actorId": "p", "action": "cast", "ability": "Salt Lance", "resources": [], "effects": [op], **change}
    result = r.resolve_adjudicated(encounter, characters, intent, r.DeterministicRollSource({"d20": [10, 10]}), "E-R1-turn-A1")
    assert any("applyOn 'hit' is only for" in text for text in result["violations"]) == (lands is None)
    assert [row["effect"]["name"] for row in result["event"]["effects"]] == (["Salt Sting"] if lands else [])
    if lands:
        from core.combat.events import validate_event

        assert not result["violations"] and not validate_event(result["event"])


@pytest.mark.parametrize("kind", ["npc", "enemy"])
@pytest.mark.parametrize("number,held", [(-7, ["Salt Glow"]), (0, [])])
def test_a_plan_with_a_number_and_an_effect_on_a_hit_is_not_sent_back(tmp_path, monkeypatch, kind, number, held):
    target = "g0" if kind == "npc" else "p"
    glow = dict(GLOW, applyOn="hit")
    if kind == "enemy":
        glow = {**{key: value for key, value in glow.items() if key != "combatantId"}, "owner": "Mira"}
    plan = {"action": "cast", "ability": "Ice Knife", "effects": [glow], "targets": [{"combatantId": target, "hpDelta": number}]}
    told, event, _facts = _own_row_turn(tmp_path, monkeypatch, [plan], kind=kind, rows=HOOK, change=_listed())
    assert told == [None] and [op["effect"]["name"] for op in event["effects"]] == held


@pytest.mark.parametrize("face,stated,held", [(15, -6, 1), (15, 0, 1), (2, -6, 0), (2, 0, 0)])
def test_the_dice_of_a_weapon_come_before_the_number_that_the_plan_states(face, stated, held):
    encounter, characters = world()
    characters["Mira"]["attacksAndSpellcasting"] = [{"name": "Billhook", "type": "melee", "damageDice": "1d10", "damageBonus": 3,
                                                     "attackBonus": 5, "damageType": "slashing"}]
    op = {"op": "add", "applyOn": "hit", "combatantId": "g",
          "effect": {"name": "Snagged", "description": "The hook holds.", "roundsRemaining": 1, "tickTrigger": "end_of_round"}}
    intent = {"mode": "adjudicated", "action": "attack", "actorId": "p", "targetId": "g", "ability": "Billhook", "effects": [op],
              "abilityRow": {"family": "attacksAndSpellcasting", "index": 0, "combatantId": "p"},
              "targets": [{"combatantId": "g", "hpDelta": stated}],
              "answeredRolls": [{"purpose": "attack", "terms": [[1, 20]], "faces": [[face]]}]}
    result = r.resolve_adjudicated(encounter, characters, intent, r.DeterministicRollSource({"d10": [3]}), "E-R1-turn-A1")
    assert not result["violations"] and result["event"]["outcome"]["hit"] is bool(held)
    assert len(result["event"]["effects"]) == held
