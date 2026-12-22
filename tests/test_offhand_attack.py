"""R3: the Light-weapon Off-hand Attack (SRD 5.2.1 p89 Light, p88 Two-Weapon
Fighting) and Second Wind at full hit points. Offline, typed data only; the
fight windows run in the R3 gate."""
import pytest

from core.combat.bonus_actions import (
    OFF_HAND_ATTACK,
    bonus_action_names,
    bonus_action_problem,
    holds_two_light_melee,
    off_hand_damage_rule,
)
from core.combat.resolver import resolution_from_event


def _weapon(slug, equipped=True, quantity=1):
    return {"item_name": slug.title(), "item_type": "weapon", "catalog_id": "itemdef:srd/%s" % slug,
            "equipped": equipped, "quantity": quantity}


def _fighter(*weapons, hp=12):
    return {"name": "Bram", "class": "Fighter", "level": 1, "hitPoints": hp, "maxHitPoints": 12,
            "equipment": list(weapons)}


def test_off_hand_listed_with_two_light_melee_weapons_in_hand():
    assert bonus_action_names(_fighter(_weapon("shortsword"), _weapon("scimitar"))) == ["Second Wind", OFF_HAND_ATTACK]
    assert bonus_action_names(_fighter(_weapon("shortsword"), _weapon("scimitar", equipped=False))) == ["Second Wind"]
    # A Longsword is not Light; a Light Hand Crossbow is not a melee weapon.
    assert not holds_two_light_melee(_fighter(_weapon("shortsword"), _weapon("longsword")))
    assert not holds_two_light_melee(_fighter(_weapon("shortsword"), _weapon("hand-crossbow")))
    # A stack row is one weapon in hand.
    assert not holds_two_light_melee(_fighter(_weapon("dagger", quantity=2)))
    assert holds_two_light_melee({"equipment": [_weapon("dagger"), _weapon("dagger")]})
    assert not holds_two_light_melee(None)


def test_second_wind_at_full_hit_points_is_refused_with_the_options():
    heal = {"featureName": "Second Wind", "targets": [{"combatantId": "a", "hpDelta": 7, "rolled": 6}]}
    two = _fighter(_weapon("shortsword"), _weapon("scimitar"))
    problem = bonus_action_problem(two, heal)
    assert "full hit points (12 of 12)" in problem and "'Off-hand Attack'" in problem
    # The d10 is never asked for it: refused while the intent still asks.
    assert "full hit points" in bonus_action_problem(two, {"featureName": "Second Wind"}, asking=True)
    alone = bonus_action_problem(_fighter(), heal)
    assert "no other bonus action" in alone
    assert bonus_action_problem(_fighter(hp=5), heal) is None
    assert bonus_action_problem(_fighter(hp=5), {"featureName": "Second Wind"}, asking=True) is None


def test_off_hand_damage_rule():
    style = {"classFeatures": [{"name": "Fighting Style: Two-Weapon Fighting"}]}
    assert off_hand_damage_rule({}, {"ability": "dexterity", "abilityModifier": 3}) == {
        "ability": "dexterity", "abilityModifier": 3, "modifierAdded": False, "removed": 3, "source": "SRD Light"}
    assert off_hand_damage_rule(style, {"ability": "dexterity", "abilityModifier": 3})["removed"] == 0
    # A negative modifier stays on the damage (SRD: "unless that modifier is negative").
    assert off_hand_damage_rule({}, {"ability": "strength", "abilityModifier": -1})["removed"] == 0


def _target(cid, before, after):
    return {"combatantId": cid, "hpBefore": before, "hpAfter": after, "statusAfter": "alive" if after else "dead"}


def test_replay_applies_the_off_hand_after_the_action():
    encounter = {"creatures": [{"combatantId": "b2", "name": "Bandit_2", "type": "enemy", "currentHitPoints": 11}]}
    event = {"eventId": "e1", "actorId": "p", "stateVersion": 1, "intent": {"action": "attack"}, "rolls": [],
             "resources": [], "outcome": {"kind": "attack", "targets": [_target("b2", 11, 11)]},
             "bonusAction": {"featureName": OFF_HAND_ATTACK, "order": "afterAction",
                             "outcome": {"targets": [_target("b2", 11, 5)]}, "resources": []}}
    assert resolution_from_event(encounter, {}, event)["creatureDeltas"]["b2"]["currentHitPoints"] == 5
    # R2's bonus actions (no order) still come first.
    event["bonusAction"].pop("order")
    assert resolution_from_event(encounter, {}, event)["creatureDeltas"]["b2"]["currentHitPoints"] == 11


def _rogue_swing():
    sword = dict(_weapon("shortsword"), nql_id="item:test:1")
    dagger = dict(_weapon("dagger"), nql_id="item:test:2")
    sheet = _fighter(sword, dagger)
    row = {"name": "Shortsword (Dexterity)", "type": "melee", "damageDice": "1d6",
           "damageType": "piercing", "damageBonus": 3, "attackBonus": 5, "engine": True}
    sheet.update({"class": "Rogue", "classFeatures": [{"name": "Sneak Attack"}],
                  "abilities": {"dexterity": 16}, "attacksAndSpellcasting": [
                      row, dict(row, name="Dagger (Dexterity)", damageDice="1d4")]})
    encounter = {"creatures": [
        {"combatantId": "a", "name": "Bram", "type": "player", "currentHitPoints": 12, "faction": "party"},
        {"combatantId": "b", "name": "Bandit", "type": "enemy", "armorClass": 12,
         "currentHitPoints": 30, "maxHitPoints": 30, "faction": "hostile"}]}
    intent = {"action": "attack", "actorId": "a", "targetId": "b", "ability": row["name"],
              "abilityRow": {"family": "attacksAndSpellcasting", "index": 0, "combatantId": "a"},
              "attackMode": "advantage"}
    return encounter, {"Bram": sheet}, intent, row


def test_sneak_attack_pending_damage_reload_and_event_replay():
    import json
    from core.combat import resolver
    from core.managers import combat_orchestrator as coordinator

    enc, sheets, intent, row = _rogue_swing()
    phase = resolver.open_player_weapon_attack(enc, sheets, intent, row)
    phase["faces"]["attack"] = [8, 19]
    assert coordinator._finish_weapon_roll(enc, sheets, phase, row, "attack")
    phase = json.loads(json.dumps(phase))
    assert phase["cardShown"] == ("Shortsword hit, 24 vs AC 12, on Bandit. Roll 1d6 for your Shortsword "
                                  "and 1d6 for Sneak Attack, one number for each.")
    assert coordinator._open_phase_roll(phase)["dice"] == [
        {"count": 1, "sides": 6}, {"count": 1, "sides": 6, "name": "Sneak Attack"}]
    assert coordinator._parse_weapon_roll("6 7", phase, row) == "invalid"
    assert coordinator._parse_weapon_roll("6 4", phase, row) == [6, 4]
    phase["faces"]["damage"] = 6
    phase["damageRiders"][0].update(faces=[4], source="player")
    event = resolver.resolve_player_weapon_attack(enc, sheets, intent, phase, "event")["event"]
    assert coordinator._scored_damage_lines([event], enc, sheets) == [
        "Shortsword damage on Bandit: 1d6 = 6, +3 bonus, Sneak Attack 1d6 = 4, total = 13 piercing."]
    for _ in range(2):
        replay = resolution_from_event(enc, sheets, json.loads(json.dumps(event)))
        enc, sheets = resolver.apply_resolution(enc, sheets, replay)
        assert enc["creatures"][1]["currentHitPoints"] == 17
    del phase["damageRiders"]
    assert resolver.resolve_player_weapon_attack(enc, sheets, intent, phase, "old")["event"]["outcome"]["damage"] == 9


def test_sneak_attack_critical_cancellation_and_combined_treatment():
    from core.combat import resolver
    from core.managers import combat_orchestrator as coordinator

    enc, sheets, intent, row = _rogue_swing()
    sheets["Bram"]["condition"] = "poisoned"
    phase = resolver.open_player_weapon_attack(enc, sheets, intent, row)
    assert phase["mode"] == "normal"
    phase["faces"]["attack"] = [19]
    coordinator._finish_weapon_roll(enc, sheets, phase, row, "attack")
    assert "damageRiders" not in phase
    del sheets["Bram"]["condition"]
    phase = resolver.open_player_weapon_attack(enc, sheets, intent, row)
    phase["faces"]["attack"] = [20, 3]
    coordinator._finish_weapon_roll(enc, sheets, phase, row, "attack")
    assert phase["dice"] == "2d6+2d6"
    assert coordinator._parse_weapon_roll("2 4 1 2", phase, row) == [2, 4, [1, 2]]
    phase["faces"].update(damage=6, damageFaces=[2, 4])
    phase["damageRiders"][0].update(faces=[1, 2], source="game")
    for trait, dealt in (("damageResistances", 6), ("damageImmunities", 0)):
        sheets["Bandit"] = {trait: ["piercing"]}
        result = resolver.resolve_player_weapon_attack(enc, sheets, intent, phase, "critical")
        assert result["event"]["outcome"]["damage"] == dealt
        assert result["event"]["outcome"]["sneakAttack"]["rawDamage"] == 12


def test_sneak_attack_once_between_action_and_off_hand():
    from core.combat import pipeline, resolver

    enc, sheets, intent, row = _rogue_swing()
    enc["creatures"][1]["conditions"] = ["prone"]
    bonus = dict(intent, ability="Dagger (Dexterity)", abilityRow=dict(intent["abilityRow"], index=1))
    for first in (19, 1):
        rolls = resolver.DeterministicRollSource({"d20": [first, first, 8, 19], "d6": [6, 4], "d4": [3]})
        event = resolver.resolve_intent(enc, sheets, intent, rolls, "turn")["event"]
        used = "sneakAttack" in event["outcome"]
        assert used == (first == 19)
        off, _, _ = pipeline._resolve_off_hand(enc, sheets, enc["creatures"][0], "actor_agent",
                                               bonus, "turn", rolls, None, sneak_used=used)
        assert ("sneakAttack" in off["outcome"]) != used
        assert off["outcome"]["damage"] == (3 if used else 9)


def test_adjudicated_sneak_attack_keeps_verified_faces_and_ignores_inflated_sum():
    from core.combat import resolver
    from core.managers import combat_orchestrator as coordinator

    enc, sheets, intent, row = _rogue_swing()
    request = {"kind": "roll", "phase": "damage", "die": "1d6", "prompt": "Roll."}
    intent.update(mode="adjudicated", targets=[{"combatantId": "b", "hpDelta": -23}],
                  answeredRolls=[{"purpose": "attack", "terms": [[2, 20]], "faces": [[8, 19]], "source": "player"}])
    question = dict(intent, requiresPlayerInput=request)
    proof = coordinator._weapon_question(enc, sheets, question)
    offer = coordinator._rider_offer(enc, sheets, {}, {"intents": [question]}, "a", request, proof)
    intent["riderRolls"] = [dict(offer["riders"][0], faces=[4], source="player")]
    intent["answeredRolls"].append({"purpose": "damage", "terms": [[1, 6]], "faces": [[6]], "source": "player"})
    result = resolver.resolve_adjudicated(enc, sheets, intent, resolver.DeterministicRollSource({}), "turn")
    assert not result["violations"]
    assert result["event"]["outcome"]["targets"][0]["hpAfter"] == 17
    assert len(coordinator._scored_damage_lines([result["event"]], enc, sheets)) == 1


def test_sneak_attack_fallback_keeps_both_terms_for_the_same_swing():
    from core.combat import resolver
    from core.managers import combat_orchestrator as coordinator, combat_transaction

    enc, sheets, intent, row = _rogue_swing()
    phase = resolver.open_player_weapon_attack(enc, sheets, intent, row)
    phase["faces"]["attack"] = [8, 19]
    coordinator._finish_weapon_roll(enc, sheets, phase, row, "attack")
    phase["faces"]["damage"] = 6
    phase["damageRiders"][0].update(faces=[4], source="player")
    coordinator._finish_weapon_roll(enc, sheets, phase, row, "damage")
    exchanges = [{"requestedPhase": "damage", "dmRequest": "Roll."}, {"playerInput": "6 4"}]
    combat_transaction._keep_code_weapon_damage(exchanges, phase)
    pending = {"actorIds": ["a"], "playerExchanges": exchanges}
    intent.update(mode="adjudicated", targets=[{"combatantId": "b", "hpDelta": -13}])
    assert coordinator._has_code_weapon_damage(pending, intent, sheets["Bram"])
    assert not coordinator._has_code_weapon_damage(pending, dict(intent, targetId="other"), sheets["Bram"])
    coordinator._attach_answered_rolls({"intents": [intent]}, enc, pending)
    result = resolver.resolve_adjudicated(enc, sheets, intent, resolver.DeterministicRollSource({}), "turn")
    assert result["event"]["outcome"]["targets"][0]["hpAfter"] == 17


def test_sneak_attack_one_concentration_save_unless_lethal():
    from core.combat import resolver

    for hp in (30, 13):
        enc, sheets, intent, row = _rogue_swing()
        enc["creatures"][1].update(type="npc", currentHitPoints=hp, conditions=["prone"])
        sheets["Bandit"] = {"name": "Bandit", "hitPoints": hp, "maxHitPoints": 30, "armorClass": 12,
                            "concentration": {"group": "bandit", "name": "Bless"}}
        rolls = resolver.DeterministicRollSource({"d20": [8, 19], "d6": [6, 4]})
        event = resolver.resolve_intent(enc, sheets, intent, rolls, "turn")["event"]
        assert event["outcome"]["targets"][0]["hpAfter"] == hp - 13
        assert len(event.get("engineChecks", [])) == (1 if hp == 30 else 0)
        if hp == 13:
            assert event["concentrationEnded"]


def test_sneak_attack_automatic_critical_next_turn_and_fallback(monkeypatch):
    from core.combat import resolver
    from core.nql import attacks

    enc, sheets, intent, row = _rogue_swing()
    enc["creatures"][1]["conditions"] = ["prone"]
    sheets["Bram"]["level"] = 20
    sheets["Bandit"] = {"damageResistances": ["piercing"]}
    for turn in (1, 2):
        if turn == 2:
            # Same treatment and spend when the throwaway NQL treatment fails.
            monkeypatch.setattr(attacks, "treat", lambda **kwargs: attacks.Treatment(False))
        rolls = resolver.DeterministicRollSource({"d20": [8, 20], "d6": [3, 3] + [1] * 20})
        outcome = resolver.resolve_intent(enc, sheets, intent, rolls, str(turn))["event"]["outcome"]
        assert outcome["sneakAttack"]["die"] == "20d6"
        assert outcome["damage"] == 14
        assert rolls.remaining("d6") == 0


def test_adjudicated_sneak_attack_uses_the_attack_ask_not_a_later_mode():
    from core.managers import combat_orchestrator as coordinator

    enc, sheets, intent, row = _rogue_swing()
    request = {"kind": "roll", "phase": "damage", "die": "1d6", "prompt": "Roll."}
    for initial, later in (("advantage", "disadvantage"), ("disadvantage", "advantage")):
        intent.update(mode="adjudicated", attackMode=initial)
        ask = {"kind": "roll", "phase": "attack", "die": "2d20"}
        bound = coordinator._weapon_question(enc, sheets, dict(intent, requiresPlayerInput=ask))
        pending = {"playerExchanges": [
            {"dmRequest": "Roll.", "requestedRoll": "2d20", "requestedPhase": "attack", "weaponRoll": bound},
            {"rolledBy": "game", "rolledFaces": [[17, 19]]}]}
        batch = {"intents": [dict(intent, requiresPlayerInput=request, attackMode=later)]}
        coordinator._attach_answered_rolls(batch, enc, pending)
        proof = coordinator._weapon_question(enc, sheets, batch["intents"][0])
        offer = coordinator._rider_offer(enc, sheets, pending, batch, "a", request, proof)
        assert bool(offer) == (initial == "advantage")


@pytest.mark.parametrize("omit", [False, True])
def test_thrown_dagger_sneak_ask_and_hp_use_scored_dice(tmp_path, monkeypatch, omit):
    import json
    from core.combat import resolver
    from core.managers import combat_orchestrator as coordinator, combat_transaction

    monkeypatch.chdir(tmp_path)
    enc, sheets, intent, _ = _rogue_swing()
    enc["creatures"][1].update(currentHitPoints=40, maxHitPoints=40)
    dagger = sheets["Bram"]["attacksAndSpellcasting"][1]
    dagger.update(name="Dagger (thrown, Dexterity)", thrown=True, type="ranged")
    intent.update(mode="adjudicated", ability=dagger["name"], targets=[{"combatantId": "b"}])
    intent["abilityRow"]["index"] = 1
    if omit:
        intent.pop("abilityRow")
    path = tmp_path / "encounter.json"

    for d20, proposed, expected, weapon, extra, hp in (
        (20, "1d4", "2d4", [3, 2], [4, 5], 23),
        (20, "2d8", "2d4", [3, 2], [4, 5], 23),
        (19, "2d6", "1d4", [3], [4], 30),
        (19, "1d4", "1d4", [3], [4], 30),
    ):
        request = {"kind": "roll", "phase": "damage", "die": proposed, "prompt": "Roll " + proposed}
        attack = {"purpose": "attack", "terms": [[2, 20]], "faces": [[8, d20]], "source": "player"}
        batch = {"intents": [dict(intent, requiresPlayerInput=request, answeredRolls=[attack])]}
        request["weaponName"] = "Dagger"
        coordinator._bind_weapon_rows(batch, enc, sheets, set())
        question = batch["intents"][0]
        proof = coordinator._weapon_question(enc, sheets, question)
        ask = question["requiresPlayerInput"]
        offer = coordinator._rider_offer(enc, sheets, {}, batch, "a", ask, proof)
        assert coordinator._typed_roll(ask) == expected
        if proposed != expected:
            assert "prompt" not in ask
        else:
            assert ask == request
        for source in ("player", "game"):
            enc["combatState"] = {"pendingTurn": {"turnId": "turn", "stage": "intent_pending",
                                                  "playerExchanges": [{"playerInput": "Attack"}]}}
            path.write_text(json.dumps(enc))
            combat_transaction.record_pending_player_request(
                str(path), "turn", coordinator._request_text(ask), requested_phase="damage",
                requested_die=coordinator._authoritative_requested_die(ask),
                requested_roll=coordinator._typed_roll(ask), rider_offer=offer, weapon_roll=proof)
            pending = json.loads(path.read_text())["combatState"]["pendingTurn"]
            card = coordinator.open_roll_request(pending)
            assert card["dice"] == [{"count": len(weapon), "sides": 4},
                                    {"count": len(extra), "sides": 6, "name": "Sneak Attack"}]
            terms = iter([[weapon], [extra]])
            monkeypatch.setattr(coordinator, "_roll_terms", lambda dice: next(terms))
            line = "roll" if source == "game" else " ".join(map(str, weapon + extra))
            assert coordinator._answer_rider_offer(str(path), enc, pending, line)
            pending = json.loads(path.read_text())["combatState"]["pendingTurn"]
            for delta in (-1, -23, 0):
                ruled = dict(intent, targets=[{"combatantId": "b", "hpDelta": delta}])
                coordinator._attach_answered_rolls({"intents": [ruled]}, enc, pending)
                result = resolver.resolve_adjudicated(enc, sheets, ruled, resolver.DeterministicRollSource({}), "turn")
                assert not result["violations"]
                outcome = result["event"]["outcome"]
                assert outcome["targets"][0]["hpAfter"] == hp
                assert sum(r.get("damageRider") == "Sneak Attack" for r in result["event"]["rolls"]) == 1
                assert outcome["sneakAttack"]["weapon"] == {"die": expected, "value": sum(weapon)}


def test_adjudicated_weapon_without_roll_source_requests_only_missing_faces():
    from core.combat import resolver

    enc, sheets, intent, row = _rogue_swing()
    intent.update(mode="adjudicated", attackMode="normal", targets=[{"combatantId": "b", "hpDelta": -23}])
    for attack in ([], [{"purpose": "attack", "terms": [[1, 20]], "faces": [[19]]}]):
        intent["answeredRolls"] = attack
        absent = resolver.resolve_adjudicated(enc, sheets, intent, None, "turn")
        empty = resolver.resolve_adjudicated(enc, sheets, intent, resolver.DeterministicRollSource({}), "turn")
        assert absent["weaponRequest"] == empty["weaponRequest"]
        assert absent["weaponRequest"]["request"] == dict(kind="roll", phase="damage", die="1d6",
                                                          weaponName=row["name"])
        assert absent["violations"] and not any(absent[k] for k in ("charDeltas", "creatureDeltas", "effectOps"))
        intent["answeredRolls"] = attack + [{"purpose": "damage", "terms": [[1, 6]], "faces": [[4]]}]
        scored = resolver.resolve_adjudicated(enc, sheets, intent, None, "turn")
        assert not scored["violations"] and scored["event"]["outcome"]["targets"][0]["hpAfter"] == 23


def test_missing_source_for_rider_does_not_reask_verified_weapon_damage():
    from core.combat import resolver

    enc, sheets, intent, _ = _rogue_swing()
    enc["creatures"][1]["activeEffects"] = [dict(authoredBy="engine", sourceCombatantId="a",
                        damageRider=dict(die="1d6", label="Hex", damageType="necrotic"))]
    intent.update(mode="adjudicated", attackMode="normal", targets=[{"combatantId": "b", "hpDelta": -23}],
                  answeredRolls=[{"purpose": "damage", "terms": [[1, 6]], "faces": [[4]]}])
    result = resolver.resolve_adjudicated(enc, sheets, intent, None, "turn")
    assert result["violations"] and not result.get("weaponRequest")
    assert not any(result[k] for k in ("charDeltas", "creatureDeltas", "effectOps"))


def test_unusable_trial_weapon_term_never_charges_the_declared_delta():
    from core.combat import resolver

    enc, sheets, intent, row = _rogue_swing()
    intent.update(mode="adjudicated", answeredRolls=[
        {"purpose": "attack", "terms": [[2, 20]], "faces": [[8, 20]], "source": "player"},
        {"purpose": "damage", "terms": [[1, 4]], "faces": [[3]], "source": "player"}])
    rider = resolver.critical_rider(resolver.sneak_attack_rider(sheets["Bram"], row, "advantage"))
    rider.update(combatantId="b", abilityRow=intent["abilityRow"], rowAtOpen=row)
    intent["riderRolls"] = [dict(rider, faces=[4, 5], source="player")]
    for delta in (-1, -23):
        intent["targets"] = [{"combatantId": "b", "hpDelta": delta}]
        rolls = resolver.DeterministicRollSource({"d6": [3, 2]})
        result = resolver.resolve_adjudicated(enc, sheets, intent, rolls, "turn")
        assert not result["violations"]
        assert result["event"]["outcome"]["targets"][0]["hpAfter"] == 13
        assert rolls.remaining("d6") == 0


def test_adjudicated_sneak_reserves_both_terms_and_treats_the_sum_once():
    from core.combat import resolver
    from core.managers import combat_orchestrator as coordinator

    enc, sheets, intent, _ = _rogue_swing()
    sheets["Bandit"] = {"damageResistances": ["piercing"]}
    intent.update(mode="adjudicated", targets=[{"combatantId": "b", "hpDelta": -23}],
                  answeredRolls=[{"purpose": "attack", "terms": [[2, 20]], "faces": [[8, 19]]}])
    short = resolver.DeterministicRollSource({"d6": [4]})
    result = resolver.resolve_adjudicated(enc, sheets, intent, short, "turn")
    assert short.remaining("d6") == 1 and not result["creatureDeltas"]
    recovery = result["weaponRequest"]
    offer = coordinator._rider_offer(enc, sheets, {}, {"intents": [intent]}, "a",
                                      recovery["request"], recovery["weaponRoll"])
    assert recovery["request"]["die"] == "1d6" and offer["riders"][0]["die"] == "1d6"
    rolls = resolver.DeterministicRollSource({"d6": [4, 5]})
    result = resolver.resolve_adjudicated(enc, sheets, intent, rolls, "turn")
    assert not result["violations"] and rolls.remaining("d6") == 0
    outcome = result["event"]["outcome"]
    assert outcome["sneakAttack"]["rawDamage"] == 12
    assert outcome["targets"][0]["hpAfter"] == 24


@pytest.fixture
def weapon_window(tmp_path, monkeypatch):
    import json
    from copy import deepcopy
    from core.managers import combat_orchestrator as co

    monkeypatch.chdir(tmp_path)
    enc, sheets, swing, _ = _rogue_swing()
    sheets["Bram"]["equipment"].append(dict(item_name="Torch", nql_id="item:seat:4",
                                            catalog_id="itemdef:srd/torch", quantity=2, equipped=False))
    enc.update(encounterId="test", round=1, combatState={"pipelineMode": "agentic"})
    for creature, initiative in zip(enc["creatures"], (17, 8)):
        creature.update(status="alive", initiative=initiative, initiativeTieBreaker=initiative)
    path = tmp_path / "fight.json"
    path.write_text(json.dumps(enc))
    swing.update(mode="adjudicated", attackMode="normal", attacks=1, targets=[], resources=[], effects=[])
    original = deepcopy(sheets)
    calls = []

    def play(line, *drafts):
        calls.clear()

        def scripted(encounter, characters, pending, player_input, **kwargs):
            calls.append((player_input, kwargs["correction"]))
            if len(calls) > len(drafts):
                pytest.fail("Unexpected resend")
            draft = drafts[len(calls) - 1]
            if isinstance(draft, Exception):
                raise draft
            intents = draft if isinstance(draft, list) else [draft, dict(actorId="b", mode="known", action="defend")]
            return {"stateVersion": encounter["combatState"]["revision"], "intents": deepcopy(intents)}

        with pytest.raises(co.CombatTurnPaused) as pause:
            co.execute_agentic_turn(str(path), ["a", "b"], {}, sheets, line, intent_provider=scripted,
                                    narrator=lambda *args: pytest.fail("Unexpected narration"))
        saved = json.loads(path.read_text())
        assert sheets == original and saved["creatures"] == enc["creatures"]
        return pause.value.player_message, saved["combatState"]["pendingTurn"]

    return play, calls, swing


def _torch(prompt="Roll."):
    return dict(actorId="a", mode="adjudicated", action="attack", ability="Improvised torch strike",
                targetId="b", targets=[], resources=[],
                requiresPlayerInput=dict(kind="roll", phase="attack", weaponName="Torch", die="1d20", prompt=prompt))


@pytest.mark.parametrize("case", ["A1", "B1", "B2", "identical", "prompt"])
def test_improvised_refusal_choice_then_reopen(weapon_window, case):
    from core.managers import combat_orchestrator as co

    # Typed portions of tickets 128/129, 134/135 and 144/145, with fixture ids.
    play, calls, swing = weapon_window
    first, second = _torch(), _torch("Again." if case != "identical" else "Roll.")
    if case == "A1":
        second["requiresPlayerInput"] = dict(kind="choice", prompt="Choose.")
    elif case in ("B1", "B2"):
        first["requiresPlayerInput"]["targetRef"] = {"publicObject": "adhesive filament"}
        second["requiresPlayerInput"].update(itemRef="item:seat:4", targetRef={"publicObject": "adhesive filament"})
        if case == "B1":
            first.pop("targets")
            first.pop("resources")
        else:
            second["effects"] = []
    question = "I need one more detail before resolving that action. What do you do?"
    shown, pending = play("Use the torch.", first, second)
    assert len(calls) == 2 and not calls[0][1] and calls[1][1]["details"]["weaponRowAmbiguous"]
    assert shown == question and not co.open_roll_request(pending)
    assert pending["playerExchanges"] == [dict(playerInput="Use the torch.", dmRequest=question,
                                               weaponRowRequiredFor="a")]
    _, resumed = play("Use the sword instead.", swing)
    assert len(calls) == 1 and resumed["turnId"] == pending["turnId"]
    assert resumed["playerExchanges"][0] == pending["playerExchanges"][0]
    assert co.open_roll_request(resumed)["label"] == swing["ability"]


def test_improvised_refusal_cannot_free_a_delta_by_omission(weapon_window):
    play, calls, _ = weapon_window
    question, pending = play("Torch.", _torch(), _torch())
    bare = dict(actorId="a", mode="adjudicated", action="attack", targetId="b",
                targets=[dict(combatantId="b", hpDelta=-23)])
    shown, resumed = play("Same.", bare, bare)
    assert shown == question and len(calls) == 2 and resumed["turnId"] == pending["turnId"]
    assert len(resumed["playerExchanges"]) == 2


@pytest.mark.parametrize("repair", [False, True])
def test_improvised_refusal_allows_legal_weapon(weapon_window, repair):
    from core.managers import combat_orchestrator as co

    play, calls, swing = weapon_window
    _, pending = play("Sword.", *([_torch(), swing] if repair else [swing]))
    assert len(calls) == 1 + repair and co.open_roll_request(pending)["phase"] == "attack"


def test_improvised_refusal_automatic_actor_still_defends_at_three(weapon_window):
    play, calls, swing = weapon_window
    drafts = [[swing, dict(_torch(str(n)), actorId="b", targetId="a")] for n in range(3)]
    _, pending = play("Sword.", *drafts)
    assert len(calls) == 3 and pending["playerExchanges"][0]["requestedPhase"] == "attack"


def test_improvised_refusal_provider_failure_is_not_a_second_refusal(weapon_window):
    from utils.capture import live_provider_call as live

    play, calls, _ = weapon_window
    failure = live.LiveProviderCompletedError("T096", live._synthesized_envelope(
        "timeout", "T096", {"_request_provider": "openai", "model": "stub"}, "trial", 1))
    with pytest.raises(live.LiveProviderCompletedError) as caught:
        play("Torch.", _torch(), failure)
    assert caught.value is failure and len(calls) == 2


@pytest.mark.parametrize("source", ["game", "player"])
def test_improvised_refusal_retains_verified_answer(weapon_window, monkeypatch, source):
    from core.managers import combat_orchestrator as co

    play, calls, _ = weapon_window
    draws = []

    def roll(terms):
        draws.append(terms)
        return [[17]]

    monkeypatch.setattr(co, "_roll_terms", roll)
    _, asked = play("Try.", dict(actorId="a", mode="adjudicated", action="other", targets=[], resources=[],
                                requiresPlayerInput=dict(kind="roll", phase="attack", die="1d20", prompt="Roll.")))
    assert co.open_roll_request(asked)
    answer = dict(_torch(), playerRoll=dict(phase="attack", faces=[[17]]))
    drafts = [answer, answer]
    _, pending = play("Roll for me." if source == "game" else "17", *drafts)
    assert not co.open_roll_request(pending) and len(calls) == len(drafts)
    assert len(draws) == (source == "game")
    assert [(r["source"], r["faces"]) for r in co._answered_rolls(pending)] == [(source, [[17]])]


def test_improvised_refusal_count_belongs_to_each_human():
    from core.managers import combat_orchestrator as co

    enc, sheets, _, _ = _rogue_swing()
    enc["creatures"][1].update(type="player", faction="party")
    unresolved, refused = set(), set()
    for actor in ("a", "b"):
        with pytest.raises(co.CombatIntentError) as correction:
            co._bind_weapon_rows({"intents": [dict(_torch(), actorId=actor)]}, enc, sheets, unresolved, refused)
        assert correction.value.feedback["weaponRowAmbiguous"]
    assert refused == {"a", "b"}
    with pytest.raises(co.CombatPlayerInputRequired) as choice:
        co._bind_weapon_rows({"intents": [_torch()]}, enc, sheets, unresolved, refused)
    assert choice.value.actor_id == "a" and choice.value.feedback["request"] == {"kind": "choice"}


def test_improvised_refusal_unrelated_error_does_not_spend_repair(weapon_window):
    play, calls, swing = weapon_window
    _, pending = play("Try.", [], _torch(), swing)
    assert len(calls) == 3 and pending["playerExchanges"][0]["requestedPhase"] == "attack"


@pytest.mark.parametrize("kinds,face,contact", [
    (["melee"], 17, True), (["melee"], 1, True), (["melee", "melee"], 17, True),
    (["melee", "ranged"], 17, False), (["ranged", "melee"], 17, False),
    (["ranged"], 17, False), ([None], 17, False), (["melee", None], 17, False),
])
def test_melee_contact_uses_every_actual_swing(kinds, face, contact):
    from core.ai.combat_narration import build_scene_dossier
    from core.combat import resolver

    enc, sheets, _, _ = _rogue_swing()
    enc["creatures"][1]["numAttacks"] = len(kinds)
    actions = [{"name": "Strike %d" % index, "attackBonus": 4, "damageDice": "1d6",
                "damageBonus": 0, "damageType": "bludgeoning", "kind": "attack",
                **({"attackKind": kind} if kind else {})} for index, kind in enumerate(kinds)]
    sheets["Bandit"] = {"actions": actions}
    intent = {"actorId": "b", "targetId": "a", "action": "attack", "ability": "Strike 0",
              "abilityRow": {"family": "actions", "index": 0, "combatantId": "b"}}
    rolls = resolver.DeterministicRollSource({"d20": [face] * len(kinds), "d6": [1] * len(kinds)})
    result = resolver.resolve_intent(enc, sheets, intent, rolls, "turn")
    event = result["event"]
    swings = event["outcome"]["swings"]
    assert [s.get("attackKind") for s in swings] == kinds
    assert event["outcome"]["hit"] == (face == 17)
    fact, = build_scene_dossier(enc, [event], sheets)["authoritativeFacts"]["events"]
    assert ("attackKind" in fact) == contact
    if contact:
        assert fact["attackKind"] == "melee"
    for swing in swings:
        swing.pop("attackKind", None)
    legacy, = build_scene_dossier(enc, [event], sheets)["authoritativeFacts"]["events"]
    assert "attackKind" not in legacy
    assert legacy == {k: v for k, v in fact.items() if k != "attackKind"}


@pytest.mark.parametrize("thrown", [False, True])
def test_melee_contact_excludes_thrown_and_indirect(thrown):
    from core.ai.combat_narration import build_scene_dossier
    from core.combat import resolver

    enc, sheets, intent, row = _rogue_swing()
    row["thrown"] = thrown
    rolls = resolver.DeterministicRollSource({"d20": [1, 1]})
    event = resolver.resolve_intent(enc, sheets, intent, rolls, "turn")["event"]
    fact, = build_scene_dossier(enc, [event], sheets)["authoritativeFacts"]["events"]
    assert ("attackKind" in fact) == (not thrown)
    event["outcome"]["kind"] = "adjudicated"
    indirect, = build_scene_dossier(enc, [event], sheets)["authoritativeFacts"]["events"]
    assert "attackKind" not in indirect
