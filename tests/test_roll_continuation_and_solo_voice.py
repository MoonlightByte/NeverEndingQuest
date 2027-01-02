"""Player roll continuation and empty companion batch regressions (no providers)."""
import ast
from pathlib import Path
from unittest.mock import Mock
import pytest
from core.managers import checks_runtime, checks_state, roll_prompt
from core.npc import voice_context, voice_service

@pytest.fixture
def check_world(tmp_path, monkeypatch):
    monkeypatch.setattr(checks_state, "CHECKS_STATE_PATH", str(tmp_path / "modules" / "checks_state.json"))
    monkeypatch.setattr(checks_runtime, "_resolve_character", lambda name: (name, "player", "hero.json", {}))
    yield
    roll_prompt.publish(None)

@pytest.mark.parametrize("typed,expected", [("", None), ("15", [15])])
def test_roll_persists_once_and_returns_for_narration(check_world, monkeypatch, typed, expected):
    # #1118 item 4: the player's next line answers the check; a blank line or a fitting number calls no model.
    entry = {"characterName": "Hero", "stat": "perception", "faces": 1, "dc": 12}
    checks_state.add_pending(entry)
    resolve = Mock(return_value=checks_runtime.checks.CheckResult(True, "perception", "Hero", faces=[15]))
    monkeypatch.setattr(checks_runtime.checks, "resolve", resolve)
    monkeypatch.setattr(checks_runtime.checks, "describe", lambda result: "Hero Perception: 15 +4 = 19")
    assert checks_runtime.settle_pending_rolls(typed, [])["settled"] is True
    assert resolve.call_args.kwargs["faces"] == expected
    assert roll_prompt.current() is None
    assert checks_runtime.settle_pending_rolls(typed, [])["pending"] is False
    resolve.assert_called_once()
    assert checks_state.consume_results(4) == ["Hero Perception: 15 +4 = 19"]
    assert checks_state.consume_results(4) == ["Hero Perception: 15 +4 = 19"]
    assert checks_state.consume_results(5) == []

def test_review_names_remaining_check_without_rescoring(check_world, monkeypatch):
    for skill in ("arcana", "investigation"):
        checks_state.add_pending({"characterName": "Mira", "stat": "skill:" + skill,
                                  "faces": 1, "dc": 12, "reason": "private"})
    resolve = Mock(side_effect=[checks_runtime.checks.CheckResult(True, stat, "Mira", faces=[15])
                                for stat in ("skill:arcana", "skill:investigation")])
    monkeypatch.setattr(checks_runtime.checks, "resolve", resolve)
    monkeypatch.setattr(checks_runtime.checks, "describe", lambda result: "scored")
    assert checks_runtime.settle_pending_rolls("", [])["settled"]
    line = checks_runtime.remaining_check_line()
    assert line == checks_runtime.pending_roll_note().rstrip("\n")
    assert "Mira's Investigation check" in line and "private" not in line
    assert "A roll is pending." in checks_runtime.validation_context()
    monkeypatch.setattr(checks_runtime, "LAST_NOTE", "scored")
    for _ in range(5):
        context = checks_runtime.validation_context(remaining_check=line)
        assert context.count(line) == 1 and "A roll is pending." not in context
    resolve.assert_called_once()
    assert checks_runtime.settle_pending_rolls("15", [])["settled"]
    assert resolve.call_count == 2 and not checks_runtime.remaining_check_line()
    monkeypatch.setattr(checks_state, "pending_rest", lambda: {"die": 8})
    assert not checks_runtime.remaining_check_line()
    assert "pending short rest" in checks_runtime.validation_context()


def _ask(mode=None, stat="check:strength", dc=13, **more):
    faces = {None: 1}.get(mode, 2)
    return dict(characterName="Mira", stat=stat, dc=dc, mode=mode, netMode=mode or "normal", faces=faces,
                reason="lifting the beam", **more)


def test_a_friend_called_while_the_roll_waits_changes_that_roll(check_world, monkeypatch):
    """One attempt, one roll (#2577): the same check with another mode takes the waiting one's place in the queue."""
    helped, other = _ask("advantage"), _ask(stat="skill:arcana")
    assert checks_state.add_pending(_ask()) and checks_state.add_pending(other)
    assert checks_state.add_pending(helped)
    assert checks_state.pending_checks() == [helped, other]
    before = Path(checks_state.CHECKS_STATE_PATH).read_bytes()
    assert not checks_state.add_pending(_ask("advantage"))  # a turn that is played again changes nothing
    assert Path(checks_state.CHECKS_STATE_PATH).read_bytes() == before
    # The player now gives two dice, and the engine scores the helped roll.
    resolve = Mock(return_value=checks_runtime.checks.CheckResult(True, "check:strength", "Mira", faces=[4, 15]))
    monkeypatch.setattr(checks_runtime.checks, "resolve", resolve)
    monkeypatch.setattr(checks_runtime.checks, "describe", lambda result: "scored")
    assert checks_runtime.settle_pending_rolls("4", [])["unfitting"] == [4]
    assert checks_runtime.settle_pending_rolls("4 15", [])["settled"]
    assert (resolve.call_args.kwargs["mode"], resolve.call_args.kwargs["faces"]) == ("advantage", [4, 15])
    assert checks_state.pending_checks() == [other]
    # Ice under the feet instead: that roll changes again. Another stat or DC is another check.
    for entry in (helped, _ask("disadvantage"), _ask("advantage", dc=15), _ask("advantage", stat="skill:athletics")):
        assert checks_state.add_pending(entry)
    assert checks_state.pending_checks()[1:] == [
        _ask("disadvantage"), _ask("advantage", dc=15), _ask("advantage", stat="skill:athletics")]


@pytest.mark.parametrize("mode", ["advantage", "disadvantage"])
def test_a_repeat_that_names_no_mode_leaves_the_waiting_roll(check_world, mode):
    """The storyteller forgot a word; that takes no earned advantage away (#2577)."""
    assert checks_state.add_pending(_ask(mode))
    before = Path(checks_state.CHECKS_STATE_PATH).read_bytes()
    assert not checks_state.add_pending(_ask())
    assert not checks_state.arm_damage("d1", _armed(_ask(damageCheckId="d1"), "spikes"))
    assert Path(checks_state.CHECKS_STATE_PATH).read_bytes() == before


def _armed(entry, hazard):
    return dict(stage="armed", waits=True, entry=entry, hazardId=hazard)


def test_a_changed_mode_keeps_what_a_failure_costs(check_world):
    waiting = _ask(damageCheckId="d1")
    assert checks_state.arm_damage("d1", _armed(waiting, "spikes"))
    # Said again without the hazard: its damage stays with the roll, in the record too, so the roll can be scored.
    assert checks_state.add_pending(_ask("advantage"))
    state = checks_state.load_checks_state()
    assert state["pending"] == [_ask("advantage", damageCheckId="d1")] == [state["damageChecks"]["d1"]["entry"]]
    assert state["damageChecks"]["d1"]["stage"] == "armed"
    # Said again with it: the new record counts, and the old one is closed.
    slowed = _ask("disadvantage", damageCheckId="d2")
    assert checks_state.arm_damage("d2", _armed(slowed, "spikes"))
    state = checks_state.load_checks_state()
    assert state["pending"] == [slowed] and state["damageChecks"]["d2"]["stage"] == "armed"
    assert (state["damageChecks"]["d1"]["stage"], state["damageChecks"]["d1"]["dropReason"]) == ("closed", "replaced")
    # Another hazard is another roll, whatever its mode; the same one with the same mode waits already.
    rocks = _ask("advantage", damageCheckId="d3")
    assert checks_state.arm_damage("d3", _armed(rocks, "rocks"))
    assert not checks_state.arm_damage("d4", _armed(_ask(damageCheckId="d4"), "spikes"))
    assert checks_state.pending_checks() == [slowed, rocks]


def test_a_plain_check_that_turns_out_to_have_a_hazard_is_one_roll(check_world):
    armed = _ask("advantage", damageCheckId="d1")
    assert checks_state.add_pending(_ask()) and checks_state.arm_damage("d1", _armed(armed, "spikes"))
    assert checks_state.pending_checks() == [armed]


def test_invalid_dice_and_interruption_preserve_pending(check_world, monkeypatch):
    entry = {"characterName": "Hero", "stat": "perception", "faces": 2, "mode": "advantage", "netMode": "advantage", "sources": []}
    checks_state.add_pending(entry)
    resolve = Mock()
    monkeypatch.setattr(checks_runtime.checks, "resolve", resolve)
    assert checks_runtime.settle_pending_rolls("25 2", [])["unfitting"] == [25, 2]

    def eof(prompt):
        assert roll_prompt.current()["label"]  # the panel is published while the read waits
        raise EOFError()

    with pytest.raises(EOFError):
        checks_runtime.read_player_line(eof, "> ")
    assert checks_state.pending_checks() == [entry]
    assert roll_prompt.current() is None
    resolve.assert_not_called()

@pytest.mark.parametrize("typed,marker", [("", True), ("14", False)])
def test_actual_main_roll_branch_does_not_read_another_command(typed, marker):
    # #1118 item 4: a blank line that settles the roll is the marker turn; any other line is the player's own.
    tree = ast.parse((Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8"))
    body = next(n.body for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_main_game_loop")
    loop = next(n for n in body if isinstance(n, ast.While))
    i = next(i for i, n in enumerate(loop.body) if isinstance(n, ast.Assign)
             and getattr(n.targets[0], "id", None) == "check_continuation")
    output = Mock()
    read = Mock(side_effect=AssertionError("Roll must continue without another input"))
    env = {"roll_settle": {"settled": True}, "user_input_text": typed, "display_dm_narration": output, "input": read}
    exec(compile(ast.Module(body=loop.body[i:i + 2], type_ignores=[]), "main-roll-boundary", "exec"), env)
    assert env["check_continuation"] is marker
    assert ("submitted roll" in env["user_input_text"]) is marker
    output.assert_not_called()
    read.assert_not_called()

@pytest.mark.parametrize("roster", [[], None])
def test_solo_skips_service_and_recall(monkeypatch, roster):
    service = Mock(side_effect=AssertionError("No companion service for solo play"))
    monkeypatch.setattr(voice_context, "_default_service", service)
    result = voice_context.run_ooc_voice_stage(party_tracker_data={"partyNPCs": roster}, player_name="Hero", raw_input="Look", location_data={"npcs": ["Mayor"]}, conversation_prefix=[], path_manager=None)
    assert result.results == ()
    service.assert_not_called()

def test_ineligible_roster_skips_voice_dispatch(monkeypatch):
    service = Mock()
    monkeypatch.setattr(voice_context, "build_ooc_packets_for_turn", lambda **kwargs: ())
    handle = Mock(side_effect=AssertionError("No dispatch for empty eligible packets"))
    monkeypatch.setattr(voice_context, "PreparedOocVoiceHandle", handle)
    result = voice_context.run_ooc_voice_stage(party_tracker_data={"partyNPCs": [{"name": "Ally"}]}, player_name="Hero", raw_input="Look", location_data={}, conversation_prefix=[], path_manager=None, service=service)
    assert result.results == ()
    handle.assert_not_called()

@pytest.mark.parametrize("has_result", [False, True])
def test_completion_status_requires_actual_voice_result(has_result):
    handle = voice_service.VoiceBatchHandle(service=Mock(), batch_id="batch", npc_ids=(), futures={}, immediate=(), candidate_count=0, counters={}, scopes={}, parent_scope=None, batch_started=0, provider="test", completion_required=True, batch_mode="OUT_OF_COMBAT")
    if has_result:
        handle._collected = [object()]
    handle._finalize = Mock(return_value="batch")
    emit = Mock()
    assert handle.collect_to_completion(emit) == "batch"
    assert emit.call_count == int(has_result)



@pytest.mark.parametrize("typed,faces", [("", [7]), ("18", [18]), ("2 18", [2, 18]), ("", [4, 19])])
def test_accepted_roll_is_a_natural_player_reply_once(check_world, monkeypatch, typed, faces):
    from web import shared_state
    checks_state.add_pending({"characterName": "Hero", "stat": "perception", "faces": len(faces), "dc": 12, "netMode": "advantage"})
    result = checks_runtime.checks.CheckResult(True, "perception", "Hero", faces=faces)
    monkeypatch.setattr(checks_runtime.checks, "resolve", lambda *a, **kw: result)
    monkeypatch.setattr(checks_runtime.checks, "describe", lambda r: "Resolved check")
    output = Mock()
    monkeypatch.setattr(shared_state, "emit_player_output", output)
    checks_runtime.settle_pending_rolls(typed, [])
    assert checks_runtime.settle_pending_rolls(typed, [])["pending"] is False
    sent = [call.args[0] for call in output.call_args_list]
    # #530: the scored line once as a system card. #1118 item 4: the settle never echoes;
    # the web shows the player's own line, or the panel's dice, when it is sent.
    assert [m["content"] for m in sent if m["type"] == "system"] == ["Resolved check"]
    assert len(sent) == 1

# #2399: a new ask carries none of an earlier ask's keys, and a game roll or an answer is stored
# only for the ask it was read against (step a, then step d).
_ACTOR = "cmb-player-sable-1"
_OLD_ASK = {"dmRequest": "Roll 1d8+1d6 for damage.", "readySpell": "Guiding Bolt", "requestedDie": "1d8", "requestedPhase": "damage",
            "requestedRoll": "1d8+1d6", "requestedSlotLevel": 2, "requestedDc": 13, "riderReasked": True,
            "riderOffer": {"riders": [{"label": "Mark", "die": "1d6", "damageType": "force"}]},
            "attackBinding": {"kind": "rowless"}}
_ANSWER = {"playerInput": "15", "rolledBy": "game", "rolledFaces": [[15]]}

def _pending_file(tmp_path, exchanges):
    import json
    path = tmp_path / "encounter.json"
    path.write_text(json.dumps({"encounterId": "e", "creatures": [
        {"name": "Sable", "type": "player", "combatantId": _ACTOR, "initiative": 15, "currentHitPoints": 20,
         "maxHitPoints": 20, "status": "alive"}], "combatState": {"pendingTurn": {
        "turnId": "t", "stage": "intent_pending", "actorIds": [_ACTOR], "playerExchanges": exchanges}}}))
    return path

def _exchanges(path):
    import json
    return json.loads(path.read_text())["combatState"]["pendingTurn"]["playerExchanges"]

@pytest.mark.parametrize("writer", ["code", "words"])
def test_new_ask_drops_an_earlier_asks_keys(tmp_path, writer):
    from core.managers import combat_transaction as ct
    path = _pending_file(tmp_path, [dict(_ANSWER, **_OLD_ASK)])
    if writer == "code":
        ct.write_weapon_attack(str(path), "t", {"phase": "attack"}, player_message="Roll a d20.",
                               requested_die="1d20", requested_phase="attack", timeout_seconds=None)
        expected = dict(_ANSWER, dmRequest="Roll a d20.", requestedDie="1d20", requestedPhase="attack")
    else:
        ct.record_pending_player_request(str(path), "t", "What do you do instead?", timeout_seconds=None)
        expected = dict(_ANSWER, dmRequest="What do you do instead?")
    assert _exchanges(path) == [expected]

def test_game_roll_and_answer_only_for_the_ask_they_were_read_against(tmp_path):
    from core.managers import combat_transaction as ct
    ask = {"playerInput": "I punch it", "dmRequest": "Roll a d20.", "requestedRoll": "1d20", "requestedPhase": "attack"}
    path = _pending_file(tmp_path, [ask])
    read = {"playerExchanges": [ask]}
    # The ask is replaced at the same place (same shape, new words): nothing is stored for the old one.
    ct.record_pending_player_request(str(path), "t", "Roll a d20 again.", requested_roll="1d20",
                                     requested_phase="attack", timeout_seconds=None)
    replaced = _exchanges(path)
    assert ct.mark_pending_game_roll(str(path), "t", "roll", [[12]], expected_ask=ct.ask_occurrence(read)) is None
    assert ct.append_pending_player_input(str(path), "t", "15", timeout_seconds=None,
                                          expected_ask=ct.ask_occurrence(read)) is False
    assert ct.mark_rider_reask(str(path), "t", expected_ask=ct.ask_occurrence(read)) is False
    assert _exchanges(path) == replaced
    # Read against the live ask, the roll is stored once; a resumed turn re-reading it stores nothing.
    live = {"playerExchanges": replaced}
    assert ct.mark_pending_game_roll(str(path), "t", "roll", [[12]], expected_ask=ct.ask_occurrence(live)) == "appended"
    assert _exchanges(path)[-1] == {"playerInput": "roll", "rolledBy": "game", "rolledFaces": [[12]]}
    again = {"playerExchanges": _exchanges(path)}
    assert ct.mark_pending_game_roll(str(path), "t", "roll", [[3]],
                                     expected_ask=ct.ask_occurrence(again, answered=True)) is None
    assert _exchanges(path) == again["playerExchanges"]

_OFFERED = "I hook the boat with my billhook and hold it fast"
_SUGGESTED = ("\nSuggestion the game had shown the player before that: " + _OFFERED + "\nNote: when the "
              "original player action only accepts the suggestion (such as \"send it\" or \"go ahead\"), rule the "
              "suggestion. When it says anything else, rule what it says alone and leave the suggestion out.")

@pytest.mark.parametrize("said,offer,tail", [
    ("I strike the eel.", {}, _SUGGESTED),  # another act
    ("Send it as is.", {}, _SUGGESTED),
    (_OFFERED, {}, ""),  # sent as shown
    ("I strike the eel.", {"openingActionAnswered": None}, ""),  # a save from before the flag
    ("I strike the eel.", {"openingActionAnswered": True}, ""),  # answered in an earlier turn
])
def test_offered_action_stands_behind_the_players_own_words(tmp_path, said, offer, tail):
    import json
    from core.managers import combat_orchestrator as co, combat_transaction as ct
    path = _pending_file(tmp_path, [])
    fight = json.loads(path.read_text())
    fight.update(combatState={}, openingAction=_OFFERED, openingActionOffered=True, openingActionAnswered=False)
    fight.update(offer)
    path.write_text(json.dumps({k: v for k, v in fight.items() if v is not None}))
    _, pending = ct.claim_turn(str(path), [_ACTOR], turn_id="t", player_input=said)
    first = "Original player action: " + said + tail
    assert co._composed_player_input(pending, "") == first
    # The game asks and the player goes on: both follow the note, and the offer is told once.
    ct.record_pending_player_request(str(path), "t", "Which one?", timeout_seconds=None)
    ct.append_pending_player_input(str(path), "t", "The big one.", timeout_seconds=None)
    read = {"playerExchanges": _exchanges(path)}
    assert co._composed_player_input(read, "") == first + "\nDM requested: Which one?\nPlayer follow-up: The big one."
    # Taken back before its roll: neither the words nor the offer behind them count.
    read["playerExchanges"][0]["withdrawn"] = True
    assert co._composed_player_input(read, "") == "Withdrawn player action: %s\nPlayer action: The big one." % said

def test_game_roll_marks_the_answer_that_follows_its_ask(tmp_path):
    from core.managers import combat_transaction as ct
    ask = {"playerInput": "I punch it", "dmRequest": "Roll a d20.", "requestedRoll": "1d20", "requestedPhase": "attack"}
    path = _pending_file(tmp_path, [ask, {"playerInput": "you roll"}])
    read = {"playerExchanges": _exchanges(path)}
    assert ct.mark_pending_game_roll(str(path), "t", "you roll", [[9]],
                                     expected_ask=ct.ask_occurrence(read, answered=True)) == "marked"
    assert _exchanges(path)[-1] == {"playerInput": "you roll", "rolledBy": "game", "rolledFaces": [[9]]}

def test_superseded_claim_stores_no_game_roll(tmp_path, monkeypatch):
    from core.combat import invocation
    from core.managers import combat_transaction as ct
    monkeypatch.chdir(tmp_path)
    ask = {"playerInput": "I punch it", "dmRequest": "Roll a d20.", "requestedRoll": "1d20", "requestedPhase": "attack"}
    path = _pending_file(tmp_path, [ask])
    invocation.reset_invocation_authority_for_tests()
    try:
        claim = invocation.begin_invocation("test-2399")
        invocation.supersede_invocations("load")
        with pytest.raises(ct.CombatPreconditionChanged):
            ct.mark_pending_game_roll(str(path), "t", "roll", [[12]], invocation_claim=claim,
                                      expected_ask=ct.ask_occurrence({"playerExchanges": [ask]}))
    finally:
        invocation.reset_invocation_authority_for_tests()
    assert _exchanges(path) == [ask]

def test_an_ask_is_its_place_and_its_request_keys(tmp_path):
    import json
    from core.managers import combat_transaction as ct
    for name in ("again", "reasked", "replaced"):
        (tmp_path / name).mkdir()
    # The same words asked again on a new row are a new ask: the chain is longer.
    path = _pending_file(tmp_path / "again", [{"playerInput": "I punch it"}])
    ct.record_pending_player_request(str(path), "t", "Roll a d20.", requested_roll="1d20", requested_phase="attack",
                                     timeout_seconds=None)
    read = {"playerExchanges": _exchanges(path)}
    ct.append_pending_player_input(str(path), "t", "15", timeout_seconds=None)
    ct.record_pending_player_request(str(path), "t", "Roll a d20.", requested_roll="1d20", requested_phase="attack",
                                     timeout_seconds=None)
    assert ct.mark_pending_game_roll(str(path), "t", "roll", [[12]], expected_ask=ct.ask_occurrence(read)) is None
    # A re-ask of the same request is still that ask.
    path = _pending_file(tmp_path / "reasked", [{"playerInput": "I swing"}])
    ct.record_pending_player_request(str(path), "t", "Roll 1d8 for damage.", requested_roll="1d8",
                                     requested_phase="damage", rider_offer=_OLD_ASK["riderOffer"], timeout_seconds=None)
    read = {"playerExchanges": _exchanges(path)}
    assert ct.mark_rider_reask(str(path), "t") is True
    assert ct.mark_pending_game_roll(str(path), "t", "roll", [[3]], expected_ask=ct.ask_occurrence(read)) == "appended"
    # The turn's file replaced under the same turn id (as a Load of an older save would) with another ask before
    # the same line: the line's ask is the one before it.
    ask = {"playerInput": "I punch it", "dmRequest": "Roll a d20.", "requestedRoll": "1d20", "requestedPhase": "attack"}
    path = _pending_file(tmp_path / "replaced", [ask, {"playerInput": "you roll"}])
    read = {"playerExchanges": _exchanges(path)}
    other = dict(ask, dmRequest="Roll 1d8 for damage.", requestedRoll="1d8", requestedPhase="damage")
    encounter = json.loads(path.read_text())
    encounter["combatState"]["pendingTurn"]["playerExchanges"] = [other, {"playerInput": "you roll"}]
    path.write_text(json.dumps(encounter))
    assert ct.mark_pending_game_roll(str(path), "t", "you roll", [[9]],
                                     expected_ask=ct.ask_occurrence(read, answered=True)) is None
    assert _exchanges(path) == [other, {"playerInput": "you roll"}]


@pytest.mark.parametrize("answer", ["7", ""])
def test_reissue_limit_after_committed_insight(check_world, monkeypatch, answer):
    from utils.provider_errors import account_refusal_message, provider_refusal_line
    checks_state.add_pending({"characterName": "Hero", "stat": "insight", "faces": 1, "dc": 19})
    monkeypatch.setattr(checks_runtime.checks, "resolve", Mock(return_value=
                        checks_runtime.checks.CheckResult(True, "insight", "Hero", faces=[7])))
    monkeypatch.setattr(checks_runtime.checks, "describe", lambda result: "Hero Insight: 7 vs 19")
    settlement = checks_runtime.settle_pending_rolls(answer, [])
    assert checks_state.consume_results(2) == ["Hero Insight: 7 vs 19"]
    assert not checks_state.pending_checks()

    # Exercise the loop's real pre-review decision and terminal message selection.
    tree = ast.parse((Path(__file__).parents[1] / "main.py").read_bytes())
    decision = next(n for n in ast.walk(tree) if isinstance(n, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "kept_result" for t in n.targets))
    failure = next(n for n in ast.walk(tree) if isinstance(n, ast.If)
                   and "kept_result" in ast.unparse(n.test) and "provider_error" in ast.unparse(n.test))
    ns = dict(roll_settle=settlement, damage_rows=[], review_failure_status="provider_error",
              review_result={"category": "reissue_limit", "provider": "openai"},
              account_refusal_message=account_refusal_message, provider_refusal_line=provider_refusal_line)
    exec(compile(ast.Module([decision, failure], []), "main.py", "exec"), ns)
    assert ns["review_failure_message"] == account_refusal_message("reissue_limit", "openai", "followup")


@pytest.fixture(scope="module")
def project_move():
    # Use the real player boundary without booting the game or a provider.
    from utils import quest_record

    tree = ast.parse((Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8"))
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef)
                 and n.name in ("_player_move", "_travel_unsupported_siblings")]
    env = {"_turn_check_outcomes": lambda history: history, "quest_record": quest_record}
    exec(compile(ast.Module(body=functions, type_ignores=[]), "move-boundary", "exec"), env)
    party = {"module": "A", "worldConditions": {"currentLocationId": "C03"}}
    return lambda actions, history=(), **kw: env["_player_move"](actions, party, history, **kw)


def _row(kind, **params):
    return {"action": kind, "parameters": params}


@pytest.mark.parametrize("check", [False, True])
def test_only_move_and_its_bookkeeping_survive(project_move, check):
    move = _row("transitionLocation", newLocation="C05")
    time = _row("updateTime", timeEstimate=5)
    plot = _row("updatePlot")
    escort = _row("moveOccupant", locationId="C05")
    found = _row("updateCharacterInfo")
    actions = [move, _row("transferItem"), _row("createEncounter"), time, plot, escort,
               _row("moveOccupant", locationId="C07"), _row("updatePartyNPCs"), found]
    result = project_move(actions, ["result"] if check else [])
    assert actions == [move, time, plot, escort] + ([found] if check else [])
    assert result == {"droppedActionTypes": [
        "transferItem", "createEncounter", "moveOccupant", "updatePartyNPCs"
    ] + ([] if check else ["updateCharacterInfo"])}


def _review_body_nodes(*names):
    tree = ast.parse((Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8"))
    body = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                and n.name == "_review_dm_candidate_body")
    return tree, body


def _order_check(actions, module="A", feedback=None):
    """main.py's own order checks, run on one draft: the correction or None."""
    tree, body = _review_body_nodes()
    nodes = []
    for name in ("transition_indexes", "cross_module_indexes"):
        assign = next(n for n in ast.walk(body) if isinstance(n, ast.Assign)
                      and any(isinstance(t, ast.Name) and t.id == name for t in n.targets))
        check = next(n for n in ast.walk(body) if isinstance(n, ast.If)
                     and ast.unparse(n.test).startswith(name + " and"))
        nodes += [assign, check]
    fact = next(n for n in tree.body if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "_TRAVEL_ORDER_FACT" for t in n.targets))
    # The crossing check ends its branch with ``continue``: run it as a loop.
    loop = ast.parse("for _ in (0,):\n    pass").body[0]
    loop.body = nodes
    env = {"actions": actions, "party_tracker_data": {"module": module}, "retry_count": 0, "leaving": 0,
           "transition_check_passed": True, "retry_correction": None, "ai_response_content": "draft",
           "info": lambda *a, **k: None}
    exec(compile(ast.Module([fact, loop], []), "order-check", "exec"), env)
    if feedback is not None and env["retry_correction"]:
        add = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                   and n.name == "_add_review_correction")
        exec(compile(ast.Module([add], []), "feedback", "exec"), env)
        env[add.name](feedback, env.get("retry_stage", "structure"), env["retry_correction"])
    return env["retry_correction"]


def test_pickup_repair_once_and_never_auto_applied(project_move):
    import copy
    badge = _row("acquireItem", catalogId="itemdef:module/thornwood_watch/patrol_badge")
    slate = _row("acquireItem", itemName="Slate")
    sheet = _row("updateCharacterInfo", characterName="Mira", changes="Add one slate")
    move = _row("transitionLocation", newLocation="NC01")
    clock = _row("updateTime", timeEstimate=15)
    plot = _row("updatePlot")
    feedback = [{"stage": "validator", "reason": "prior"}]
    for prefix in ([badge], [badge, slate], [badge, slate]):
        draft = prefix + [move, clock, plot]
        original = copy.deepcopy(draft)
        assert project_move(draft, []) is None
        assert "or return the travel alone" not in _order_check(draft, feedback=feedback)
        assert draft == original
    assert [e["stage"] for e in feedback] == ["validator", "pickup_first"]
    assert "resolve that step with its action, do not move. If it starts with the move, " in feedback[-1]["reason"]
    # The reviewer reads this correction as a standing demand, so it must not ask for the closing question.
    assert "ready to go" not in feedback[-1]["reason"]
    assert "or return the travel alone" in _order_check([_row("updatePartyTracker", module="B"), badge, move])
    assert "or return the travel alone" in _order_check([badge, move, move])
    assert "or return the travel alone" in _order_check([clock, move, badge])
    for draft in ([badge, sheet], [badge], []):
        assert project_move(draft, []) is None
        assert _order_check(draft) is None
    travel = [move, clock, badge, sheet]
    assert project_move(travel, [])["droppedActionTypes"] == ["acquireItem", "updateCharacterInfo"]
    assert travel == [move, clock]
    assert _order_check([_row("transitionLocation", newLocation="TW02", toward="NC01"), clock]) is None


# Review of move-only14 (2026-12-18): first drafts replayed offline. On main
# each goes back whole; none is projected, trimmed, reviewed or published.
_FIRST_ROW_DRAFTS = {
    # assess/move5/006 and move5/004: the X line, live stacked drafts.
    "x_real006": [_row("updateCharacterInfo", characterName="Sable", changes="Equip Greatsword."),
                  _row("transitionLocation", newLocation="C05", toward="C07"),
                  _row("updateTime", timeEstimate=4)],
    "x_real004": [_row("updateCharacterInfo", characterName="Sable", changes="Equip Greatsword."),
                  _row("transitionLocation", newLocation="C05", toward="C07"),
                  _row("updateTime", timeEstimate=4)],
    "potion": [_row("updateCharacterInfo", characterName="Sable", changes="Drank one Potion of Healing."),
               _row("transitionLocation", newLocation="C05"), _row("updateTime", timeEstimate=4)],
    "hour_then_go": [_row("updateTime", timeEstimate=60), _row("transitionLocation", newLocation="C05")],
    "rest_then_go": [_row("rest", restType="short"), _row("updateTime", timeEstimate=60),
                     _row("transitionLocation", newLocation="C05")],
    "plain_clock_first": [_row("updateTime", timeEstimate=4), _row("transitionLocation", newLocation="C05")],
    "first_crossing_clock_first": [_row("updateTime", timeEstimate=12), _row("updatePartyTracker", module="B")],
    "crossing_hour_first": [_row("updateTime", timeEstimate=60), _row("updatePartyTracker", module="B")],
    "escort_first": [_row("moveOccupant", locationId="C05"), _row("transitionLocation", newLocation="C05")],
    "plot_first": [_row("updatePlot"), _row("transitionLocation", newLocation="C05"),
                   _row("updateTime", timeEstimate=4)],
}


@pytest.mark.parametrize("row", sorted(_FIRST_ROW_DRAFTS))
@pytest.mark.parametrize("check", [False, True])
def test_row_before_move_goes_back_whole(project_move, row, check):
    import copy

    actions = copy.deepcopy(_FIRST_ROW_DRAFTS[row])
    # Owner 2026-12-18: the action placed first resolves, by main's own
    # correction; no part of a stacked draft is applied or shown.
    assert project_move(actions, ["result"] if check else []) is None
    assert actions == _FIRST_ROW_DRAFTS[row]
    correction = _order_check(actions)
    assert correction is not None
    if any(a["action"] == "transitionLocation" for a in actions):
        assert "nearest step now, without transitionLocation" in correction


@pytest.mark.parametrize("draft,expected", [
    # assess/move14/001: the draw line, drafted as the move alone.
    ([_row("transitionLocation", newLocation="C05"), _row("updateTime", timeEstimate=4)], []),
    # assess/move11/002 and the plain M row: the move first is still projected.
    ([_row("transitionLocation", newLocation="C05", toward="C07")], []),
    ([_row("transitionLocation", newLocation="C05", toward="C07"),
      _row("updateCharacterInfo", characterName="Sable"), _row("createEncounter"),
      _row("updateTime", timeEstimate=5)], ["updateCharacterInfo", "createEncounter"]),
    ([_row("updatePartyTracker", module="B"), _row("updateTime", timeEstimate=12)], []),
])
def test_move_first_draft_is_still_projected(project_move, draft, expected):
    actions = list(draft)
    assert project_move(actions) == {"droppedActionTypes": expected}
    assert actions[0] is draft[0]
    assert _order_check(actions) is None


def test_order_verdict_is_an_ordinary_correction(project_move):
    import json

    tree, body = _review_body_nodes()
    names = {"VALIDATION_CATEGORIES", "_T065_VERDICT_SCHEMA"}
    nodes = [n for n in tree.body if isinstance(n, ast.Assign)
             and any(isinstance(t, ast.Name) and t.id in names for t in n.targets)]
    nodes += [n for n in tree.body if isinstance(n, ast.FunctionDef)
              and n.name in ("_outside_move_scope", "_parse_dm_validation_verdict")]
    env = {"json": json, "parse_json_safely": json.loads}
    exec(compile(ast.Module(nodes, []), "order-verdict", "exec"), env)
    assert "order" in env["VALIDATION_CATEGORIES"]
    assert "order" in env["_T065_VERDICT_SCHEMA"]["properties"]["category"]["enum"]
    # Review row draw_missing: live draft move14/001 (the move alone) for
    # "I draw my greatsword, then head for the Field Gate.", with T065's
    # demand for the draw labelled missing_action or order. The engine
    # dropped nothing, so neither label is waived: the draw is drafted next.
    draft = [_row("transitionLocation", newLocation="C05"), _row("updateTime", timeEstimate=4)]
    facts = {"reason_code": "approved", "narrationStage": "after_commit", "travel_minutes": 4,
             "travel_time": {"owner": "engine", "minutes_applied": 4},
             "movementOnly": project_move(draft)}
    assert facts["movementOnly"] == {"droppedActionTypes": []}
    for category in ("missing_action", "order"):
        assert not env["_outside_move_scope"](category, facts)
    # A demanded row the engine itself removed is still waived (the loop guard).
    stacked = dict(facts, movementOnly={"droppedActionTypes": ["updateCharacterInfo"]})
    assert env["_outside_move_scope"]("missing_action", stacked)
    assert not env["_outside_move_scope"]("order", stacked)
    # No travel second opinion and no travel exhaustion line read it.
    validate = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                    and n.name == "validate_ai_response")
    second = next(n for n in ast.walk(validate) if isinstance(n, ast.If)
                  and "claim_travel_second_opinion" in ast.unparse(n.test))
    exhausted = next(n for n in ast.walk(body) if isinstance(n, ast.If)
                     and "last_category in" in ast.unparse(n.test))
    scope = Mock(claim_travel_second_opinion=lambda: True)
    for category, travel in (("order", False), ("action_order", True), ("missing_action", False)):
        test = compile(ast.Expression(second.test), "second", "eval")
        assert eval(test, {"verdict_category": category, "travel_second_opinion_scope": scope}) is travel
        test = compile(ast.Expression(exhausted.test), "exhausted", "eval")
        assert eval(test, {"retry_stage": "validator", "last_category": category,
                           "approved_transition_plan": object()}) is travel
    verdict = json.dumps({"valid": False, "reason": "Draw first.", "category": "order"})
    assert env["_parse_dm_validation_verdict"](verdict)[2] == "order"


@pytest.mark.parametrize("suffix", ["", "_compressed"])
def test_reviewer_names_order_and_no_engine_deferral(suffix):
    prompts = Path(__file__).parents[1] / "prompts"
    text = (prompts / "validation" / f"validation_prompt{suffix}.txt").read_text(encoding="utf-8")
    storyteller = (prompts / f"system_prompt{suffix}.txt").read_text(encoding="utf-8")
    search = (
        "For a mundane search in an established scene with no authored result and no check required "
        "or pending, the DM may describe finding nothing useful or a trivial find with no mechanical "
        "value on this attempt as a complete, valid outcome, without granting inventory or inventing "
        "rewards, exits, creatures or plot facts."
    )
    assert text.count(search) == 1
    assert storyteller.count(search) == 1
    first_step = (
        "When a search or other step comes before travel, open with the chosen actor's attempt "
        "('you' for the player's own action), discard any companion suggestion that reassigns it, "
        "and mention later steps only as intentions: nobody starts them, rolls for them or records "
        "them as progress. For the first step, either ask only for its required roll and wait (a "
        "rejected proposal is not pending) or give its grounded outcome now and ask if the player "
        "is ready to go."
    )
    assert storyteller.count(first_step) == 1
    review_step = (
        "When a step comes before travel, require only the first step by the player's chosen actor: "
        "accept its grounded outcome or a request for its needed roll (a rejected proposal is not "
        "pending), regardless of the closing question. Reject starting a later step in narration or "
        "actions, even by a companion, but never require that step or its check or reject a mere "
        "intention."
    )
    assert text.count(review_step) == 1
    # A player's claim finishes no quest (D-XP-9 pays for it); replay13 tried it as the last sentence.
    claim = (
        "What the player says is done is not proof: a quest is complete only when the conversation "
        "shows that its condition was met."
    )
    assert text.count(claim) == 1 and text.endswith(claim + "\n")
    # replay36 (rows N1 to N5, T1; X1 to X4 stay refused): a true quest note and five minutes are no reason to reject.
    note = (
        "fails or reopens (by its plot status id). A new note for a quest that already has that status is "
        "welcome, it keeps the record current: judge only whether its plotImpact is true and already told, "
        "and never reject a draft because the quest did not advance or is already recorded. Reject a "
        "plotImpact that records"
    )
    minutes = "; five minutes beside a talk or a short look are never by themselves a reason to reject\n"
    clock = "updateTime: activities >=5min" if suffix else '"updateTime": For activities taking 5+ minutes'
    assert text.count(note) == 1 and text.count(clock + minutes) == 1
    # replay103 (rows PLAN and STAIR; NOW, UNASKED and WHICH stay refused): the answer to "how?" is a plan, "we go now" is not.
    plan = (
        "A line that says the party goes now is the move, also when it answers a question and also when it "
        "tells the plan. So is a line that picks where or which way to go. Otherwise, when somebody present "
        "has just asked how the party means to do something, the line that tells them is a plan, also when it"
        " says \"I will\": the party stays and the talk goes on."
    )
    move = ("not for discussion/questions/plans/quotes/negation. " if suffix else
            "Discussion, questions, plans, quotations, and negated movement do not require it. ")
    assert text.count(plan) == 1 and text.count(move + plan + " ") == 1
    # replay127 (17 of 17 right kinds accepted, 0 of 15 wrong ones; an invented smithy's frozen doors among both): the place
    # names a kind of damage that works on a thing, and a spell of that kind works on it.
    kind = (
        "When the place's own record says that a kind of damage works on a thing there, a spell, breath or "
        "flame that deals that kind of damage and that the character has works on that thing, also when its "
        "rule text speaks only of creatures; what it costs is still paid."
    )
    assert text.count(kind) == 1
    assert text.count("it needs no attack result or invented opponent. " + kind + " When no check is required") == 1
    assert "moveDeferred" not in text
    finding = (
        "A failed search leaves the clue undiscovered and proves no absence. Seeing a trail does not "
        "tell you where it leads or move the party along it. Reveal a gated connection only when its "
        "check succeeds, preserving what the party already knows."
    )
    assert storyteller.count(finding) == 1
    assert text.count("missing_action means only an extra action beside the move") == 1
    assert text.count("a draft that moves instead is rejected as order. When you reject as order, "
                      "say in the reason: resolve the step, do not move. Never reject a draft that "
                      "resolves a step before leaving only for its closing question.") == 1
    assert text.count("resolve that step with its action, do not move. If it starts with the move, ") == 1
    # The storyteller asks the closing question; the reviewer never demands it.
    assert "ready to go" not in text
    # Move-only15 live M: the draft-narration scope covers every after-commit move.
    assert text.count("On every move whose narrationStage is after_commit, trip stop or not") == 1
    assert "When narrationStage is after_commit, the game writes" not in text


def test_module_move_keeps_only_clock(project_move):
    actions = [_row("updatePartyTracker", module="B"), _row("updatePlot"), _row("updateTime")]
    assert project_move(actions) == {"droppedActionTypes": ["updatePlot"]}
    assert [a["action"] for a in actions] == ["updatePartyTracker", "updateTime"]


def test_no_choice_between_moves_or_same_place(project_move):
    for destinations in (["C03"], ["C05", "C07"]):
        actions = [_row("transitionLocation", newLocation=d) for d in destinations] + [_row("buy")]
        original = list(actions)
        assert project_move(actions) is None
        assert actions == original


def test_scene_encounter_at_destination_still_reaches_combat(project_move):
    from core.combat.scene import validate_typed_encounter_actions

    encounter = _row("createEncounter", player="Sable", npcs=[], monsters=["Wolf"], scene={
        "participants": [
            {"participantKey": key, "participation": "active", "initiativeEligible": True,
             "controller": controller}
            for key, controller in [("player:0", "human"), ("monster:0", "actor_agent")]
        ], "relations": [], "objectives": [], "disclosureGrants": []})
    actions = [encounter]
    assert project_move(actions) is None
    assert actions == [encounter]
    validate_typed_encounter_actions({"actions": actions})


@pytest.mark.parametrize("reason", ["unvisited", "hostile_presence", "route_halt", None, "untrusted"])
def test_goal_only_carries_engine_stop_enum(reason):
    tree = ast.parse((Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8"))
    goal = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_trip_goal")
    env = {}
    exec(compile(ast.Module(body=[goal], type_ignores=[]), "trip-goal", "exec"), env)
    original = {"location_id": "C07", "name": "Corn"}
    record = {**original, "hostiles": ["hidden"]}
    if reason:
        record["stop_reason"] = reason
    expected = dict(original)
    if reason and reason != "untrusted":
        expected["stop_reason"] = reason
    assert env["_trip_goal"]({"trip_goal": record}) == expected


@pytest.mark.parametrize("line,down", [
    ('I walk. "Wait!"\nWhat now?', False), (None, False), ("", False),
    ({"action": "createEncounter"}, False), ("I walk.", True),
])
def test_stitch_line_last_or_missing(line, down):
    import json

    tree = ast.parse((Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8"))
    stitch = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                  and n.name == "generate_seamless_transition_narration")
    # Stop at the provider boundary and exercise only the actual prompt builder.
    stitch.body = [n for n in stitch.body if not isinstance(n, (ast.ImportFrom, ast.Try))]
    stitch.body.append(ast.parse("return stitching_prompt").body[0])
    env = {"json": json, "debug": Mock()}
    exec(compile(ast.Module(body=[stitch], type_ignores=[]), "stitch", "exec"), env)
    fact = '\n{"movementOnly": {"droppedActionTypes": []}}'
    text = env[stitch.name]("Walk.", "Gate.", player_line=line, move_fact=fact,
                            down_rules="Down." if down else None)
    line_rule = (
        "Use the player's line only to offer a requested next action. Abandoning a search "
        "does not establish where an object is or that anyone left it behind."
    )
    stop_rule = (
        "Say plainly that the party stops here on the way to its destination and has not "
        "yet continued."
    )
    assert text.count(line_rule) == int(bool(line) and isinstance(line, str) and not down)
    assert stop_rule not in text
    if line and isinstance(line, str) and not down:
        assert json.loads(text.splitlines()[-1]) == {"playerLine": line}
        assert text.splitlines()[-2] == fact.strip()
        # A manner in the player's line ("greatsword ready") is not a committed fact.
        assert ("Do not state gear, position or condition beyond the committed facts, "
                "including any the player's line describes.") in text
        # One closing: on a trip stop the later step follows the road onward. Where the trip
        # has ended there is no road on to offer: a hero sent on that way walked back.
        road_on = ("do not repeat the line. When the invitation also offers the road on, name that "
                   "choice after the road onward, in the same closing, and ask only one question.\n")
        assert "do not repeat the line. Ask only one question.\n" in text and "road on" not in text
        goal = {"name": "Corn", "stop_reason": "unvisited"}
        stop = env[stitch.name]("Walk.", "Gate.", player_line=line, move_fact=fact, onward_goal=goal)
        assert stop.count(line_rule) == 1
        assert stop.count(stop_rule) == stop.count(road_on) == 1 and "Ask only one question" not in stop
        for reason in ("hostile_presence", "route_halt"):
            other = env[stitch.name]("Walk.", "Gate.", player_line=line, move_fact=fact,
                                     onward_goal=dict(goal, stop_reason=reason))
            assert stop_rule not in other
        assert json.loads(stop.splitlines()[-1]) == {"playerLine": line}
        assert json.loads(stop.splitlines()[-3]) == {"stop_reason": "unvisited"}
        assert (stop.index("the invitation offers the road on toward Corn")
                < stop.index("The player's line for this turn is given last.")
                < stop.index("When the invitation also offers the road on"))
    else:
        assert text.endswith(fact)
        assert "The player's line for this turn" not in text
        assert "When the invitation also offers the road on" not in text


def test_move_review_missing_action_is_scoped_to_projected_turn():
    tree = ast.parse((Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
              and n.name == "_outside_move_scope")
    env = {}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "move-review", "exec"), env)
    outside = env[fn.name]
    for removed in ([], ["updateCharacterInfo"], ["createEncounter", "rollCheck"]):
        facts = {"reason_code": "approved", "narrationStage": "after_commit", "travel_minutes": 4,
                 "travel_time": {"owner": "engine", "minutes_applied": 4},
                 "movementOnly": {"droppedActionTypes": removed}}
        # Only rows the engine removed from this draft can be waived.
        assert outside("missing_action", facts) == bool(removed)
        for category in ("travel", "action_order", "order", "reference", "inventory",
                         "unrequested_action", "other", None):
            assert not outside(category, facts)
        for key in facts:
            assert not outside("missing_action", {k: v for k, v in facts.items() if k != key})
        assert not outside("missing_action", dict(facts, reason_code="unvisited_stop"))
        assert not outside("missing_action", dict(facts, narrationStage="before"))
    assert not outside("missing_action", None)


@pytest.fixture(scope="module")
def travel_clock():
    import json

    tree = ast.parse((Path(__file__).parents[1] / "main.py").read_bytes())
    names = {"_bind_move_clock", "_engine_timed_candidate", "_outside_move_scope",
             "_clean_move", "_transition_trip_minutes", "_move_repair_draft"}
    functions = [fn for fn in tree.body if isinstance(fn, ast.FunctionDef) and fn.name in names]
    env = {"json": json}
    exec(compile(ast.Module(functions, []), "move-clock", "exec"), env)
    return env


@pytest.mark.parametrize("estimates,rest,verdict,minutes,discarded", [
    ([4], False, "none", 4, 0),  # main's corrected draft
    ([4, 60], True, "none", 4, 1),
    ([4, 60], True, "missing_action", 4, 1),
    ([60, 4], True, "missing_action", 4, 1),
    ([60], True, "none", 4, 1),
    ([60, 90], True, "none", 4, 2),
    ([4, 4], False, "none", 4, 1),
    ([], True, "missing_action", 4, 0),
    ([12], False, "none", 4, 0),  # #2577: a longer one gives way too
    ([2], False, "none", 4, 0),
])
def test_one_committed_travel_clock(project_move, travel_clock, estimates, rest, verdict,
                                    minutes, discarded):
    import json
    from updates.update_world_time import calculate_world_time_fields

    bind = travel_clock["_bind_move_clock"]
    time_candidate = travel_clock["_engine_timed_candidate"]
    outside = travel_clock["_outside_move_scope"]
    move = _row("transitionLocation", newLocation="C05")
    actions = [move] + [_row("updateTime", timeEstimate=n) for n in estimates]
    if rest:
        actions.append(_row("rest", restType="short"))
    movement = project_move(actions)
    bound = bind(actions, movement, 4)
    raw, applied = time_candidate(json.dumps({"actions": bound}), 4)
    assert json.loads(raw)["actions"] == [move, _row("updateTime", timeEstimate=minutes)]
    assert movement["droppedActionTypes"] == (["rest"] if rest else []) + ["updateTime"] * discarded
    facts = {"reason_code": "approved", "narrationStage": "after_commit", "travel_minutes": 4,
             "movementOnly": movement, "travel_time": {"owner": "engine", "minutes_applied": applied}}
    assert verdict == "none" or outside(verdict, facts)
    assert applied == minutes
    arrival = calculate_world_time_fields({"time": "14:32:00", "day": 7}, applied)
    assert arrival["time"] == "14:36:00"
    assert outside("missing_action", facts) == bool(movement["droppedActionTypes"])


def test_clock_ownership_and_sibling_boundaries(project_move, travel_clock):
    bind = travel_clock["_bind_move_clock"]
    outside = travel_clock["_outside_move_scope"]
    move = _row("transitionLocation", newLocation="C05")
    clock = _row("updateTime", timeEstimate=4)
    for clocks in ([], [clock, clock], [clock, _row("rest")],
                   [_row("updateTime", timeEstimate=60, restType="short")],
                   [_row("updateTime", timeEstimate=True)]):
        actions = [move] + clocks
        movement = project_move(actions)
        assert bind(actions, movement, None) == (None if clocks else [move])
        assert not outside("missing_action", {"reason_code": "approved",
                           "narrationStage": "after_commit", "movementOnly": movement})
        assert bind(actions, movement, 4) == [move, clock]
    for destination in ("C05", "C07"):
        actions = [move, clock, _row("transitionLocation", newLocation=destination)]
        assert project_move(actions) is None

    # Multiple escorts and immediate plot effects are independent receipts.
    siblings = [_row("moveOccupant", occupantId=x, locationId="C05") for x in ("A", "B")]
    siblings += [_row("updatePlot", plotId=x) for x in ("X", "Y")]
    actions = [move, clock, *siblings, _row("updateCharacterInfo"), _row("updateCharacterInfo")]
    movement = project_move(actions)
    assert bind(actions, movement, 4) == [move, clock, *siblings]
    assert movement["droppedActionTypes"] == ["updateCharacterInfo"] * 2


@pytest.mark.parametrize("path", ["direct", "overshoot", "redraft", "late", "reload", "cross"])
def test_stacked_clock_is_stripped_and_repair_is_independent(path, project_move, travel_clock, monkeypatch):
    import json
    from core.effects.clock import scalar_from_calendar
    from core.nql import travel
    from updates.update_world_time import calculate_world_time_fields
    from utils import module_joins

    crossing = path == "cross"
    move = (_row("updatePartyTracker", module="B") if crossing else
            _row("transitionLocation", newLocation="C07" if path == "overshoot" else "C05"))
    hour = _row("updateTime", timeEstimate=60)
    actions = [move, hour, _row("rest", restType="short")]
    movement = project_move(actions)
    assert not travel_clock["_clean_move"](actions, movement)
    if path in ("overshoot", "redraft", "late", "cross"):
        packet = travel_clock["_move_repair_draft"](json.dumps({"actions": actions}), {"module": "A"})
        actions = json.loads(packet)["actions"]
        assert actions == [move]
        if path == "overshoot":
            actions[0]["parameters"] = {"newLocation": "C05", "toward": "C07"}
        elif path != "cross":
            actions.append(hour)  # A fresh estimate, however long, prices nothing either.
        movement = project_move(actions)
        assert travel_clock["_clean_move"](actions, movement)

    duration = 4
    if crossing:
        join = module_joins.proposed("A", "C03", "B", "C05", 4, "")
        monkeypatch.setattr(module_joins, "between", lambda *a: join)
        view = {"destinations": [{"to": module_joins.place("B", "C05"), "ticks": 240}]}
        monkeypatch.setattr(travel, "map_view", lambda *a, **kw: {"view": view})
        trip = travel.crossing("A", "C03", "B", "C05", None)
        assert trip["minutes"] == duration == travel.clock_minutes(trip["clock_action"])
        assert travel.clock_minutes(travel.crossing("A", "C03", "B", "C05", hour)["clock_action"]) == 60
    bound = travel_clock["_bind_move_clock"](actions, movement, duration)
    if crossing:
        applied = travel.clock_minutes(bound[1])
    else:
        _, applied = travel_clock["_engine_timed_candidate"](json.dumps({"actions": bound}), duration)
    assert applied == duration
    facts = {"reason_code": "approved", "narrationStage": "after_commit", "movementOnly": movement,
             "travel_minutes": duration, "travel_time": {"owner": "engine", "minutes_applied": 60}}
    assert not travel_clock["_outside_move_scope"]("missing_action", facts)

    before = {"time": "14:32:00", "day": 7}
    deferred = travel.timed_deferred(bound[1:], duration)
    assert deferred == [_row("updateTime", timeEstimate=applied)]
    after = calculate_world_time_fields(before, travel.clock_minutes(deferred[0]))
    record = {"family": "updateTime", "receipt": {"before": before, "arrivedTick": scalar_from_calendar(after)}}
    checkpoint = {"deferred_actions": {"actions": [record]}}
    if path == "reload":
        checkpoint = json.loads(json.dumps(checkpoint))
    assert travel_clock["_transition_trip_minutes"](checkpoint) == applied
    assert after["time"] == "14:36:00"


@pytest.mark.parametrize("initial", ["rest", "omit", "plot", "dirty", "double"])
def test_first_crossing_accepts_clean_correction(project_move, travel_clock, monkeypatch, initial):
    import json
    from core.nql import travel
    from utils import module_joins

    monkeypatch.setattr(module_joins, "between", lambda *a: None)
    move = _row("updatePartyTracker", module="B")
    clean = _row("updateTime", timeEstimate=12)
    first = [move] + {
        "rest": [_row("updateTime", timeEstimate=60), _row("rest", restType="short")],
        "omit": [],
        "plot": [clean, _row("updatePlot", plotId="PP001")],
        "dirty": [_row("updateTime", timeEstimate=60, restType="short")],
        "double": [clean, clean],
    }[initial]
    for index, actions in enumerate((first, [move, clean])):
        movement = project_move(actions)
        proposed = actions[1] if len(actions) == 2 and travel_clock["_clean_move"](actions, movement) else None
        trip = travel.crossing("A", "C03", "B", "C05", proposed)
        if index == 0:
            assert proposed is None and trip["join"] is None
            packet = travel_clock["_move_repair_draft"](json.dumps({"actions": actions}), {"module": "A"})
            assert json.loads(packet)["actions"] == [move]
        else:
            assert trip["minutes"] == trip["join"]["minutes"] == 12
            assert travel_clock["_bind_move_clock"](actions, movement, trip["minutes"]) == actions
    for row in (None, _row("updateTime", timeEstimate=60, restType="short"),
                _row("updateTime", timeEstimate=True), _row("updateTime", timeEstimate=-1)):
        assert travel.crossing("A", "C03", "B", "C05", row)["join"] is None


def test_only_a_known_way_between_modules_keeps_a_longer_time(project_move, travel_clock):
    """#2577: inside a module the time of a move is the engine's, however long the draft makes it."""
    import json
    from core.nql.travel import timed_deferred

    actions = [_row("transitionLocation", newLocation="C05"), _row("updateTime", timeEstimate=12)]
    movement, engine = project_move(actions), _row("updateTime", timeEstimate=4)
    bind = travel_clock["_bind_move_clock"]
    assert bind(actions, movement, None) is actions  # the engine gave no time
    assert bind(actions, movement, 4) == [actions[0], engine]
    assert bind(actions, movement, 4, longer_stands=True) is actions
    assert bind(actions, movement, 4, hosted_removed=True)[1] == engine
    raw, applied = travel_clock["_engine_timed_candidate"](json.dumps({"actions": actions}), 4)
    assert (json.loads(raw)["actions"], applied) == ([actions[0], engine], 4)
    # One move has one clock.
    note = _row("updatePlot", plotId="PP001")
    assert timed_deferred([actions[1], note, engine, actions[1]], 4) == [engine, note]
    assert timed_deferred([note], 4) == [engine, note] and timed_deferred([actions[1], note], None) == [actions[1], note]


@pytest.mark.parametrize("route", ["local", "known", "first"])
@pytest.mark.parametrize("shape,leg,first", [
    # M move, T hour, R rest. None means a correction is required.
    # O means a row before the move: main's order check sends it back whole.
    ("M", 4, None), ("MT", 60, 60), ("TM", "O", "O"),
    ("MTT", 4, None), ("TMT", "O", "O"), ("TTM", "O", "O"),
    ("MR", 4, None), ("RM", "O", "O"),
    ("MTR", 4, None), ("MRT", 4, None), ("TMR", "O", "O"),
    ("TRM", "O", "O"), ("RMT", "O", "O"), ("RTM", "O", "O"),
    ("MZ", 4, 1), ("MN", 4, None), ("MF", 4, None),
    ("MS", 4, None), ("MB", 4, None), ("MP", 4, None),
    ("ML", 4, 2), ("MM", None, None),
    ("EM", "O", "O"), ("MQ", 4, None), ("MH", 4, None),
])
def test_original_travel_shape(project_move, travel_clock, monkeypatch, route, shape, leg, first):
    import json
    from core.nql import travel
    from utils import module_joins

    move = (_row("transitionLocation", newLocation="C05") if route == "local"
            else _row("updatePartyTracker", module="B"))
    rows = {"M": move, "R": _row("rest", restType="short"),
            "P": _row("updateTime", timeEstimate=60, restType="short")}
    values = {"T": 60, "Z": 0, "N": -2, "F": 12.5, "S": "12", "B": True, "L": 2, "E": 4}
    rows.update({code: _row("updateTime", timeEstimate=n) for code, n in values.items()})
    rows["Q"] = dict(rows["T"], restType="short")
    rows["H"] = rows["T"]  # A shorthand row after structural repair.
    actions = [rows[key].copy() for key in shape]
    movement = project_move(actions, repaired="H" in shape)
    if shape == "MM":
        assert movement is None and actions == [move, move]
        return
    if leg == "O":
        # Main's outcome: nothing is projected and the whole draft goes back.
        assert movement is None and actions == [rows[key] for key in shape]
        assert _order_check(actions) is not None
        return
    clean = travel_clock["_clean_move"](actions, movement)
    assert clean == (shape in {"M", "MT", "ML", "MZ"})
    expected = first if route == "first" else leg
    duration = 4
    if route != "local":
        join = module_joins.proposed("A", "C03", "B", "C05", 4, "") if route == "known" else None
        monkeypatch.setattr(module_joins, "between", lambda *a: join)
        view = {"destinations": [{"to": module_joins.place("B", "C05"), "ticks": 240}]}
        monkeypatch.setattr(travel, "map_view", lambda *a, **kw: {"view": view})
        proposed = actions[1] if clean and len(actions) == 2 else None
        trip = travel.crossing("A", "C03", "B", "C05", proposed)
        duration = trip["minutes"]
        assert duration == (first if route == "first" else 4)
        if expected is None:
            assert trip["join"] is None and proposed is None
            repair = travel_clock["_move_repair_draft"](json.dumps({"actions": actions}), {"module": "A"})
            assert json.loads(repair)["actions"] == [move]
            return
        assert trip["join"]["minutes"] == duration
    bound = travel_clock["_bind_move_clock"](actions, movement, duration, longer_stands=route != "local")
    if route == "local":
        expected = 4  # #2577: the engine's time, however long the draft makes it
    assert bound == [move, _row("updateTime", timeEstimate=expected)]
    if not clean:
        dropped = movement["droppedActionTypes"]
        assert dropped.count("updateTime") == len(shape) - 1 - shape.count("R")
        assert dropped.count("rest") == shape.count("R")


def _dagger_window():
    dagger = {"name": "Dagger (thrown, Dexterity)", "type": "ranged", "damageDice": "1d4",
              "damageType": "piercing", "damageBonus": 3, "attackBonus": 5, "thrown": True}
    encounter = {"creatures": [
        {"combatantId": _ACTOR, "name": "Sable", "type": "player", "currentHitPoints": 12, "faction": "party"},
        {"combatantId": "b", "name": "Bandit", "type": "enemy", "armorClass": 12,
         "currentHitPoints": 40, "maxHitPoints": 40, "faction": "hostile"}]}
    intent = {"mode": "adjudicated", "action": "attack", "actorId": _ACTOR, "targetId": "b",
              "abilityRow": {"family": "attacksAndSpellcasting", "index": 0, "combatantId": _ACTOR},
              "targets": [{"combatantId": "b"}]}
    return encounter, {"Sable": {"attacksAndSpellcasting": [dagger]}}, intent


@pytest.mark.parametrize("mode,asked,expected,faces,hp", [
    ("advantage", "1d4", "2d4", [3, 2], 32),
    ("advantage", "2d4", "2d4", [3, 2], 32),
    ("disadvantage", "2d8", "1d4", [3], 34),
])
@pytest.mark.parametrize("omit", [False, True])
def test_adjudicated_dagger_follows_the_roll_across_reload(tmp_path, mode, asked, expected, faces, hp, omit):
    from core.combat import resolver
    from core.managers import combat_orchestrator as co, combat_transaction as ct

    enc, sheets, intent = _dagger_window()
    if omit:
        intent.pop("abilityRow")
        intent.update(ability="Dagger (thrown, Dexterity)", weaponName="Dagger")
    first = dict(intent, attackMode=mode, requiresPlayerInput={"kind": "roll", "phase": "attack", "die": "2d20"})
    co._bind_weapon_rows({"intents": [first]}, enc, sheets, set())
    assert first["abilityRow"]["index"] == 0
    path = _pending_file(tmp_path, [{"playerInput": "Throw"}])
    ct.record_pending_player_request(str(path), "t", "Attack", requested_roll="2d20", requested_phase="attack",
                                     weapon_roll=co._weapon_question(enc, sheets, first))
    assert ct.append_pending_player_input(str(path), "t", "8 20")
    second = dict(intent, requiresPlayerInput={"kind": "roll", "phase": "damage", "die": asked, "prompt": asked})
    co._attach_answered_rolls({"intents": [second]}, enc, {"playerExchanges": _exchanges(path)}, {1: [[8, 20]]})
    proof = co._weapon_question(enc, sheets, second)
    request = second["requiresPlayerInput"]
    assert co._typed_roll(request) == expected
    assert request.get("prompt") == (asked if asked == expected else None)
    ct.record_pending_player_request(str(path), "t", co._request_text(request), requested_roll=expected,
                                     requested_phase="damage", weapon_roll=proof, verified_faces=[[8, 20]])
    assert ct.append_pending_player_input(str(path), "t", " ".join(map(str, faces)))
    for declared in (-1, -23, 0, 8):
        final = dict(intent, targets=[{"combatantId": "b", "hpDelta": declared}])
        co._attach_answered_rolls({"intents": [final]}, enc, {"playerExchanges": _exchanges(path)}, {2: [faces]})
        resolution = resolver.resolve_adjudicated(enc, sheets, final, resolver.DeterministicRollSource({}), "turn")
        assert not resolution["violations"]
        assert resolution["creatureDeltas"]["b"]["currentHitPoints"] == hp
        assert [r["value"] for r in resolution["event"]["rolls"]] == [8, 20] + faces


def test_adjudicated_weapon_miss_pool_and_rowless_control():
    from core.combat import resolver
    from core.managers import combat_orchestrator as co

    enc, sheets, intent = _dagger_window()
    intent["targets"][0]["hpDelta"] = -23
    rolls = resolver.DeterministicRollSource({"d4": [3, 2]})

    def hp():
        result = resolver.resolve_adjudicated(enc, sheets, intent, rolls, "turn")
        assert not result["violations"]
        return result["creatureDeltas"]["b"]["currentHitPoints"]

    intent["answeredRolls"] = [{"purpose": "attack", "terms": [[1, 20]], "faces": [[1]]}]
    intent["requiresPlayerInput"] = {"kind": "roll", "phase": "damage", "die": "1d4"}
    co._weapon_question(enc, sheets, intent)
    assert "requiresPlayerInput" not in intent
    assert hp() == 40
    sheets["Bandit"] = {"damageResistances": ["piercing"]}
    intent["answeredRolls"][0]["faces"] = [[20]]
    assert hp() == 36
    assert rolls.remaining("d4") == 0
    intent.pop("abilityRow")
    assert hp() == 17
    intent["targets"][0]["hpDelta"] = -9999
    assert hp() == 0


@pytest.mark.parametrize("source", ["game", "player"])
def test_adjudicated_native_fallback_keeps_damage(tmp_path, source):
    from core.combat import resolver
    from core.managers import combat_orchestrator as co, combat_transaction as ct

    enc, sheets, intent = _dagger_window()
    row = sheets["Sable"]["attacksAndSpellcasting"][0]
    record = resolver.open_player_weapon_attack(enc, sheets, intent, row)
    record.update(phase="damage", ready=True, critical=True, hit=True,
                  faces={"attack": [20], "damageFaces": [3, 2], "damage": 5}, sources={"damage": source})
    path = _pending_file(tmp_path, [{"playerInput": "Attack", "dmRequest": "Damage",
                                    "requestedPhase": "damage", "requestedDie": "2d4"}])
    ct.write_weapon_attack(str(path), "t", record, answer="3 2",
                           rolled_faces=[[3, 2]] if source == "game" else None)
    pending = ct.write_weapon_attack(str(path), "t", None, keep_damage_receipt=True)
    intent["targets"][0]["hpDelta"] = -23
    co._attach_answered_rolls({"intents": [intent]}, enc, pending)
    co._validate_unrolled_player_damage({"intents": [intent]}, enc, sheets, pending)
    result = resolver.resolve_adjudicated(enc, sheets, intent, resolver.DeterministicRollSource({}), "turn")
    assert not result["violations"]
    assert result["creatureDeltas"]["b"]["currentHitPoints"] == 32
    assert "codeWeaponDamage" not in result["event"]["intent"]


def test_adjudicated_weapon_ignores_invented_faces_and_uses_both_real_swings():
    from core.combat import resolver
    from core.managers import combat_orchestrator as co

    enc, sheets, intent = _dagger_window()
    intent.update(attacks=2, codeWeaponDamage={"damage": 20},
                  answeredRolls=[{"purpose": "damage", "terms": [[1, 4]], "faces": [[4]]}])
    intent["targets"][0]["hpDelta"] = -23
    co._attach_answered_rolls({"intents": [intent]}, enc, {})
    assert "answeredRolls" not in intent and "codeWeaponDamage" not in intent
    intent["answeredRolls"] = [
        {"purpose": "attack", "terms": [[1, 20]], "faces": [[20]]},
        {"purpose": "damage", "terms": [[2, 4]], "faces": [[3, 2]]},
        {"purpose": "attack", "terms": [[1, 20]], "faces": [[18]]},
        {"purpose": "damage", "terms": [[1, 4]], "faces": [[1]]},
    ]
    result = resolver.resolve_adjudicated(enc, sheets, intent, resolver.DeterministicRollSource({}), "turn")
    assert not result["violations"]
    assert result["creatureDeltas"]["b"]["currentHitPoints"] == 28


def test_old_short_critical_ask_keeps_the_face_and_draws_only_the_missing_die():
    from core.combat import resolver

    enc, sheets, intent = _dagger_window()
    intent.update(answeredRolls=[{"purpose": "attack", "terms": [[1, 20]], "faces": [[20]]},
                                 {"purpose": "damage", "terms": [[1, 4]], "faces": [[3]]}])
    for declared in (-1, -23):
        intent["targets"][0]["hpDelta"] = declared
        rolls = resolver.DeterministicRollSource({"d4": [2]})
        result = resolver.resolve_adjudicated(enc, sheets, intent, rolls, "turn")
        assert not result["violations"]
        assert result["creatureDeltas"]["b"]["currentHitPoints"] == 32
        assert [r["value"] for r in result["event"]["rolls"]] == [20, 3, 2]


def test_automatic_adjudicated_enemy_uses_sheet_and_persisted_dice():
    from core.combat import resolver

    enc, sheets, intent = _dagger_window()
    enc["creatures"][0].update(type="enemy", faction="hostile")
    row = sheets["Sable"]["attacksAndSpellcasting"][0]
    row["onHit"] = {"damage": [{"damageDice": "1d6", "damageType": "fire"}]}
    for declared in (-1, -23):
        intent["targets"][0]["hpDelta"] = declared
        rolls = resolver.DeterministicRollSource({"d4": [3], "d6": [5]})
        result = resolver.resolve_adjudicated(enc, sheets, intent, rolls, "turn")
        assert not result["violations"]
        assert result["creatureDeltas"]["b"]["currentHitPoints"] == 29


def test_adjudicated_native_miss_cannot_become_a_declared_hit(tmp_path):
    from core.combat import resolver
    from core.managers import combat_orchestrator as co, combat_transaction as ct

    enc, sheets, intent = _dagger_window()
    row = sheets["Sable"]["attacksAndSpellcasting"][0]
    record = resolver.open_player_weapon_attack(enc, sheets, intent, row)
    record["faces"]["attack"] = [1]
    assert not co._finish_weapon_roll(enc, sheets, record, row, "attack")
    assert record["ready"] and not record["hit"]
    path = _pending_file(tmp_path, [{"playerInput": "Attack", "dmRequest": "Roll",
                                    "requestedPhase": "attack", "requestedDie": "1d20"}])
    ct.write_weapon_attack(str(path), "t", record, answer="1")
    pending = ct.write_weapon_attack(str(path), "t", None, keep_damage_receipt=True)
    intent["targets"][0]["hpDelta"] = -23
    co._attach_answered_rolls({"intents": [intent]}, enc, pending)
    co._validate_unrolled_player_damage({"intents": [intent]}, enc, sheets, pending)
    result = resolver.resolve_adjudicated(enc, sheets, intent, resolver.DeterministicRollSource({}), "turn")
    assert not result["violations"]
    assert result["creatureDeltas"]["b"]["currentHitPoints"] == 40


@pytest.mark.parametrize("dice, hit, critical, end", [
    ("bound 5", False, False, 19), ("bound 14", True, False, 13), ("bound 20", True, True, 13),
    ("typed 5", False, False, 19), ("typed 14", True, False, 13), ("none", None, None, 13)])
def test_a_blow_the_dice_decided_keeps_its_verdict_when_the_turn_was_corrected(tmp_path, dice, hit, critical, end):
    """The corrected plan comes back as a ruling with hpDelta 0: the event and the storyteller's fact still say miss."""
    from core.ai import combat_narration
    from core.combat import resolver
    from core.managers import combat_orchestrator as co, combat_transaction as ct

    hook = {"name": "Billhook", "type": "melee", "damageDice": "1d10", "damageType": "slashing", "damageBonus": 3,
            "attackBonus": 5}
    enc = {"creatures": [
        {"combatantId": _ACTOR, "name": "Ysolde Karr", "type": "player", "currentHitPoints": 12, "faction": "party"},
        {"combatantId": "eel", "name": "Pan Eel", "type": "enemy", "armorClass": 12, "currentHitPoints": 19,
         "maxHitPoints": 19, "faction": "hostile"}]}
    sheets = {"Ysolde Karr": {"attacksAndSpellcasting": [hook]}}
    intent = {"mode": "adjudicated", "action": "attack", "actorId": _ACTOR, "targetId": "eel", "ability": "Billhook",
              "abilityRow": {"family": "attacksAndSpellcasting", "index": 0, "combatantId": _ACTOR},
              "targets": [{"combatantId": "eel", "hpDelta": 0 if hit is False else -6}]}
    how, _, face = dice.partition(" ")
    rolls = resolver.DeterministicRollSource({"d10": [3] if how != "bound" else []})
    if how == "bound":  # the engine's own swing, finished before the plan was corrected
        row = sheets["Ysolde Karr"]["attacksAndSpellcasting"][0]
        record = resolver.open_player_weapon_attack(enc, sheets, intent, row)
        record["faces"]["attack"] = [int(face)]
        path = _pending_file(tmp_path, [{"playerInput": "I strike the eel", "dmRequest": "Roll",
                                         "requestedPhase": "damage" if hit else "attack", "requestedDie": "1d20"}])
        if co._finish_weapon_roll(enc, sheets, record, row, "attack"):
            record.update(phase="damage", ready=True, sources={"damage": "game"})
            record["faces"].update(damageFaces=[1, 2] if critical else [3], damage=3)
        assert (record["hit"], record["critical"]) == (hit, critical)
        ct.write_weapon_attack(str(path), "t", record, answer=face)
        pending = ct.write_weapon_attack(str(path), "t", None, keep_damage_receipt=True)
        co._attach_answered_rolls({"intents": [intent]}, enc, pending)
        assert intent["codeWeaponDamage"]["hit"] is hit
    elif how == "typed":
        intent["answeredRolls"] = [{"purpose": "attack", "terms": [[1, 20]], "faces": [[int(face)]]}]
    result = resolver.resolve_adjudicated(enc, sheets, intent, rolls, "turn")
    assert not result["violations"] and result["creatureDeltas"]["eel"]["currentHitPoints"] == end
    event = resolver.resolution_from_event(enc, sheets, result["event"])["event"]  # as the journal gives it back
    assert (event["outcome"].get("hit"), event["outcome"].get("critical")) == (hit, critical)
    fact = combat_narration._fact_event(event, combat_narration._creature_map(enc))
    assert fact["kind"] == "adjudicated" and (fact.get("hit"), fact.get("critical")) == (hit, critical)
    told = {None: "Ysolde Karr uses Billhook on Pan Eel.", True: "Ysolde Karr attacks Pan Eel with Billhook and hits.",
            False: "Ysolde Karr attacks Pan Eel with Billhook and misses."}
    assert combat_narration.render_committed_events(enc, [event]) == told[hit]


@pytest.mark.parametrize("face, hit", [(5, False), (14, True)])
def test_the_stand_in_sentence_tells_a_spell_attacks_verdict_too(face, hit):
    """A spell attack resolves as a ruling whose event has always carried hit; the sentence now says it."""
    from core.ai import combat_narration
    from core.combat import resolver

    enc = {"creatures": [
        {"combatantId": _ACTOR, "name": "Ysolde Karr", "type": "player", "currentHitPoints": 12, "faction": "party"},
        {"combatantId": "eel", "name": "Pan Eel", "type": "enemy", "armorClass": 12, "currentHitPoints": 19,
         "maxHitPoints": 19, "faction": "hostile"}]}
    sheets = {"Ysolde Karr": {"level": 1, "spellcasting": {
        "ability": "Intelligence", "spellAttackBonus": 5, "spells": {"cantrips": ["Ray of Frost"]}}}}
    intent = {"mode": "adjudicated", "action": "cast", "actorId": _ACTOR, "targetId": "eel", "ability": "Ray of Frost",
              "targets": [{"combatantId": "eel", "hpDelta": 0}]}
    spell = resolver.player_spell_attack_entry(enc, sheets, intent)
    record = resolver.open_player_spell_attack(enc, sheets, intent, spell)
    record["faces"].update(attack=[face], **({"damage": 6} if hit else {}))
    event = resolver.resolve_player_spell_attack(
        enc, sheets, intent, record, "turn", resolver.DeterministicRollSource({}))["event"]
    fact = combat_narration._fact_event(event, combat_narration._creature_map(enc))
    assert (fact["kind"], fact["hit"], fact["targets"][0]["hpAfter"]) == ("adjudicated", hit, 13 if hit else 19)
    assert combat_narration.render_committed_events(enc, [event]) == (
        "Ysolde Karr attacks Pan Eel with Ray of Frost and %s." % ("hits" if hit else "misses"))


def test_a_ruled_blow_at_two_targets_names_no_single_verdict():
    from core.combat import resolver

    enc, sheets, intent = _dagger_window()
    enc["creatures"].append(dict(enc["creatures"][1], combatantId="c", name="Lookout"))
    intent.update(targets=[{"combatantId": "b", "hpDelta": 0}, {"combatantId": "c", "hpDelta": 0}],
                  answeredRolls=[{"purpose": "attack", "terms": [[1, 20]], "faces": [[1]]}])
    result = resolver.resolve_adjudicated(enc, sheets, intent, resolver.DeterministicRollSource({}), "turn")
    assert not result["violations"] and "hit" not in result["event"]["outcome"]


@pytest.mark.parametrize("duplicate", [False, True])
def test_adjudicated_unknown_or_ambiguous_weapon_needs_a_row(duplicate):
    from core.combat import resolver
    from core.managers import combat_orchestrator as co

    enc, sheets, intent = _dagger_window()
    ref = intent.pop("abilityRow")
    rows = sheets["Sable"]["attacksAndSpellcasting"]
    if duplicate:
        rows.append(dict(rows[0]))
    intent["weaponName"] = rows[0]["name"] if duplicate else "Dagger"
    intent["targets"][0]["hpDelta"] = -23
    result = resolver.resolve_adjudicated(enc, sheets, intent, resolver.DeterministicRollSource({}), "t")
    assert result["violations"] and not result["creatureDeltas"]
    unresolved = set()
    for attempt in (intent, dict(intent, weaponName=None)):
        with pytest.raises(co.CombatIntentError) as exc:
            co._bind_weapon_rows({"intents": [attempt]}, enc, sheets, unresolved)
        assert exc.value.feedback["weaponRowAmbiguous"]
        assert [r["name"] for r in exc.value.feedback["legalRows"]].count(rows[0]["name"]) == len(rows)
    intent["abilityRow"] = ref
    co._bind_weapon_rows({"intents": [intent]}, enc, sheets, unresolved)


@pytest.mark.parametrize("partial", [False, True])
def test_adjudicated_empty_damage_pool_reopens_missing_faces(tmp_path, partial):
    from core.combat import resolver
    from core.managers import combat_orchestrator as co, combat_transaction as ct

    enc, sheets, intent = _dagger_window()
    intent["targets"][0]["hpDelta"] = -23
    answers = [{"purpose": "attack", "terms": [[1, 20]], "faces": [[20]]}]
    if partial:
        answers.append({"purpose": "damage", "terms": [[1, 4]], "faces": [[3]]})
    rolls = resolver.DeterministicRollSource({})
    result = resolver.resolve_adjudicated(enc, sheets, dict(intent, answeredRolls=answers), rolls, "t")
    assert not result["creatureDeltas"] and not result["charDeltas"] and not result["effectOps"]
    recovery = result["weaponRequest"]
    request = recovery["request"]
    faces = [2] if partial else [3, 2]
    path = _pending_file(tmp_path, [{"playerInput": "Throw"}])
    ct.record_pending_player_request(str(path), "t", co._request_text(request), requested_roll=co._typed_roll(request),
                                     requested_phase="damage", weapon_roll=recovery["weaponRoll"])
    card = co.open_roll_request({"playerExchanges": _exchanges(path)})
    assert card["phase"] == "damage" and card["dice"] == [{"count": len(faces), "sides": 4}]
    assert ct.append_pending_player_input(str(path), "t", " ".join(map(str, faces)))
    co._attach_answered_rolls({"intents": [intent]}, enc, {"playerExchanges": _exchanges(path)}, {1: [faces]})
    result = resolver.resolve_adjudicated(enc, sheets, intent, rolls, "t")
    assert not result["violations"]
    assert result["creatureDeltas"]["b"]["currentHitPoints"] == 32


def test_adjudicated_unnamed_attack_damage_ceiling():
    from core.combat import resolver

    enc, sheets, intent = _dagger_window()
    intent.pop("abilityRow")
    enc["creatures"][1]["type"] = "npc"
    sheets["Bandit"] = {"temporaryHitPoints": 5, "hitPoints": 40, "maxHitPoints": 40}
    intent["targets"][0]["hpDelta"] = -9999
    result = resolver.resolve_adjudicated(enc, sheets, intent, resolver.DeterministicRollSource({}), "t")
    assert any(n["kind"] == "unnamedDamageLimit" and n["allowed"] == -45
               for n in result["event"]["normalizations"])


_RETREAT_TEXT = (
    "After this retreat the downed companions remain with the party, unconscious until actual recovery. "
    "Do not describe them as left behind, captured or needing retrieval."
)


@pytest.fixture
def retreat_close(monkeypatch, tmp_path):
    import json
    from core.managers import combat_manager as combat

    monkeypatch.chdir(tmp_path)
    party = {"partyNPCs": [{"name": "Gareth", "occupantId": "occ:g"}]}
    rows = [
        dict(combatantId="p", name="Mira", faction="party", type="player",
             currentHitPoints=5, status="defeated", resolution="fled"),
        dict(combatantId="g", name="Gareth", faction="party", type="npc",
             currentHitPoints=0, status="unconscious"),
        dict(combatantId="e", name="Captain", faction="hostile", type="npc",
             currentHitPoints=0, status="unconscious"),
        dict(combatantId="w", name="Warrior", faction="hostile", type="enemy",
             currentHitPoints=22, status="alive"),
    ]
    participants = [dict(combatantId=c["combatantId"], participation="active", initiativeEligible=True)
                    for c in rows]
    encounter = dict(creatures=rows, combatState={"pipelineMode": "agentic"},
                     sceneFacts=dict(contractVersion="typed-agentic-v1", participants=participants))
    sheets = {"Gareth": dict(name="Gareth", hitPoints=0, maxHitPoints=12, status="unconscious")}
    monkeypatch.setattr(combat, "_end_state_sheets", lambda enc, paths=None: sheets)
    path = Path("modules/encounters/encounter_TW05-E4.json")
    path.parent.mkdir(parents=True)

    def close():
        path.write_text(json.dumps(encounter))
        Path("party_tracker.json").write_text(json.dumps(party))
        return combat.closed_combat_marker("TW05-E4", "Summary")

    return encounter, sheets, party, close


@pytest.mark.parametrize("case", [
    "flight", "matched_id", "yield", "defeat", "still_fighting", "observer", "departed",
    "hostile", "removed", "different_id", "duplicate", "unknown_sheet", "recovered", "dead", "legacy",
])
def test_retreat_close_only_names_real_withdrawal(retreat_close, case):
    from core.managers import combat_manager as combat

    encounter, sheets, party, close = retreat_close
    player, npc = encounter["creatures"][:2]
    member = encounter["sceneFacts"]["participants"][1]
    if case == "matched_id":
        npc["occupantId"] = "occ:g"
    elif case == "yield":
        player["resolution"] = "yielded"
    elif case == "defeat":
        player.update(currentHitPoints=0, status="unconscious", resolution=None)
    elif case == "still_fighting":
        player.update(status="alive", resolution=None)
    elif case in ("observer", "departed"):
        member.update(initiativeEligible=False, participation=case)
    elif case == "hostile":
        npc["faction"] = "hostile"
    elif case == "removed":
        party["partyNPCs"].clear()
    elif case == "different_id":
        npc["occupantId"] = "occ:other"
    elif case == "duplicate":
        party["partyNPCs"] *= 2
    elif case == "unknown_sheet":
        sheets.clear()
    elif case == "recovered":
        sheets["Gareth"].update(hitPoints=12, status="alive")
    elif case == "dead":
        npc["status"] = "dead"
    elif case == "legacy":
        encounter.pop("sceneFacts")
    marker = close()
    expected = case in ("flight", "matched_id")
    assert combat._retreat_together(encounter, sheets) is expected
    ordinary = combat.render_combat_record_marker("Combat Summary: Summary", "agentic",
                                                  end_state=combat.combat_end_state(encounter, sheets))
    assert marker == ordinary + ("\n" + _RETREAT_TEXT if expected else "")
    assert close() == marker


def test_retreat_summary_instruction_only_in_model_request(retreat_close, monkeypatch):
    from contextlib import nullcontext
    from core.managers import combat_manager as combat, combat_transaction
    from core.effects import clock
    from core.nql import event_xp
    import model_config

    encounter, sheets, party, close = retreat_close
    close()
    monkeypatch.setattr(model_config, "MODEL_PROVIDER", "openai")
    monkeypatch.setattr(combat.config, "COMBAT_SUMMARY_GPT54MINI_NONE", {"model": "stub"}, raising=False)
    calls = []

    class StopAtSend(BaseException):
        pass

    def capture(task, sender, **kwargs):
        assert task == "T041"
        calls.append(kwargs["messages"])
        raise StopAtSend()

    monkeypatch.setattr(combat, "capture_and_fanout", capture)
    monkeypatch.setattr(clock, "scalar_from_calendar", lambda world: 0)
    monkeypatch.setattr(combat_transaction, "exit_effect_clock", lambda *a, **k: None)
    monkeypatch.setattr(combat_transaction, "recover_ammunition", lambda *a, **k: {})
    monkeypatch.setattr(event_xp, "settle_combat", lambda *a, **k: ("0", encounter, None))
    monkeypatch.setattr(combat, "completion_lease", lambda *a, **k: nullcontext(encounter))
    monkeypatch.setattr(combat, "safe_write_json", lambda *a, **k: True)
    encounter["combatState"]["completion"] = {}
    path = "modules/encounters/encounter_TW05-E4.json"
    for resolution in ("yielded", "fled"):
        encounter["creatures"][0]["resolution"] = resolution
        history = []
        for attempt in range(2):  # resume after the XP line was stored
            with pytest.raises(StopAtSend):
                combat._complete_agentic_combat(encounter, path, {}, history, {}, party, "TW05-E4", "")
            assert len(history) == 1 and _RETREAT_TEXT not in history[0]["content"]
    assert calls[0] == calls[1] and calls[2] == calls[3]
    assert calls[2][0]["content"] == calls[0][0]["content"] + " " + _RETREAT_TEXT
    assert calls[2][1:] == calls[0][1:]


@pytest.fixture
def resting_party(check_world, tmp_path, monkeypatch):
    import json
    from core.managers import effects_runtime, rest_manager

    monkeypatch.chdir(tmp_path)
    party = {"partyMembers": ["Mira"], "partyNPCs": [{"name": "Gareth"}, {"name": "Kael"}],
             "worldConditions": {"currentLocationId": "NC01"}}
    for name, role, hp, maximum in (("Mira", "Ranger", 7, 12), ("Gareth", "Ranger", 6, 12),
                                    ("Kael", "Bard", 9, 9)):
        sheet = {"name": name, "class": role, "level": 1, "abilities": {"constitution": 14},
                 "hitPoints": hp, "maxHitPoints": maximum,
                 "spellcasting": {"spellSlots": {"level1": {"current": 1, "max": 2}}}}
        (tmp_path / (name + ".json")).write_text(json.dumps(sheet))

    def resolve(name):
        path = tmp_path / (name + ".json")
        if not path.exists():
            raise effects_runtime.EffectsRuntimeError("Missing fixture sheet")
        return name, "player" if name == "Mira" else "npc", str(path), json.loads(path.read_text())

    monkeypatch.setattr(effects_runtime, "_resolve_character", resolve)
    monkeypatch.setattr(effects_runtime, "process_effect_lifecycle", lambda *a, **kw: None)
    monkeypatch.setattr(rest_manager.game_clock, "clock_tick", lambda: 100)
    monkeypatch.setattr(rest_manager.game_clock, "declared_tick", lambda party: 100)
    return party, lambda name: resolve(name)[3]


def _change_rest_sheet(read, name="Gareth", **changes):
    import json
    Path(name + ".json").write_text(json.dumps(dict(read(name), **changes)))


def test_rest_receipt_includes_wounded_companion_after_reload(resting_party, monkeypatch):
    from core.managers import rest_manager as rest

    party, read = resting_party
    _change_rest_sheet(read, hitDice={"d10": 0})
    first = rest.execute_rest("short", party)
    assert first["success"], first
    lines = rest.rest_outcome_lines(first)
    assert lines["line"] == (
        "Rest: short rest applied by the rules engine. Gareth: HP 6/12; "
        "Kael: nothing to recover; Mira: 1 Hit Die left to spend.")
    assert lines["summary"] == "Rest: Gareth: HP 6/12; Kael: nothing to recover; Mira: 1 Hit Die left to spend."
    assert not lines["receipt"] and read("Gareth")["hitPoints"] == 6
    from web import shared_state
    sent = []
    monkeypatch.setattr(shared_state, "_player_output_sink", sent.append)
    checks_runtime._show_check_receipt(lines["summary"])
    assert [(e["type"], e["content"]) for e in sent] == [("system", lines["summary"])]
    assert roll_prompt.current() is None
    assert read("Gareth")["hitDice"]["d10"] == 0
    offer, = checks_state.settle_rest_offers(100)
    assert offer["characterId"] == "char:mira"
    delayed = rest.execute_rest("short", party, hit_dice={"char:mira": 1},
                                faces={"Mira": [7]}, after_rest=offer["restId"])
    assert delayed["success"], delayed
    assert read("Mira")["hitPoints"] == 12 and read("Mira")["hitDice"]["d10"] == 0
    assert not checks_state.rest_offers() and not rest.rest_outcome_lines(delayed)["summary"]
    assert "Gareth: HP 6/12" in delayed["message"]
    second = rest.execute_rest("short", party)
    assert rest.rest_outcome_lines(second)["summary"] == (
        "Rest: Gareth: HP 6/12; Kael: nothing to recover; Mira: nothing to recover.")
    assert read("Gareth")["spellcasting"]["spellSlots"]["level1"]["current"] == 1


@pytest.mark.parametrize("combined", [False, True])
def test_rest_companion_spend_and_long_refill(resting_party, combined):
    from core.managers import rest_manager as rest

    party, read = resting_party
    spend = {"char:gareth": 1}
    if combined:
        spend["char:mira"] = 1
    assert rest.player_hit_dice(party, spend) == (("Mira", 10, 1) if combined else None)
    result = rest.execute_rest("short", party, hit_dice=spend, faces={"Mira": [7]} if combined else None)
    assert result["success"], result
    assert len(result["hit_dice_receipts"]) == len(spend)
    assert "Gareth: hit points (hit dice)" in result["message"]
    assert 9 <= read("Gareth")["hitPoints"] <= 12 and read("Gareth")["hitDice"]["d10"] == 0
    assert read("Mira")["hitPoints"] == (12 if combined else 7)
    assert bool(checks_state.rest_offers()) == (not combined)
    long = rest.execute_rest("long", party)
    assert long["success"], long
    assert not checks_state.rest_offers()
    for name, die in (("Mira", "d10"), ("Gareth", "d10"), ("Kael", "d8")):
        sheet = read(name)
        assert sheet["hitPoints"] == sheet["maxHitPoints"]
        assert sheet["spellcasting"]["spellSlots"]["level1"]["current"] == 2
        assert sheet["hitDice"][die] == 1


def test_automatic_companion_die_once_from_legacy_sheet(resting_party, monkeypatch):
    from core.managers import rest_manager as rest
    from core.nql import checks

    party, read = resting_party
    seed = Mock(return_value=(1, 2))
    monkeypatch.setattr(checks, "fresh_seed", seed)
    assert "hitDice" not in read("Gareth")
    assert rest.player_hit_dice(party, {}) is None
    result = rest.execute_rest("short", party)
    assert result["success"], result
    receipt = rest.rest_outcome_lines(result)
    assert "Gareth: hit points (hit dice)" in receipt["summary"]
    assert receipt["receipt"] == (
        "Gareth spends 1 hit die (d10 +2 Constitution each, at least 1): rolled 8 (the game rolled), "
        "regains 6 hit points (12/12); d10 hit dice left: 0.")
    assert receipt["line"].count(receipt["receipt"]) == 1
    assert read("Gareth")["hitPoints"] == 12 and read("Gareth")["hitDice"] == {"d10": 0}
    assert read("Mira")["hitPoints"] == 7 and "hitDice" not in read("Mira")
    assert read("Kael")["hitPoints"] == 9 and "hitDice" not in read("Kael")
    assert roll_prompt.current() is None
    _change_rest_sheet(read, hitPoints=6)
    again = rest.execute_rest("short", party)
    assert again["success"] and not again["hit_dice_receipts"]
    seed.assert_called_once()
    long = rest.execute_rest("long", party)
    assert long["success"] and not long["hit_dice_receipts"]
    assert read("Gareth")["hitPoints"] == 12 and read("Gareth")["hitDice"]["d10"] == 1


@pytest.mark.parametrize("changes", [
    {"hitPoints": 12}, {"hitPoints": 0}, {"status": "dead"}, {"status": "unconscious"},
    {"condition": "unconscious"}, {"condition_affected": ["Unconscious"]},
    {"temporaryEffects": [{"conditions": ["unconscious"]}]}, {"class": None},
    {"class": "Commoner"}, {"level": 0}, {"abilities": {}}, {"hitDice": {"d10": 0}},
    {"hitDice": {"d10": 2}}, {"hitDice": {"d10": True}}, {"hitDice": {"d8": 1}},
    {"hitDice": None},
])
def test_companion_auto_spend_requires_verified_pool_and_conscious_wound(resting_party, changes):
    from core.managers import rest_manager as rest

    party, read = resting_party
    _change_rest_sheet(read, **changes)
    before = read("Gareth")
    result = rest.execute_rest("short", party)
    assert result["success"], result
    assert not result["hit_dice_receipts"] and read("Gareth") == before


@pytest.mark.parametrize("case", ["missing", "duplicate", "player", "absent_root", "bystander"])
def test_companion_auto_spend_requires_party_identity(resting_party, case):
    from core.managers import effects_runtime, rest_manager as rest

    party, read = resting_party
    if case == "missing":
        party["partyNPCs"] = [{"name": "Missing"}, {"name": "Kael"}]
        with pytest.raises(effects_runtime.EffectsRuntimeError):
            read("Missing")
    elif case == "duplicate":
        party["partyNPCs"].append({"name": "Gareth"})
    elif case == "player":
        party["partyMembers"].append("Gareth")
        party["partyNPCs"].append({"name": "Mira"})
    elif case == "absent_root":
        party["partyMembers"] = []
    else:
        party["partyNPCs"] = [{"name": "Kael"}]
    result = rest.execute_rest("short", party)
    assert result["success"] and not result["hit_dice_receipts"]
    assert read("Mira")["hitPoints"] == 7 and read("Gareth")["hitPoints"] == 6


@pytest.mark.parametrize("explicit, left", [(None, 2), (1, 2), (2, 1)])
def test_two_companions_and_explicit_override(resting_party, explicit, left):
    from core.managers import rest_manager as rest

    party, read = resting_party
    _change_rest_sheet(read, level=3, maxHitPoints=28, hitDice={"d10": 3})
    _change_rest_sheet(read, "Kael", hitPoints=8)
    request = {} if explicit is None else {"char:gareth": explicit}
    result = rest.execute_rest("short", party, hit_dice=request)
    assert result["success"], result
    assert read("Gareth")["hitDice"]["d10"] == left
    assert read("Kael")["hitPoints"] == 9 and read("Kael")["hitDice"]["d8"] == 0
    assert len(result["hit_dice_receipts"]) == 2
    assert request == ({} if explicit is None else {"char:gareth": explicit})
    offer, = checks_state.settle_rest_offers(100)
    delayed = rest.execute_rest("short", party, hit_dice={"char:mira": 1},
                                faces={"Mira": [7]}, after_rest=offer["restId"])
    assert delayed["success"] and len(delayed["hit_dice_receipts"]) == 1
    assert read("Gareth")["hitDice"]["d10"] == left


def test_held_player_roll_delays_both_spends(resting_party, monkeypatch):
    import json
    from core.managers import rest_manager as rest

    party, read = resting_party
    Path("party_tracker.json").write_text(json.dumps(party))
    request = {"char:mira": 1}
    assert rest.player_hit_dice(party, request) == ("Mira", 10, 1)
    checks_state.hold_rest({"characterName": "Mira", "die": 10, "count": 1,
                            "restType": "short", "hitDice": request})
    shown = []
    monkeypatch.setattr(checks_runtime, "_show_check_receipt", shown.append)
    assert read("Gareth")["hitPoints"] == 6
    assert checks_runtime.settle_pending_rest("7", [])["settled"]
    assert not checks_runtime.settle_pending_rest("7", [])["pending"]
    assert read("Mira")["hitPoints"] == 12 and read("Gareth")["hitPoints"] >= 9
    assert read("Mira")["hitDice"] == read("Gareth")["hitDice"] == {"d10": 0}
    assert len(shown) == 2 and shown[1].count("spends 1 hit die") == 2
    assert not checks_state.rest_offers()


def test_automatic_spend_rolled_back_with_party_write(resting_party, monkeypatch):
    from core.managers import currency_transfer, rest_manager as rest

    party, read = resting_party
    before = {name: read(name) for name in ("Gareth", "Mira", "Kael")}
    write = currency_transfer.safe_write_json

    def fail_last(path, data):
        return False if Path(path).stem == "Mira" else write(path, data)

    monkeypatch.setattr(currency_transfer, "safe_write_json", fail_last)
    result = rest.execute_rest("short", party)
    assert not result["success"] and not checks_state.rest_offers()
    assert {name: read(name) for name in before} == before


def test_downed_only_spend_has_no_roll_or_applied_summary(resting_party):
    from core.managers import rest_manager as rest

    party, read = resting_party
    _change_rest_sheet(read, hitPoints=0, hitDice={"d10": 1})
    for request in ({"char:gareth": 1}, None):
        result = rest.execute_rest("short", party, hit_dice=request)
        assert result["success"], result
        lines = rest.rest_outcome_lines(result)
        assert bool(lines["refused"]) == bool(request)
        assert not lines["receipt"] and lines["summary"].startswith("Rest: Gareth: HP 0/12;")
        assert read("Gareth")["hitPoints"] == 0 and read("Gareth")["hitDice"] == {"d10": 1}


def test_refused_explicit_companion_spend_has_no_automatic_retry(resting_party):
    from core.managers import rest_manager as rest

    party, read = resting_party
    result = rest.execute_rest("short", party, hit_dice={"char:gareth": 2})
    assert result["success"] and "Gareth" in result["hit_dice_refused"]
    assert not result["hit_dice_receipts"] and read("Gareth")["hitPoints"] == 6
    assert rest.execute_rest("short", party)["hit_dice_receipts"]


@pytest.mark.parametrize("left, requested", [(0, 1), (1, 2)])
def test_explicit_companion_refusal_does_not_block_automatic_die(resting_party, left, requested):
    from core.managers import rest_manager as rest

    party, read = resting_party
    _change_rest_sheet(read, hitDice={"d10": left})
    _change_rest_sheet(read, "Kael", hitPoints=8, level=2, hitDice={"d8": 2})
    result = rest.execute_rest("short", party, hit_dice={"char:gareth": requested})
    assert result["success"], result
    assert read("Kael")["hitPoints"] == 9 and read("Kael")["hitDice"] == {"d8": 1}
    assert set(result["hit_dice_refused"]) == {"Gareth"}
    assert f"cannot spend {requested}" in result["hit_dice_refused"]["Gareth"]
    assert read("Gareth")["hitPoints"] == 6 and read("Gareth")["hitDice"] == {"d10": left}
    assert read("Mira")["hitPoints"] == 7 and "hitDice" not in read("Mira")
    assert len(result["hit_dice_receipts"]) == 1
    assert rest.rest_outcome_lines(result)["line"].count("Kael spends 1 hit die") == 1
    assert "Kael's hit dice were not spent" not in result["message"]


@pytest.mark.parametrize("bad_first", [False, True])
def test_overdraw_spares_player_explicit_and_automatic_spends(resting_party, bad_first):
    import json
    from core.managers import rest_manager as rest

    party, read = resting_party
    _change_rest_sheet(read, "Kael", hitPoints=8, level=2, hitDice={"d8": 2})
    party["partyNPCs"].append({"name": "Scout"})
    scout = dict(read("Gareth"), name="Scout", level=3, hitDice={"d10": 3}, maxHitPoints=30)
    Path("Scout.json").write_text(json.dumps(scout))
    request = {"char:gareth": 2, "char:scout": 2, "char:mira": 1}
    if not bad_first:
        request = dict(reversed(list(request.items())))
    result = rest.execute_rest("short", party, hit_dice=request, faces={"Mira": [7]})
    assert result["success"] and set(result["hit_dice_refused"]) == {"Gareth"}
    assert read("Mira")["hitPoints"] == 12 and read("Mira")["hitDice"] == {"d10": 0}
    assert read("Gareth")["hitPoints"] == 6 and "hitDice" not in read("Gareth")
    assert read("Scout")["hitDice"] == {"d10": 1}
    assert read("Kael")["hitPoints"] == 9 and read("Kael")["hitDice"] == {"d8": 1}
    assert len(result["hit_dice_receipts"]) == 3
    assert result["message"].count("Scout spends 2 hit dice") == 1
    assert not checks_state.rest_offers()


def _ammo_spend(after):
    return {"owner": "Sable", "kind": "ammunition", "name": "Arrows", "delta": -1,
            "before": after + 1, "after": after, "engine": False}


@pytest.mark.parametrize("actor_type,after", [
    ("player", 0), ("player", 1), ("player", 2), ("player", 3), ("npc", 1),
])
def test_ammo_notice_after_commit_only(tmp_path, monkeypatch, actor_type, after):
    import json
    from core.managers import combat_orchestrator as co, combat_transaction as ct
    from web import shared_state

    monkeypatch.chdir(tmp_path)
    enc, sheets, intent = _dagger_window()
    enc["creatures"][0]["type"] = actor_type
    enc.update(encounterId="e", round=1, combatState={
        "pipelineMode": "agentic", "controllers": {_ACTOR: {"controller": "human"}},
    })
    for actor, initiative in zip(enc["creatures"], (17, 8)):
        actor.update(status="alive", initiative=initiative)
    sheet = sheets["Sable"]
    sheet.update(name="Sable", hitPoints=12, maxHitPoints=12,
                 ammunition=[{"name": "Arrows", "quantity": after + 1}])
    sheet["attacksAndSpellcasting"][0].update(name="Shortbow", thrown=False, damageDice="1d6")
    fight = tmp_path / "fight.json"
    hero = tmp_path / "hero.json"
    fight.write_text(json.dumps(enc))
    hero.write_text(json.dumps(sheet))
    paths = {"Sable": str(hero)}
    sent = []
    monkeypatch.setattr(shared_state, "_player_output_sink", sent.append)
    event = {"actorId": _ACTOR, "intent": intent, "outcome": {"hit": False},
             "resources": [_ammo_spend(after)], "targets": [], "effects": []}
    _, pending = ct.claim_turn(str(fight), [_ACTOR, "b"], turn_id="turn", player_input="Shoot")
    events = [dict(event, eventId="e1"),
              {"eventId": "e2", "actorId": "b", "outcome": {}, "intent": {"action": "defend"}}]
    for item in events:
        item["stateVersion"] = pending["baseRevision"]
    post = {"Sable": dict(sheet, ammunition=[{"name": "Arrows", "quantity": after}])}
    ct.stage_events(str(fight), "turn", events, character_paths=paths,
                    character_preconditions=sheets, character_postconditions=post)
    assert not sent

    class Interrupted(BaseException):
        pass

    def narrate(*args, **kwargs):
        assert "Arrows left:" not in repr((args, kwargs))
        assert json.loads(hero.read_text())["ammunition"][0]["quantity"] == after
        raise Interrupted

    for _ in range(2):
        with pytest.raises(Interrupted):
            co.execute_agentic_turn(str(fight), [_ACTOR, "b"], paths, {}, "Shoot", narrator=narrate)
        visible = actor_type == "player" and after <= 2
        expected = [("system", "Sable: Arrows left: %d." % after)] if visible else []
        assert [(e["type"], e["content"]) for e in sent] == expected
        assert "Arrows left:" not in fight.read_text() + hero.read_text()


def test_ammo_notice_uses_final_own_spend_per_stock_only():
    from core.managers.combat_orchestrator import _low_ammunition_lines

    enc, sheets, _ = _dagger_window()
    arrows = {"name": "Arrows", "catalog_id": "arrows", "quantity": 1, "recoverable": 6}
    bolts = {"name": "Bolts", "catalog_id": "bolts", "quantity": 2}
    sheets["Sable"].update(name="Sable", ammunition=[arrows, bolts])
    first = {"actorId": _ACTOR, "resources": [_ammo_spend(2)]}
    last = {"actorId": _ACTOR, "resources": [dict(_ammo_spend(1), engine=True, recoverableAfter=6),
                                              dict(_ammo_spend(2), name="Bolts")]}
    events = [first, last]
    assert list(_low_ammunition_lines(events, enc, sheets)) == [
        "Sable: Arrows left: 1.", "Sable: Bolts left: 2."]
    enc["combatState"] = {"controllers": {_ACTOR: {"controller": "actor_agent"}}}
    assert not list(_low_ammunition_lines(events, enc, sheets))


def test_ammo_notice_requires_unambiguous_committed_debit():
    from core.managers.combat_orchestrator import _low_ammunition_lines

    enc, sheets, _ = _dagger_window()
    row = {"name": "Arrows", "catalog_id": "arrows", "quantity": 1}
    sheets["Sable"].update(name="Sable", ammunition=[row])
    spend = _ammo_spend(1)
    event = {"actorId": _ACTOR, "resources": [spend]}
    assert list(_low_ammunition_lines([event], enc, sheets)) == ["Sable: Arrows left: 1."]
    for change in ({"kind": "charge"}, {"owner": "Other"}, {"name": "Other"},
                   {"before": None}, {"before": 3}, {"after": True}, {"delta": -1.0},
                   {"before": 0, "delta": 1}, {"before": 1, "delta": 0}):
        assert not list(_low_ammunition_lines([dict(event, resources=[dict(spend, **change)])], enc, sheets))
    proposed = {"actorId": _ACTOR, "intent": {"resources": [spend]}, "resourceRefusals": [spend]}
    assert not list(_low_ammunition_lines([proposed, dict(event, actorId="b")], enc, sheets))
    row["quantity"] = 2
    assert not list(_low_ammunition_lines([event], enc, sheets))
    row["quantity"] = 1
    for other in (dict(row), dict(row, name="Spare"), {"name": "Unknown", "quantity": 1}):
        sheets["Sable"]["ammunition"] = [row, other]
        assert not list(_low_ammunition_lines([event], enc, sheets))


@pytest.mark.parametrize("hp, maximum, pool, hint", [
    (9, 20, {"d10": 0}, True), (10, 20, {"d10": 0}, False),
    (5, 11, {"d10": 0}, True), (0, 20, {"d10": 0}, False),
    (1, 20, {"d10": 1}, False), (1, 20, {}, False),
    (1, 20, {"d10": False}, False), (1, 20, {"d10": -1}, False),
    (1, 20, {"d10": 0, "d8": 1}, False),
])
def test_empty_dice_hint_only_in_player_summary(resting_party, hp, maximum, pool, hint):
    from core.managers import rest_manager as rest

    party, read = resting_party
    _change_rest_sheet(read, "Mira", hitPoints=hp, maxHitPoints=maximum, hitDice=pool)
    _change_rest_sheet(read, hitDice={"d10": 0})
    result = rest.execute_rest("short", party)
    assert result["success"], result
    lines = rest.rest_outcome_lines(result)
    sentence = "Mira has no Hit Dice left. A long rest restores HP and Hit Dice."
    details = lines["line"].replace("short rest applied by the rules engine. ", "")
    assert lines["summary"] == details + (" " + sentence if hint else "")
    assert "no Hit Dice left" not in lines["line"] + (lines["receipt"] or "")


def test_empty_dice_hint_after_companion_and_player_spend(resting_party):
    from core.managers import rest_manager as rest

    party, read = resting_party
    for name in ("Mira", "Gareth"):
        _change_rest_sheet(read, name, hitPoints=1, maxHitPoints=30, hitDice={"d10": 1})
    result = rest.execute_rest("short", party, hit_dice={"char:mira": 1}, faces={"Mira": [1]})
    lines = rest.rest_outcome_lines(result)
    for name in ("Mira", "Gareth"):
        assert read(name)["hitDice"] == {"d10": 0}
        assert lines["summary"].count(f"{name} has no Hit Dice left. A long rest restores HP and Hit Dice.") == 1
    assert "no Hit Dice left" not in lines["line"] + lines["receipt"]
    long = rest.rest_outcome_lines(rest.execute_rest("long", party))
    assert long["summary"] is None and "no Hit Dice left" not in long["line"]


@pytest.fixture
def save_window(tmp_path, monkeypatch):
    import json
    from copy import deepcopy
    from core.managers import combat_orchestrator as co

    monkeypatch.chdir(tmp_path)
    enc, _, _ = _dagger_window()
    enc.update(encounterId="e", round=1, combatState={"pipelineMode": "agentic"})
    for actor, initiative in zip(enc["creatures"], (17, 8)):
        actor.update(status="alive", initiative=initiative)
    enc["creatures"][0]["name"] = "Tessa"
    sheet = {"name": "Tessa", "level": 1, "hitPoints": 12, "maxHitPoints": 12,
             "spellcasting": {"spellSaveDC": 13, "spells": {"cantrips": ["Sacred Flame"]}}}
    path = tmp_path / "fight.json"
    calls = []
    # Seat14, 375: the planner names the caster as saver, but targets the bandit.
    cast = {"actorId": _ACTOR, "mode": "adjudicated", "action": "cast", "ability": "Sacred Flame",
            "targetId": "b", "targets": [], "resources": [], "rollLead": "Wrong lead",
            "requiresPlayerInput": {"kind": "roll", "phase": "save", "die": "1d20",
                                    "saverId": _ACTOR, "dc": 0, "prompt": "Wrong request"}}

    def play(line, *drafts, face=14, second=False, yield_answer=None):
        if not path.exists():
            if second:
                enc["creatures"].append(dict(enc["creatures"][1], combatantId="c", name="Guard", initiative=5))
            saves = {enemy["combatantId"]: {"DEX": [face, 20]} for enemy in enc["creatures"][1:]}
            enc["preroll_cache"] = {"agenticRollReserve": {"saves": saves}}
            path.write_text(json.dumps(enc))
        remaining = list(drafts)

        def scripted(encounter, characters, pending, player_input, **kwargs):
            calls.append(kwargs["correction"])
            if not remaining:
                pytest.fail("Unexpected T096 %r" % calls[-1])
            draft = deepcopy(remaining.pop(0))
            if not isinstance(draft, list):
                draft = [draft] + [dict(actorId=c["combatantId"], mode="known", action="defend")
                                   for c in enc["creatures"][1:]]
            return {"stateVersion": encounter["combatState"]["revision"], "intents": draft}

        return co.execute_agentic_turn(str(path), [c["combatantId"] for c in enc["creatures"]], {},
                                       {"Tessa": sheet, "Bandit": {"savingThrows": {"dexterity": 1}}},
                                       line, intent_provider=scripted, narrator=lambda *a, **k: "The bandit turns.",
                                       yield_answer=yield_answer)

    return play, calls, path, cast, sheet


@pytest.mark.parametrize("mode", ["known", "adjudicated"])
def test_hero_yield_waits_for_this_question_only(save_window, mode):
    import json
    from core.managers import combat_orchestrator as co
    from core.managers.combat_transaction import inspect_recovery

    play, calls, path, _, _ = save_window
    line = "Warden, surrender the three smithies."
    drafts = [dict(actorId=_ACTOR, action="yield", mode=mode)]
    if mode == "known":  # The existing human-mode correction still comes first.
        drafts.append(dict(drafts[0], mode="adjudicated"))
    with pytest.raises(co.HeroYieldPending):
        play(line, *drafts)
    saved = path.read_bytes()
    enc = json.loads(saved)
    assert enc["creatures"][0]["status"] == "alive"
    assert not enc["combatState"]["appliedEventIds"]
    pending = inspect_recovery(str(path))["pendingTurn"]
    assert pending["stage"] == "yield_pending" and pending["events"] == []
    question = pending["yieldOffer"]["question"]
    stale = [(dict(question, **{key: "other"}), True) for key in question]
    for wrong in [None, (question, 1), *stale]:
        with pytest.raises(co.HeroYieldPending):
            play("Continue", yield_answer=wrong)
        assert path.read_bytes() == saved
    path.write_bytes(saved)
    outcome = play("", yield_answer=(question, True))
    assert outcome["historyInput"] == line
    hero = outcome["encounter"]["creatures"][0]
    assert (hero["status"], hero["resolution"], hero["currentHitPoints"]) == ("defeated", "yielded", 12)
    committed = path.read_bytes()
    with pytest.raises(co.HeroYieldPending):
        play("", yield_answer=(question, True))
    assert path.read_bytes() == committed
    assert len(calls) == len(drafts)


@pytest.mark.parametrize("confirm", [True, False])
def test_hero_yield_revision_drift_returns_to_ordinary_input(save_window, confirm):
    import json
    from core.managers import combat_orchestrator as co
    from core.managers.combat_transaction import inspect_recovery

    play, calls, path, _, _ = save_window
    with pytest.raises(co.HeroYieldPending):
        play("Parley", dict(actorId=_ACTOR, action="yield", mode="adjudicated"))
    enc = json.loads(path.read_bytes())
    state = enc["combatState"]
    question = state["pendingTurn"]["yieldOffer"]["question"]
    state["revision"] += 1
    path.write_text(json.dumps(enc))
    with pytest.raises(co.HeroYieldPending):
        play("Defend", yield_answer=(question, confirm))
    assert not inspect_recovery(str(path)).get("pendingTurn")
    after = json.loads(path.read_bytes())
    assert after["combatState"]["phase"] == "awaiting_actor"
    assert after["creatures"] == enc["creatures"] and len(calls) == 1


def test_replacing_hero_yield_keeps_initiative_and_retires_choice(save_window):
    from core.managers import combat_orchestrator as co
    from core.managers.combat_transaction import inspect_recovery

    play, calls, path, _, _ = save_window
    proposal = dict(actorId=_ACTOR, action="yield", mode="adjudicated")
    with pytest.raises(co.HeroYieldPending):
        play("Parley", proposal)
    def question():
        return inspect_recovery(str(path))["pendingTurn"]["yieldOffer"]["question"]
    first = question()
    with pytest.raises(co.HeroYieldPending):
        play("Wait", proposal, yield_answer=(first, False))
    second = question()
    assert second["questionId"] != first["questionId"] and second["turnId"] == first["turnId"]
    with pytest.raises(co.HeroYieldPending):
        play("", yield_answer=(first, True))
    result = play("Guard", dict(actorId=_ACTOR, action="defend", mode="adjudicated"), yield_answer=(second, False))
    assert result["historyInput"] == "Guard"
    assert result["encounter"]["creatures"][0]["status"] == "alive"
    assert result["events"][0]["intent"]["action"] == "defend"
    assert calls == [None, None, None]


@pytest.mark.parametrize("who,action", [(_ACTOR, "flee"), ("b", "yield")])
def test_other_exits_need_no_confirm(save_window, who, action):
    play, calls, _, _, _ = save_window
    result = play("Guard", [dict(actorId=a, action=action if a == who else "defend",
                                 mode="adjudicated" if a == _ACTOR else "known")
                            for a in (_ACTOR, "b")])
    assert calls == [None]
    assert next(c for c in result["encounter"]["creatures"] if c["combatantId"] == who)["status"] == "defeated"


@pytest.mark.parametrize("kind,controller", [("npc", "actor_agent"), ("npc", "human"), ("player", "actor_agent")])
def test_only_the_players_own_hero_needs_yield_consent(kind, controller):
    from core.managers.combat_transaction import _yielding_hero

    encounter, _, _ = _dagger_window()
    encounter["creatures"][0]["type"] = kind
    encounter["combatState"] = {"controllers": {_ACTOR: {"controller": controller}}}
    assert _yielding_hero(encounter, [{"actorId": _ACTOR, "outcome": {"kind": "yield"}}]) is None


def test_yield_codes_cannot_become_story_input(monkeypatch, tmp_path):
    from core.managers.checks_runtime import read_player_line

    monkeypatch.chdir(tmp_path)
    lines = iter(["YIELD-BC5D61", " yield-bc5d61 ", "Look around."])
    assert read_player_line(lambda prompt: next(lines), "") == "Look around."


def test_yield_terminal_confirmation_is_an_exact_menu_answer(monkeypatch, capsys):
    from core.managers import combat_manager as combat
    from web import shared_state

    monkeypatch.setattr(shared_state, "_player_output_sink", None)
    question = {"questionId": "q"}

    def read(_):
        shown = capsys.readouterr().out
        prefix, suffix = combat._HERO_YIELD_QUESTION.split("%s")
        code = shown.split(prefix)[-1].split(suffix)[0]
        assert combat._yield_control(code)
        return code

    monkeypatch.setattr(combat, "input", read, raising=False)
    assert combat._read_yield_choice(question) == (None, (question, True))
    monkeypatch.setattr(combat, "input", lambda _: "Ask the warden to surrender.", raising=False)
    assert combat._read_yield_choice(question) == ("Ask the warden to surrender.", (question, False))


@pytest.mark.parametrize("face", [14, 4])
def test_spell_save_owner_before_player_request(save_window, face):
    import json
    from core.managers import combat_orchestrator as co

    play, calls, path, cast, _ = save_window
    if face == 14:
        result = play("Sacred Flame", cast)
    else:
        with pytest.raises(co.CombatTurnPaused) as pause:
            play("Sacred Flame", cast, face=face)
        assert pause.value.player_message is None
        assert "1d8" in pause.value.card
        pending = json.loads(path.read_text())["combatState"]["pendingTurn"]
        assert co.open_roll_request(pending)["phase"] == "damage"
        assert "Wrong" not in path.read_text()
        result = play("5")
    assert calls == [None]
    event = result["events"][0]
    saves = [r for r in event["rolls"] if r["purpose"] == "save"]
    assert [(r["combatantId"], r["faces"], r["success"]) for r in saves] == [("b", [face], face == 14)]
    target, = event["outcome"]["targets"]
    assert target["combatantId"] == "b" and target["hpAfter"] == (40 if face == 14 else 35)


def test_spell_save_owner_one_correction_then_choice(save_window):
    import json
    from core.managers import combat_orchestrator as co

    play, calls, path, cast, sheet = save_window
    del sheet["spellcasting"]["spellSaveDC"]
    with pytest.raises(co.CombatTurnPaused) as pause:
        play("Sacred Flame", cast, dict(cast, targets=[{"combatantId": "b"}]))
    assert len(calls) == 2 and calls[0] is None
    assert calls[1]["details"]["requestOwnership"] == "non_player_save"
    assert calls[1]["details"]["nonPlayerCombatantId"] == "b"
    assert pause.value.player_message == "I need one more detail before resolving that action. What do you do?"
    saved = json.loads(path.read_text())
    pending = saved["combatState"]["pendingTurn"]
    assert co.open_roll_request(pending) is None
    assert pending["playerExchanges"][0]["playerInput"] == "Sacred Flame"
    assert saved["creatures"][1]["currentHitPoints"] == 40
    assert not saved["preroll_cache"].get("consumed", {}).get("saves")


@pytest.mark.parametrize("change", [
    {"targetId": _ACTOR},
    {"targets": [{"combatantId": "b"}, {"combatantId": _ACTOR}]},
    {"targets": [{"combatantId": "b"}, {"combatantId": "c"}]},
    {"targets": [{"combatantId": _ACTOR}]},
    {"targetId": None},
    {"ability": "Unlisted"},
])
def test_spell_save_owner_preserves_other_asks(save_window, change):
    import json
    from core.managers import combat_orchestrator as co

    play, calls, path, cast, _ = save_window
    cast["requiresPlayerInput"].update(prompt="Your save", dc=13)
    with pytest.raises(co.CombatTurnPaused) as pause:
        play("Cast", dict(cast, **change))
    assert calls == [None] and pause.value.player_message == "Your save"
    saved = json.loads(path.read_text())
    assert co.open_roll_request(saved["combatState"]["pendingTurn"])["phase"] == "save"
    assert not saved["preroll_cache"].get("consumed", {}).get("saves")


def test_spell_save_owner_choice_before_cast(save_window):
    from core.managers import combat_orchestrator as co

    play, calls, _, cast, _ = save_window
    choice = dict(cast, ability="Cure Wounds", targetId=_ACTOR,
                  requiresPlayerInput={"kind": "choice", "prompt": "What do you do instead?"})
    with pytest.raises(co.CombatTurnPaused) as pause:
        play("Cure Wounds", choice)
    assert pause.value.player_message == "What do you do instead?"
    result = play("Then I use Sacred Flame on the nearest bandit.", cast)
    assert calls == [None, None]
    assert result["events"][0]["outcome"]["targets"][0]["hpAfter"] == 40


def test_spell_save_owner_corrected_cast_keeps_damage(save_window):
    from core.managers import combat_orchestrator as co

    play, calls, _, cast, _ = save_window
    # A nonzero proposal cannot open the native phase. Allow a corrected cast.
    premature = dict(cast, targets=[{"combatantId": "b", "hpDelta": -8}])
    corrected = dict(cast, targets=[{"combatantId": "b", "hpDelta": 0}], rollLead="")
    corrected.pop("requiresPlayerInput")
    with pytest.raises(co.CombatTurnPaused) as pause:
        play("Sacred Flame", premature, corrected, face=4)
    assert len(calls) == 2 and calls[1]["details"]["requestOwnership"] == "non_player_save"
    assert "1d8" in pause.value.card
    result = play("3")
    assert result["events"][0]["outcome"]["targets"][0]["hpAfter"] == 37


@pytest.mark.parametrize("face", [18, 3])
@pytest.mark.parametrize("ask", [None, "damage", "save"])
def test_spell_save_owner_correction_cannot_switch_target(save_window, face, ask):
    import json
    from core.managers import combat_orchestrator as co

    play, calls, path, cast, _ = save_window
    premature = dict(cast, targets=[{"combatantId": "b", "hpDelta": -8}])
    changed = dict(cast, targetId="c", targets=[{"combatantId": "c", "hpDelta": 0}])
    if ask is None:
        changed.pop("requiresPlayerInput")
    elif ask == "damage":
        changed["requiresPlayerInput"] = dict(kind="roll", phase="damage", die="1d8", spellName="Sacred Flame")
    with pytest.raises(co.CombatTurnPaused) as pause:
        play("Sacred Flame", premature, changed, face=face, second=True)
    assert len(calls) == 2 and calls[1]["details"]["nonPlayerCombatantId"] == "b"
    assert pause.value.player_message == "Do you mean Bandit or Guard?"
    saved = json.loads(path.read_text())
    assert co.open_roll_request(saved["combatState"]["pendingTurn"]) is None
    assert not saved["preroll_cache"].get("consumed", {}).get("saves")
    assert [c["currentHitPoints"] for c in saved["creatures"][1:]] == [40, 40]


def test_spell_save_owner_fireball_can_include_caster(save_window):
    import json
    from core.managers import combat_orchestrator as co

    play, calls, path, cast, sheet = save_window
    sheet["level"] = 5
    sheet["spellcasting"]["spells"]["level3"] = ["Fireball"]
    sheet["spellcasting"]["spellSlots"] = {"level3": {"current": 1, "max": 1}}
    cast.update(ability="Fireball", slotLevel=3)
    cast["requiresPlayerInput"].update(dc=13, prompt="Your save")
    with pytest.raises(co.CombatTurnPaused) as pause:
        play("Fireball", cast)
    assert calls == [None] and pause.value.player_message == "Your save"
    saved = json.loads(path.read_text())
    assert co.open_roll_request(saved["combatState"]["pendingTurn"])["phase"] == "save"
    assert not saved["preroll_cache"].get("consumed", {}).get("saves")


def test_spell_save_owner_target_bound_before_other_actor_correction(save_window):
    from core.managers import combat_orchestrator as co

    play, calls, _, cast, _ = save_window
    incomplete = [cast, dict(actorId="b", mode="known", action="defend")]
    with pytest.raises(co.CombatTurnPaused) as pause:
        play("Sacred Flame", incomplete, dict(cast, targetId="c"), second=True)
    assert len(calls) == 2 and calls[1]["actorId"] == "c"
    assert pause.value.player_message == "Do you mean Bandit or Guard?"


def test_spell_save_owner_correction_cannot_switch_the_spell(save_window):
    from core.managers import combat_orchestrator as co

    play, calls, _, cast, _ = save_window
    incomplete = [cast, dict(actorId="b", mode="known", action="defend")]
    with pytest.raises(co.CombatTurnPaused) as pause:
        play("Sacred Flame", incomplete, dict(cast, ability="Vicious Mockery"), second=True)
    assert len(calls) == 2
    assert pause.value.player_message == "I need one more detail before resolving that action. What do you do?"


@pytest.fixture
def restored_scene(tmp_path, monkeypatch):
    import json
    from utils import shipped_modules

    monkeypatch.chdir(tmp_path)
    install = tmp_path / "install"
    monkeypatch.setattr(shipped_modules, "install_root", lambda: str(install))
    pair = dict(locationId="R01", description="The bridge stands again.")
    side = dict(id="SQ001", involvedLocations=["R02"], status="completed")
    point = dict(id="PP001", location="R", sideQuests=[side])
    plot = dict(plotPoints=[point])
    declaration = dict(format="neq-module-declaration", version=1, module="Old_World",
                       start=dict(areaId="R", locationId="R01"))
    for root in (tmp_path, install):
        folder = root / "modules/Old_World"
        folder.mkdir(parents=True)
        (folder / "module_declaration.json").write_text(json.dumps(declaration))
        if root == install:
            side["completedScenes"] = [pair]
        else:
            (folder / "module_plot.json").write_text(json.dumps(plot))
        (folder / "module_plot_BU.json").write_text(json.dumps(plot))
    live = dict(format="nql-live-state", places=["loc:Old_World/R01", "loc:Old_World/R02"],
                quests=[dict(id="quest:Old_World/SQ001", status="completed")])
    Path("live_state.json").write_text(json.dumps(live))
    room = dict(locationId="R01", description="Broken.", adventureSummary="Previously broken.",
                accessibility="Blocked.", weatherConditions="Rain", typedFacts={"version": 1})
    return room, live, folder, plot


def test_completed_scene_upgrade_reopen_load_and_history(restored_scene, monkeypatch):
    import json
    from utils import completed_scenes, quest_record
    room, live, folder, plot = restored_scene
    previous = json.dumps(room)
    saved = {p: p.read_bytes() for p in Path("modules").rglob("*.json")}
    for status in ("started", "completed", "completed", "started", "failed", "completed"):
        live["quests"][0]["status"] = status
        Path("live_state.json").write_text(json.dumps(live))
        view = completed_scenes.project("Old World", room)
        if status == "completed":
            assert view == dict(locationId="R01", description="The bridge stands again.",
                                weatherConditions="Rain", typedFacts={"version": 1})
        else:
            assert view is room
        assert json.dumps(room) == previous
        assert all(p.read_bytes() == data for p, data in saved.items())
    assert completed_scenes.project("Other", room) is room
    monkeypatch.setattr(quest_record, "quest_view", lambda *a, **kw: None)
    Path("modules/Old_World/module_plot.json").write_text(json.dumps(plot))
    assert "completedScenes" not in json.dumps(quest_record.module_plot("Old World"))


@pytest.mark.parametrize("fault", ["identity", "duplicate", "conflict", "unknown", "empty", "wrong_quest",
                                   "wrong_module", "unreadable", "symlink", "parent", "absolute", "no_scene"])
def test_completed_scene_ambiguous_or_missing_keeps_room(restored_scene, fault):
    import json
    from utils.completed_scenes import project
    room, live, folder, plot = restored_scene
    module = "Old_World"
    point = plot["plotPoints"][0]
    side = point["sideQuests"][0]
    if fault == "identity":
        (folder / "module_declaration.json").write_text("{}")
    elif fault == "duplicate":
        point["sideQuests"].append(side)
    elif fault == "conflict":
        point["completedScenes"] = side["completedScenes"]
    elif fault == "unknown":
        side["completedScenes"][0]["locationId"] = "X"
    elif fault == "empty":
        side["completedScenes"][0]["description"] = " "
    elif fault == "wrong_quest":
        live["quests"][0]["id"] = "quest:Old_World/SQ002"
    elif fault == "wrong_module":
        live["quests"][0]["id"] = "quest:New/SQ001"
    elif fault == "parent":
        module = "../Old_World"
    elif fault == "absolute":
        module = str(folder)
    elif fault == "no_scene":
        del side["completedScenes"]
    Path("live_state.json").write_text("{" if fault == "unreadable" else json.dumps(live))
    master = folder / "module_plot_BU.json"
    master.write_text(json.dumps(plot))
    if fault == "symlink":
        other = folder.parent.parent / "elsewhere"
        master.rename(other)
        try:
            master.symlink_to(other)
        except OSError:
            pytest.skip("symlinks unavailable")
    assert project(module, room) is room


def test_completed_scene_worker_and_admission(tmp_path, monkeypatch):
    import json
    from core.generators import module_generator as worker, plot_generator
    from core.validation.validate_module_files import ModuleValidator

    generator = plot_generator.PlotGenerator()
    assert "completedScenes" not in json.dumps(plot_generator.model_facing_plot_schema(generator.schema))
    good = dict(locationId="R01", description="The bridge stands again.")
    scenes = [good, dict(good, locationId="X"), dict(good, description=None), 3]
    point = dict(id="PP001", title="One", description="A", location="R01", nextPoints=[],
                 status="not started", plotImpact="", sideQuests=[], completedScenes=scenes)
    plot = dict(plotTitle="Bridge", mainObjective="Build", plotPoints=[point])
    area = dict(locations=[dict(locationId="R01")])
    assert not generator.validate_plot(plot, area)
    assert point["completedScenes"] == [good]
    assert worker._update_completion_ids(point, {"R01": "Z01"})
    assert point["completedScenes"][0]["locationId"] == "Z01"
    assert "completedScenes" not in json.dumps(worker._project_creator_plot(plot))
    monkeypatch.chdir(tmp_path)
    folder = Path("modules/Test")
    (folder / "areas").mkdir(parents=True)
    (folder / "R.json").write_text(json.dumps(area))
    (folder / "areas/R_BU.json").write_text(json.dumps(area))
    stage = dict(stageName="Bridge", completedScenes=[dict(good, locationId="R01"), {"bad": True}])
    data = dict(mainPlot=dict(plotStages=[stage]))
    worker.ModuleGenerator.generate_unified_plot_file(None, data, ["R"], "Test")
    output = folder / "module_plot.json"
    result = json.loads(output.read_bytes())
    assert result["plotPoints"][0]["completedScenes"] == [stage["completedScenes"][0]]
    result["plotPoints"][0]["completedScenes"] = [dict(good, locationId="X")]
    output.write_text(json.dumps(result))
    validator = ModuleValidator(folder, Path(__file__).parents[1] / "schemas")
    validator.validate_typed_facts()
    assert validator.completed_scene_advisories == ["PP001"]


def _scene_inputs(room, module, area, monkeypatch):
    import json
    import main
    from core.ai import conversation_utils as history
    from core.nql import occupants
    from utils import quest_record

    here = room["locationId"]
    party = dict(module=module, partyMembers=[], partyNPCs=[],
                 worldConditions=dict(currentAreaId=area, currentLocationId=here))
    monkeypatch.setattr(history, "current_location_data", lambda *a, **kw: room)
    monkeypatch.setattr(history, "_loot_for_view", lambda loc, *a: (loc, None, True))
    monkeypatch.setattr(occupants, "location_record", lambda *a, **kw: None)
    monkeypatch.setattr(occupants, "view", lambda *a, **kw: [])
    monkeypatch.setattr(main, "get_location_data_from_party_tracker", lambda p: room)
    monkeypatch.setattr(main.location_manager, "get_storage_at_location", lambda loc: [])
    message = history._location_context_message(party, area, here)["content"]
    arrival = main._transition_arrival_facts(party)
    monkeypatch.setattr(main, "current_location_data", lambda *a, **kw: room)
    monkeypatch.setattr(main, "create_module_validation_context", lambda *a, **kw: "")
    monkeypatch.setattr(quest_record, "quest_view", lambda *a, **kw: None)
    monkeypatch.setattr(quest_record, "typed_open_ids", lambda *a: [])
    monkeypatch.setattr(occupants, "party_world", lambda *a, **kw: None)
    monkeypatch.setattr(occupants, "place_roster", lambda *a, **kw: None)
    monkeypatch.setattr(main, "_validation_storage_view", lambda *a: [])
    candidate = json.dumps(dict(narration="Here.", actions=[]))
    normal = dict(candidate=candidate, original_response=candidate, fixed_response=candidate, structure_message="")
    node = dict(location_data=room, area_id=area, location_id=here)
    snapshot = dict(module_name=module, nodes={here: node})
    assembled = []

    class StopBeforeProvider(Exception):
        pass

    def capture(messages, *args, **kw):
        assembled.append(json.dumps(messages))
        raise StopBeforeProvider

    monkeypatch.setattr(main, "_assemble_validation_messages", capture)
    for source in (snapshot, dict(module_name=module, nodes={})):
        with pytest.raises(StopBeforeProvider):
            main.validate_ai_response(candidate, "Wait", "Validate", [], party, normalization=normal,
                                      module_snapshot=source, campaign_end=False)
    return [message, arrival, *assembled]


@pytest.mark.parametrize("own", ["running", "loaded after a Reset"])
@pytest.mark.parametrize("change,same", [
    ("nothing", True), ("new side quest", True), ("new side quest first", True), ("two new side quests", True),
    ("side quest renamed", False), ("side quest missing", False), ("side quest moved", False),
    ("side quest elsewhere", True), ("side quest now a main one", False), ("known one needs the new one", False),
    ("main quest elsewhere", False), ("main quest leads on", False), ("main quest renamed", False),
    ("new main quest", False), ("new side quest twice", False), ("new side quest with a main id", False),
    ("new side quest without an id", False), ("other adventure", False)])
def test_a_side_quest_added_later_leaves_a_running_game_as_it_was(restored_scene, own, change, same):
    """An update may add a side quest. The game that began before it keeps its leads and its restored rooms."""
    import copy
    import json
    from utils import quest_leads
    from utils.completed_scenes import project
    room, _, folder, plot = restored_scene
    mine = Path("modules/Old_World")
    old = json.loads((mine / "module_plot.json").read_text())
    for played in (old, plot):
        played["plotPoints"].append(dict(id="PP002", location="R"))
    for name in ("module_plot.json", "module_plot_BU.json"):
        (mine / name).write_text(json.dumps(old))
    first, second = plot["plotPoints"]
    first["publicLead"] = dict(version=1, waypoints=[dict(label="Mend the bridge", destinationLocationId="R01")])
    expected = copy.deepcopy(plot)
    side, new = first["sideQuests"][0], dict(id="SQ009", involvedLocations=["R01"], publicLead=dict(version=1))
    if change == "new side quest":
        first["sideQuests"].append(new)
    elif change == "new side quest first":
        first["sideQuests"].insert(0, new)
    elif change == "two new side quests":
        first["sideQuests"].append(new)
        second["sideQuests"] = [dict(new, id="SQ010")]
        expected["plotPoints"][1]["sideQuests"] = []
    elif change == "side quest renamed":
        side["id"] = "SQ009"
    elif change == "side quest missing":
        first["sideQuests"] = [new]
    elif change == "side quest moved":
        second["sideQuests"], first["sideQuests"] = [side], [new]
    elif change == "side quest elsewhere":  # an author's list set right; the quest itself is the same
        side["involvedLocations"] = ["R01"]
        expected["plotPoints"][0]["sideQuests"][0]["involvedLocations"] = ["R01"]
    elif change == "side quest now a main one":
        plot["plotPoints"].append(first["sideQuests"].pop())
    elif change == "known one needs the new one":
        first["sideQuests"].append(new)
        side["prerequisites"] = ["SQ009"]
    elif change == "main quest elsewhere":
        first["sideQuests"].append(new)
        second["location"] = "Q"
    elif change == "main quest leads on":
        first["nextPoints"] = ["PP002"]
    elif change == "main quest renamed":
        second["id"] = "PP003"
    elif change == "new main quest":
        plot["plotPoints"].append(dict(id="PP003", location="R"))
    elif change == "new side quest twice":
        first["sideQuests"] += [new, new]
    elif change == "new side quest with a main id":
        first["sideQuests"].append(dict(new, id="PP002"))
    elif change == "new side quest without an id":
        first["sideQuests"].append(dict(new, id=" "))
    elif change == "other adventure":
        first["sideQuests"].append(new)
        said = json.loads((folder / "module_declaration.json").read_text())
        (folder / "module_declaration.json").write_text(json.dumps(dict(said, start=dict(areaId="R", locationId="R02"))))
    (folder / "module_plot_BU.json").write_text(json.dumps(plot))
    if own != "running":
        (mine / "module_plot_BU.json").write_text(json.dumps(plot))
    assert quest_leads._authored("Old_World", ".") == (expected if same else {})
    assert (project("Old World", room)["description"] == "The bridge stands again.") is same
    old["plotPoints"][1]["location"] = "Q"  # the game's own author's file has to match as well
    (mine / "module_plot_BU.json").write_text(json.dumps(old))
    assert quest_leads._authored("Old_World", ".") == {} and project("Old World", room) is room


# A game begun in October: the place list of one side quest was still wrong, no declared start, and in the rooms fewer or
# differently worded rows. {room: rows of each list, in order, the ones that go when the bells ring or the relic falls marked "-"}
_OCTOBER = {
    "The_Thornwood_Watch": ("SQ002", ["RO001"], "SQ001", dict(
        RO01=dict(features=["Command Table", "-Sabotaged Silver Bell Network", "Ranger Equipment Racks", "Temporary Holding Area"],
                  dcChecks=["Insight DC 12: Elen's concern", "Investigation DC 10: tactical maps",
                            "-Perception DC 8: signals from the bell network", "-Investigation DC 15: corruption in the bell network"],
                  plotHooks=["PRIMARY CRISIS", "Rusk", "-SECONDARY CONCERN (after intel): bells", "Scout Kira", "SUPPLY LOGISTICS"]),
        RO04=dict(features=["Watch Platform", "Signal Equipment", "Observation Logs", "-East Tower Bell"],
                  dcChecks=["Perception DC 10", "Survival DC 12", "Investigation DC 11", "Perception DC 13"],
                  plotHooks=["Dark energy", "Wildlife", "Malarok's agents", "-No word from the northern posts"]),
        RO05=dict(features=["Relay Towers", "Signal Platform", "Equipment Cache", "Disturbed Undergrowth", "-West Tower Bell"],
                  dcChecks=["Investigation DC 12", "Investigation DC 15", "Perception DC 13", "Survival DC 11"]),
        RO06=dict(features=["-Ancient Watchtower", "Scenic Overlook", "Sabotage Evidence", "-Hidden Bell Clapper", "Surveillance Post"],
                  dcChecks=["Investigation DC 12: the clapper", "Perception DC 13", "Investigation DC 10", "Survival DC 11"],
                  plotHooks=["-The missing bell clapper", "Insider knowledge", "Coordinated sabotage", "-An early warning post once restored"]),
        TW02=dict(dcChecks=["-Stealth DC 13: bandit patrols", "Survival DC 11", "Perception DC 12"]))),
    "Keep_of_Doom": ("SQ001", ["HH001"], "PP004", dict(E07=dict(features=["Shadow Relic", "Ritual Channels", "History Pillars"]))),
}


@pytest.mark.parametrize("module", sorted(_OCTOBER))
@pytest.mark.parametrize("layout,change", [("same", ""), ("separate", ""), ("same", "own quests"), ("separate", "own quests"),
                                           ("separate", "other start"), ("separate", "damaged start")])
def test_a_game_begun_in_october_gets_the_settled_rooms_and_the_leads(tmp_path, monkeypatch, module, layout, change):
    """Its folder is the install itself, updated in place, or one of its own. A player's own adventure that carries a
    shipped name gets nothing."""
    import copy
    import json
    from utils import shipped_modules
    from utils.completed_scenes import authored_field, project
    from utils.quest_leads import FIELD, HIDDEN_WAYS, _authored

    quest, places, done, rooms = _OCTOBER[module]
    shipped = Path(__file__).parents[1] / "modules" / module
    declared = json.loads((shipped / "module_declaration.json").read_bytes())
    plot = json.loads((shipped / "module_plot_BU.json").read_bytes())
    for point in plot["plotPoints"]:
        point["sideQuests"] = [side for side in point["sideQuests"] if side["id"] not in ("SQ006", "SQ007")]
    expected, old = plot, copy.deepcopy(plot)
    scenes = {}
    for key, entry in [(e["id"], e) for point in old["plotPoints"] for e in (point, *point["sideQuests"])]:
        for part in (entry, *entry.pop("parts", ())):
            scenes.update({row["locationId"]: row for row in part.pop("completedScenes", ()) if key == done})
        entry.pop(FIELD, None)
        if key == quest:
            assert entry["involvedLocations"] != places
            entry["involvedLocations"] = places
    assert set(scenes) == set(rooms)
    if change == "own quests":
        old["plotPoints"][1]["location"] = "X01"
    start = {"other start": dict(declared["start"], locationId="RO02"), "damaged start": "RO01"}.get(change)

    monkeypatch.chdir(tmp_path)
    local = Path("modules") / module
    local.mkdir(parents=True)
    (local / "module_plot.json").write_text(json.dumps(old))
    if layout == "same":
        monkeypatch.setattr(shipped_modules, "install_root", lambda: str(tmp_path))
        for name in ("module_plot_BU.json", "module_declaration.json"):
            (local / name).write_bytes((shipped / name).read_bytes())
    else:
        monkeypatch.setattr(shipped_modules, "install_root", lambda: str(shipped.parents[1]))
        (local / "module_plot_BU.json").write_text(json.dumps(old))
        (local / "module_declaration.json").write_text(json.dumps(
            dict(format=declared["format"], version=1, module=module, start=start)))
        try:
            borrowed = authored_field(".", module, HIDDEN_WAYS)
        except ValueError:
            assert change == "damaged start"
            borrowed = None
        assert borrowed == (None if change else declared[HIDDEN_WAYS])
    assert _authored(module, ".") == ({} if change else expected)

    for status in ("started", "completed"):
        Path("live_state.json").write_text(json.dumps(dict(
            format="nql-live-state", places=["loc:%s/%s" % (module, room) for room in rooms],
            quests=[dict(id="quest:%s/%s" % (module, done), status=status)])))
        for key, lists in rooms.items():
            room = dict(locationId=key, description="Broken.", dmInstructions="Broken.",
                        **{field: [row.lstrip("-") for row in rows] for field, rows in lists.items()})
            view = project(module, room)
            if change or status == "started":
                assert view is room
                continue
            assert view == dict(room, description=scenes[key]["description"],
                                dmInstructions=scenes[key].get("dmInstructions", "Broken."),
                                **{field: [row for row in rows if row[0] != "-"] for field, rows in lists.items()})


def test_completed_scene_story_arrival_and_review(restored_scene, monkeypatch):
    room = restored_scene[0]
    for body in _scene_inputs(room, "Old_World", "R", monkeypatch):
        assert "The bridge stands again." in body
        for hidden in ("Broken.", "Blocked.", "Previously broken.", "completedScenes"):
            assert hidden not in body
    assert room["description"] == "Broken."


def test_completed_scene_does_not_trigger_plot_repair(monkeypatch):
    import json
    from types import SimpleNamespace as Box
    from core.generators import module_generator, plot_generator
    from utils import build_inputs

    monster = {"completedScenes": [{"locationId": "R01"}], "publicLead": 3, "parts": [{"id": "one"}], "tells": ["R01"]}
    stage_schema = dict(type="array", items=dict(type="object", properties={"stageName": {"type": "string"}},
                                               additionalProperties=False))
    assert module_generator._parse_generated_field_value(
        json.dumps([dict(monster, stageName="Bridge")]), "mainPlot.plotStages", stage_schema
    ) == [{"stageName": "Bridge"}]
    row = dict(monster, id="PP001", title="Bridge", description="River", location="R01",
               status="not started", plotImpact="", nextPoints=[], sideQuests=[
                   dict(monster, id="SQ001", title="Side", description="Flood", involvedLocations=["R01"],
                        status="not started", plotImpact="", rewardOccupant="somebody", xpTier="huge")])
    answer = Box(choices=[Box(message=Box(content=json.dumps(dict(plotPoints=[row]))))])
    send = Mock(return_value=answer)
    monkeypatch.setattr(plot_generator, "capture_and_fanout", send)
    monkeypatch.setattr(build_inputs, "build_provider", lambda: "lmstudio")
    monkeypatch.setattr(plot_generator.config, "DM_MAIN_LMSTUDIO", {"model": "stub"}, raising=False)
    generator = plot_generator.PlotGenerator()
    output = generator.generate_plot_structure(1, {}, valid_location_ids=["R01"])
    assert not generator.validate_plot(dict(output, plotTitle="A", mainObjective="B"),
                                       dict(locations=[dict(locationId="R01")]))
    send.assert_called_once()
    assert not [field for field in (*monster, "rewardOccupant", "xpTier") if field in json.dumps(output)]


def test_completed_scene_linked_install_root_zero_opens(restored_scene, monkeypatch):
    import builtins
    from utils.completed_scenes import project
    room, _, folder, _ = restored_scene
    install = folder.parents[1]
    outside = install.with_name("elsewhere")
    install.rename(outside)
    try:
        install.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    opened = []
    original = builtins.open

    def watch(path, *args, **kwargs):
        if not isinstance(path, int) and outside in Path(path).resolve().parents:
            opened.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", watch)
    result = project("Old World", room)
    assert opened == []
    assert result is room


@pytest.mark.parametrize("here,stale", [
    ("RO01", ("They hang silent", "has fallen silent", "the silence comes", "The silent bells",
              "SECONDARY CONCERN: The silver bell network")),
    ("RO04", ("Thick, unnatural vines", "work the thorn splinters", "Find where the enhanced vines")),
    ("RO05", ("requiring replacement to restore the tower", "Attune the spare", "Attune the crystal")),
    ("RO06", ("Hidden Bell Clapper", "missing silver bell clapper", "missing bell clapper",
              "missing clapper hidden", "Re-hang the recovered clapper", "damaged bell frame")),
    ("TW02", ("Stealth DC 13", "ONE Stealth check", "Stealth check is asked", "On a failure the ambush is sprung")),
])
@pytest.mark.parametrize("begun", ["before the parts", "with them"])
def test_completed_scene_bells_in_story_and_reviewer(tmp_path, monkeypatch, here, stale, begun):
    """A tower's text changes with its own bell; the other two texts wait for all three. In a game begun before the
    quest had parts all of them wait for the quest."""
    import json
    from utils import completed_scenes, shipped_modules
    module = "The_Thornwood_Watch"
    root = Path(__file__).parents[1]
    src = root / "modules" / module
    area_id = here[:2] + "001"
    area = json.loads((src / "areas" / (area_id + "_BU.json")).read_bytes())
    room = next(row for row in area["locations"] if row["locationId"] == here)
    before = json.dumps(room)
    plot = json.loads((src / "module_plot_BU.json").read_bytes())
    quest = plot["plotPoints"][0]["sideQuests"][0]
    owner, scene = next(("." + owner["id"] if owner is not quest else "", row) for owner in (quest, *quest["parts"])
                        for row in owner.get("completedScenes", ()) if row["locationId"] == here)
    assert bool(owner) == (here in ("RO04", "RO05", "RO06"))
    if begun == "before the parts":
        del quest["completedScenes"], quest["parts"]
        owner = ""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(shipped_modules, "install_root", lambda: str(root))
    local = Path("modules") / module
    local.mkdir(parents=True)
    (local / "module_declaration.json").write_bytes((src / "module_declaration.json").read_bytes())
    for name in ("module_plot.json", "module_plot_BU.json"):
        (local / name).write_text(json.dumps(plot))
    state = dict(format="nql-live-state", places=["loc:%s/%s" % (module, here)],
                 quests=[dict(id="quest:%s/SQ001%s" % (module, owner), status="completed")])
    Path("live_state.json").write_text(json.dumps(state))
    bodies = _scene_inputs(room, module, area_id, monkeypatch)
    for body in bodies:
        assert scene["description"][:35] in body
        for old in stale:
            assert old not in body
    view = completed_scenes.project(module, room)
    for field, rows in room.items():
        if field in ("description", "accessibility", "adventureSummary", "dmInstructions"):
            continue
        if field in scene.get("omit", {}):
            rows = [row for i, row in enumerate(rows) if i not in scene["omit"][field]]
        assert view[field] == rows
    assert view["dmInstructions"] == scene.get("dmInstructions", room["dmInstructions"])
    assert json.dumps(room) == before
    state["quests"][0]["status"] = "started"
    Path("live_state.json").write_text(json.dumps(state))
    assert completed_scenes.project(module, room) is room


@pytest.mark.parametrize("here,ways", [
    ("RO03", ("not as part of the initial crisis briefing. While SQ002 is not started and the party asks her about "
              "supplies or about her chest, have Sila say, ", "Raiders took my cart and my iron-banded chest. Bring me "
              "that chest, and I will stay.", "the trail is hard to read but not lost", "takes one hour and needs no new check",
              "can follow it. The offer itself takes no time; the hour passes only when they search on.")),
    ("RO05", ("when they examine the tracks: ", "iron banding stamped with Sila's trade mark",
              "Finding the cache still takes the Investigation check, DC 12. Sila's iron-banded chest is in it. If "
              "that check fails, the cache is well hidden but not lost.", "takes one hour and needs no new check; when the hour has passed, the party finds the cache: "
              "tools, papers and Sila's iron-banded chest, locked. The offer itself takes no time; the hour passes only when they search on.")),
    ("RO06", ("they find the missing clapper hidden among the rubble. If that check fails, the clapper is well "
              "hidden but not lost. Say so, and offer to keep searching.", "takes one hour and needs no new check; when "
              "the hour has passed, the party finds the clapper. The offer itself takes no time; the hour passes only "
              "when they search on. The bandits will flee")),
])
@pytest.mark.parametrize("bells", ["started", "completed"])
def test_second_ways_reach_story_and_reviewer(tmp_path, monkeypatch, here, ways, bells):
    """A failed search for the trail, the cache or the bell clapper costs an hour, not the thing. Ringing the bells
    hides neither the trail nor the cache; the clapper is no longer looked for."""
    import json
    from utils import completed_scenes, shipped_modules
    module = "The_Thornwood_Watch"
    root = Path(__file__).parents[1]
    src = root / "modules" / module
    area = json.loads((src / "areas/RO001_BU.json").read_bytes())
    room = next(row for row in area["locations"] if row["locationId"] == here)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(shipped_modules, "install_root", lambda: str(root))
    local = Path("modules") / module
    local.mkdir(parents=True)
    (local / "module_declaration.json").write_bytes((src / "module_declaration.json").read_bytes())
    for name in ("module_plot.json", "module_plot_BU.json"):
        (local / name).write_bytes((src / "module_plot_BU.json").read_bytes())
    Path("live_state.json").write_text(json.dumps(dict(
        format="nql-live-state", places=["loc:%s/%s" % (module, here)],
        quests=[dict(id="quest:%s/SQ001%s" % (module, part), status=bells) for part in ("", ".east", ".west", ".north")])))
    swapped = completed_scenes.project(module, room) is not room
    assert swapped == (here != "RO03" and bells == "completed")
    story, _arrival, *reviews = _scene_inputs(room, module, "RO001", monkeypatch)  # arrival prose gets no instructions
    assert len(reviews) == 2
    for body in (story, *reviews):
        for words in ways:
            assert (words in body) == (here != "RO06" or bells == "started")
    if here == "RO05":  # the check the mark points to is still offered
        assert any(check.startswith("Investigation DC 12: Follow drag marks") for check in room["dcChecks"])


def test_the_hermit_has_the_water_that_frees_the_naiad(monkeypatch, tmp_path):
    """Word for word the text tried on the real model (replay34, arm S)."""
    import json
    monkeypatch.chdir(tmp_path)
    area = json.loads((Path(__file__).parents[1] / "modules/The_Thornwood_Watch/areas/TW001_BU.json").read_bytes())
    room = next(row for row in area["locations"] if row["locationId"] == "TW04")
    story, _arrival, *reviews = _scene_inputs(room, "The_Thornwood_Watch", "TW001", monkeypatch)
    assert len(reviews) == 2
    for body in (story, *reviews):
        assert ("or peaceful persuasion with an offering of purified spring water (DC 15). Maelo has one flask of clean water "
                "left from before the taint. When the party wants to free her, he tells them so and pours it out as their "
                "offering. She rises every time someone calls to her; on a failed check she attacks. A freed naiad ") in body


@pytest.mark.parametrize("status", ["not started", "started", "completed"])
def test_thane_is_seen_at_his_camp_until_his_quest_is_done(tmp_path, monkeypatch, status):
    """Word for word the text tried on the real model (replay32, arm T). A game begun before it is left as it was."""
    import json
    from utils import completed_scenes, shipped_modules
    module, thane = "The_Thornwood_Watch", (
        " Ranger Thane sits against a broken tent pole. His sword arm is blackened by a wound, but he is alive, awake and "
        "able to speak.")
    root = Path(__file__).parents[1]
    src = root / "modules" / module
    area = json.loads((src / "areas/NCW001_BU.json").read_bytes())
    room = dict(next(row for row in area["locations"] if row["locationId"] == "NC04"), adventureSummary="They met.")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(shipped_modules, "install_root", lambda: str(root))
    local = Path("modules") / module
    local.mkdir(parents=True)
    (local / "module_declaration.json").write_bytes((src / "module_declaration.json").read_bytes())
    plot = json.loads((src / "module_plot_BU.json").read_bytes())
    side = next(side for point in plot["plotPoints"] for side in point["sideQuests"] if side["id"] == "SQ006")
    (scene,) = side.pop("completedScenes")  # the installed copy has it; a game begun before it does not
    for name in ("module_plot.json", "module_plot_BU.json"):
        (local / name).write_text(json.dumps(plot))
    Path("live_state.json").write_text(json.dumps(dict(
        format="nql-live-state", places=["loc:%s/NC04" % module],
        quests=[dict(id="quest:%s/SQ006" % module, status=status)])))
    done = status == "completed"
    assert room["description"].endswith("spreads further each day." + thane)
    for body in _scene_inputs(room, module, "NCW001", monkeypatch):
        assert "spreads further each day." in body and (thane in body) is not done
    if done:
        view = completed_scenes.project(module, room)
        assert view["description"] + thane == room["description"] and "adventureSummary" not in view
    before = dict(room, description=scene["description"])
    assert completed_scenes.project(module, before) is before


_CAGE_FALLS = (" When Sir Garran is defeated or himself again, or the relic is bound, cleansed or destroyed, the Shadow Cage "
               "falls apart at once and Scout Elen is free. Until then only breaking the cage frees her.")
_RITUAL_ENDS = (" The containment ritual binds the relic only when its Arcana check succeeds; it does not use up "
                 "the Knight's Heart, which the hero keeps. Outside a fight, once the relic is bound, cleansed or "
                 "destroyed, its hold on Sir Garran ends: he is himself again, lays down his sword and yields. "
                 "After the ritual, record only that it is solved and that he surrendered (submission); the "
                 "relic, the cage, Elen and the quest need no entry.")
_ELEN_FREE = ("Sir Garran's fate is settled. The Shadow Cage has fallen apart and Scout Elen is free: weak, but alive and able "
              "to walk and speak. ")


@pytest.mark.parametrize("status", ["not started", "started", "completed"])
@pytest.mark.parametrize("game", ["new", "running"])
def test_elen_is_free_when_garrans_fate_is_settled(tmp_path, monkeypatch, status, game):
    """Word for word the texts tried on the real model (replay53, replay61). Before the quest is closed she is caged. A game
    begun before these texts keeps its own room, and gets the settled one from the installed copy."""
    import json
    from utils import completed_scenes, shipped_modules
    module, root = "Keep_of_Doom", Path(__file__).parents[1]
    src = root / "modules" / module
    area = json.loads((src / "areas/TCD001_BU.json").read_bytes())
    room = dict(next(row for row in area["locations"] if row["locationId"] == "E07"), adventureSummary="Elen is caught.")
    plot = json.loads((src / "module_plot_BU.json").read_bytes())
    if game == "running":
        room["dmInstructions"] = room["dmInstructions"].replace(_RITUAL_ENDS + _CAGE_FALLS, "")
        del next(point for point in plot["plotPoints"] if point["id"] == "PP004")["completedScenes"]
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(shipped_modules, "install_root", lambda: str(root))
    local = Path("modules") / module
    local.mkdir(parents=True)
    (local / "module_declaration.json").write_bytes((src / "module_declaration.json").read_bytes())
    for name in ("module_plot.json", "module_plot_BU.json"):
        (local / name).write_text(json.dumps(plot))
    Path("live_state.json").write_text(json.dumps(dict(
        format="nql-live-state", places=["loc:%s/E07" % module],
        quests=[dict(id="quest:%s/PP004" % module, status=status)])))
    done = status == "completed"
    story, arrival, *reviews = _scene_inputs(room, module, "TCD001", monkeypatch)
    assert len(reviews) == 2
    for body in (story, arrival, *reviews):
        assert ("only wisps of shadow are left." in body) is done
        assert ("holds the fully manifested form of Sir Garran Vael" in body) is not done
    for body in (story, *reviews):  # arrival prose gets no instructions
        assert (_ELEN_FREE in body) is done and (_RITUAL_ENDS + _CAGE_FALLS in body) is (game == "new" and not done)
    view = completed_scenes.project(module, room)
    if not done:
        assert view is room
        return
    assert "adventureSummary" not in view and "accessibility" not in view
    assert view["dmInstructions"].startswith(_ELEN_FREE)
    # What stays true of the relic is said in the room's own words.
    for sentence in view["dmInstructions"][len(_ELEN_FREE):].split(". "):
        assert sentence.rstrip(".") in room["dmInstructions"]


def test_the_people_and_things_of_the_relic_chamber_agree_with_its_rule():
    import json
    area = json.loads((Path(__file__).parents[1] / "modules/Keep_of_Doom/areas/TCD001_BU.json").read_bytes())
    room = next(row for row in area["locations"] if row["locationId"] == "E07")
    assert room["dmInstructions"].count(_RITUAL_ENDS + _CAGE_FALLS) == 1
    # Bound, cleansed or destroyed: he and she go free each time, so no sentence may promise otherwise.
    assert "different consequences for Sir Garran" not in room["dmInstructions"]
    elen = next(row for row in room["npcs"] if row["name"] == "Scout Elen")
    cage = next(row for row in room["monsters"] if row["name"] == "Shadow Cage")
    assert elen["description"] == ("Held in the Shadow Cage near the ceiling until it falls apart, barely conscious but still "
                                   "alive.")
    assert "Breaking it frees Elen." in cage["strategy"] and "only way" not in cage["strategy"]


def test_the_shipped_places_are_written_in_plain_letters():
    """#2608: a word with an accent came back damaged in a live summary of the Forgotten Ossuary."""
    import json
    found = [(path.name, letter) for path in (Path(__file__).parents[1] / "modules").glob("*/areas/*_BU.json")
             for letter in json.dumps(json.loads(path.read_bytes()), ensure_ascii=False)
             if letter.isalpha() and not letter.isascii()]
    assert found == []


@pytest.mark.parametrize("omit", [{"typedFacts": [0]}, {"features": [-1]}, {"dcChecks": [True]},
                                  {"features": [1, 1]}, {"plotHooks": ["0"]}, None, {}])
def test_completed_scene_rejects_invalid_omissions(omit):
    from utils.completed_scenes import clean_scenes
    entry = dict(id="PP001", completedScenes=[dict(locationId="A01", description="Open.", omit=omit)])
    assert clean_scenes(dict(plotPoints=[entry]), ["A01"]) == ["PP001"]
    assert "completedScenes" not in entry


def test_open_quest_context_separates_author_from_progress(tmp_path, monkeypatch):
    """Seat 19: a closed parent, last repair logged, side quest still started."""
    import json
    from core.nql import party_helpers
    from utils import quest_record

    module = "The_Thornwood_Watch"
    source = Path(__file__).resolve().parents[1] / "modules" / module / "module_plot_BU.json"
    monkeypatch.chdir(tmp_path)
    folder = Path("modules") / module
    folder.mkdir(parents=True)
    (folder / source.name).write_bytes(source.read_bytes())
    plot = json.loads(source.read_bytes())
    side = next(row for key, _, row in quest_record.entries(plot) if key == "SQ001")
    authored = side["plotImpact"]
    assert "The quest is done when all three bells ring again" in authored and "updatePlot" not in authored
    progress = "All three repairs recorded."
    side.update(status="in progress", plotImpact=progress)
    (folder / "module_plot.json").write_text(json.dumps(plot))
    Path("party_tracker.json").write_text(json.dumps(dict(
        module="The Thornwood Watch", worldConditions=dict(currentLocationId="RO06"))))
    live = dict(format="nql-live-state", checksum="stub", places=[], requests=[], occupants=[],
                quests=[dict(id=quest_record.quest_id(module, "PP001"), status="completed"),
                        dict(id=quest_record.quest_id(module, "SQ001"), status="started",
                             log=[dict(kind="started", text="First repair"), dict(kind="note", text=progress)]),
                        dict(id="quest:Other/SQ002", status="started")])
    Path("live_state.json").write_text(json.dumps(live))
    monkeypatch.setattr(party_helpers, "service_people", lambda *args: ({}, {}))
    monkeypatch.setattr(party_helpers, "_notes", party_helpers.ContextVar("test_notes", default=()))
    before = {p: p.read_bytes() for p in tmp_path.rglob("*.json")}
    for dm in (True, False, True):
        history = [dict(role="system", content="Stable"), dict(role="user" if dm else "assistant", content="Turn")]
        messages = party_helpers.model_context(history, tell_departures=dm)
        assert messages[::2] == history and len(history) == 2
        facts = json.loads(messages[1]["content"])
        assert facts.pop("authoredPlotImpact") == {"SQ001": authored}
        assert facts.pop("latestPlotImpact", None) == ({"SQ001": progress} if dm else None)
        assert facts == dict(inServiceIds=[], startedTaskIds=[quest_record.quest_id(module, "SQ001")], helpers=[])
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*.json")}


@pytest.mark.parametrize("case", ["started", "reopened", "unstarted", "completed", "failed",
                                  "duplicate", "duplicate_live", "typed", "unknown_version", "empty", "legacy", "missing"])
def test_open_quest_impact_scope(tmp_path, monkeypatch, case):
    import json
    from utils.quest_record import open_quest_impacts

    monkeypatch.chdir(tmp_path)
    folder = Path("modules/New_Map")
    folder.mkdir(parents=True)
    quest = dict(id="quest:New_Map/P1", status=case if case in ("completed", "failed", "unstarted") else "started")
    if case == "reopened":
        quest["log"] = [dict(kind="completed"), dict(kind="reopened")]
    entry = dict(id="P1", status="in progress" if case == "legacy" else "not started",
                 plotImpact="" if case == "empty" else "Finish at the quay.")
    if case in ("typed", "unknown_version"):
        entry["completion"] = {"version": 1 if case == "typed" else 42}
    if case != "missing":
        (folder / "module_plot.json").write_text(json.dumps(dict(plotPoints=[entry] * (2 if case == "duplicate" else 1))))
    live = dict(quests=[quest] * (2 if case == "duplicate_live" else 1))
    wanted = {"authoredPlotImpact": {"P1": "Finish at the quay."}} if case in ("started", "reopened", "unknown_version") else {}
    assert open_quest_impacts("New Map", live, include_progress=True) == wanted


@pytest.fixture
def leads_game(tmp_path, monkeypatch):
    """A small two-area module: A01 - A02 - B01, a hidden A03, all of it on disk."""
    import json
    from types import SimpleNamespace
    from utils import quest_leads

    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "modules/Old_World"
    (folder / "areas").mkdir(parents=True)

    def room(key, name, links, area=(), seen=True, **more):
        return dict(locationId=key, name=name, connectivity=links, areaConnectivity=[], areaConnectivityId=list(area),
                    doors=[], explorationState=dict(status="visited" if seen else "unvisited"), **more)

    areas = {
        "A001": [room("A01", "Camp", ["A02", "A03"]), room("A02", "Ford", ["A01"], ["B01"]),
                 room("A03", "Hidden Vault", ["A01"], seen=False)],
        "B001": [room("B01", "Old Gate", ["B02"], ["A02"]), room("B02", "Secret Crypt", ["B01"], seen=False)]}
    live = dict(format="nql-live-state", characters=[dict(id="char:hilda", location="loc:Old_World/A01")],
                quests=[], journal=dict(entries=[]),
                map=dict(party=["char:hilda"], visited=["loc:Old_World/" + k for k in ("A01", "A02", "B01")],
                         closed=[], hazards=[]))
    party = dict(module="Old World", partyMembers=["Hilda"],
                 worldConditions=dict(currentLocationId="A01", currentAreaId="A001"))
    word = dict(unstarted="not started", started="in progress", completed="completed", failed="failed")
    game = SimpleNamespace(areas=areas, live=live, party=party, status=dict(P1="completed", P2="started"),
                           ticks={}, open={}, parts={}, target="B001", folder=folder)

    def entry(key, title, **more):
        return dict(id=key, title=title, status=word[game.status.get(key, "unstarted")], ready=True,
                    open=game.open.get(key, []), bypassed=False, description="SECRET", **more)

    def lines():
        plot = dict(plotPoints=[
            entry("P1", "Hold the Ford", location="A001",
                  sideQuests=[entry("S%d" % n, "Task %d" % n, involvedLocations=["A02"]) for n in range(1, 5)]),
            entry("P2", "Beyond the Gate", location=game.target), entry("P3", "The Traitor Is Hilda", location="B001")])
        live["quests"] = [dict(id="quest:Old_World/" + key, status=game.status.get(key, "unstarted"),
                               log=[dict(kind="started", tick=game.ticks.get(key, 1))])
                          for key in ("P1", "S1", "S2", "S3", "S4", "P2", "P3")]
        live["quests"] += [dict(id="quest:Old_World/" + key, status=state,
                                log=[dict(kind=state, tick=game.ticks[key])] if key in game.ticks else [])
                           for key, state in game.parts.items()]
        for area, rooms in areas.items():
            (folder / "areas" / (area + ".json")).write_text(json.dumps(
                dict(areaId=area, areaName=area, locations=rooms)))
        Path("live_state.json").write_text(json.dumps(live))
        Path("party_tracker.json").write_text(json.dumps(party))
        before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
        answer = quest_leads.leads("Old World", plot)
        assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
        assert "SECRET" not in str(answer) and "Traitor" not in str(answer)
        return answer

    game.lines, game.module = lines, quest_leads
    game.stand = lambda key, area: (party["worldConditions"].update(currentLocationId=key, currentAreaId=area),
                                    live["characters"][0].update(location="loc:Old_World/" + key))
    return game


MAIN_LEAD = "Main quest: Beyond the Gate."


def test_leads_name_the_known_road_and_follow_the_party(leads_game):
    game = leads_game
    assert game.lines() == [MAIN_LEAD + " Head toward Old Gate via Ford."]
    game.stand("A02", "A001")
    assert game.lines() == [MAIN_LEAD + " Head to Old Gate."]
    game.stand("B01", "B001")
    assert game.lines() == [MAIN_LEAD]
    game.target = "B01"
    assert game.lines() == [MAIN_LEAD + " You're at Old Gate."]


@pytest.mark.parametrize("case", ["unvisited", "map_only", "locked_door", "duplicate_name", "closed_road", "tie",
                                  "old_save", "party_elsewhere", "second_entrance", "unknown_room", "unreadable_area"])
def test_leads_drop_an_unproven_place_and_keep_the_task(leads_game, case):
    game = leads_game
    rooms = {r["locationId"]: r for rows in game.areas.values() for r in rows}
    travel = game.live["map"]
    if case == "unvisited":
        travel["visited"].remove("loc:Old_World/B01")
    elif case == "map_only":
        rooms["B01"]["explorationState"] = dict(status="unvisited")
    elif case == "locked_door":
        rooms["A02"]["doors"] = [dict(name="Gate", type="regular", locked=True)]
    elif case == "duplicate_name":
        rooms["A03"]["name"] = "old gate"
    elif case == "closed_road":
        travel["closed"] = [dict(any="record")]
    elif case == "tie":
        game.areas["A001"].append(dict(rooms["A02"], locationId="A04", name="Bridge"))
        rooms["A01"]["connectivity"].append("A04")
        travel["visited"].append("loc:Old_World/A04")
    elif case == "old_save":
        del game.live["map"]
    elif case == "party_elsewhere":
        game.live["characters"][0]["location"] = "loc:Old_World/A02"
    elif case == "second_entrance":
        rooms["B02"].update(explorationState=dict(status="visited"), areaConnectivityId=["A01"])
        travel["visited"].append("loc:Old_World/B02")
    elif case == "unknown_room":
        game.target = "B02"
    else:
        (game.folder / "areas/C001.json").write_text("{")
    assert game.lines() == [MAIN_LEAD]


def test_leads_use_a_locked_road_only_after_walking_it(leads_game):
    game = leads_game
    game.areas["A001"][1]["doors"] = [dict(name="Gate", type="regular", locked=True)]
    assert game.lines() == [MAIN_LEAD]
    for trip, (start, end) in enumerate((("A01", "A02"), ("A02", "B01"))):
        for kind, key in (("departure", start), ("arrival", end)):
            game.live["journal"]["entries"].append(
                dict(id="journal:Old_World/t%d/%s" % (trip, kind), kind=kind, place="loc:Old_World/" + key))
    assert game.lines() == [MAIN_LEAD + " Head toward Old Gate via Ford."]


def test_rewinding_the_journal_does_not_keep_an_ending_or_reveal_the_plot(leads_game, monkeypatch):
    from utils import quest_player_formatter as journal, quest_record

    leads_game.lines()
    step = dict(id="P", status="in progress", title="Repair the forges", description="SECRET",
                sideQuests=[dict(id="S", title="The bell", status="in progress", description="SECRET")])
    plot = dict(plotPoints=[step, dict(id="Q", title="Arrival", status="completed")])
    old = dict(quests=dict(P=dict(status="completed", playerDescription="All three forges work.",
                                  sideQuests=dict(S=dict(status="failed", playerDescription="Lost."))),
                           Q=dict(status="completed", playerDescription="You arrived.")))
    monkeypatch.setattr(quest_record, "module_plot", lambda module: plot)
    monkeypatch.setattr(quest_record, "quest_view", lambda module: {})
    now = journal._as_of_now("Old_World", old)["quests"]
    assert now["P"]["status"] == "in progress" and now["P"]["playerDescription"] == ""
    assert now["P"]["sideQuests"]["S"]["playerDescription"] == ""
    assert now["Q"]["playerDescription"] == "You arrived."

    # An older file with no words has no ending to suppress. Keep the
    # author's fallback for both a blank main entry and an empty side entry.
    old["quests"]["P"]["playerDescription"] = " \t"
    old["quests"]["P"]["sideQuests"]["S"]["playerDescription"] = ""
    step["description"] = "Repair the forges."
    step["sideQuests"][0]["description"] = "Find the bell."
    now = journal._as_of_now("Old_World", old)["quests"]
    assert now["P"]["playerDescription"] == "Repair the forges."
    assert now["P"]["sideQuests"]["S"]["playerDescription"] == "Find the bell."


def test_leads_rows_never_reveal_or_guess(leads_game):
    game = leads_game
    game.status.update(S1="started", S2="started", S3="started", S4="failed")
    game.ticks.update(S1=5, S2=9, S3=7)
    assert game.lines()[1:] == ["Side quest: Task 2.", "Side quest: Task 3."]
    game.status = dict(P2="started", P3="started", S1="started")
    game.open = dict(P3=["P2"])  # begun early: the earlier quest is the way on
    assert game.lines()[0].startswith(MAIN_LEAD)
    game.status, game.open = dict(P1="started", P2="started"), {}
    assert game.lines() == []  # two current main quests: no choice, and no claim of none
    game.status = dict(P1="completed")
    assert game.lines() == []  # between two quests: nothing, not a dead end
    game.status = {}
    assert game.lines() == ["No known leads yet."]
    game.status = dict(P1="completed", P2="completed", P3="failed")
    assert game.lines() == []


@pytest.mark.parametrize("case", ["no_document", "other_module", "status_differs", "file_statuses", "duplicate",
                                  "moved_while_reading", "linked_folder", "bad_module", "no_plot"])
def test_leads_unavailable_leaves_the_ordinary_journal(leads_game, monkeypatch, case):
    import json
    game = leads_game
    leads = game.module.leads
    assert game.lines()
    row = dict(id="P2", title="Beyond the Gate", status="in progress", ready=True, open=[], location="B001")
    plot, module = dict(plotPoints=[row]), "Old World"
    assert leads(module, plot)
    if case == "no_document":
        Path("live_state.json").unlink()
    elif case == "other_module":
        module = "Other World"
    elif case == "status_differs":
        row["status"] = "completed"
    elif case == "file_statuses":
        del row["ready"]
    elif case == "duplicate":
        plot["plotPoints"].append(dict(row))
    elif case == "moved_while_reading":
        real = game.module._lines
        monkeypatch.setattr(game.module, "_lines", lambda *a: (
            real(*a), Path("party_tracker.json").write_text(json.dumps(dict(game.party, moved=True))))[0])
    elif case == "linked_folder":
        game.folder.rename("elsewhere")
        game.folder.symlink_to(Path("elsewhere").absolute(), target_is_directory=True)
    elif case == "bad_module":
        module = "../Old_World"
    else:
        plot = None
    assert leads(module, plot) is None


@pytest.mark.parametrize("answer", [["Main quest: X."], None, [], OSError("busy")])
def test_journal_answer_carries_leads_only_when_available(tmp_path, monkeypatch, answer):
    import ast
    from utils import quest_leads, quest_parts, quest_player_formatter, quest_record

    source = Path(__file__).resolve().parents[1] / "web/web_interface.py"
    node = next(n for n in ast.parse(source.read_text(encoding="utf-8")).body
                if isinstance(n, ast.FunctionDef) and n.name == "handle_plot_data_request")
    node.decorator_list = []
    monkeypatch.chdir(tmp_path)
    Path("party_tracker.json").write_text('{"module": "Old World"}')
    monkeypatch.setattr(quest_player_formatter, "load_current_player_quests", lambda m: {"quests": {}})
    monkeypatch.setattr(quest_record, "module_plot", lambda m, **kw: {"plotPoints": []})

    def fake(module, plot, **kwargs):
        assert (module, plot) == ("Old_World", {"plotPoints": []})
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(quest_leads, "leads", fake)
    # The rows of a quest's parts come the same way, and a fault there costs only them.
    rows = [dict(label="Mend the upper forge", state="done"), dict(label="Mend the gate forge", state="open")]
    monkeypatch.setattr(quest_player_formatter, "load_current_player_quests", lambda m: {"quests": {
        "PP001": {"id": "PP001", "sideQuests": {"SQ001": {"id": "SQ001"}, "SQ002": {"id": "SQ002"}}}}})
    monkeypatch.setattr(quest_parts, "journal", fake if isinstance(answer, Exception) else lambda module, **kw: {"SQ001": rows})
    sent = []
    env = dict(os=__import__("os"), json=__import__("json"), debug=lambda *a, **kw: None,
               _ui_response=lambda data, body: body, emit=lambda name, body: sent.append((name, body)))
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), "exec"), env)
    env["handle_plot_data_request"]()
    (name, body), = sent
    assert name == "plot_data_response" and "error" not in body
    assert body["data"].get("leads", "absent") == (answer if isinstance(answer, list) and answer else "absent")
    (point,) = body["data"]["plotPoints"]
    assert "parts" not in point and [side.get("parts") for side in point["sideQuests"]] == [
        None if isinstance(answer, Exception) else rows, None]


def _way(label="Cross the ford to the old gate", to="B01", **more):
    return dict(label=label, destinationLocationId=to, **more)


@pytest.fixture
def waypoint_game(leads_game):
    import json
    game = leads_game

    def author(**leads):
        """The game's own plot file with these publicLead blocks."""
        plot = dict(plotPoints=[dict(id="P1", sideQuests=[dict(id="S%d" % n) for n in range(1, 5)]),
                                dict(id="P2"), dict(id="P3")])
        rows = {e["id"]: e for p in plot["plotPoints"] for e in [p, *p.get("sideQuests", [])]}
        for key, value in leads.items():
            rows[key]["publicLead"] = dict(dict(version=1), **value)
            rows[key].update(parts=rows[key]["publicLead"].pop("parts")) if "parts" in value else None
        (game.folder / "module_plot.json").write_text(json.dumps(plot))

    game.author = author
    return game


def test_waypoint_shows_the_label_and_only_a_known_or_public_road(waypoint_game):
    game = waypoint_game
    seen = game.live["map"]["visited"]
    row = "Main quest: Cross the ford to the old gate."
    game.author(P2=dict(waypoints=[_way()]))
    assert game.lines() == [row + " Head toward Old Gate via Ford."]
    seen.remove("loc:Old_World/B01")
    assert game.lines() == [row + " Head to Old Gate."]  # the place is public, the road is not
    seen.remove("loc:Old_World/A02")
    game.author(P2=dict(waypoints=[_way(publicRoad=["A02", "B01"])]))
    assert game.lines() == [row + " Head to Old Gate."]  # nothing fills the gap to A02
    game.author(P2=dict(waypoints=[_way(publicRoad=["A01", "A02", "B01"])]))
    assert game.lines() == [row + " Head toward Old Gate via Ford."]
    game.live["map"]["closed"] = [dict(any="record")]
    assert game.lines() == [row + " Head to Old Gate."]
    game.stand("B01", "B001")
    assert game.lines() == [row + " You're at Old Gate."]
    del game.live["map"]  # an old save: step 1's title, no place
    assert game.lines() == [MAIN_LEAD]


def test_the_authors_road_decides_between_two_that_are_as_quick(waypoint_game):
    """At the Nexus two ways lead back to the hermit, both as quick: the note named him and no road."""
    game = waypoint_game
    row = "Main quest: Cross the ford to the old gate."
    camp, ford = game.areas["A001"][:2]
    game.areas["A001"].append(dict(ford, locationId="A04", name="Bridge"))
    camp["connectivity"].append("A04")
    game.live["map"]["visited"].append("loc:Old_World/A04")
    game.author(P2=dict(waypoints=[_way()]))
    assert game.lines() == [row + " Head to Old Gate."]  # nobody says which
    for stop, name in (("A02", "Ford"), ("A04", "Bridge")):
        game.author(P2=dict(waypoints=[_way(publicRoad=["A01", stop, "B01"])]))
        assert game.lines() == [row + " Head toward Old Gate via %s." % name]
        game.author(P2=dict(waypoints=[_way(publicRoad=[stop, "B01"])]))  # it need not begin where the party stands
        assert game.lines() == [row + " Head toward Old Gate via %s." % name]
    game.author(P2=dict(waypoints=[_way(publicRoad=["A02", "A01", "A04", "B01"])]))
    assert game.lines() == [row + " Head to Old Gate."]  # it names both
    # The quicker road stands, whatever the author names.
    camp["connectivity"].append("B01")
    game.areas["B001"][0]["areaConnectivityId"].append("A01")
    game.author(P2=dict(waypoints=[_way(publicRoad=["A01", "A02", "B01"])]))
    assert game.lines() == [row + " Head to Old Gate."]


@pytest.fixture
def smith_game(tmp_path, monkeypatch):
    """An adventure nobody has written: three smithies round a hall, a spring behind the
    third. No step has a publicLead; every step has a typed deed."""
    import json
    from types import SimpleNamespace
    from utils import quest_leads

    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "modules/Cold_Forges"
    (folder / "areas").mkdir(parents=True)

    def room(key, name, links, area=()):
        return dict(locationId=key, name=name, connectivity=links, areaConnectivity=[], areaConnectivityId=list(area), doors=[])

    rooms = {r["locationId"]: r for r in (
        room("S00", "Gather Hall", ["S01", "S02", "S03"]), room("S01", "Ashhand Smithy", ["S00"]),
        room("S02", "Deepvein Smithy", ["S00"]), room("S03", "Stonebrow Smithy", ["S00"], ["H01"]),
        room("H01", "Frozen Spring", ["H02"], ["S03"]), room("H02", "Frost Cellar", ["H01"]))}
    areas = dict(V001=dict(areaName="Forge Vale", recommendedLevel=1), H001=dict(areaName="High Moor", recommendedLevel=1))
    visit = lambda *keys: dict(version=1, visited=list(keys))
    steps = dict(M1=dict(title="Light the Cold Forges", location="V001", completion=visit("S01", "S02", "S03")),
                 M2=dict(title="What Sleeps Under the Spring", location="H001",
                         completion=dict(version=1, resolved=[dict(locationId="H01", occupant="frost_spirit")])))
    game = SimpleNamespace(rooms=rooms, areas=areas, steps=steps, status={}, began={}, noted={}, ended={}, again={}, moves=[], start="S00", visit=visit,
                           gone=set(), live={}, parts={}, side={}, module=quest_leads)
    words = dict(unstarted="not started", started="in progress", completed="completed")

    def log(key):
        kinds = dict(started=game.began, note=game.noted, completed=game.ended, reopened=game.again)
        return [dict(kind=kind, tick=ticks[key]) for kind, ticks in kinds.items() if key in ticks]

    def ask(read=None):
        place = "loc:Cold_Forges/%s".__mod__
        here = game.moves[-1][1] if game.moves else game.start
        seen = {game.start, *(end for move in game.moves for end in move[:2])}
        for area, more in areas.items():
            locations = [dict(r, explorationState=dict(status="visited" if key in seen else "unvisited"))
                         for key, r in rooms.items() if (key[0] == "H") == (area == "H001")]
            (folder / "areas" / (area + ".json")).write_text(json.dumps(dict(areaId=area, locations=locations, **more)))
        side = dict(dict(id="Q1", title="The Lost Hammer", completion=visit("S02")), **game.side)
        points = [dict(dict(id=key, sideQuests=[side] if key == "M1" else []), **step) for key, step in steps.items()]
        (folder / "module_plot.json").write_text(json.dumps(dict(plotPoints=points)))
        state, errand = {key: game.status.get(key, "unstarted") for key in steps}, game.status.get("Q1", "unstarted")
        Path("live_state.json").write_text(json.dumps(dict(dict(
            format="nql-live-state", characters=[dict(id="char:hilda", location=place(here))],
            occupants=[dict(id="occ:Cold_Forges/H01/frost_spirit", count=1)] if "frost_spirit" not in game.gone else [],
            quests=[dict(id="quest:Cold_Forges/" + key, status=word, log=log(key))
                    for key, word in dict(state, Q1=errand, **game.parts).items()],
            journal=dict(entries=[dict(id="journal:Cold_Forges/%d/%s" % (n, kind), kind=kind, place=place(end), tick=tick, seq=2 * n + k)
                                  for n, (start, to, tick) in enumerate(game.moves)
                                  for k, (kind, end) in enumerate((("departure", start), ("arrival", to)))]),
            map=dict(party=["char:hilda"], visited=sorted(map(place, seen)), closed=[], hazards=[])), **game.live)))
        Path("party_tracker.json").write_text(json.dumps(dict(module="Cold Forges", partyMembers=["Hilda"], worldConditions=dict(
            currentLocationId=here, currentAreaId="H001" if here[0] == "H" else "V001"))))
        plot, before = dict(plotPoints=[]), None
        for key, step in steps.items():
            waits = [before] if before and state[before] != "completed" else []
            plot["plotPoints"].append(dict(id=key, title=step["title"], location=step["location"], status=words[state[key]],
                                           ready=state[key] == "unstarted" and not waits, open=waits, bypassed=False,
                                           requires=[before] if before else [], description="SECRET", sideQuests=[dict(
                                               id="Q1", title="The Lost Hammer", status=words[errand], ready=True, open=[],
                                               bypassed=False)] if key == "M1" else []))
            before = key
        answer = (read or quest_leads.leads)("Cold Forges", plot)
        assert "SECRET" not in str(answer)
        assert errand == "started" or "Hammer" not in str(answer)  # a side quest is the author's to tell
        return answer

    game.ask = ask
    return game


FORGES, SPRING = "Main quest: Light the Cold Forges.", "Main quest: What Sleeps Under the Spring."


@pytest.fixture
def step_line(smith_game, monkeypatch):
    """game -> the engine's line for the screen, as the turn loop asks for it."""
    def look():
        def read(module, plot):
            monkeypatch.setattr(smith_game.module.quests, "module_plot", lambda *_args, **_more: plot)
            return smith_game.module.step_done(module)
        return smith_game.ask(read)
    return look


def test_the_screen_line_tells_an_ended_main_step_once_and_the_next(smith_game, step_line):
    game, line = smith_game, 'Your journal: "Light the Cold Forges" is done. Next: "What Sleeps Under the Spring", at Frozen Spring.'
    assert step_line() is None  # the first look only takes note
    game.status["M1"], game.began["M1"] = "started", 1
    assert step_line() is None
    game.status["M1"], game.ended["M1"] = "completed", 9
    assert step_line() == line
    assert step_line() is None  # once
    game.status["M1"], game.again["M1"] = "started", 10
    assert step_line() is None
    game.status["M1"], game.ended["M1"] = "completed", 12
    assert step_line() == line  # ended again
    game.status["M2"], game.ended["M2"] = "completed", 20
    assert step_line() is None  # the adventure is over: it has its own words


def test_the_notice_and_the_journal_keep_the_same_secret(smith_game, step_line, monkeypatch):
    from utils.quest_parts import Seen

    monkeypatch.setattr(Seen, "item", lambda self, key: "catalog:box" if key == "box" else None)
    monkeypatch.setattr(Seen, "things", property(lambda self: {"catalog:box": {("lies", "H01")}}))
    game = smith_game
    game.steps["M2"]["parts"] = [dict(id="box", label="Take the sealed box", locationId="H01", done=dict(found=["box"]))]
    game.parts = {"M2.box": "unstarted"}
    assert step_line() is None
    game.status, game.ended, game.began = dict(M1="completed", M2="started"), dict(M1=8), dict(M2=9)
    assert step_line() == 'Your journal: "Light the Cold Forges" is done. Next: "What Sleeps Under the Spring", at Frozen Spring.'
    assert game.ask() == [SPRING + " Head toward Frozen Spring via Stonebrow Smithy."]
    game.moves = [("S00", "S03", 10), ("S03", "H01", 11)]
    assert game.ask() == ["Main quest: Take the sealed box. You're at Frozen Spring."]
    assert all("Take the sealed box" in line for line in game.ask(game.module.notes))


def test_the_screen_line_is_silent_after_a_load_and_names_several_steps(smith_game, step_line):
    game = smith_game
    game.status["M1"], game.ended["M1"] = "completed", 9
    assert step_line() is None  # an old deed
    game.steps["M3"] = dict(title="Home to the Hall", location="S00", completion=game.visit("S00"))
    game.status["M1"] = "started"
    assert step_line() is None
    game.status.update(M1="completed", M2="completed")
    game.ended["M2"] = 12
    assert step_line() == (
        'Your journal: "Light the Cold Forges" and "What Sleeps Under the Spring" are done. '
        'Next: "Home to the Hall", at Gather Hall.')


@pytest.mark.parametrize("waits", ["a check", "a rest"])
def test_the_screen_line_does_not_come_between_a_question_for_a_roll_and_the_roll(smith_game, step_line, monkeypatch, waits):
    from core.managers import checks_state
    game = smith_game
    assert step_line() is None
    game.status["M1"], game.ended["M1"] = "completed", 9
    with monkeypatch.context() as held:
        held.setattr(checks_state, *(("pending_checks", lambda: [dict(checkId="check-1")]) if waits == "a check"
                                     else ("pending_rest", lambda: dict(kind="long"))))
        assert step_line() is None and step_line() is None
    assert step_line().startswith('Your journal: "Light the Cold Forges" is done.')  # told once the roll is over


def test_the_screen_line_forgets_what_it_told_when_the_game_loop_starts(smith_game, step_line):
    """A Load in the terminal stays in the same process: an early save, then a later one."""
    game = smith_game
    assert step_line() is None
    game.status["M1"], game.ended["M1"] = "completed", 9
    assert step_line() is not None
    game.status.clear(), game.ended.clear()
    game.module.forget_steps_done()
    assert step_line() is None
    game.module.forget_steps_done()
    game.status["M1"], game.ended["M1"] = "completed", 9
    assert step_line() is None
    # The loop forgets before it takes its first turn.
    loop = next(n for n in ast.parse((Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8")).body
                if isinstance(n, ast.FunctionDef) and n.name == "_main_game_loop")
    texts = [ast.unparse(n) for n in loop.body]
    assert texts.index("forget_steps_done()") < next(i for i, text in enumerate(texts) if "quest_leads.step_done(" in text)


def test_the_screen_line_waits_for_the_end_of_a_fight(smith_game, step_line, monkeypatch):
    import json
    from pathlib import Path

    game = smith_game
    assert step_line() is None
    game.status["M1"], game.ended["M1"] = "completed", 9
    write = Path.write_text

    def fight(self, text, *args, **more):
        if self.name == "party_tracker.json":
            party = json.loads(text)
            party["worldConditions"]["activeCombatEncounter"] = "S03-E1"
            text = json.dumps(party)
        return write(self, text, *args, **more)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_text", fight)
        assert step_line() is None
    assert step_line().startswith('Your journal: "Light the Cold Forges" is done.')


def test_the_screen_line_names_no_hidden_place_and_keeps_the_authors_words(smith_game, step_line, monkeypatch):
    game = smith_game
    game.rooms["S03"]["doors"] = [dict(name="Slab", type="secret")]
    assert step_line() is None
    game.status["M1"], game.ended["M1"] = "completed", 9
    assert step_line() is None  # nothing that may be named is open
    game.status["M2"] = "started"
    assert step_line() == 'Your journal: "Light the Cold Forges" is done. Next: "What Sleeps Under the Spring".'
    assert step_line() is None
    game.status["M1"] = "started"
    assert step_line() is None
    game.steps["M2"]["publicLead"] = dict(version=1, waypoints=[dict(
        label="Ask the smiths about the spring", destinationLocationId="S00", recommendedLevel=3)])
    game.status.update(M1="completed", M2="unstarted")
    assert step_line() is None  # this author's lead waits until its step has begun, and so does the line
    game.status["M2"] = "started"
    assert step_line() == 'Your journal: "Light the Cold Forges" is done. Next: "Ask the smiths about the spring", at Gather Hall.'
    game.status["M1"] = "started"
    assert step_line() is None
    monkeypatch.setattr(game.module, "_hero_level", lambda *_args: 1)
    game.status["M1"] = "completed"
    assert step_line() == ('Your journal: "Light the Cold Forges" is done. Next: "Ask the smiths about the spring", '
                           'at Gather Hall. This may be too hard for you yet.')


def test_made_lead_follows_the_open_places_where_the_author_wrote_none(smith_game):
    game = smith_game
    assert game.ask() == [FORGES + " Head to Ashhand Smithy."]  # not begun yet: this is the next step
    game.status["M1"] = "started"
    game.moves = [("S00", "S01", 10), ("S01", "S00", 20)]
    assert game.ask() == [FORGES + " Head to Deepvein Smithy."]
    game.moves += [("S00", "S02", 30)]
    assert game.ask() == [FORGES + " Head toward Stonebrow Smithy via Gather Hall."]
    game.moves += [("S02", "S00", 40), ("S00", "S03", 50)]
    assert game.ask() == [FORGES + " You're at Stonebrow Smithy."]  # the whole stay belongs to the step
    game.moves += [("S03", "S00", 60)]  # nobody has closed the step, and nothing is left of it
    assert game.ask() == [SPRING + " Head toward Frozen Spring via Stonebrow Smithy."]
    story, review = game.ask(game.module.notes)
    assert _told(story) == ("(1) What Sleeps Under the Spring at Frozen Spring. The road from here: Stonebrow Smithy, then "
                            "Frozen Spring.") == _told(review)


def test_made_lead_waits_for_somebody_whose_home_is_another_room(smith_game):
    """The engine keeps such a person once, at home; the step names the room where the party meets them."""
    import json
    game = smith_game
    game.steps["M1"].update(completion=dict(version=1, resolved=[dict(locationId="S02", occupant="old_hob")]))
    declared = Path("modules/Cold_Forges/module_declaration.json")
    declared.write_text(json.dumps(dict(beings=[dict(name="Old Hob", home="S01", appearances=["S01", "S02"])])))
    hob = dict(id="occ:Cold_Forges/S01/old_hob", count=1, location="loc:Cold_Forges/S01")
    game.live["occupants"] = [hob, dict(id="occ:Cold_Forges/H01/frost_spirit", count=1)]
    game.status["M1"], game.began["M1"] = "started", 1
    game.moves = [("S00", "S02", 2), ("S02", "S00", 5)]
    assert game.ask() == [FORGES + " Head to Deepvein Smithy."]
    hob["count"] = 0
    onward = [SPRING + " Head toward Frozen Spring via Stonebrow Smithy."]
    assert game.ask() == onward
    # Without the author's word nobody of that name is on record in that room.
    hob["count"] = 1
    declared.write_text(json.dumps(dict(beings=[])))
    assert game.ask() == onward


def test_made_lead_counts_only_visits_since_the_step_before_was_over(smith_game):
    game = smith_game
    game.steps["M2"]["completion"] = game.visit("S02", "S01")
    game.status, game.ended = dict(M1="completed"), dict(M1=35)
    game.moves = [("S00", "S02", 10), ("S02", "S00", 20), ("S00", "S03", 30)]
    deepvein, ashhand = (SPRING + " Head toward %s Smithy via Gather Hall." % name for name in ("Deepvein", "Ashhand"))
    assert game.ask() == [deepvein]  # the party has been there, but for the step before
    game.ended["M1"] = 15  # that step ended while the party stood there: the visit counts
    assert game.ask() == [ashhand]
    game.ended["M1"], game.status["M2"], game.began["M2"] = 35, "started", 15  # begun early: from then on
    assert game.ask() == [ashhand]
    game.began["M2"] = 36
    game.moves += [("S03", "S00", 40), ("S00", "S02", 50)]
    assert game.ask() == [ashhand]
    game.moves += [("S02", "S00", 60), ("S00", "S01", 70), ("S01", "S00", 80)]
    assert game.ask() == [SPRING + " Head to Ashhand Smithy."]  # the last step, nothing left: back to where it ends
    game.again["M2"] = 90  # reopened: it starts anew
    assert game.ask() == [SPRING + " Head to Deepvein Smithy."]


def test_made_lead_takes_a_step_that_nobody_closed_as_over_since_it_was_left(smith_game):
    game = smith_game
    game.steps["M2"]["completion"] = game.visit("S02", "S01")
    game.status["M1"], game.began["M1"] = "started", 5
    ways = ["S00", "S01", "S00", "S02", "S00", "S03", "S00"]
    game.moves = [(start, end, 10 * n) for n, (start, end) in enumerate(zip(ways, ways[1:]), 1)]
    assert game.ask() == [SPRING + " Head to Deepvein Smithy."]  # both seen, but for the first step


def test_made_lead_returns_to_a_typed_enemy_that_still_stands(smith_game):
    import json
    game = smith_game
    game.status, game.ended = dict(M1="completed", M2="started"), dict(M1=5)
    game.moves = [("S00", "S03", 10), ("S03", "H01", 20), ("H01", "S03", 30)]
    game.steps["M3"] = dict(title="The Frost Cellar", location="H001", completion=game.visit("H02"))
    assert game.ask() == [SPRING + " Head to Frozen Spring."]
    onward = ["Main quest: The Frost Cellar. Head toward Frost Cellar via Frozen Spring."]
    game.gone.add("frost_spirit")
    assert game.ask() == onward
    # A beast that the party may get past does not call it back, unless that is where the story ends.
    beast = dict(id="occ:Cold_Forges/H01/frost_spirit", kind="creatures", count=1)
    game.live["occupants"] = [beast]
    assert game.ask() == onward
    game.status["M2"] = "unstarted"  # nor when the storyteller has not told that it began
    assert game.ask() == onward
    beast["kind"] = "person"
    assert game.ask() == [SPRING + " Head to Frozen Spring."]
    beast["kind"] = "creatures"
    declared = Path("modules/Cold_Forges/module_declaration.json")
    for fields in (dict(arrivals=["M1"]), dict(bossEncounters=[dict(locationId="H01", occupant="frost_spirit")])):
        declared.write_text(json.dumps(fields))
        assert game.ask() == [SPRING + " Head to Frozen Spring."]
    declared.write_text("{")  # it may say so; it cannot be read just now
    assert game.ask() == [SPRING + " Head to Frozen Spring."]
    declared.unlink()
    del game.steps["M3"]
    game.steps["M2"]["completion"]["resolved"].append(dict(locationId="H02", occupant="ice_rat"))
    game.live["occupants"].append(dict(id="occ:Cold_Forges/H02/ice_rat", kind="creatures", count=0))
    game.moves[2:] = [("H01", "H02", 30), ("H02", "H01", 40), ("H01", "S03", 50)]
    assert game.ask() == [SPRING + " Head to Frozen Spring."]  # to the one that is left


def test_made_lead_goes_to_the_open_parts_of_a_step(smith_game):
    """Being in a smithy mends nothing: the way leads to what is open, what it needs first, and not on to the next step."""
    game = smith_game
    game.status, game.began = dict(M1="started"), dict(M1=1)
    mend = lambda room: dict(checks=[dict(locationId=room, stat="skill:athletics", dc=12)])  # noqa: E731
    game.parts = {"M1.ash": "unstarted", "M1.deep": "unstarted", "M1.ore": "unstarted"}
    game.steps["M1"]["parts"] = [dict(id="deep", label="Mend the Deepvein forge", after=["ore"], done=mend("S02")),
                                 dict(id="ore", label="Fetch the ore", done=dict(visited=["S03"])),
                                 dict(id="ash", label="Mend the Ashhand forge", done=mend("S01"))]
    game.moves = [("S00", "S02", 10), ("S02", "S00", 20)]
    assert game.ask() == [FORGES + " Head to Stonebrow Smithy."]
    assert "Fetch the ore" in game.ask(game.module.notes)[0]  # the models still know the job
    game.moves += [("S00", "S01", 30)]
    assert game.ask() == ["Main quest: Mend the Ashhand forge. You're at Ashhand Smithy."]  # something is open here as well
    game.moves += [("S01", "S00", 40), ("S00", "S03", 50)]
    game.parts["M1.ore"] = "completed"
    assert game.ask() == ["Main quest: Mend the Deepvein forge. Head toward Deepvein Smithy via Gather Hall."]
    game.parts["M1.deep"] = "completed"
    assert game.ask() == ["Main quest: Mend the Ashhand forge. Head toward Ashhand Smithy via Gather Hall."]
    # What is left is a part that no typed place tells of: the step stays, and the signpost with it.
    game.steps["M1"]["parts"][2]["done"] = {}
    game.moves += [("S03", "S00", 60)]
    assert game.ask() == [FORGES + " Head to Stonebrow Smithy."]
    game.status["M1"], game.ended["M1"], game.parts["M1.ash"] = "completed", 70, "completed"
    assert game.ask() == [SPRING + " Head toward Frozen Spring via Stonebrow Smithy."]


def test_a_step_does_not_begin_where_its_deed_waits_for_another_one(smith_game):
    """The party stands in a smithy that needs the ore first: the way leads to the ore, before and after the step has begun."""
    game = smith_game
    mend = lambda room: dict(checks=[dict(locationId=room, stat="skill:athletics", dc=12)])  # noqa: E731
    game.parts = {"M1.ore": "unstarted", "M1.deep": "unstarted", "M1.ash": "unstarted"}
    game.steps["M1"]["parts"] = [dict(id="ore", label="Fetch the ore", done=dict(found=["ore"]), locationId="S03"),
                                 dict(id="deep", label="Mend the Deepvein forge", after=["ore"], done=mend("S02")),
                                 dict(id="ash", label="Mend the Ashhand forge", after=["ore"], done=mend("S01"))]
    game.start = "S02"
    assert game.ask() == [FORGES + " Head toward Stonebrow Smithy via Gather Hall."]
    game.status, game.began = dict(M1="started"), dict(M1=1)
    assert game.ask() == ["Main quest: Fetch the ore. Head toward Stonebrow Smithy via Gather Hall."]  # no catalog
    # The ore was found before anybody asked for it: now the smithy itself is a place to begin at.
    game.status, game.began, game.parts["M1.ore"] = {}, {}, "completed"
    assert game.ask() == [FORGES + " You're at Deepvein Smithy."]
    game.start = "S03"
    assert game.ask() == [FORGES + " Head toward Deepvein Smithy via Gather Hall."]  # nothing is left to do for it here


def test_the_signpost_names_a_deed_only_once_it_is_asked_for_and_can_be_done(smith_game, step_line):
    """The label of a deed may tell a secret: until its quest has begun the signpost has the title, as the journal does.
    Then it is the deed that can be done now, also of a side quest, and also where only the deed names its place."""
    game = smith_game
    game.steps["M2"]["parts"] = [dict(id="bind", label="Bind Hild, who froze the forges", done=dict(
        resolved=[dict(locationId="H01", occupant="frost_spirit")]))]
    game.parts = {"M2.bind": "unstarted"}
    step_line()
    game.status["M1"], game.began["M1"] = "started", 1
    step_line()
    game.status["M1"], game.ended["M1"] = "completed", 9
    assert step_line() == 'Your journal: "Light the Cold Forges" is done. Next: "What Sleeps Under the Spring", at Frozen Spring.'
    assert game.ask() == [SPRING + " Head toward Frozen Spring via Stonebrow Smithy."]
    game.status["M2"], game.began["M2"] = "started", 10
    assert game.ask() == [SPRING + " Head toward Frozen Spring via Stonebrow Smithy."]
    assert "Bind Hild, who froze the forges" in game.ask(game.module.notes)[0]
    game.moves = [("S00", "S03", 11), ("S03", "H01", 12), ("H01", "S03", 13), ("S03", "S00", 14)]
    assert game.ask() == ["Main quest: Bind Hild, who froze the forges. Head toward Frozen Spring via Stonebrow Smithy."]
    # The forge waits for its coal; its chimney does not. Both are at the first smithy.
    mend = lambda dc: dict(checks=[dict(locationId="S01", stat="skill:athletics", dc=dc)])  # noqa: E731
    game.status, game.began, game.ended = dict(M1="started"), dict(M1=1), {}
    game.steps["M1"]["parts"] = [dict(id="light", label="Light the Ashhand forge", after=["coal"], done=mend(12)),
                                 dict(id="sweep", label="Sweep the Ashhand chimney", done=mend(10)),
                                 dict(id="coal", label="Fetch the coal", locationId="S03")]
    game.parts = {"M1.light": "unstarted", "M1.sweep": "unstarted", "M1.coal": "unstarted"}
    game.moves = [("S00", "S01", 2), ("S01", "S00", 3)]
    assert game.ask() == ["Main quest: Light the Ashhand forge. Head to Ashhand Smithy."]  # no typed deed brings the coal
    game.steps["M1"]["parts"][2]["done"] = dict(found=["coal"])
    assert game.ask() == ["Main quest: Sweep the Ashhand chimney. Head to Ashhand Smithy."]
    # A deed whose ways have places of their own is done there, not at the place its author wrote beside them.
    sweep = game.steps["M1"]["parts"][1]
    game.steps["M1"]["parts"][1] = dict(sweep, locationId="S01", done=dict(checks=[dict(sweep["done"]["checks"][0], locationId="S02")]))
    assert game.ask() == ["Main quest: Sweep the Ashhand chimney. Head to Deepvein Smithy."]  # unknown coal key
    game.moves += [("S00", "S02", 4), ("S02", "S00", 5)]
    assert game.ask() == ["Main quest: Sweep the Ashhand chimney. Head to Deepvein Smithy."]
    game.parts["M1.sweep"] = "completed"
    assert game.ask() == ["Main quest: Fetch the coal. Head to Stonebrow Smithy."]
    assert "Fetch the coal" in game.ask(game.module.notes)[0]
    # A side quest in progress whose deeds are listed has a signpost too; not begun, only its author sends the party.
    main = game.ask()
    game.side = dict(parts=[dict(id="mallet", label="Bring the mallet back", locationId="S02")])
    game.parts["Q1.mallet"] = "unstarted"
    assert game.ask() == main
    game.status["Q1"] = "started"
    assert game.ask() == [*main, "Side quest: Bring the mallet back. Head to Deepvein Smithy."]
    game.side = {}
    game.parts.pop("Q1.mallet")
    assert game.ask() == [*main, "Side quest: The Lost Hammer."]


SEARCH = "Main quest: Find the Third Smith."


@pytest.fixture
def search_game(smith_game):
    """The third smith is held in the Frost Cellar. A smith at Deepvein knows it, and so does a stone at Stonebrow."""
    game = smith_game
    person = lambda room, slug: dict(id="occ:Cold_Forges/%s/%s" % (room, slug), kind="person", count=1,  # noqa: E731
                                     location="loc:Cold_Forges/" + room)
    game.bram, game.goal = person("S02", "bram_coalhand"), SEARCH + " Head toward Frost Cellar via %s."
    game.live["occupants"] = [game.bram, person("H02", "tolm_ash")]
    search = dict(title="Find the Third Smith", location="V001", tells=["S02", "S03"], parts=[
        dict(id="free", label="Free Tolm Ash", done=dict(resolved=[dict(locationId="H02", occupant="tolm_ash")]))])
    last = game.steps.pop("M2")
    game.steps.clear()
    game.steps.update(M0=dict(title="Light the Hall", location="V001", completion=game.visit("S00")), M1=search, M2=last)
    game.parts, game.status = {"M1.free": "unstarted"}, dict(M0="completed", M1="started")
    game.ended, game.began = dict(M0=5), dict(M1=8)
    return game


def test_a_search_leads_first_to_somebody_who_can_tell_the_way(search_game, step_line):
    game = search_game
    assert game.ask() == [SEARCH + " Head to Deepvein Smithy."]
    story, review = game.ask(game.module.notes)
    assert _told(story) == ("(1) Find the Third Smith: the way is learned at Deepvein Smithy. The road from here: Deepvein "
                            "Smithy.") == _told(review)
    # The player's line for the next step does not say that the smith is there.
    game.status["M0"] = "started"
    assert step_line() is None
    game.status["M0"] = "completed"
    assert step_line() == 'Your journal: "Light the Hall" is done. Next: "Find the Third Smith".'
    game.moves = [("S00", "S02", 1), ("S02", "S00", 2)]  # a visit from before the search
    assert game.ask() == [SEARCH + " Head to Deepvein Smithy."]
    game.moves += [("S00", "S02", 10)]
    assert game.ask() == [game.goal % "Gather Hall"]
    game.moves += [("S02", "S00", 20)]
    assert game.ask() == [game.goal % "Stonebrow Smithy"]


@pytest.mark.parametrize("change, line", [
    ("dead", SEARCH + " Head to Stonebrow Smithy."), ("moved", SEARCH + " Head to Stonebrow Smithy."), ("no road", SEARCH + " Head to Stonebrow Smithy."),
    ("nobody left", None), ("all roads closed", "Main quest: Free Tolm Ash. Head to Frost Cellar."), ("behind the goal", None),
    ("noted", None), ("noted before", SEARCH + " Head to Deepvein Smithy."), ("been to the goal", None), ("no tells", None), ("odd tells", None),
    ("not begun", SEARCH + " Head to Deepvein Smithy."), ("the goal tells", None), ("the goal tells too", SEARCH + " Head to Deepvein Smithy.")])
def test_a_search_never_waits_for_somebody_who_cannot_tell(search_game, change, line):
    """Somebody dead or gone, a road that is closed, a way that is known already: the signpost leads on to the goal."""
    game, step = search_game, search_game.steps["M1"]
    if change in ("dead", "nobody left"):
        game.bram["count"] = 0
    if change == "moved":
        game.bram["location"] = "loc:Cold_Forges/S01"
    if change == "no road":
        game.rooms["S00"]["connectivity"].remove("S02")
        game.rooms["S02"]["connectivity"].clear()
    if change == "all roads closed":
        game.live["map"] = dict(party=["char:hilda"], visited=["loc:Cold_Forges/S00"], closed=[dict(any="record")], hazards=[])
    if change == "nobody left":
        step["tells"] = ["S02"]
    if change == "behind the goal":
        step["tells"], step["parts"][0]["done"] = ["H02"], dict(visited=["H01"])
        line = SEARCH + " Head toward Frozen Spring via Stonebrow Smithy."
    if change in ("noted", "noted before"):
        game.noted = dict(M1=9 if change == "noted" else 4)
    if change == "been to the goal":
        game.moves = [("S00", "H02", 1), ("H02", "S00", 2)]
        line = "Main quest: Free Tolm Ash. Head toward Frost Cellar via Stonebrow Smithy."
    if change in ("no tells", "odd tells"):
        step["tells"] = [] if change == "no tells" else ["S02", 3]
    if change.startswith("the goal tells"):  # the module check reports it
        step["tells"] = ["H02"] + ["S02"] * change.endswith("too")
    if change == "not begun":
        game.status, game.began = dict(M0="completed"), {}
    assert game.ask() == [line or game.goal % "Stonebrow Smithy"]


def test_somebody_of_several_places_can_tell_the_way_in_each(search_game):
    import json
    game = search_game
    game.steps["M1"]["tells"] = ["S01"]
    Path("modules/Cold_Forges/module_declaration.json").write_text(json.dumps(dict(beings=[
        dict(name="Bram Coalhand", home="S02", appearances=["S02", "S01"])])))
    assert game.ask() == [SEARCH + " Head to Ashhand Smithy."]
    game.bram["count"] = 0
    assert game.ask() == [game.goal % "Stonebrow Smithy"]


def test_a_side_quest_that_is_a_search_leads_to_a_teller_as_well(search_game):
    game = search_game
    game.side = dict(tells=["S02"], parts=[dict(id="find", label="Bring back the hammer", done=dict(visited=["H02"]))])
    game.status, game.began = dict(M1="started", Q1="started"), dict(M1=5, Q1=30)
    game.parts["Q1.find"] = "unstarted"
    game.moves = [("S00", "S02", 10), ("S02", "S00", 20)]  # before it was asked for
    assert game.ask()[1:] == ["Side quest: The Lost Hammer. Head to Deepvein Smithy."]
    game.moves += [("S00", "S02", 40)]
    assert game.ask()[1:] == ["Side quest: The Lost Hammer. Head toward Frost Cellar via Gather Hall."]
    assert "Bring back the hammer" in game.ask(game.module.notes)[0]
    # The last step of the adventure is a search as well, and the party has been to its end: back there, and the side
    # quest still asks its way.
    last = dict(title="Hear the Spring", location="H001", tells=["S03"], completion=game.visit("H01"))
    game.steps.update(M1=dict(title="Ask in the Hall", location="V001", completion=game.visit("S00")), M2=last)
    game.status, game.ended, game.began = dict(M0="completed", M1="completed", M2="started", Q1="started"), dict(M0=5, M1=6), dict(M2=7, Q1=30)
    game.moves = [("S00", "S03", 10), ("S03", "H01", 11), ("H01", "S03", 12), ("S03", "S00", 13)]
    assert game.ask() == ["Main quest: Hear the Spring. Head toward Frozen Spring via Stonebrow Smithy.",
                          "Side quest: The Lost Hammer. Head to Deepvein Smithy."]


def test_made_lead_leads_on_through_a_place_that_was_left_before(smith_game):
    game = smith_game  # the step is nobody's yet: neither the engine nor the storyteller has begun it
    game.steps["M2"]["completion"] = game.visit("H01", "H02")
    game.status, game.ended = dict(M1="completed"), dict(M1=5)
    game.moves = [("S00", "S03", 10), ("S03", "H01", 20)]
    assert game.ask() == [SPRING + " You're at Frozen Spring."]
    game.moves.append(("H01", "S03", 30))
    assert game.ask() == [SPRING + " Head toward Frost Cellar via Frozen Spring."]
    game.moves.append(("S03", "H01", 40))
    assert game.ask() == [SPRING + " Head to Frost Cellar."]


def test_the_authors_lead_goes_first_and_the_made_one_follows_when_it_is_used_up(smith_game):
    game = smith_game
    game.steps["M1"]["publicLead"] = dict(version=1, waypoints=[
        _way("Warm your hands at the third forge", "S03", activation="ready", until=dict(visited=["S03"]))])
    assert game.ask() == ["Main quest: Warm your hands at the third forge. Head to Stonebrow Smithy."]
    game.status["M1"], game.moves = "started", [("S00", "S03", 10), ("S03", "S00", 20)]
    assert game.ask() == [FORGES + " Head to Ashhand Smithy."]


def test_a_held_back_lead_of_a_main_step_is_told_once_the_party_was_there_for_it(smith_game):
    """The step waits until the storyteller begins it. Beaten back, or on an older save, the party had no main lead."""
    game = smith_game
    lead = game.steps["M2"]["publicLead"] = dict(version=1, waypoints=[
        _way("Find out what the frost comes from", "H01"), _way("Bring word to the hall", "S00")])
    told, back = "Main quest: Find out what the frost comes from.", "Main quest: Bring word to the hall."
    game.moves = [("S00", "S03", 1), ("S03", "H01", 2), ("H01", "S03", 3)]
    game.status, game.ended = dict(M1="completed"), dict(M1=5)
    assert game.ask() == []  # an early look at the spring was before this step
    game.moves += [("S03", "S00", 10)]
    assert game.ask() == []  # in the hall, whose turn has not come
    game.moves += [("S00", "S03", 15), ("S03", "H01", 20)]
    assert game.ask() == [told + " You're at Frozen Spring."]
    game.moves += [("H01", "S03", 30), ("S03", "S00", 40)]
    assert game.ask() == [told + " Head toward Frozen Spring via Stonebrow Smithy."]
    note, review = game.ask(game.module.notes)
    assert "(1) Find out what the frost comes from at Frozen Spring" in note and "at Frozen Spring" in review
    lead["waypoints"][0]["until"] = dict(visited=["H01"])
    assert game.ask() == [back + " You're at Gather Hall."]
    lead["waypoints"][1]["until"] = dict(visited=["S00"])
    game.moves += [("S00", "S01", 50)]
    assert game.ask() == []  # used up before the step began: its title is still the author's
    del lead["waypoints"][0]["until"]
    game.status["M1"], game.again["M1"] = "started", 60
    assert "frost" not in str(game.ask()) and "word to" not in str(game.ask())  # the step waits again


def test_a_held_back_lead_of_a_side_quest_stays_held_back(smith_game):
    game = smith_game
    game.side["publicLead"] = dict(version=1, waypoints=[_way("Look for the old hammer", "S02")])
    game.status, game.began = dict(M1="started"), dict(M1=1)
    game.moves = [("S00", "S02", 10), ("S02", "S00", 20)]
    assert "hammer" not in str(game.ask()).lower()


@pytest.mark.parametrize("live", [dict(occupants=["frost"]), dict(occupants=None), dict(occupants=[{}])])
def test_a_fault_in_the_made_lead_never_takes_the_authors_down(smith_game, live):
    game = smith_game
    game.live = live
    game.steps["M1"]["publicLead"] = dict(version=1, waypoints=[_way("Warm your hands at the third forge", "S03", activation="ready")])
    assert game.ask() == ["Main quest: Warm your hands at the third forge. Head to Stonebrow Smithy."]


def test_made_lead_never_names_a_place_behind_a_secret_door(smith_game):
    game = smith_game
    game.steps["M1"]["completion"] = game.visit("S02", "S03")
    game.rooms["S02"]["doors"] = [dict(name="Panel", type="secret", locked=False)]
    assert game.ask() == [FORGES + " Head to Stonebrow Smithy."]
    game.steps["M1"]["completion"] = game.visit("S02")
    assert "Deepvein" not in str(game.ask())


def test_made_lead_warns_only_where_the_ground_gets_harder(smith_game):
    game = smith_game
    Path("characters").mkdir()
    Path("characters/hilda.json").write_text('{"level": 1}')
    game.status, game.ended = dict(M1="completed"), dict(M1=5)
    game.areas["H001"]["recommendedLevel"] = 3
    line = SPRING + " Head toward Frozen Spring via Stonebrow Smithy."
    # Three smithies that nobody has been to, and no word of the side quest that waits in one of them.
    fresh = "Places you have not been to yet: %s (straight from here)." % (
        " (straight from here), ".join(("Ashhand Smithy", "Deepvein Smithy", "Stonebrow Smithy")))
    assert game.ask() == [line + " " + game.module.TOO_HARD, fresh]
    game.moves = [("S00", "S01", 6)]
    assert game.ask()[1] == ("Places you have not been to yet: Deepvein Smithy (past Gather Hall), "
                             "Stonebrow Smithy (past Gather Hall).")
    game.moves += [("S01", "S00", 7), ("S00", "S02", 8), ("S02", "S00", 9), ("S00", "S03", 10), ("S03", "S00", 11)]
    assert game.ask() == [line + " " + game.module.TOO_HARD]  # all three seen: the spring is the lead's own place
    game.moves = []
    game.areas["V001"]["recommendedLevel"] = 3
    assert game.ask() == [line]


def test_two_places_of_one_name_get_their_area_in_the_made_lead_alone(smith_game):
    game = smith_game
    game.rooms["H01"]["name"] = "Stonebrow Smithy"
    game.status, game.ended = dict(M1="completed"), dict(M1=5)
    assert game.ask() == [SPRING + " Head toward Stonebrow Smithy in High Moor via Stonebrow Smithy in Forge Vale."]
    # The list of ways is as it was: it leaves such a place out.
    assert game.ask(lambda module, plot: game.module.ways(module)) == "Ashhand Smithy (5 minutes) and Deepvein Smithy (5 minutes)"


def test_waypoints_run_in_order_and_retire(waypoint_game):
    game = waypoint_game
    seen = game.live["map"]["visited"]
    seen[:] = ["loc:Old_World/A01"]
    game.author(S1=dict(activation="ready", waypoints=[
        _way("Mend the ford's old marker", "A02", publicRoad=["A01", "A02"], until=dict(visited=["A02"])),
        _way("Speak with the gate warden", "B01", after=dict(completed=["P1"]))]))
    first, second = "Side quest: Mend the ford's old marker.", "Side quest: Speak with the gate warden."
    for parent, shown in (("unstarted", False), ("started", True), ("completed", True), ("failed", False)):
        game.status = dict(P1=parent)
        assert (first + " Head to Ford." in game.lines()) is shown, parent
    game.status = dict(P1="completed")
    seen.append("loc:Old_World/A02")
    game.stand("A02", "A001")  # reached: the task there stands until the party leaves
    assert game.lines() == [first + " You're at Ford."]
    game.stand("A01", "A001")
    assert game.lines() == [second + " Head to Old Gate."]
    game.live["journal"]["entries"].append(
        dict(id="journal:Old_World/1/departure", kind="departure", place="loc:Old_World/A02", tick=1))
    game.stand("A02", "A001")
    assert game.lines() == [second + " Head to Old Gate."]  # back at the ford: that task is behind them
    game.stand("A01", "A001")
    game.status = dict(P1="completed", S1="completed")
    assert game.lines() == []
    game.author(S1=dict(activation="ready", waypoints=[
        _way("Mend the ford's old marker", "A02", until=dict(visited=["A02"])),
        _way("Speak with the gate warden", "B01", activation="started")]))
    game.status = dict(P1="completed")
    assert game.lines() == []  # the second waits for the quest itself
    game.status = dict(P1="completed", S1="started")
    assert game.lines() == [second + " Head to Old Gate."]
    game.author(S1=dict(waypoints=[_way("Mend the ford's old marker", "A02")]))
    game.status = dict(P1="completed")
    assert game.lines() == []  # not begun, and not marked ready
    game.status = dict(P1="completed", S1="started", S2="started")
    game.ticks = dict(S2=9)
    assert game.lines() == [first + " Head to Ford.", "Side quest: Task 2."]


def test_a_direction_ends_with_the_part_it_leads_to(waypoint_game):
    """Being there does not mend the marker: with the deed as a part of the quest, the direction stays until
    the deed is done, and then it is over at once. A game begun without the parts keeps the old rule."""
    game = waypoint_game
    both = dict(visited=["A02"], completed=["S1.ford"])
    first, second = "Side quest: Mend the ford's old marker.", "Side quest: Speak with the gate warden."
    game.author(S1=dict(waypoints=[_way("Mend the ford's old marker", "A02", until=both),
                                   _way("Speak with the gate warden", "B01", after=dict(completed=["S1.ford"]))],
                        parts=[dict(id="ford", label="Mend the ford's marker"), dict(id="gate", label="Warn the warden")]))
    game.status, game.parts = dict(P1="completed", S1="started"), {"S1.ford": "unstarted", "S1.gate": "unstarted"}
    assert game.lines() == [first + " Head to Ford."]
    _travel(game, ("-A01", 5), ("+A02", 6))
    assert game.lines() == [first + " You're at Ford."]
    game.parts["S1.ford"] = "completed"
    assert game.lines() == [second + " Head to Old Gate."]  # done on the first visit, before they leave
    game.parts["S1.ford"] = "unstarted"
    _travel(game, ("-A02", 7), ("+A01", 8))
    assert game.lines() == [first + " Head to Ford."]  # been there, not mended
    _travel(game, ("-A01", 9), ("+A02", 10))
    game.parts["S1.ford"] = "completed"
    assert game.lines() == [second + " Head to Old Gate."]  # while they still stand there
    game.parts = {}
    game.stand("A01", "A001")
    assert game.lines() == ["Side quest: Task 1."]  # been there: over; the next one waits for the quest
    game.author(S1=dict(waypoints=[_way("Mend the ford's old marker", "A02", until=dict(completed=["S1.ford"]))],
                        parts=[dict(id="ford", label="Mend the ford's marker"), dict(id="gate", label="Warn the warden")]))
    assert game.lines() == [first + " Head to Ford."]
    game.author(S1=dict(waypoints=[_way("Mend the ford's old marker", "A02", until=dict(completed=["S1.ford"]))]))
    assert game.lines() == ["Side quest: Task 1."]  # no such part: the direction is not used


def test_waypoint_level_line_reads_the_hero_only(waypoint_game):
    import json
    game = waypoint_game
    game.author(P2=dict(waypoints=[_way(recommendedLevel=3)]))
    row = "Main quest: Cross the ford to the old gate. Head toward Old Gate via Ford."
    assert game.lines() == [row]  # no readable sheet: nothing is claimed
    Path("characters").mkdir()
    fresh = "Places you have not been to yet: Hidden Vault (straight from here), Secret Crypt (past Old Gate)."
    for level, caution in ((2, True), (3, False), (5, False), ("2", False)):
        Path("characters/hilda.json").write_text(json.dumps(dict(level=level)))
        assert game.lines() == ([row + " This may be too hard for you yet.", fresh] if caution else [row])


@pytest.mark.parametrize("case", ["same", "other_place", "other_start"])
def test_old_game_borrows_waypoints_from_the_same_shipped_adventure(waypoint_game, tmp_path, monkeypatch, case):
    import json
    from utils import shipped_modules
    game = waypoint_game
    game.author()
    plain = (game.folder / "module_plot.json").read_text()
    (game.folder / "module_plot_BU.json").write_text(plain)
    declared = dict(format="neq-module-declaration", version=1, module="Old_World",
                    start=dict(areaId="A001", locationId="A01"))
    (game.folder / "module_declaration.json").write_text(json.dumps(declared))
    shipped = tmp_path / "install/modules/Old_World"
    shipped.mkdir(parents=True)
    plot = json.loads(plain)
    plot["plotPoints"][1]["publicLead"] = dict(version=1, waypoints=[_way()])
    if case == "other_place":
        plot["plotPoints"][2]["location"] = "B001"
    if case == "other_start":
        declared["start"]["locationId"] = "A02"
    (shipped / "module_plot_BU.json").write_text(json.dumps(plot))
    (shipped / "module_declaration.json").write_text(json.dumps(declared))
    monkeypatch.setattr(shipped_modules, "install_root", lambda: str(tmp_path / "install"))
    label = "Main quest: Cross the ford to the old gate." if case == "same" else MAIN_LEAD
    assert game.lines() == [label + " Head toward Old Gate via Ford."]


def test_a_direction_to_go_back_ends_once_the_party_went_and_left(waypoint_game):
    game = waypoint_game
    row, title = "Side quest: Tell the camp how the ford stands.", "Side quest: Task 1."
    game.author(S1=dict(waypoints=[_way("Tell the camp how the ford stands", "A01", until=dict(revisited=["A01"]))]))
    game.status, game.ticks = dict(P1="completed", S1="started"), dict(S1=50)

    def left(tick, place="loc:Old_World/A01", kind="departure"):
        game.live["journal"]["entries"].append(
            dict(id="journal:Old_World/%d/%s" % (tick, kind), kind=kind, place=place, tick=tick))

    game.stand("A02", "A001")
    assert game.lines() == [row + " Head to Camp."]
    left(40)  # before the quest's last record
    left(60, "loc:Old_World/A02")
    left(60, "loc:Elsewhere/A01")
    left(60, kind="arrival")
    assert game.lines() == [row + " Head to Camp."]
    game.stand("A01", "A001")
    assert game.lines() == [row + " You're at Camp."]  # there now, not yet left
    left(70)
    game.stand("A02", "A001")
    assert game.lines() == [title]  # the quest itself is still open
    game.stand("A01", "A001")
    assert game.lines() == [title]  # a later stay does not bring it back
    game.ticks = dict(S1=80)
    assert game.lines() == [row + " You're at Camp."]  # new progress does
    game.status["S1"] = "completed"
    assert game.lines() == []


def test_a_direction_for_help_does_not_last_for_ever(waypoint_game):
    """The boat is broken at the gate, with an axe from the ford. Who has earned the axe already goes straight there; who
    went to ask for it, and came away with it or without, is sent there as well."""
    game = waypoint_game
    ask, cut = "Main quest: Ask at the ford for an axe.", "Main quest: Break the boat at the gate."
    boat = lambda *done: _way("Break the boat at the gate", "B01", after=dict(completed=["P2.watch", *done]))  # noqa: E731
    game.author(P2=dict(waypoints=[
        _way("Beat the watch at the gate", "B01", until=dict(completed=["P2.watch"])), boat("S1"),
        _way("Ask at the ford for an axe", "A02", after=dict(completed=["P2.watch"]), until=dict(revisited=["A02"])), boat()],
        parts=[dict(id="watch", label="Beat the watch"), dict(id="boat", label="Break the boat")]))
    main = lambda: [line for line in game.lines() if line.startswith("Main")]  # noqa: E731
    game.status, game.ticks = dict(P1="completed", P2="started", S1="started"), dict(P2=5)
    game.parts = {"P2.watch": "unstarted", "P2.boat": "unstarted"}
    game.stand("B01", "B001")
    assert main() == ["Main quest: Beat the watch at the gate. You're at Old Gate."]
    game.parts["P2.watch"], game.ticks["P2.watch"] = "completed", 6
    assert main()[0].startswith(ask)
    game.status["S1"] = "completed"
    assert main() == [cut + " You're at Old Gate."]
    game.status["S1"] = "failed"
    _travel(game, ("-B01", 7), ("+A02", 8))
    assert main() == [ask + " You're at Ford."]
    _travel(game, ("-A02", 9), ("+A01", 10))
    assert main()[0].startswith(cut)


def _travel(game, *steps):
    """Journal entries in order: ("-A01", 5) left the camp at tick 5, ("+A02", 6) reached the ford."""
    entries = game.live["journal"]["entries"]
    for step, tick in steps:
        kind = "departure" if step[0] == "-" else "arrival"
        entries.append(dict(id="journal:Old_World/%d/%s" % (len(entries), kind), kind=kind, tick=tick,
                            place="loc:Old_World/" + step[1:]))
        if kind == "arrival":
            game.stand(step[1:], step[1] + "001")


@pytest.mark.parametrize("recorded", [4, 5, 7], ids=["at the post", "as they left", "at the first tower"])
@pytest.mark.parametrize("own_after", [False, True])
def test_the_errand_back_waits_for_the_places_before_it(waypoint_game, recorded, own_after):
    """Briefed at the post with no later record: leaving to do the job is not the return."""
    game = waypoint_game
    game.live["map"]["visited"][:] = ["loc:Old_World/A01"]
    back = _way("Tell the camp how the ford stands", "A01", until=dict(revisited=["A01"]))
    towers = [_way("Mend the ford's old marker", "A02", until=dict(visited=["A02"])),
              _way("Speak with the gate warden", "B01", until=dict(visited=["B01"]))]
    game.author(S1=dict(waypoints=[dict(back, after=dict(visited=["B01"]))] if own_after else [*towers, back]))
    game.status, game.ticks = dict(P1="completed", S1="started"), dict(S1=recorded)
    row, title = "Side quest: Tell the camp how the ford stands.", "Side quest: Task 1."

    def side():
        return [line.split(" Head")[0].split(" You're")[0] for line in game.lines()]

    if not own_after:
        assert side() == ["Side quest: Mend the ford's old marker."]
    _travel(game, ("-A01", 5), ("+A02", 6))
    game.live["map"]["visited"].append("loc:Old_World/A02")
    _travel(game, ("-A02", 7), ("+A01", 8), ("-A01", 9), ("+A02", 10), ("-A02", 11))  # home once between them
    assert side() == ([title] if own_after else ["Side quest: Speak with the gate warden."])
    game.live["map"]["visited"].append("loc:Old_World/B01")
    _travel(game, ("+B01", 12), ("-B01", 13), ("+A02", 14))
    assert side() == [row]
    _travel(game, ("-A02", 15), ("+A01", 16))
    assert side() == [row]  # there now
    _travel(game, ("-A01", 17), ("+A02", 18))
    assert side() == [title]


def test_an_errand_back_stays_when_the_order_is_not_recorded(waypoint_game):
    game = waypoint_game
    row = "Side quest: Tell the camp how the ford stands. Head to Camp."
    game.author(S1=dict(waypoints=[_way("Tell the camp how the ford stands", "A01", after=dict(visited=["B01"]),
                                        until=dict(revisited=["A01"]))]))
    game.status, game.ticks = dict(P1="completed", S1="started"), dict(S1=5)
    # One tick for all of it: the journal's own order decides.
    _travel(game, ("-A01", 9), ("+B01", 9), ("-B01", 9), ("+A02", 9))
    assert game.lines() == [row]
    _travel(game, ("-A02", 9), ("+A01", 9), ("-A01", 9), ("+A02", 9))
    assert game.lines() == ["Side quest: Task 1."]
    game.ticks = dict(S1=9)  # the quest's record shares the tick: before or after is not known
    assert game.lines() == [row]
    game.ticks = dict(S1=5)
    game.live["journal"]["entries"][:] = [e for e in game.live["journal"]["entries"] if not e["place"].endswith("B01")]
    assert game.lines() == [row]  # the visit is known, its time is not


GOOD_WAY = dict(label="Cross the ford to the old gate", destinationLocationId="B01", publicRoad=["A01", "A02", "B01"],
                after=dict(visited=["A01"]), until=dict(visited=["B01"], revisited=["A02"], completed=["P1"]), recommendedLevel=2)


@pytest.mark.parametrize("change,schema_ok", [
    (dict(), True), (dict(label="Go east"), False), (dict(label="x" * 65), False), (dict(label="Cross the ford."), False),
    (dict(label="Cross the f\u00f6rd now"), False), (dict(destinationLocationId="gate"), False), (dict(extra=1), False),
    (dict(publicRoad=["B01"]), False), (dict(recommendedLevel=0), False), (dict(recommendedLevel=21), False),
    (dict(after=dict(revisited=["A01"])), False), (dict(until=dict(revisited=["Z09"])), True),
    (dict(activation="soon"), False), (dict(after={}), False), (dict(until=dict(visited=[])), False), (dict(after=dict(seen=["A01"])), False),
    (dict(destinationLocationId="Z09", publicRoad=["A01", "Z09"]), True), (dict(publicRoad=["A02", "B01", "A01"]), True),
    (dict(publicRoad=["A01", "B01"]), True), (dict(after=dict(completed=["P9"])), True),
    (dict(after=dict(visited=["B01"]), until=dict(visited=["B01"])), True)])
def test_bad_waypoint_is_dropped_alone_and_the_schema_agrees_on_shape(change, schema_ok):
    import copy, json
    import jsonschema
    from utils.quest_leads import clean_leads
    rooms = [dict(locationId="A01", connectivity=["A02"]), dict(locationId="A02", areaConnectivityId=["B01"]),
             dict(locationId="B01")]
    row = dict(GOOD_WAY, **change)
    block = dict(version=1, activation="ready", waypoints=[row, _way()])
    plot = dict(plotPoints=[dict(id="P1", publicLead=copy.deepcopy(block),
                                 sideQuests=[dict(id="S1", publicLead=dict(version=1, waypoints=[row]))])])
    notes = clean_leads(plot, rooms)
    point = plot["plotPoints"][0]
    assert point["publicLead"]["waypoints"] == ([_way()] if change else [row, _way()])
    assert ("publicLead" in point["sideQuests"][0]) is (not change) and len(notes) == (2 if change else 0)
    schema = json.loads((Path(__file__).parents[1] / "schemas/plot_schema.json").read_text())
    top = schema["properties"]["plotPoints"]["items"]["properties"]
    for part in (top["publicLead"], top["sideQuests"]["items"]["properties"]["publicLead"]):
        assert jsonschema.Draft7Validator(part).is_valid(block) is schema_ok


@pytest.mark.parametrize("lead", [None, [], "x", {}, dict(version=2, waypoints=[_way()]), dict(version=True, waypoints=[_way()]),
                                  dict(version=1, waypoints=[]), dict(version=1, waypoints=[_way()] * 7),
                                  dict(version=1, activation="now", waypoints=[_way()]), dict(version=1, waypoints=[None])])
def test_bad_public_lead_is_dropped_whole(lead):
    from utils.quest_leads import clean_leads, strip
    plot = dict(plotPoints=[dict(id="P1", publicLead=lead)])
    assert len(clean_leads(plot, [dict(locationId="B01")])) == 1 and plot == dict(plotPoints=[dict(id="P1")])
    assert strip(dict(plotPoints=[dict(publicLead=lead, sideQuests=[dict(publicLead=lead), 3]), 4])) == dict(
        plotPoints=[dict(sideQuests=[{}, 3]), 4])
    assert strip(None) is None and strip([1]) == [1]


@pytest.mark.parametrize("module", ["The_Thornwood_Watch", "Keep_of_Doom"])
def test_every_way_to_finish_a_shipped_part_is_in_the_module(module):
    """Its check is offered in its room, once, and no other deed there has the same skill and DC; the plain check of that
    skill's ability may stand for it. Its things lie somewhere."""
    import json
    from core.nql import srd_stats
    from utils import quest_parts
    folder = Path(__file__).parents[1] / "modules" / module
    rooms = {r["locationId"]: r for f in sorted((folder / "areas").glob("*_BU.json")) for r in json.loads(f.read_text())["locations"]}
    lying = {row["itemKey"] for room in rooms.values() for row in room.get("lootItems", [])}
    parts = quest_parts.declared(json.loads((folder / "module_plot_BU.json").read_text()))
    assert {key: list(own) for key, own in parts.items()} == dict(Keep_of_Doom={}, The_Thornwood_Watch=dict(
        SQ001=["SQ001.east", "SQ001.west", "SQ001.north"], SQ002=["SQ002.chest", "SQ002.home"],
        SQ007=["SQ007.reach", "SQ007.heartwood", "SQ007.rite"], PP004=["PP004.malarok", "PP004.stone"]))[module]
    for key, part in [row for own in parts.values() for row in own.items()]:
        way = quest_parts.ways(part)
        assert way, key
        for row in way.get("checks", ()):
            room, check = rooms[row["locationId"]], (row["stat"], row["dc"])
            offered = len(room["dcChecks"]) - len(quest_parts.without_spent(room, {check: ""})["dcChecks"])
            listed = [r for r in way["checks"] if r != row and r["locationId"] == row["locationId"] and r["dc"] == row["dc"]
                      and row["stat"] == "check:" + srd_stats.SKILLS.get(r["stat"].partition(":")[2], "")]
            assert offered == (0 if listed else 1), key
            assert not [fact["name"] for kind in ("readables", "leads") for fact in room.get("typedFacts", {}).get(kind, [])
                        if (fact.get("check", {}).get("stat"), fact.get("check", {}).get("dc")) == check], key
        assert {row["itemKey"] for row in way.get("handedOver", ())} | set(way.get("found", ())) <= lying, key


@pytest.mark.parametrize("module", ["The_Thornwood_Watch", "Keep_of_Doom"])
def test_shipped_waypoints_are_valid_and_match_the_plain_validator(module):
    import copy, json
    from core.validation.validate_module_files import ModuleValidator
    from utils import quest_record
    from utils.quest_leads import clean_leads
    root = Path(__file__).parents[1]
    folder = root / "modules" / module
    rooms = [r for f in sorted((folder / "areas").glob("*_BU.json")) for r in json.loads(f.read_text())["locations"]]
    plot = json.loads((folder / "module_plot_BU.json").read_text())
    before = copy.deepcopy(plot)
    assert clean_leads(plot, rooms) == [] and plot == before
    leads = {key: e["publicLead"] for key, _, e in quest_record.entries(plot) if "publicLead" in e}
    assert sum(len(lead["waypoints"]) for lead in leads.values()) == {"The_Thornwood_Watch": 25, "Keep_of_Doom": 18}[module]
    levels = {key: [w.get("recommendedLevel") for w in lead["waypoints"]] for key, lead in leads.items()
              if any("recommendedLevel" in w for w in lead["waypoints"])}
    assert levels == dict(The_Thornwood_Watch=dict(PP002=[2, 2], PP003=[None, None, 3], PP004=[3, None, None, None]), Keep_of_Doom=dict(
        PP002=[None, None, 4], PP003=[4], PP004=[4, 4, 4, 4, 4, 4], SQ005=[5]))[module]
    assert leads["PP005"]["activation"] == "ready" and leads["PP005"]["waypoints"][0]["label"].startswith("Re")
    ready = [key for key, lead in leads.items() if key.startswith("SQ") and lead.get("activation") == "ready"]
    assert ready == dict(The_Thornwood_Watch=["SQ001", "SQ002", "SQ004"], Keep_of_Doom=["SQ001", "SQ002"])[module]
    if module == "Keep_of_Doom":  # inside the keep the search is told at once, the chamber only when it was found
        assert [(w["destinationLocationId"], w.get("activation")) for w in leads["PP004"]["waypoints"]] == [
            ("C05", "ready"), ("C05", "ready"), ("C07", "ready"), ("E01", "ready"), ("E06", "ready"), ("E07", None)]
    if module == "The_Thornwood_Watch":  # Sila does not know where the chest is, and the row must not say
        assert leads["SQ002"]["waypoints"][2] == _way(
            "Search around Trader's Rest for the trail to Sila's stolen chest", "RO03",
            publicRoad=["RO01", "RO03"], activation="started")
    going_back = [(k, w["until"]["revisited"]) for k, lead in leads.items() for w in lead["waypoints"]
                  if "revisited" in w.get("until", {})]
    assert going_back == ([("SQ001", ["RO01"]), ("PP004", ["TW04"])] if module == "The_Thornwood_Watch" else [])
    validator = ModuleValidator(folder, root / "schemas")
    validator.validate_typed_facts()
    assert not validator.results["typed_facts"]["failed"]
    assert not any("waypoint" in note for note in validator.public_lead_advisories)


def test_creator_keeps_waypoints_true_when_rooms_are_renumbered():
    from core.generators.module_generator import _update_completion_ids
    entry = dict(publicLead=dict(version=1, waypoints=[
        _way(to="B01", publicRoad=["A01", "B01"], after=dict(visited=["A01"]), until=dict(visited=["B01"], revisited=["B01"], completed=["B01"])),
        None, dict(publicRoad="A01", after=3)]))
    assert _update_completion_ids(entry, dict(A01="A11", B01="B11"))
    assert entry["publicLead"]["waypoints"] == [
        _way(to="B11", publicRoad=["A11", "B11"], after=dict(visited=["A11"]), until=dict(visited=["B11"], revisited=["B11"], completed=["B01"])),
        None, dict(publicRoad="A01", after=3)]
    assert not _update_completion_ids(dict(publicLead=[1]), dict(A01="A11"))
    linked = dict(rewardOccupant=dict(locationId="A01", occupant="guard"))
    assert _update_completion_ids(linked, dict(A01="A11")) and linked == dict(
        rewardOccupant=dict(locationId="A11", occupant="guard"))
    assert not any(_update_completion_ids(dict(rewardOccupant=odd), dict(A01="A11"))
                   for odd in (None, "A01", {}, dict(locationId=["A01"])))


@pytest.mark.parametrize("field, odd", [("rewardOccupant", "somebody"), ("xpTier", "huge"), ("publicLead", 3), ("parts", 3), ("tells", 3)])
def test_an_odd_author_only_field_does_not_stop_publication(tmp_path, field, odd):
    import json
    from core.generators.module_stitcher import ModuleStitcher
    row = dict(id="PP001", title="Bridge", description="River", location="R01", status="not started", plotImpact="",
               nextPoints=[], sideQuests=[dict(id="SQ001", title="Side", description="Flood", involvedLocations=["R01"],
                                               status="not started", plotImpact="", **{field: odd})])
    (tmp_path / "module_plot.json").write_text(json.dumps(dict(plotTitle="A", mainObjective="B", plotPoints=[row])))
    (tmp_path / "module_context.json").write_text("{}")
    checked = ModuleStitcher._validate_required_publication_files(ModuleStitcher.__new__(ModuleStitcher), str(tmp_path))
    assert checked == (False, "Required areas directory is missing")  # the plot itself was taken


def test_public_lead_reaches_no_model_request(restored_scene, monkeypatch):
    """Built requests: review, storyteller plot, T090, startup location, NPC codex, plot creator."""
    import json
    from types import SimpleNamespace as Box
    from core.generators import plot_generator
    from core.validation import npc_codex_generator
    from utils import build_inputs, quest_player_formatter, quest_record, startup_wizard
    from utils.plot_formatting import format_plot_for_ai

    room, _, folder, _ = restored_scene
    lead = dict(version=1, waypoints=[_way("Sentinel label for the gate", "R01")])
    files = [Path("modules/Old_World/module_plot.json"), Path("modules/Old_World/module_plot_BU.json")]
    for path in files:
        plot = json.loads(path.read_text())
        for _, parent, entry in quest_record.entries(plot):
            entry.update(publicLead=lead, status="in progress", parts=[
                dict(id=key, label="Sentinel part %s" % key, done=dict(visited=["R01"])) for key in ("one", "two")], tells=["R01"])
            if parent is not None:
                entry["xpTier"] = "milestone"  # D-XP-9: both read by core/nql/quest_xp.py alone
                entry["rewardOccupant"] = dict(locationId="R01", occupant="sentinel_guard")
        path.write_text(json.dumps(plot))
    assert all("Sentinel" in path.read_text() for path in files)
    bodies = _scene_inputs(room, "Old_World", "R", monkeypatch)
    view = quest_record.module_plot("Old_World")
    bodies.append(json.dumps(format_plot_for_ai(view)))

    class Sent(BaseException):
        pass

    def capture(task, *args, **kw):
        bodies.append(task + json.dumps([kw["messages"], kw.get("response_format")]))
        raise Sent

    for module in (quest_player_formatter, startup_wizard, npc_codex_generator, plot_generator):
        monkeypatch.setattr(module, "capture_and_fanout", capture)
    monkeypatch.setattr(startup_wizard, "_declared_starting_location", lambda name: None)
    monkeypatch.setattr(build_inputs, "build_provider", lambda: "lmstudio")
    monkeypatch.setattr(plot_generator.config, "DM_MAIN_LMSTUDIO", {"model": "stub"}, raising=False)
    root = Path(__file__).resolve().parents[1]
    Path("schemas").mkdir()
    Path("schemas/plot_schema.json").write_bytes((root / "schemas/plot_schema.json").read_bytes())
    schema = plot_generator.model_facing_plot_schema(json.loads(Path("schemas/plot_schema.json").read_text()))
    bodies.append(json.dumps(schema))
    raw = json.loads(files[1].read_text())
    for send in (
            lambda: quest_player_formatter._build_player_quests("Old_World", view, "x", max_attempts=1),
            lambda: startup_wizard.get_ai_starting_location(dict(moduleName="Old_World")),
            lambda: npc_codex_generator.generate_npc_codex("Old_World"),
            lambda: plot_generator.PlotGenerator().generate_plot_structure(
                1, {}, valid_location_ids=["R01"], repair=dict(previous=raw, errors=["e"]))):
        with pytest.raises(Sent):
            send()
    assert [b[:4] for b in bodies[-4:]] == ["T090", "T093", "T059", "T037"]
    assert all("xpTier" in path.read_text() and '"parts"' in path.read_text() for path in files)
    assert not [b[:60] for b in bodies if "Sentinel" in b or "publicLead" in b or "xpTier" in b or "milestone" in b
                or '"parts"' in b.replace("\\", "") or '"tells"' in b.replace("\\", "")
                or "rewardOccupant" in b or "sentinel_guard" in b]


@pytest.fixture
def helper_game(tmp_path, monkeypatch):
    """Seat 29, screen 136: Marcus is in service, Gareth is not, Kael is dead; all at the Command Post."""
    import json
    import shutil
    from types import SimpleNamespace as Box
    from core.ai import action_handler
    from core.nql import occupants, party_helpers

    module, task = "The_Thornwood_Watch", "quest:The_Thornwood_Watch/PP002"
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "modules" / module
    folder.mkdir(parents=True)
    shutil.copy(Path(__file__).resolve().parents[1] / "modules" / module / "module_declaration.json", folder)
    post = "loc:%s/RO01" % module
    rows = {"marcus": ("RO01/ranger_marcus", "Ranger Marcus"), "gareth": ("TW06/ranger_gareth", "Ranger Gareth"),
            "kael": ("TW06/merchant_kael", "Merchant Kael")}
    ids = {key: "occ:%s/%s" % (module, tail) for key, (tail, _) in rows.items()}
    live = dict(format="nql-live-state", checksum="stub", places=[post], requests=[],
                quests=[dict(id=task, status="started", log=[])],
                occupants=[dict(id=ids[key], name=name, kind="person", location=post, count=1, tally=[], attitude="friendly")
                           for key, (_, name) in rows.items()])
    live["occupants"][2].update(count=0, tally=[dict(outcome="died", count=1)])
    party = dict(module=module, partyMembers=["Mara Vale"], partyNPCs=[],
                 worldConditions=dict(currentLocationId="RO01", activeCombatEncounter=""))
    Path("party_tracker.json").write_text(json.dumps(party))
    Path("characters").mkdir()
    for _, name in rows.values():
        Path("characters/%s.json" % name.lower().replace(" ", "_")).write_text(
            json.dumps(dict(name=name, hitPoints=12, maxHitPoints=12, status="alive", condition="none")))
    game = Box(live=live, party=party, task=task, ids=ids, handler=action_handler, module=module)
    monkeypatch.setattr(party_helpers, "primary", lambda: game.live)
    monkeypatch.setattr(occupants, "party_world", lambda *a, **kw: game.live)

    def add(who, name=None, tag=True):
        return dict(operation="add", occupantId=ids.get(who, who), npc=dict({"name": name or rows[who][1]}, **{"class": "Ranger"}),
                    **(dict(helperTaskId=task) if tag else {}))

    game.add = add
    game.plan = lambda parameters: action_handler.plan_party_change(
        [], parameters, game.live, turn_roster=[], module=module, location="RO01", request_id=None)
    return game


def test_helper_tag_outside_service_is_an_ordinary_join(helper_game):
    game = helper_game
    tagged = game.add("gareth")
    before = dict(tagged)
    joined = game.plan(tagged)
    assert joined == game.plan(game.add("gareth", tag=False)) and tagged == before
    assert joined["kind"] == "join" and joined["entry"] == dict(
        name="Ranger Gareth", role="Ranger", occupantId=game.ids["gareth"])
    served = game.plan(game.add("marcus"))  # in service: the tag still decides
    assert served["kind"] == "join" and served["entry"]["helperTaskId"] == game.task


@pytest.mark.parametrize("case", ["no_tag", "task_over", "borrowed_name", "borrowed_id", "new_double", "no_world"])
def test_helper_tag_never_opens_a_way_round_service(helper_game, case):
    game = helper_game
    parameters = {"no_tag": lambda: game.add("marcus", tag=False), "task_over": lambda: game.add("marcus"),
                  "borrowed_name": lambda: game.add("gareth", "Ranger Marcus"),
                  "borrowed_id": lambda: game.add("marcus", "Ranger Gareth"),
                  "new_double": lambda: game.add("new", "Ranger Marcus"), "no_world": lambda: game.add("gareth")}[case]()
    if case == "task_over":
        game.live["quests"][0]["status"] = "completed"
    if case == "no_world":
        game.live = None
    refused = game.plan(parameters)
    assert refused["kind"] == "correction" and refused["roster_after"] == []
    assert refused["text"].endswith("is not someone who joins the party; play them as they are.")


def test_helper_tag_on_the_dead_is_still_refused(helper_game):
    game = helper_game
    refused = game.plan(game.add("kael"))
    assert refused["kind"] == "correction" and "so they cannot join" in refused["text"]
    assert refused == game.plan(game.add("kael", tag=False))


def test_helper_tag_on_a_goodbye(helper_game):
    """Review of seat 29's fix, note 1: Gareth's row has no tag, so a tagged remove is an ordinary one."""
    import json
    game = helper_game
    handler = game.handler
    gareth = dict(name="Ranger Gareth", role="Ranger", occupantId=game.ids["gareth"])
    old = dict(name="Merchant Orrin", role="Merchant")  # a row from before occupant ids: only a slot names it
    marcus = dict(name="Ranger Marcus", role="Ranger", occupantId=game.ids["marcus"], helperTaskId=game.task)

    def goodbye(rows, tag=True, **who):
        party = dict(json.loads(json.dumps(game.party)), partyNPCs=rows)
        Path("party_tracker.json").write_text(json.dumps(party))
        asked = dict(operation="remove", lifecycleContext=dict(reason="The assault is over."),
                     **who, **(dict(helperTaskId=game.task) if tag else {}))
        staged = handler.prepare_party_npc_update(asked, "op")
        done = handler.update_party_npcs(party, asked, turn_roster=rows, request_id="r")
        return done, staged, json.loads(Path("party_tracker.json").read_text())["partyNPCs"]

    for who in (dict(occupantId=game.ids["gareth"], npc=dict(name="Ranger Gareth")), dict(rosterSlot=1)):
        done, staged, left = goodbye([gareth, old], **who)
        plain, plain_staged, _ = goodbye([gareth, old], tag=False, **who)
        assert done == plain and done["kind"] == "leave" and "npc_status" not in staged
        assert left == staged["roster_after"] == plain_staged["roster_after"] == (
            [old] if "occupantId" in who else [gareth])
    # In service, with no tag or another task's tag on the row: as before.
    for row in (dict(marcus, helperTaskId="quest:%s/PP001" % game.module),
                {key: value for key, value in marcus.items() if key != "helperTaskId"}):
        done, staged, left = goodbye([row], occupantId=game.ids["marcus"])
        assert done["kind"] == "correction" and left == [row] and staged["npc_status"] == "dropped"


def test_helper_sent_home_early_with_their_own_tag(helper_game, monkeypatch):
    """The remove repeats the tag on Marcus's row: the same goodbye as without it."""
    import json
    from types import SimpleNamespace as Box
    from core.nql import party_helpers

    game, asked = helper_game, []
    marcus = dict(name="Ranger Marcus", role="Ranger", occupantId=game.ids["marcus"], helperTaskId=game.task)

    def release(party, *, ident=None, reason=None):
        asked.append((ident, reason))
        return Box(removed=(marcus,), departed=(marcus,))

    monkeypatch.setattr(party_helpers, "release", release)
    results = []
    for tag in (dict(helperTaskId=game.task), {}):
        party = dict(json.loads(json.dumps(game.party)), partyNPCs=[marcus])
        Path("party_tracker.json").write_text(json.dumps(party))
        change = dict(operation="remove", occupantId=game.ids["marcus"], lifecycleContext=dict(reason="Go home."), **tag)
        results.append((game.handler.update_party_npcs(party, change, turn_roster=[marcus], request_id="r"),
                        game.handler.prepare_party_npc_update(change, "op")))
    assert results[0] == results[1] and results[0][0]["kind"] == "leave"
    assert asked == [(game.ids["marcus"], "Go home.")] * 2


def test_helper_tag_is_dropped_at_the_commit_and_before_travel(helper_game):
    import json
    game = helper_game
    handler, party = game.handler, json.loads(json.dumps(game.party))
    done = handler.update_party_npcs(party, game.add("gareth"), turn_roster=[], request_id="r")
    assert done["kind"] == "join"
    want = [dict(name="Ranger Gareth", role="Ranger", occupantId=game.ids["gareth"])]
    assert party["partyNPCs"] == want == json.loads(Path("party_tracker.json").read_text())["partyNPCs"]
    Path("party_tracker.json").write_text(json.dumps(game.party))
    receipt = handler.prepare_party_npc_update(game.add("gareth"), "op")
    assert receipt["roster_after"] == want and "npc_status" not in receipt
    assert handler.prepare_party_npc_update(game.add("marcus"), "op")["npc_status"] == "dropped"  # as before


# #2577: replay7 K1 and replay8 R4b with the reviewer's road limited to the storyteller's stops.
_STORY_K1 = (
    "Engine note for the storyteller. Leads this party may be told, from the game's own records: "
    "(1) Scout the Bandit Trail beyond the Ambush Site at Bandit Trail (this is beyond the hero's strength for now, "
    "so say it may be too hard for them yet). The road from here: Rangers' Command Post, then Trader's Rest. "
    "(2) Get the East Tower's bell ringing again at Scout's Watch at the East Tower. The party is there now. "
    "When the player asks where to go, what to do next or what to fight, the character who is speaking tells them these "
    "leads plainly, in their own voice, and names the first stop on the road. If nobody is there to speak, the narration "
    "tells them. Do not invent other places. When the player asks about something in the place where they are, answer only "
    "that. Then, and on any other turn, do not bring these leads up.")
_REVIEW_R4B = (
    "Engine note for this review. The storyteller was given these public leads from the game's own records: "
    "(1) Scout the Bandit Trail beyond the Ambush Site at Bandit Trail. The road from here: Ambush Site, then Bandit Trail. "
    "The storyteller was also told this is beyond the hero's strength for now, so a character may warn that it may be too "
    "hard for them yet. (2) Get the East Tower's bell ringing again at Scout's Watch at the East Tower. The road from here: "
    "Trader's Rest, then Rangers' Command Post. A character may tell the player any of "
    "them, with the places and roads as listed, without a check and without having been shown learning them. Do not reject a "
    "draft for that. The leads prove nothing else: no check passed, no hidden clue found, no travel made, no task finished, "
    "no fight safe. Judge every other place, road or claim by the usual rules. A draft that leaves the leads out is not "
    "wrong for that.")


# replay135 U5 and R1 (seat 40, turn 291): the plain end of the warning and the places not seen yet.
_GOES = ("; when the player sets out for it, the party goes: move it in this reply and do not ask again)")
_FRESH_STORY = (
    " Engine note: the party is not strong enough for its main task yet. By the game's map there are places it has seen the "
    "way to and never been to, nearest first: %s. When the player asks for other work, for help with that task or for "
    "something to do first, the character who is speaking offers one or two of these as places the party could look at "
    "before. What is there is unknown: say so or say nothing about it, and begin no quest for it. If nobody is there to "
    "speak, the narration offers them. On any other turn, leave these places out.")
_FRESH_REVIEW = (
    " Engine note for this review. The storyteller was also told that the party is not strong enough for its main task yet, "
    "and was given places it has seen the way to and never been to, by the game's map: %s. A character may offer these "
    "places as something to look at first, and may say that what is there is unknown, without a check and without having "
    "been shown learning them. Do not reject a draft for that. It proves nothing else: no quest begun, nothing known about "
    "what is there. A draft that leaves them out is not wrong for that.")


def _fresh(note, listed):
    """A lead note as it stands while the main step is too hard and `listed` has not been seen."""
    warned = "too hard for them yet)"
    if note.startswith("Engine note for this review"):
        return note + _FRESH_REVIEW % listed
    assert note.count(warned) == 1
    return note.replace(warned, warned[:-1] + _GOES) + _FRESH_STORY % listed


def test_lead_notes_are_the_replayed_texts_for_the_replayed_states(tmp_path, monkeypatch):
    import json
    import shutil
    from utils import quest_leads, quest_parts, quest_record

    monkeypatch.chdir(tmp_path)
    module = "The_Thornwood_Watch"
    shipped, folder = Path(__file__).resolve().parents[1] / "modules" / module, tmp_path / "modules" / module
    (folder / "areas").mkdir(parents=True)
    seen, area = ("RO01", "RO03", "RO04", "RO06", "TW01"), "RO001"
    for source in (shipped / "areas").glob("*_BU.json"):
        shutil.copy(source, folder / "areas")
        data = json.loads(source.read_text())
        for room in data["locations"]:
            room["explorationState"] = dict(status="visited" if room["locationId"] in seen else "unvisited")
        (folder / "areas" / source.name.replace("_BU", "")).write_text(json.dumps(data))
    for name in ("module_plot_BU.json", "module_declaration.json"):
        shutil.copy(shipped / name, folder)
    plot = json.loads((shipped / "module_plot_BU.json").read_text())
    (folder / "module_plot.json").write_text(json.dumps(plot))
    status = dict(PP001="completed", PP002="started")
    words = dict(started="in progress", completed="completed", unstarted="not started")
    Path("characters").mkdir()
    Path("characters/hilda.json").write_text(json.dumps(dict(level=1)))

    def stand(here, places, moves=()):
        for key, _, entry in quest_record.entries(plot):
            entry.update(status=words[status.get(key, "unstarted")], open=[], ready=True)
        Path("party_tracker.json").write_text(json.dumps(dict(
            module="The Thornwood Watch", partyMembers=["Hilda"],
            worldConditions=dict(currentLocationId=here, currentAreaId=area, activeCombatEncounter=""))))
        Path("live_state.json").write_text(json.dumps(dict(
            format="nql-live-state", characters=[dict(id="char:hilda", location="loc:%s/%s" % (module, here))],
            quests=[dict(id="quest:%s/%s" % (module, key), status=status.get(key, "unstarted"),
                         log=[dict(kind="started", tick=1)] if key in status else [])
                    for key, _, _ in quest_parts.with_entries(plot)],
            journal=dict(entries=[dict(id="journal:%s/%d/%s" % (module, n, kind), kind=kind, place="loc:%s/%s" % (module, end), tick=n)
                                  for n, move in enumerate(moves) for kind, end in zip(("departure", "arrival"), move)]),
            map=dict(party=["char:hilda"], closed=[], hazards=[],
                     visited=["loc:%s/%s" % (module, place) for place in places]))))
        return quest_leads.notes(module, plot)

    # The two notes of the first replays, each with the places not seen yet behind it.
    west = "Forgotten Waystation at the West Tower (past Trader's Rest)"
    near = "Supply Depot (straight from here), %s, Hermit's Refuge (past Ambush Site)" % west
    assert stand("RO04", seen)[0] == _fresh(_STORY_K1, near)
    # The East Tower has not been seen either, but the side lead goes there: it is told once.
    near = "%s, Supply Depot (past Rangers' Command Post), Hermit's Refuge (past Ambush Site)" % west
    assert stand("RO06", [place for place in seen if place != "RO04"])[1] == _fresh(_REVIEW_R4B, near)

    # replay21 S1: the party has been to Trader's Rest, and Sila's quest has not begun. Her lead stays until it does.
    ask = ("Ask Trader Sila about the stolen goods at Trader's Rest. ", "The road from here: Trader's Rest.", "The party is there now.")
    # The party has been to the grove, so the way on is the one beyond it.
    Path("characters/hilda.json").write_text(json.dumps(dict(level=3)))
    grove = ("(1) Follow the corruption beyond the grove to its source at The Corrupted Nexus. The road from here: Trader's Rest, "
             "then North Tower Overlook")
    status.update(PP002="completed", PP003="started", SQ001="completed", SQ004="completed")
    walked = [*seen, "TW02", "TW05", "NC01", "NC02"]
    for path in (folder / "areas").glob("*001.json"):
        data = json.loads(path.read_text())
        for room in data["locations"]:
            room["explorationState"] = dict(status="visited" if room["locationId"] in walked else "unvisited")
        path.write_text(json.dumps(data))
    road = ["RO01", "RO03", "RO06", "TW01", "TW02", "TW05", "NC01", "NC02"]
    moves = list(zip(road, road[1:]))
    told, reviewed = (_told(note) for note in stand("RO01", walked, moves))
    assert told == "%s. (2) %s%s" % (grove, *ask[:2])
    assert reviewed == told
    assert _told(stand("RO03", walked)[0]).endswith("(2) " + ask[0] + ask[2])
    status["SQ002"] = "started"
    for here in ("RO01", "RO03"):
        text = _told(stand(here, walked)[0])
        assert "(2) Search around Trader's Rest for the trail to Sila's stolen chest at Trader's Rest. " in text and "Ask" not in text
    status["SQ002"] = "completed"
    assert "Sila" not in stand("RO01", walked)[0]

    # The parts of a quest say where to go next; a game begun before it had them keeps to the places seen.
    def first(here="RO01", places=walked):
        return _told(stand(here, places)[0]).split(" at ")[0][4:]

    status.update(PP003="completed", PP004="completed", PP005="completed", SQ001="started")
    for done, places, wanted in (("", walked, "Get the East Tower's bell ringing again"), ("east", walked, "Ask Quartermaster Brann for the spare crystal"),
                                 ("", [*walked, "RO02"], "Get the West Tower's bell ringing again"),
                                 ("west", [*walked, "RO02", "RO05"], "Get the North Tower's bell ringing again")):
        status.update({"SQ001." + done: "completed"} if done else {})
        assert first(places=places) == wanted
    status.update(SQ001="completed", SQ002="started")
    for done, places, wanted in (("", walked, "Search around Trader's Rest for the trail to Sila's stolen chest"),
                                 ("", [*walked, "RO05"], "Search the waystation for the raiders' cache"),
                                 ("chest", [*walked, "RO05"], "Bring the iron-banded chest back to Trader Sila")):
        status.update({"SQ002." + done: "completed"} if done else {})
        assert first(places=places) == wanted
    status.update(SQ002="completed", PP004="started", PP005="unstarted")
    assert first() == "Stop the ritual"
    status["PP004.malarok"] = "completed"
    assert first() == "Ask the hermit"
    status["SQ003"] = "completed"
    assert first() == "Break the Voidstone"
    for _, _, entry in quest_record.entries(plot):
        entry.pop("parts", None)
    (folder / "module_plot.json").write_text(json.dumps(plot))
    assert first() == "Stop the ritual"
    status.update(PP004="completed", PP005="completed", SQ001="started")
    assert first(places=[*walked, "RO02"]) == "Get the West Tower's bell ringing again"


def _told(note):
    """The leads between a note's fixed first and last sentences."""
    return note.split("game's own records: ")[1].split(" When the player asks where")[0].split(" A character may tell")[0]


_SEAT_40 = (  # its walk up to turn 291: from the Command Post to the Nexus and home
    "RO01 RO04 RO03 RO05 RO03 RO06 TW01 TW06 TW04 TW02 TW05 NC01 NC02 NC05 NC02 NC01 TW05 RO06 RO03 RO01 RO02 RO05 RO04 "
    "RO01 RO06 RO01").split()


def _walk(game, road, level, plot, **status):
    """The party has walked `road` with these tasks on record; the plot as the turn reads it."""
    import json
    from utils import quest_parts, quest_record

    for path in (game.folder / "areas").glob("*.json"):
        if not path.stem.endswith("_BU"):
            area = json.loads(path.read_text())
            for room in area["locations"]:
                room["explorationState"] = dict(status="visited" if room["locationId"] in road else "unvisited")
            path.write_text(json.dumps(area))
    game.stand(road[-1], list(zip(road, road[1:])), level=level)

    words = dict(started="in progress", completed="completed", unstarted="not started")
    game.live["quests"] = [dict(id="quest:%s/%s" % (game.module, key), status=status.get(key, "unstarted"), log=[])
                           for key, _, _ in quest_parts.with_entries(plot)]
    Path("live_state.json").write_text(json.dumps(game.live))
    for key, _, entry in quest_record.entries(plot):
        entry.update(status=words[status.get(key, "unstarted")], open=[], ready=True)
    return plot


def test_places_not_seen_yet_are_offered_while_the_main_step_is_too_hard(shipped_ways):
    """Seat 40, turn 291: Elen is asked for other work, and had none to give (replay135 U5 and R1)."""
    import json
    from utils import quest_leads

    game = shipped_ways
    game.load("The_Thornwood_Watch")
    plot = json.loads((game.folder / "module_plot.json").read_text())
    done = dict.fromkeys(("PP001", "PP002", "PP003", "SQ001", "SQ002", "SQ003", "SQ004"), "completed")

    def at_home(level, *more):
        return _walk(game, [*_SEAT_40, *more], level, plot, **done)

    listed = ("Abandoned Camp (past Bandit Trail), Hollow of the Withered Hart (past Corrupted Entry Cave), "
              "Doomed Explorer's Camp (past Blighted Thornbriar Grove)")
    lead = "Main quest: Stop the ritual at the Nexus. Head toward The Corrupted Nexus via Trader's Rest."
    now = at_home(2)
    story, review = quest_leads.notes(game.module, now)
    assert quest_leads.leads(game.module, now) == [
        lead + " " + quest_leads.TOO_HARD, "Places you have not been to yet: %s." % listed]
    assert _told(story) == ("(1) Stop the ritual at the Nexus at The Corrupted Nexus (this is beyond the hero's strength for "
                            "now, so say it may be too hard for them yet" + _GOES + ". The road from here: Trader's Rest, "
                            "then North Tower Overlook.")
    assert story.endswith("do not bring these leads up." + _FRESH_STORY % listed)
    assert review.endswith("not wrong for that." + _FRESH_REVIEW % listed) and _GOES not in review

    # Strong enough: the leads as they always were.
    now = at_home(3)
    story, review = quest_leads.notes(game.module, now)
    assert quest_leads.leads(game.module, now) == [lead]
    assert story.endswith("do not bring these leads up.") and review.endswith("not wrong for that.")
    assert "hero's strength" not in story + review and "not strong enough" not in story + review

    # Each place leaves the list once the party has been there, and an empty list is no note at all.
    assert quest_leads.leads(game.module, at_home(2, "RO03", "TW02", "TW03", "TW02", "RO03", "RO01"))[1:] == [
        "Places you have not been to yet: %s." % listed.split("), ", 1)[1]]
    now = at_home(2, "NC01", "NC03", "NC04", "TW03", "RO01")
    story, _ = quest_leads.notes(game.module, now)
    assert quest_leads.leads(game.module, now) == [lead + " " + quest_leads.TOO_HARD]
    assert "too hard for them yet). The road" in story and story.endswith("do not bring these leads up.")

    # Ground made for as high a level as the step itself is no help.
    for path in (game.folder / "areas").glob("NCW001*.json"):
        path.write_text(json.dumps(dict(json.loads(path.read_text()), recommendedLevel=3)))
    assert quest_leads.leads(game.module, at_home(2))[1:] == ["Places you have not been to yet: Abandoned Camp (past Bandit Trail)."]


def test_the_plain_end_of_the_warning_belongs_to_the_main_lead_alone(waypoint_game, monkeypatch):
    import json
    game = waypoint_game
    plots, leads = [], game.module.leads
    monkeypatch.setattr(game.module, "leads", lambda m, p, **kw: plots.append(p) or leads(m, p, **kw))
    game.author(P2=dict(waypoints=[_way("Look into the crypt", "B02", recommendedLevel=3)]),
                S1=dict(waypoints=[_way("Mend the ford's old marker", "A02", recommendedLevel=2)]))
    game.status["S1"] = "started"
    Path("characters").mkdir()
    Path("characters/hilda.json").write_text(json.dumps(dict(level=1)))
    assert len(game.lines()) == 3
    main, side = _told(game.module.notes("Old World", plots[-1])[0]).split(" (2) ")
    assert _GOES in main and "too hard for them yet). The road from here: Ford." in side
    # A main lead whose place cannot be told apart is not told, and the places stand beside no lead.
    game.areas["B001"][0]["name"] = "Secret Crypt"
    assert "too hard for you yet" in game.lines()[0]
    story, review = game.module.notes("Old World", plots[-1])
    assert _told(story).startswith("(1) Mend") and "not strong enough" not in story + review and _GOES not in story


def test_places_not_seen_yet_in_an_adventure_nobody_has_written(three_forges, monkeypatch):
    """Three cold smithies and a mine that is too hard: the engine knows none of them by name."""
    import json
    from utils import quest_leads

    game = three_forges
    game.plot["plotPoints"][1]["publicLead"] = dict(version=1, waypoints=[dict(
        label="Bring coal for the three fires", destinationLocationId="M01", publicRoad=["V01", "V02", "V03", "M01"],
        recommendedLevel=3)])
    (game.folder / "module_plot_BU.json").unlink()  # made by the creator: its own plot file is the author's
    (game.folder / "module_plot.json").write_text(json.dumps(game.plot))

    def at(level, *road):
        return _walk(game, road, level, json.loads(json.dumps(game.plot)), PP001="completed", PP002="started")

    now = at(1, "V01", "V02")
    warned = "Main quest: Bring coal for the three fires. Head toward Mine Mouth via Stonebrow Smithy. " + quest_leads.TOO_HARD
    assert quest_leads.leads(game.module, now) == [
        warned, "Places you have not been to yet: Stonebrow Smithy (straight from here)."]
    story, review = quest_leads.notes(game.module, now)
    assert _GOES in story and story.endswith(_FRESH_STORY % "Stonebrow Smithy (straight from here)")
    assert review.endswith(_FRESH_REVIEW % "Stonebrow Smithy (straight from here)")
    assert "Coal Face" not in story + review  # the mine is as hard as the step itself
    assert quest_leads.leads(game.module, at(3, "V01", "V02")) == [warned[:-len(" " + quest_leads.TOO_HARD)]]

    # A place its author calls too hard, in whatever area, is not offered.
    game.plot["plotPoints"][1]["publicLead"]["waypoints"].append(dict(
        label="Ask the last smith", destinationLocationId="V03", publicRoad=["V01", "V02", "V03"], recommendedLevel=2))
    (game.folder / "module_plot.json").write_text(json.dumps(game.plot))
    assert quest_leads.leads(game.module, at(1, "V01", "V02")) == [warned]
    del game.plot["plotPoints"][1]["publicLead"]["waypoints"][1]
    (game.folder / "module_plot.json").write_text(json.dumps(game.plot))

    # A way that its author hides is told to nobody, and a road that is not simply open is told by nobody.
    now = at(1, "V01", "V02")
    with monkeypatch.context() as patch:
        patch.setattr(quest_leads, "_secret", lambda nodes, marks, walked, start, end: end == "V03")
        assert not any("not been to" in line for line in quest_leads.leads(game.module, now))
    game.live["map"]["closed"] = [dict(any="record")]
    Path("live_state.json").write_text(json.dumps(game.live))
    assert not any("not been to" in line for line in quest_leads.leads(game.module, now))

    # A fault costs the list and the plain end, never the lead.
    now = at(1, "V01", "V02")
    monkeypatch.setattr(quest_leads, "_hidden_ways", lambda *a: [][0])
    assert quest_leads.leads(game.module, now) == [warned]
    story, _ = quest_leads.notes(game.module, now)
    assert "too hard for them yet). The road" in story and "not strong enough" not in story


def test_lead_notes_follow_the_journal_rows(waypoint_game, monkeypatch):
    import json
    game = waypoint_game

    plots, leads = [], game.module.leads
    monkeypatch.setattr(game.module, "leads", lambda m, p, **kw: plots.append(p) or leads(m, p, **kw))

    def notes():
        assert game.lines()  # the journal's rows for the same records
        found = game.module.notes("Old World", plots[-1])
        return found and tuple(_told(note) for note in found)

    assert notes() is None  # a title alone has no label: the journal's row, no note
    far = _way("Look into the crypt", "B02", publicRoad=["A01", "A02", "B01", "B02"], recommendedLevel=3)
    game.author(P2=dict(waypoints=[far]), S1=dict(waypoints=[_way("Mend the ford's old marker", "A02")]),
                S2=dict(waypoints=[_way()]))
    game.status.update(S1="started", S2="started")
    Path("characters").mkdir()
    Path("characters/hilda.json").write_text(json.dumps(dict(level=1)))
    story, review = notes()  # one main and one side, with identical roads
    side = "(2) Mend the ford's old marker at Ford. The road from here: Ford."
    assert story == ("(1) Look into the crypt at Secret Crypt (this is beyond the hero's strength for now, so say it may be "
                     "too hard for them yet" + _GOES + ". The road from here: Ford, then Old Gate. " + side)
    assert review == ("(1) Look into the crypt at Secret Crypt. The road from here: Ford, then Old Gate. "
                      "The storyteller was also told this is beyond the hero's strength for now, so a character may warn "
                      "that it may be too hard for them yet. " + side)
    game.live["map"]["closed"] = [dict(any="record")]
    assert "road" not in "".join(notes())  # not simply open: no road is told
    game.live["map"]["closed"] = []
    game.status.update(P2="completed")
    assert notes() == ("(1) " + side[4:],) * 2  # only a side lead: it is number one
    game.stand("A02", "A001")
    assert notes() == ("(1) Mend the ford's old marker at Ford. The party is there now.",) * 2


def test_lead_note_over_its_size_drops_the_side_lead_then_the_note(waypoint_game, monkeypatch):
    import json
    game = waypoint_game
    ford, gate = game.areas["A001"][1], game.areas["B001"][0]
    game.author(P2=dict(waypoints=[_way()]), S1=dict(waypoints=[_way("Mend the ford's old marker", "A02")]))
    game.status["S1"] = "started"
    plots, leads = [], game.module.leads
    monkeypatch.setattr(game.module, "leads", lambda m, p, **kw: plots.append(p) or leads(m, p, **kw))
    for name, both in (("Ford", True), ("F" * 150, False)):
        ford["name"] = name
        assert len(game.lines()) == 2
        story, review = game.module.notes("Old World", plots[-1])
        assert ("(2)" in story, "(2)" in review) == (both, both) and name in story and name in review
        assert len(json.dumps(story, ensure_ascii=False).encode()) <= 1024
    # The longer warning, which comes with the places not seen yet, costs no lead its place.
    game.author(P2=dict(waypoints=[_way("Look into the crypt", "B02", publicRoad=["A01", "A02", "B01", "B02"], recommendedLevel=3)]),
                S1=dict(waypoints=[_way("Mend the ford's old marker", "A02")]))
    Path("characters").mkdir()
    Path("characters/hilda.json").write_text(json.dumps(dict(level=1)))
    size = lambda text: len(json.dumps(text, ensure_ascii=False).encode())
    for name in ("F" * n for n in range(1, 150, 2)):
        ford["name"] = name
        assert len(game.lines()) == 3
        story = game.module.notes("Old World", plots[-1])[0]
        with monkeypatch.context() as patch:
            patch.setattr(game.module, "_untaken", lambda *a: None)
            before = game.module.notes("Old World", plots[-1])[0]
        assert ("(2)" in story) == ("(2)" in before)
        assert size(before) <= 1024 and size(story.split(" Engine note: the party")[0]) <= 1024 + size(_GOES)
    assert "(2)" not in story
    game.author(P2=dict(waypoints=[_way()]), S1=dict(waypoints=[_way("Mend the ford's old marker", "A02")]))
    ford["name"], gate["name"] = "F" * 160, "\u00e9" * 160
    assert len(game.lines()) == 2  # the journal still shows them
    assert game.module.notes("Old World", plots[-1]) is None


@pytest.mark.parametrize("case", ["fight", "no_live", "damaged_live", "no_tracker", "other_place", "no_leads", "turned"])
def test_lead_notes_need_sound_records_and_no_fight(waypoint_game, monkeypatch, case):
    game = waypoint_game
    game.author(P2=dict(waypoints=[_way()]))
    plots, keep = [], game.module.leads
    monkeypatch.setattr(game.module, "leads", lambda m, p, **kw: plots.append(p) or keep(m, p, **kw))
    if case == "fight":
        game.party["worldConditions"]["activeCombatEncounter"] = "A01-E1"
    if case == "no_leads":
        game.status["P2"] = "completed"
    if case == "other_place":
        game.live["characters"][0]["location"] = "loc:Old_World/B01"
    game.lines()
    if case == "no_live":
        Path("live_state.json").unlink()
    if case == "damaged_live":
        Path("live_state.json").write_text("{")
    if case == "no_tracker":
        Path("party_tracker.json").unlink()
    if case == "turned":
        stamps = iter([1, 2])
        monkeypatch.setattr(game.module, "_stamp", lambda root: next(stamps))
    assert game.module.notes("Old World", plots[-1]) is None


def test_turn_lead_notes_skip_rolls_campaign_end_and_faults(monkeypatch):
    import main
    from core.managers.campaign_manager import TransitionFenceBusy
    from utils import quest_leads, quest_record
    from utils.capture.live_provider_call import LiveProviderSuperseded

    calls = []
    monkeypatch.setattr(quest_record, "module_plot", lambda m, **kw: calls.append((m, kw)) or {})
    monkeypatch.setattr(quest_leads, "notes", lambda m, plot: ("S", "R"))
    party = dict(module="Old World")
    assert main._turn_lead_notes(party, settles_roll=False, check_failed=False, campaign_end=False) == ("S", "R")
    assert calls == [("Old_World", dict(busy_raises=TransitionFenceBusy))]
    assert main._turn_lead_notes(party, settles_roll=True, check_failed=False, campaign_end=False) is None
    assert main._turn_lead_notes(party, settles_roll=False, check_failed=False, campaign_end=True) is None
    assert len(calls) == 1

    def fail(error):
        def read(*args, **kw):
            raise error
        monkeypatch.setattr(quest_record, "module_plot", read)

    for error in (TransitionFenceBusy("busy"), KeyError("x")):
        fail(error)
        assert main._turn_lead_notes(party, settles_roll=False, check_failed=False, campaign_end=False) is None
    fail(LiveProviderSuperseded("a load"))
    with pytest.raises(LiveProviderSuperseded):
        main._turn_lead_notes(party, settles_roll=False, check_failed=False, campaign_end=False)


# #2577: the minutes until morning, byte for byte as kits 275 and 284 sent them.
_MORNING_STORY = (
    "Engine note: by the game's clock it is %s, and the next 6:00 AM is %d minutes from now. When the player rests or waits until "
    "morning, updateTime takes these minutes. A rest asked for by hours takes those hours. On any other turn, leave this out.")
_MORNING_REVIEW = (
    "Engine note for this review. By the game's clock it is %s, and the next 6:00 AM is %d minutes from now. When the player rests "
    "or waits until morning, an updateTime of about these minutes is right, however long it is. A rest asked for by hours takes "
    "those hours.")


@pytest.mark.parametrize("time, told", [
    ("09:23:00", ("9:23 AM", 1237)), ("09:43:00", ("9:43 AM", 1217)), ("09:08:00", ("9:08 AM", 1252)),  # as replayed
    ("21:00:00", ("9:00 PM", 540)), ("01:00:00", ("1:00 AM", 300)), ("00:00:00", ("12:00 AM", 360)), ("12:00:00", ("12:00 PM", 1080)),
    ("05:59:00", ("5:59 AM", 1)), ("05:59:59", ("5:59 AM", 1)), ("06:00:00", ("6:00 AM", 1440)), ("06:01:00", ("6:01 AM", 1439)),
    ("23:59:30", ("11:59 PM", 361))])
def test_the_minutes_until_morning_end_at_the_next_six_o_clock(tmp_path, time, told):
    """Also on the last day of a year: the clock that is so many minutes on stands at 6:00."""
    import json
    from core.effects import clock as calendar
    from core.nql import game_clock

    party = dict(module="Any", worldConditions=dict(year=1492, month=calendar.MONTHS[-1], day=28, time=time))
    (tmp_path / "party_tracker.json").write_text(json.dumps(party))
    assert game_clock.morning_notes(party, root=str(tmp_path)) == (_MORNING_STORY % told, _MORNING_REVIEW % told)
    then = calendar.calendar_from_scalar(game_clock.tracker_seconds(party) + 60 * told[1])
    assert then["time"][:5] == "06:00" and (then["year"], then["day"]) == ((1493, 1) if told[1] != 1 and time >= "06" else (1492, 28))


def test_the_minutes_until_morning_need_one_sure_time_and_no_fight(tmp_path):
    import json
    from core.nql import game_clock

    world = dict(year=1492, month="Springmonth", day=2, time="09:23:00", activeCombatEncounter="")
    party = dict(module="Any", worldConditions=world)
    notes = lambda **change: game_clock.morning_notes(dict(party, worldConditions=dict(world, **change)), root=str(tmp_path))
    (tmp_path / "party_tracker.json").write_text(json.dumps(party))
    assert notes() is not None
    assert notes(activeCombatEncounter="A01-E1") is None
    for time in ("", None, "dawn", "25:00:00"):
        assert notes(time=time) is None
    assert notes(month="May") is None and game_clock.morning_notes(None, root=str(tmp_path)) is None
    # The engine's document holds the same time, then a later one that the tracker has not been told yet.
    tick = game_clock.tracker_seconds(party)
    for ahead, sure in ((0, True), (60, False)):
        (tmp_path / "live_state.json").write_text(json.dumps(dict(
            format="nql-live-state", version=4, clock=dict(unit="second", tick=tick + ahead))))
        assert (notes() is not None) == sure


def test_a_turn_has_the_minutes_until_morning_unless_it_answers_a_roll(tmp_path, monkeypatch):
    import json
    import main
    from core.nql import game_clock
    from utils.capture.live_provider_call import LiveProviderSuperseded

    monkeypatch.chdir(tmp_path)
    party = dict(module="Any", worldConditions=dict(year=1492, month="Springmonth", day=2, time="09:23:00"))
    Path("party_tracker.json").write_text(json.dumps(party))
    turn = lambda **kw: main._turn_morning_notes(party, **dict(dict(settles_roll=False, campaign_end=False), **kw))
    assert turn() == (_MORNING_STORY % ("9:23 AM", 1237), _MORNING_REVIEW % ("9:23 AM", 1237))
    assert turn(settles_roll=True) is None and turn(campaign_end=True) is None

    def fail(error):
        def read(*args, **kw):
            raise error
        monkeypatch.setattr(game_clock, "clock_tick", read)

    fail(OSError("gone"))
    assert turn() is None
    fail(LiveProviderSuperseded("a load"))
    with pytest.raises(LiveProviderSuperseded):
        turn()


# #2577: the languages of the creatures here, byte for byte as kits 296 and 300 sent them to the reviewer.
_LANGUAGES_REVIEW = "Engine note for this review. The languages of the creatures here, by their stat sheets: %s."


@pytest.fixture
def coke_shaft(tmp_path, monkeypatch):
    """An invented place: put(sheets) lays stat sheets, by their keys; stand(rows) puts occupants there; note() reads."""
    import json
    from types import SimpleNamespace as Box
    from core.nql import occupants

    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "modules" / "The_Winch" / "monsters"
    folder.mkdir(parents=True)
    party = dict(module="The Winch", worldConditions=dict(currentLocationId="F06", activeCombatEncounter=""))
    here = Box(party=party, places={}, reads=[])
    row = lambda key, **more: dict(dict(id="occ:The_Winch/F06/" + key, name=key, kind="creatures", monsterKey=key), **more)

    def roster(module, *, root=".", busy_raises=None):
        here.reads.append((module, busy_raises))
        return here.places

    monkeypatch.setattr(occupants, "module_roster", roster)
    here.row = row
    here.put = lambda **sheets: [(folder / (key + ".json")).write_text(
        sheet if isinstance(sheet, str) else json.dumps(sheet)) for key, sheet in sheets.items()]
    here.stand = lambda *rows: here.places.update(F06=dict(present=list(rows)))
    here.note = lambda **world: occupants.languages_note(
        dict(party, worldConditions=dict(party["worldConditions"], **world)), root=str(tmp_path))
    return here


def test_the_languages_line_of_a_stat_sheet_is_told_word_for_word(coke_shaft):
    told = lambda words: _LANGUAGES_REVIEW % words
    mute, speaks = "understands Common but cannot speak", "Common"
    coke_shaft.stand(coke_shaft.row("soot_grumling", attitude="indifferent"))
    for line in (mute, speaks, "None"):
        coke_shaft.put(soot_grumling=dict(name="Soot Grumling", languages=line))
        assert coke_shaft.note() == told('Soot Grumling: "%s"' % line)
    # Two kinds, one of them in two groups: each kind once, in the order of the record.
    coke_shaft.put(ash_hound=dict(name="Ash Hound", languages="-"))
    coke_shaft.stand(coke_shaft.row("ash_hound"), coke_shaft.row("soot_grumling"), coke_shaft.row("ash_hound", id="other"))
    assert coke_shaft.note() == told('Ash Hound: "-"; Soot Grumling: "None"')
    # One sheet that cannot be read takes nothing from the other.
    for bad in ("{", "[]", dict(name="Ash Hound"), dict(name="Ash Hound", languages=" "), dict(languages="Common"),
                dict(name="Ash Hound", languages=["Common"])):
        coke_shaft.put(ash_hound=bad)
        assert coke_shaft.note() == told('Soot Grumling: "None"'), bad


def test_no_languages_are_told_without_a_creature_or_in_a_fight(coke_shaft):
    from core.nql import occupants

    coke_shaft.put(soot_grumling=dict(name="Soot Grumling", languages="Common"))
    assert coke_shaft.note() is None  # the place has no record
    coke_shaft.stand()
    assert coke_shaft.note() is None
    coke_shaft.stand(dict(id="occ:The_Winch/F06/mara", name="Mara", kind="person"), coke_shaft.row("no_sheet"))
    assert coke_shaft.note() is None
    coke_shaft.stand(coke_shaft.row("soot_grumling"))
    assert coke_shaft.note() and coke_shaft.note(currentLocationId="F07") is None
    assert coke_shaft.note(activeCombatEncounter="F06-E1") is None
    assert occupants.languages_note(None) is None and occupants.languages_note({}) is None
    coke_shaft.places = None  # the engine gave no answer
    assert coke_shaft.note() is None


def test_a_turn_reads_the_languages_bounded_and_goes_on_without_them(coke_shaft, monkeypatch):
    import main
    from core.managers.campaign_manager import TransitionFenceBusy
    from core.nql import occupants
    from utils.capture.live_provider_call import LiveProviderSuperseded

    coke_shaft.put(soot_grumling=dict(name="Soot Grumling", languages="Common"))
    coke_shaft.stand(coke_shaft.row("soot_grumling"))
    turn = lambda ends=False: main._turn_languages_note(coke_shaft.party, campaign_end=ends)
    assert turn(True) is None and not coke_shaft.reads
    assert turn() == _LANGUAGES_REVIEW % 'Soot Grumling: "Common"'
    assert coke_shaft.reads == [("The_Winch", TransitionFenceBusy)]
    for error in (TransitionFenceBusy("busy"), OSError("gone"), LiveProviderSuperseded("a load")):
        def read(*args, **kw):
            raise error
        monkeypatch.setattr(occupants, "module_roster", read)
        if isinstance(error, LiveProviderSuperseded):
            with pytest.raises(LiveProviderSuperseded):
                turn()
        else:
            assert turn() is None


# #2577: the ways on, as replay14 sent them.
_GROVE = ("Corrupted Entry Cave (5 minutes, the way the party came), Doomed Explorer's Camp (5 minutes) and The Corrupted "
          "Nexus (8 minutes; it may be too hard for the hero yet, say so)")
_CAVE = ("Bandit Stronghold (90 minutes, the way the party came), Blighted Thornbriar Grove (5 minutes) and Hollow of the "
         "Withered Hart (5 minutes)")
_WAYS_STORY = (
    "Engine note: the ways on from here, by the game's map: " + _GROVE + ". When the player looks for a way, asks about "
    "one, or keeps going without choosing or naming a place, name them and ask which. When the player picks one, turns "
    "back the way they came or names a place further away, move the party there and do not ask. Name no "
    "other way unless the party has found it. On any other turn, leave these ways out.")
_WAYS_REVIEW = (
    "Engine note for this review. The storyteller was given the ways on from here, by the game's map: " + _GROVE + ". A "
    "character may name any of them, with these minutes, without a check and without having been shown learning them. Do not "
    "reject a draft for that. Naming a way moves nobody and proves nothing else.")
_WAYS_KIRA = (
    "The ways on from here, as Scout Kira can see them: " + _GROVE + ". When you are asked for a way, name these; never say "
    "there is none. Otherwise do not bring them up.")


@pytest.fixture
def shipped_ways(tmp_path, monkeypatch):
    """A shipped adventure on disk, the party anywhere in it, with the moves it made."""
    import json
    import shutil
    from types import SimpleNamespace
    from utils import quest_leads

    monkeypatch.chdir(tmp_path)
    Path("characters").mkdir()
    game = SimpleNamespace(module=None, folder=None, areas={}, live=None)

    def load(module, shipped=None):
        shipped = shipped or Path(__file__).resolve().parents[1] / "modules" / module
        game.module, game.folder = module, tmp_path / "modules" / module
        (game.folder / "areas").mkdir(parents=True)
        for source in (shipped / "areas").glob("*_BU.json"):
            shutil.copy(source, game.folder / "areas")
            shutil.copy(source, game.folder / "areas" / source.name.replace("_BU", ""))
            data = json.loads(source.read_text())
            game.areas.update({room["locationId"]: (data["areaId"], room) for room in data["locations"]})
        for name in ("module_plot_BU.json", "module_declaration.json"):
            shutil.copy(shipped / name, game.folder)
        shutil.copy(shipped / "module_plot_BU.json", game.folder / "module_plot.json")

    def stand(here, moves=(), level=1, fight="", **map_view):
        """The ways on from `here`; each move is (from, to)."""
        place = lambda key: "loc:%s/%s" % (game.module, key)
        Path("characters/pip.json").write_text(json.dumps(dict(level=level)))
        Path("party_tracker.json").write_text(json.dumps(dict(
            module=game.module.replace("_", " "), partyMembers=["Pip"], worldConditions=dict(
                currentLocationId=here, currentAreaId=game.areas[here][0], activeCombatEncounter=fight))))
        game.live = dict(
            format="nql-live-state", characters=[dict(id="char:pip", location=place(here))], quests=[],
            journal=dict(entries=[dict(id="journal:%s/%d/%s" % (game.module, n, kind), kind=kind, place=place(end), tick=n)
                                  for n, move in enumerate(moves) for kind, end in zip(("departure", "arrival"), move)]),
            map=dict(dict(party=["char:pip"], closed=[], hazards=[],
                          visited=[place(key) for move in moves for key in move]), **map_view))
        Path("live_state.json").write_text(json.dumps(game.live))
        return quest_leads.ways(game.module)

    game.load, game.stand = load, stand
    return game


def test_ways_are_the_replayed_texts_for_the_replayed_states(shipped_ways):
    from utils import quest_leads
    game = shipped_ways
    game.load("The_Thornwood_Watch")
    walk = [("TW05", "NC01"), ("NC01", "NC02")]
    assert game.stand("NC01", walk[:1]) == _CAVE
    listed = game.stand("NC02", walk)
    assert listed == _GROVE
    assert quest_leads.with_ways(None, listed) == (_WAYS_STORY, _WAYS_REVIEW)
    assert quest_leads.with_ways(("S", "R"), listed) == ("S " + _WAYS_STORY, "R " + _WAYS_REVIEW)
    assert quest_leads.with_ways(("S", "R"), None) == ("S", "R") and quest_leads.with_ways(None, None) is None
    assert quest_leads.companion_ways("Scout Kira", listed) == _WAYS_KIRA


def _on_the_way(here, goal, **other):
    """The party's last move ended `here`, short of its goal, as the game keeps it."""
    import json

    party = json.loads(Path("party_tracker.json").read_text())
    party["lastMoveEscorts"] = dict(module=party["module"], locationId=here, occupantIds=[], goal=goal, **other)
    Path("party_tracker.json").write_text(json.dumps(party))


def _going(text, name, goal):
    """The storyteller's ways as replayed while a trip is under way (replay135)."""
    asked = "When the player looks for a way, asks about one, or keeps going without choosing or naming a place, name them and ask which."
    assert text.count(asked) == 1
    return text.replace(asked, (
        "The party is on its way to %s (%s). When the player goes on without naming another place, newLocation is %s. "
        "When the player looks for a way or asks about one, name them and ask which.") % (name, goal, goal))


def test_a_trip_under_way_names_its_goal_to_the_storyteller_alone(shipped_ways, monkeypatch):
    import json
    import main
    from utils import quest_leads, quest_parts, quest_record

    game, monkey = shipped_ways, monkeypatch.setattr
    game.load("The_Thornwood_Watch")
    listed = game.stand("NC02", [("NC01", "NC02")])
    assert listed == _GROVE and quest_leads.trip(game.module) is None  # a save from before the record, or no trip
    _on_the_way("NC02", "RO01")
    going = quest_leads.trip(game.module)
    assert going == ("Rangers' Command Post", "RO01")
    assert quest_leads.with_ways(None, listed, going) == (_going(_WAYS_STORY, *going), _WAYS_REVIEW)
    assert quest_leads.with_ways(("S", "R"), listed, going) == ("S " + _going(_WAYS_STORY, *going), "R " + _WAYS_REVIEW)
    assert quest_leads.with_ways(("S", "R"), None, going) == ("S", "R")

    # The turn's notes: with the ways and never without them.
    monkey(quest_record, "module_plot", lambda m, **kw: {})
    monkey(quest_parts, "notes", lambda m: None)
    party = json.loads(Path("party_tracker.json").read_text())
    turn = lambda **kw: main._turn_lead_notes(party, **dict(dict(settles_roll=False, check_failed=False, campaign_end=False), **kw))
    assert turn() == turn(settles_roll=True) == (_going(_WAYS_STORY, *going), _WAYS_REVIEW)
    assert turn(check_failed=True) is turn(campaign_end=True) is None

    # The trip is over, or stands on another place's record, or its goal is no place here: the note of every other turn.
    for record in (dict(goal="NC02"), dict(goal=""), dict(goal="ZZ09"), dict(goal=None), dict(goal="RO01", locationId="NC01"),
                   dict(goal="RO01", module="Keep_of_Doom")):
        party["lastMoveEscorts"] = dict(dict(module=game.module, locationId="NC02", occupantIds=[]), **record)
        Path("party_tracker.json").write_text(json.dumps(party))
        assert quest_leads.trip(game.module) is None, record
        assert turn() == (_WAYS_STORY, _WAYS_REVIEW)
    _on_the_way("NC02", "RO01")
    monkey(quest_leads, "_under_way", lambda *a: 1 / 0)
    assert turn() is not None and "on its way" not in turn()[0]  # a fault costs the sentence, not the ways


def test_a_trip_goes_on_in_an_invented_adventure_with_three_smithies(three_forges):
    import json
    from utils import quest_leads

    game = three_forges
    listed = game.stand("V02", [("V01", "V02")])
    assert listed == "Ashhand Smithy (5 minutes, the way the party came) and Stonebrow Smithy (5 minutes)"
    _on_the_way("V02", "M01")
    going = quest_leads.trip(game.module)
    assert going == ("Mine Mouth", "M01")
    story, review = quest_leads.with_ways(None, listed, going)
    assert "The party is on its way to Mine Mouth (M01). When the player goes on without naming another place, newLocation is M01. " in story
    assert "Mine Mouth" not in review
    # Two mines of one name: the goal is told with its area.
    path = game.folder / "areas/V001.json"
    area = json.loads(path.read_text())
    area["locations"][0]["name"] = "Mine Mouth"
    path.write_text(json.dumps(area))
    assert quest_leads.trip(game.module) == ("Mine Mouth in M001", "M01")


def test_ways_warn_and_name_the_way_back_from_the_records(shipped_ways):
    game = shipped_ways
    game.load("The_Thornwood_Watch")
    hard = "; it may be too hard for the hero yet, say so"
    walk = [("NC01", "NC02")]
    assert game.stand("NC02", walk, level=3) == _GROVE.replace(hard, "")
    assert game.stand("NC02", [("NC02", "NC05"), ("NC05", "NC01"), *walk]) == _GROVE.replace(hard, "")  # been there
    # A new game: no move yet. A place left by some other means: no claim about the way back.
    for moves in ((), [("NC02", "NC01")], [("NC01", "NC02"), ("NC02", "NC01")]):
        assert "the way the party came" not in game.stand("NC02", moves)
    # One move over two stops: the last stop is the way back, though the move began further off.
    assert game.stand("TW02", [("RO06", "TW02")]).startswith("Ambush Site (5 minutes, the way the party came), ")


@pytest.mark.parametrize("case", ["fight", "closed", "hazard", "no_live", "other_place", "no_map", "turned"])
def test_ways_need_sound_records_and_no_fight(shipped_ways, monkeypatch, case):
    import json
    from utils import quest_leads
    game = shipped_ways
    game.load("The_Thornwood_Watch")
    moves = [("NC01", "NC02")]
    assert game.stand("NC02", moves)
    change = dict(fight=dict(fight="NC02-E1"), closed=dict(closed=[dict(any="record")]),
                  hazard=dict(hazards=[dict(any="record")])).get(case)
    if change:
        assert game.stand("NC02", moves, **change) is None
        return
    if case == "no_live":
        Path("live_state.json").unlink()
    if case == "other_place":
        game.live["characters"][0]["location"] = "loc:The_Thornwood_Watch/NC01"
    if case == "no_map":
        del game.live["map"]
    if case in ("other_place", "no_map"):
        Path("live_state.json").write_text(json.dumps(game.live))
    if case == "turned":
        stamps = iter([1, 2])
        monkeypatch.setattr(quest_leads, "_stamp", lambda root: next(stamps))
    assert quest_leads.ways("The_Thornwood_Watch") is None


_HARD_HERE = "This may be too hard for you yet."


@pytest.fixture
def three_forges(shipped_ways, tmp_path):
    """An invented adventure: a village (level 1), then a mine (level 3) behind the last smithy."""
    import json

    def room(key, name, links, area=()):
        return dict(locationId=key, name=name, connectivity=links, areaConnectivity=[], areaConnectivityId=list(area),
                    doors=[], monsters=[], npcs=[], explorationState=dict(status="unvisited"))

    source = tmp_path / "author/Three_Cold_Forges"
    (source / "areas").mkdir(parents=True)
    for area, level, rooms in (
            ("V001", 1, [room("V01", "Ashhand Smithy", ["V02"]), room("V02", "Deepvein Smithy", ["V01", "V03"]),
                         room("V03", "Stonebrow Smithy", ["V02"], ["M01"])]),
            ("M001", 3, [room("M01", "Mine Mouth", ["M02"], ["V03"]), room("M02", "Coal Face", ["M01"])])):
        (source / "areas" / (area + "_BU.json")).write_text(json.dumps(
            dict(areaId=area, areaName=area, recommendedLevel=level, locations=rooms)))
    (source / "module_declaration.json").write_text("{}")
    step = lambda n, title, area: dict(id="PP%03d" % n, title=title, description="x", location=area, nextPoints=[],
                                       status="not started", plotImpact="", sideQuests=[])
    plot = dict(plotTitle="Three Cold Forges", mainObjective="x",
                plotPoints=[step(1, "Mend the Bellows", "V001"), step(2, "Coal for Three Fires", "M001")])
    (source / "module_plot_BU.json").write_text(json.dumps(plot))
    shipped_ways.load("Three_Cold_Forges", source)
    shipped_ways.plot = plot
    return shipped_ways


def test_a_first_arrival_is_too_hard_by_the_author_s_mark(shipped_ways):
    from utils import quest_leads
    game = shipped_ways
    game.load("The_Thornwood_Watch")

    def line(start, end, level, *before):
        game.stand(end, [*before, (start, end)], level=level)
        return quest_leads.too_hard_here(game.module)

    assert line("NC02", "NC05", 2) == line("NC02", "NC05", 1) == _HARD_HERE
    assert line("NC02", "NC05", 3) is None
    assert line("TW01", "TW02", 1) == line("TW04", "TW05", 1) == _HARD_HERE
    assert line("TW02", "TW05", 1) is None  # marked alike, and told at the first of the two
    assert line("TW05", "TW02", 1, ("NC05", "TW05")) is None  # nor on the way back out of the forest
    assert line("NC02", "NC05", 1, ("NC02", "NC05"), ("NC05", "NC02")) is None  # been there
    assert line("NC01", "TW05", 1) is None  # out of the harder forest: the ground gets no harder
    assert line("NC01", "NC02", 1) is None  # in this area already, and nobody marked the place
    game.stand("NC05", ())
    assert quest_leads.too_hard_here(game.module) is None  # no move ended here
    assert line("TW05", "NC01", 1) == _HARD_HERE and line("TW05", "NC01", 2) is None  # no mark: the area's level
    # The mercenaries' area is made for level 5; its author marked only the room deep inside. Told at the way in.
    game.load("Keep_of_Doom")
    assert line("B07", "D01", 4) == line("B07", "D01", 3) == _HARD_HERE and line("B07", "D01", 5) is None
    assert line("D02", "D04", 4, ("B07", "D01"), ("D01", "D02")) is None
    assert line("B07", "D04", 4) == _HARD_HERE  # one trip past the way in
    keep = ("B07", "C01"), ("C01", "C04")
    assert line("B07", "C01", 3) == _HARD_HERE and line("C04", "C05", 3, *keep) is None
    assert line("C04", "E01", 3, *keep) is None  # another area, as hard as this one
    assert line("B07", "D01", 3, *keep, ("C04", "B07")) == _HARD_HERE  # and one that is harder than all before


def test_a_first_arrival_is_too_hard_by_the_area_when_no_place_is_marked(three_forges):
    import json
    from utils import quest_leads
    game = three_forges

    def line(moves, level=2):
        game.stand(moves[-1][1], moves, level=level)
        return quest_leads.too_hard_here(game.module)

    road = [("V01", "V02"), ("V02", "V03"), ("V03", "M01")]
    assert [line(road[:n]) for n in (1, 2, 3)] == [None, None, _HARD_HERE]
    assert line(road, level=3) is None
    assert line([*road, ("M01", "M02")]) is None  # told where the mine begins, and not in every room of it
    assert line([*road, ("M01", "V03"), ("V03", "M02")]) is None
    assert line([*road, ("M01", "V03")]) is None
    # The author's own mark stands in place of the area's level, for that place alone.
    for version, told in ((1, [_HARD_HERE, None, _HARD_HERE]), (9, [None, None, _HARD_HERE])):  # 9: no usable lead
        game.plot["plotPoints"][0]["publicLead"] = dict(version=version, waypoints=[
            dict(label="Warm the second forge", destinationLocationId="V02", recommendedLevel=3)])
        for name in ("module_plot_BU.json", "module_plot.json"):
            (game.folder / name).write_text(json.dumps(game.plot))
        assert [line(road[:n]) for n in (1, 2, 3)] == told
    # Two smithies marked alike: once, at the first. The mine marked deep inside: at its mouth, and once more
    # at a place that is marked harder still.
    for places, mark, told in ((("V02", "V03"), 3, [_HARD_HERE, None, _HARD_HERE, None]),
                               (("M02",), 3, [None, None, _HARD_HERE, None]),
                               (("M02",), 4, [None, None, _HARD_HERE, _HARD_HERE])):
        game.plot["plotPoints"][0]["publicLead"] = dict(version=1, waypoints=[
            dict(label="Warm this forge", destinationLocationId=key, recommendedLevel=mark) for key in places])
        for name in ("module_plot_BU.json", "module_plot.json"):
            (game.folder / name).write_text(json.dumps(game.plot))
        assert [line([*road, ("M01", "M02")][:n]) for n in (1, 2, 3, 4)] == told


@pytest.mark.parametrize("notice", [None, _HARD_HERE])
def test_the_arrival_line_stands_in_its_own_box_once(monkeypatch, notice):
    import main
    from core.ai import action_handler
    from utils.capture import live_provider_call

    shown = []
    monkeypatch.setattr(live_provider_call, "_check_live_authority", lambda scope: None)
    monkeypatch.setattr(main, "display_dm_narration", lambda text, message_id=None: shown.append((text, message_id)))
    monkeypatch.setattr(main, "show_player_notice", lambda text, message_id=None: shown.append((text, message_id)))
    monkeypatch.setattr(action_handler, "_write_location_transition_checkpoint", lambda checkpoint: None)
    trip = dict(operation_id="t1", narration=dict(status="retained", text="You arrive.", message_id="m1",
                                                  **(dict(notice=notice) if notice else {})))
    assert main._publish_transition_narration(trip, None, True, None)
    assert not main._publish_transition_narration(trip, None, True, None)
    assert shown == [("You arrive.", "m1")] + ([(_HARD_HERE, "m1-notice")] if notice else [])


def test_the_arrival_line_is_for_the_first_time_there(monkeypatch):
    import main
    from utils import quest_leads

    visits = iter([None, dict(minutesSinceLeaving=None)])
    monkeypatch.setattr(main, "_transition_previous_visit", lambda checkpoint, party: next(visits))
    monkeypatch.setattr(quest_leads, "too_hard_here", lambda module: module + "!")
    assert main._too_hard_arrival_line(dict(module_name="M"), {}) == "M!"
    assert main._too_hard_arrival_line(dict(module_name="M"), {}) is None


def _back_at_the_second_forge(monkeypatch, game, left_at, now, arrived_again=None):
    """The party walks from the second forge to the third and back; `left_at` None: it was never at the second.
    `arrived_again`: a later arrival there whose departure was never recorded."""
    import json
    import main
    from core.nql import journal
    game.stand("V02", [("V01", "V02"), ("V02", "V03"), ("V03", "V02")])
    place = "loc:%s/V02" % game.module
    been = [] if left_at is None else [
        dict(id="journal:earlier/arrival", kind="arrival", place=place, tick=left_at - 1200),
        dict(id="journal:earlier/departure", kind="departure", place=place, tick=left_at)]
    if arrived_again is not None:
        been.append(dict(id="journal:again/arrival", kind="arrival", place=place, tick=arrived_again))
    this_trip = dict(id=journal.entry_id(game.module, "op", "arrival"), kind="arrival", place=place, tick=now)
    monkeypatch.setattr(journal, "at", lambda where, kinds: [e for e in been + [this_trip] if e["place"] == where])
    monkeypatch.setattr(main, "_transition_trip_minutes", lambda checkpoint: 6)
    monkeypatch.setattr(main, "_transition_trip_arrival_tick", lambda checkpoint: now)
    party = json.loads(Path("party_tracker.json").read_text())
    party["worldConditions"]["currentLocation"] = "Deepvein Smithy"
    text = main._transition_departure_prompt(dict(module_name=game.module, operation_id="op"), party, down_rules="DOWN")
    return text, json.loads(text.split("\n\nTRIP FACTS:\n")[1].split("\n")[0])


@pytest.mark.parametrize("gap, ago", [
    (0, ""), (57, ""), (1439, ""), (1440, "1 day"), (1501, "1 day and 1 hour"),
    (1632, "1 day and 3 hours"), (2 * 1440 + 59, "2 days"), (9 * 1440 + 120, "9 days and 2 hours")])
def test_the_time_since_the_last_visit_is_told_from_one_day_on(monkeypatch, three_forges, gap, ago):
    text, facts = _back_at_the_second_forge(monkeypatch, three_forges, 500000, 500000 + gap * 60 + 30)
    assert facts["previousVisit"] is True and facts["tripMinutes"] == 6
    assert "changed only from the supplied facts. Otherwise it is a first arrival." in text
    line = ("\nBefore this trip, the player was last at Deepvein Smithy %s ago. This is not how long the journey took, "
            "and not the time since the player left the origin. Say it once, as how long ago the player was last "
            "there.\n\nDOWN" % ago)
    assert (line in text) is bool(ago) and ("last at" in text) is bool(ago)
    assert "since the player left. " not in text and "SinceLeaving" not in text and "lastLeft" not in text


def test_a_first_arrival_and_an_unknown_time_name_no_last_visit(monkeypatch, three_forges):
    text, facts = _back_at_the_second_forge(monkeypatch, three_forges, None, 500000)
    assert "previousVisit" not in facts and "last at" not in text
    assert "only from the supplied facts, such as the time since the player left. Otherwise it is a first" in text
    text, facts = _back_at_the_second_forge(monkeypatch, three_forges, 500000, 400000)  # the clock was set back
    assert facts["previousVisit"] is True and "last at" not in text


def test_no_last_visit_is_timed_when_the_last_departure_was_never_recorded(monkeypatch, three_forges):
    """Left nine days ago, back two days ago, and no record of leaving since: neither "9 days" nor "2 days" is true."""
    now = 500000 + 9 * 86400
    text, facts = _back_at_the_second_forge(monkeypatch, three_forges, 500000, now, arrived_again=now - 2 * 86400)
    assert facts["previousVisit"] is True and "last at" not in text and "Otherwise it is a first arrival." in text
    text, _facts = _back_at_the_second_forge(monkeypatch, three_forges, 500000, now)
    assert "last at Deepvein Smithy 9 days ago" in text


_GATE_CROWD = "Bandit Captain Gorvek, Bandit Sentries and Bandit Warriors"
_WHO_STORY = (
    "Engine note: here at this place now, by the game's record: " + _GATE_CROWD + ", and nobody else. Malarok the Corruptor is "
    "not at this place. Somebody who is not here cannot be fetched or asked from here, and these people say so. When the "
    "player asks to talk, or still waits for an answer, one of these gives it now, in this reply, unless this place's "
    "instructions start a fight first.")
_WHO_REVIEW = (
    "Engine note for this review. The storyteller was told who is at this place now, by the game's record: " + _GATE_CROWD +
    ", and nobody else. Malarok the Corruptor is not at this place. Any of them may come and answer when the player asks to "
    "talk, and may say who is not here, without a check and whatever was said before. Do not reject a draft for that. An "
    "answer opens no gate, wins no agreement and proves nothing else.")
_AWAY = " Malarok the Corruptor is not at this place."


@pytest.fixture
def at_the_gate(shipped_ways):
    """The party before the bandits' camp; `who(changes)` reads the note with these occupants changed."""
    import json
    from utils import quest_leads
    game = shipped_ways
    game.load("The_Thornwood_Watch")

    def who(changes=None, here="TW05", fight="", **live):
        game.stand(here, [("TW02", here)], fight=fight)
        rows = {}
        for place, key, name, size in (
                ("NC05", "malarok_the_corruptor", "Malarok the Corruptor", dict(count=1)),
                ("NC05", "corrupted_wolf", "Corrupted Wolf", dict(range=dict(min=1, max=2))),
                ("TW05", "bandit_captain_gorvek", "Bandit Captain Gorvek", dict(count=1)),
                ("TW05", "bandit_sentry", "Bandit Sentry", dict(range=dict(min=2, max=4))),
                ("TW05", "bandit_warrior", "Bandit Warrior", dict(range=dict(min=2, max=4))),
                ("TW06", "merchant_kael", "Merchant Kael", dict(count=1))):
            rows[key] = dict(id="occ:The_Thornwood_Watch/%s/%s" % (place, key), name=name,
                             location="loc:The_Thornwood_Watch/" + place, **size)
            rows[key].update((changes or {}).get(key, {}))
        Path("live_state.json").write_text(json.dumps(dict(game.live, occupants=list(rows.values()), **live)))
        return quest_leads.who("The_Thornwood_Watch")

    game.who = who
    return game


def test_who_is_here_is_the_replayed_text_at_the_marked_place_only(at_the_gate):
    import json
    from utils import quest_leads
    game = at_the_gate
    assert game.who() == (_WHO_STORY, _WHO_REVIEW)
    assert quest_leads.with_who(("S", "R"), game.who()) == ("S " + _WHO_STORY, "R " + _WHO_REVIEW)
    assert quest_leads.with_who(None, game.who()) == game.who()
    assert quest_leads.with_who(("S", "R"), None) == ("S", "R") and quest_leads.with_who(None, None) is None
    # The Nexus has people too, but no mark: its own text starts the fight.
    assert game.who(here="NC05") is None and game.who(fight="TW05-E1") is None
    # A game begun before the mark reads the installed copy; a mark that cannot be read says nothing.
    path = game.folder / "module_declaration.json"
    said = json.loads(path.read_text())
    mark = said.pop("whoIsHere")
    path.write_text(json.dumps(said))
    assert game.who() == (_WHO_STORY, _WHO_REVIEW)
    for wrong in ([], ["TW05"], dict(TW05=["x"]), dict(TW05=dict(notHere=3)), dict(TW06={})):
        path.write_text(json.dumps(dict(said, whoIsHere=wrong)))
        assert game.who() is None, wrong
    # No name, or an id that this game does not hold: the list stands without that sentence.
    for plain in ({}, dict(notHere=[]), dict(notHere=["occ:The_Thornwood_Watch/NC05/nobody"])):
        path.write_text(json.dumps(dict(said, whoIsHere=dict(TW05=plain))))
        assert game.who() == (_WHO_STORY.replace(_AWAY, ""), _WHO_REVIEW.replace(_AWAY, ""))
    assert mark == dict(TW05=dict(notHere=["occ:The_Thornwood_Watch/NC05/malarok_the_corruptor"]))


def test_who_is_here_follows_the_records(at_the_gate):
    game, here = at_the_gate, "loc:The_Thornwood_Watch/TW05"
    gone = dict(count=0)

    def crowd(**changes):
        story, review = game.who(changes)
        listed = story.partition("record: ")[2].partition(", and nobody else.")[0]
        assert review.partition("record: ")[2].partition(", and nobody else.")[0] == listed
        assert (_AWAY in story) == (_AWAY in review)
        return listed, _AWAY in story

    # Beaten or gone: not named. One left of a group: named as one.
    assert crowd(bandit_captain_gorvek=gone) == ("Bandit Sentries and Bandit Warriors", True)
    assert crowd(bandit_captain_gorvek=gone, bandit_warrior=gone, bandit_sentry=dict(count=1)) == ("Bandit Sentry", True)
    # Whoever came along stands here as well, by the record.
    assert crowd(merchant_kael=dict(location=here))[0] == (
        "Bandit Captain Gorvek, Bandit Sentries, Bandit Warriors and Merchant Kael")
    # Malarok himself at the gate, or beaten: nobody says that he is elsewhere.
    assert crowd(malarok_the_corruptor=dict(location=here)) == ("Malarok the Corruptor, " + _GATE_CROWD, False)
    assert crowd(malarok_the_corruptor=gone) == (_GATE_CROWD, False)
    # Nobody left, a name that is no line, or a party that the engine has elsewhere: no note.
    assert game.who(dict.fromkeys(("bandit_captain_gorvek", "bandit_sentry", "bandit_warrior"), gone)) is None
    assert game.who(dict(bandit_sentry=dict(name="Bandit\nSentry"))) is None
    assert game.who(characters=[dict(id="char:pip", location="loc:The_Thornwood_Watch/TW02")]) is None


def test_the_reviewer_ends_a_wait_in_the_next_reply():
    """Word for word the rule tried on the real model (replay34, replay40 and replay45, arm B)."""
    from main import load_validation_prompt
    rule = (
        "A wait ends in the next reply. When the last accepted reply left the player waiting for an answer or for someone "
        "sent for, and no check is pending, the candidate brings it: a yes, a no, the one asked for if recorded here, or word "
        "that nobody will come. That is the NPC's own choice and needs no record. INVALID: leaving the same wait open once "
        "more; ask for the answer.")
    assert "\n  1:Empty actions OK if waiting for input/consent\n  1b:%s\n" % rule in load_validation_prompt()
    root = Path(__file__).resolve().parents[1]
    assert "\n   1b. %s\n" % rule in (root / "prompts/validation/validation_prompt.txt").read_text(encoding="utf-8")


def test_the_reviewer_leaves_the_way_of_a_gift_open():
    """Kit 216: a thing for a person who is not of the party went by transferItem, and today's words refused it 3 times of 3 (#2577)."""
    from main import load_validation_prompt

    rule = (" A thing that goes to a person who is here and not in the party may leave by transferItem or by updateCharacterInfo on"
            " the giver: never reject a draft for the choice between the two. ")
    root = Path(__file__).resolve().parents[1]
    assert "with storageInteraction, or one-sided.%sCoins between party" % rule in load_validation_prompt()
    assert "or as a one-sided action.%sA trade is two" % rule in (root / "prompts/validation/validation_prompt.txt").read_text(encoding="utf-8")


def _after(game, here, moves, **map_view):
    """The party at `here` after these moves; the player's map shows their ends as visited too."""
    import json
    seen = {here, *(key for move in moves for key in move)}
    for source in (game.folder / "areas").glob("*_BU.json"):
        data = json.loads(source.read_text())
        for room in data["locations"]:
            room["explorationState"] = dict(status="visited" if room["locationId"] in seen else "unvisited")
        (game.folder / "areas" / source.name.replace("_BU", "")).write_text(json.dumps(data))
    game.stand(here, moves, **map_view)


_TO_DEN = [("RO01", "RO03"), ("RO03", "RO06"), ("RO06", "TW01"), ("TW01", "TW06")]
_TO_GATE = [*_TO_DEN, ("TW06", "TW01"), ("TW01", "TW02"), ("TW02", "TW05")]
_TO_HOLLOW = [("TW05", "NC01"), ("NC01", "NC02"), ("NC02", "NC04"), ("NC04", "NC03")]


@pytest.mark.parametrize("here,moves,stop,goal,want", [
    ("TW06", _TO_DEN, "TW01", "RO06", 75), ("TW06", _TO_DEN, "TW01", "RO01", 88),  # known places, one or more
    ("TW06", _TO_DEN, "TW01", "TW02", 20),  # the goal alone may be new
    ("TW06", _TO_DEN, "TW04", "TW03", None),  # never been to the stop
    ("TW06", _TO_DEN, "TW01", "TW03", None),  # a new place between the stop and the goal
    ("TW06", _TO_DEN, "TW01", "TW04", None),  # the stop is not on the road
    ("TW06", _TO_DEN, "RO06", "TW01", None),  # it lies behind the goal
    # The Stronghold's gate is locked: a way beside it counts once the party has walked it, on whatever trip.
    ("TW02", _TO_GATE + [("TW05", "TW02")], "TW05", "NC01", None),
    ("TW02", _TO_GATE + [("TW05", "NC01"), ("NC01", "TW05"), ("TW05", "TW02")], "TW05", "NC01", 102),
    ("TW02", _TO_GATE + [("TW05", "TW02"), ("RO01", "NC01"), ("NC01", "TW02")], "TW05", "NC01", 102),
    ("TW02", [("TW05", "NC01"), ("NC01", "TW05")], "TW05", "NC01", 102),  # the accepted step itself is not judged again
    # So does the way the author hides, from the Hollow to the Nexus; the Grove's is open.
    ("NC04", _TO_HOLLOW + [("NC03", "NC04")], "NC03", "NC05", None),
    ("NC04", _TO_HOLLOW + [("NC03", "NC04")], "NC02", "NC05", 13),
])
def test_a_road_leads_past_known_places_and_walked_doors_only(shipped_ways, here, moves, stop, goal, want):
    from core.nql import travel
    from utils import quest_leads
    game = shipped_ways
    game.load("The_Thornwood_Watch")
    _after(game, here, moves)
    ticks = quest_leads.road_past("The Thornwood Watch", stop, goal)
    assert (None if ticks is None else travel.minutes(ticks)) == want


@pytest.mark.parametrize("case", ["closed", "hazard", "no_live", "other_place", "map_differs"])
def test_no_road_leads_past_a_place_without_sound_records(shipped_ways, case):
    from utils import quest_leads
    game = shipped_ways
    game.load("The_Thornwood_Watch")
    _after(game, "TW06", _TO_DEN)
    assert quest_leads.road_past(game.module, "TW01", "RO06")
    if case in ("closed", "hazard"):  # anywhere in the world
        _after(game, "TW06", _TO_DEN, **{"closed": dict(closed=[dict(any="record")]), "hazard": dict(hazards=[dict(any="record")])}[case])
    if case == "no_live":
        Path("live_state.json").unlink()
    if case == "other_place":
        _after(game, "TW01", _TO_DEN)
    if case == "map_differs":  # only the engine says that the party was there
        for area in (game.folder / "areas").glob("*.json"):
            area.write_text(area.read_text().replace('{"status": "visited"}', '{"status": "unvisited"}'))
    assert quest_leads.road_past(game.module, "TW01", "RO06") is None


@pytest.fixture
def trip(monkeypatch):
    """An accepted move from the den to the Ambush Site, on the way to the Command Post. `answers` is what the
    engine says to each (place, goal), `road` the minutes of the road past the Ambush Site."""
    from types import SimpleNamespace
    from core.ai import action_handler as handler
    from core.nql import travel
    from utils import quest_leads

    game = SimpleNamespace(handler=handler, asked=[], answers={}, road=75, foes=False)

    def plan(end, minutes, goal="", **more):
        return handler.ApprovedTransitionPlan(**{**dict(
            origin_location_id="TW06", destination_location_id=end, module_name="The_Thornwood_Watch", path=("TW06", end),
            topology_identity="t", evidence_identity="e", authority="engine", travel_minutes=minutes, goal_location_id=goal), **more})

    def ask(parameters, party, history, graph, paths, **options):
        game.asked.append((parameters, options))
        answer = game.answers[parameters["newLocation"], parameters.get("toward")]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def past(module, stop, goal):
        assert (module, stop) == ("The_Thornwood_Watch", "TW01")
        return game.road and game.road * 60

    monkeypatch.setattr(handler, "pre_validate_transition", ask)
    monkeypatch.setattr(quest_leads, "road_past", past)
    monkeypatch.setattr(travel, "holds_enemies", lambda module, place: game.foes and place == "TW01")
    outcome = handler.TransitionPrevalidationOutcome
    game.plan = plan
    game.yes = lambda new: outcome(True, "approved", plan=new)
    game.no = lambda stop="", reason="intermediate_stop": outcome(False, reason, intermediate_destination_id=stop)
    game.first = plan("TW01", 15, "RO01")
    game.actions = [
        dict(action="transitionLocation", parameters=dict(newLocation="TW01", toward="RO01")),
        dict(action="updateTime", parameters=dict(timeEstimate=15)),
        dict(action="moveOccupant", parameters=dict(occupantId="occ:gareth", locationId="TW01")),
        dict(action="updatePlot", parameters=dict(plotPointId="PP002", newStatus="in progress", plotImpact="On the way."))]
    game.go = lambda first=None, actions=None: handler.carry_on_past_known_stop(first or game.first, actions or game.actions, {})
    return game


def test_a_trip_goes_on_past_a_known_stop_to_its_goal_or_the_first_real_stop(trip):
    import copy
    before = copy.deepcopy(trip.actions)
    whole = trip.plan("RO01", 75)
    trip.answers["RO01", None] = trip.yes(whole)
    plan, actions = trip.go()
    assert plan is whole and [row["parameters"] for row in actions] == [
        dict(newLocation="RO01"), dict(timeEstimate=15), dict(occupantId="occ:gareth", locationId="RO01"), before[3]["parameters"]]
    # The engine holds it at the North Tower: that is the end, still on the way, and who came along is there.
    held = trip.plan("RO06", 75, "RO01", stop_reason="hostile_presence")
    trip.answers.update({("RO01", None): trip.no("RO06"), ("RO06", "RO01"): trip.yes(held)})
    plan, actions = trip.go()
    assert plan is held and actions[0]["parameters"] == dict(newLocation="RO06", toward="RO01")
    assert actions[2]["parameters"]["locationId"] == "RO06" and [row["action"] for row in actions] == [row["action"] for row in before]
    # The reply itself is left as it was, and only the engine is asked.
    assert trip.actions == before and len(trip.asked) == 3
    assert all(options == dict(return_plan=True, engine_only=True) for _, options in trip.asked)
    # Someone sent elsewhere is not of the party.
    away = [before[0], dict(before[2], parameters=dict(occupantId="occ:mila", locationId="RO03"))]
    assert trip.go(actions=away)[1][1] is away[1]


@pytest.mark.parametrize("case", [
    "no plan", "own check", "at the goal", "no goal", "real stop", "quest done", "quest failed", "refused", "stops there anyway",
    "second refused", "new or barred", "slower", "enemies", "fault", "named stop"])
def test_a_trip_stays_at_its_stop_in_every_other_case(trip, case):
    from types import SimpleNamespace
    trip.answers["RO01", None] = trip.yes(trip.plan("RO01", 75))
    assert trip.go()[0] is not trip.first
    trip.asked.clear()
    first, actions = trip.first, trip.actions
    if case in ("quest done", "quest failed"):
        actions = [*actions, dict(action="updatePlot", parameters=dict(plotPointId="SQ001", newStatus=case.split()[1].replace("done", "completed")))]
    first = {"no plan": SimpleNamespace(travel_minutes=15), "own check": trip.plan("TW01", 15, "RO01", authority="snapshot"),
             "at the goal": trip.plan("TW01", 15, "TW01"), "no goal": trip.plan("TW01", 15),
             "real stop": trip.plan("TW01", 15, "RO01", stop_reason="hostile_presence"),
             "named stop": trip.plan("TW01", 15, "RO01", named_stop=True)}.get(case, first)
    trip.answers["RO01", None] = {
        "refused": trip.no(reason="engine_unavailable"), "stops there anyway": trip.no("TW01"), "second refused": trip.no("RO06"),
        "fault": ValueError("map")}.get(case, trip.answers["RO01", None])
    trip.answers["RO06", "RO01"] = trip.no(reason="not_toward_goal")
    trip.road = {"new or barred": None, "slower": 90}.get(case, 75)
    trip.foes = case == "enemies"
    plan, kept = trip.go(first, actions)
    assert plan is first and kept is actions
    asks = dict.fromkeys(("refused", "stops there anyway", "new or barred", "slower", "enemies", "fault"), 1) | {"second refused": 2}
    assert len(trip.asked) == asks.get(case, 0)


def test_a_turn_that_was_given_up_is_not_carried_on(trip):
    from core.combat.invocation import InvocationSupersededError
    from utils.capture.live_provider_call import LiveProviderSuperseded
    for stop in (LiveProviderSuperseded("gone"), InvocationSupersededError("gone")):
        trip.answers["RO01", None] = stop
        with pytest.raises(type(stop)):
            trip.go()


def test_the_last_move_keeps_its_goal_while_the_trip_goes_on(tmp_path, monkeypatch):
    import json
    from core.ai import action_handler as handler

    monkeypatch.chdir(tmp_path)
    party = dict(module="The Thornwood Watch", worldConditions=dict(currentLocationId="TW02"))
    receipt = dict(escort=True, status="committed", occupant_id="occ:gareth")
    move = dict(module_name="The_Thornwood_Watch", destination_location_id="TW02",
                deferred_actions=dict(actions=[dict(family="moveOccupant", receipt=receipt)]))

    def after(**more):
        Path("party_tracker.json").write_text(json.dumps(party))
        handler._record_last_move_escorts(dict(move, **more))
        return json.loads(Path("party_tracker.json").read_text())

    plain = dict(module="The_Thornwood_Watch", locationId="TW02", occupantIds=["occ:gareth"])
    goal = dict(trip_goal=dict(location_id="RO01", name="Rangers' Command Post"))
    under_way = after(**goal)
    assert under_way["lastMoveEscorts"] == dict(plain, goal="RO01")
    assert handler.last_move(under_way) == dict(goal="RO01", occupantIds=["occ:gareth"])
    # At the goal, without one, and on a move into another module the record is what it was.
    assert after()["lastMoveEscorts"] == after(trip_goal=dict(location_id="TW02"))["lastMoveEscorts"] == plain
    crossed = after(**goal, module_handoff=dict(target_projection=dict(module="Keep_of_Doom")))["lastMoveEscorts"]
    assert crossed == dict(plain, module="Keep_of_Doom")
    # The record counts only at the very place where that move ended; without a goal beyond it the trip has ended.
    record = under_way["lastMoveEscorts"]
    for other in (dict(under_way, module="Keep_of_Doom"), dict(under_way, worldConditions=dict(currentLocationId="TW01")),
                  dict(party), {}, None):
        assert handler.last_move(other) is None
    for ended in (plain, dict(record, goal="TW02"), dict(record, goal=None)):
        assert handler.last_move(dict(under_way, lastMoveEscorts=ended)) == dict(goal="", occupantIds=["occ:gareth"])


@pytest.mark.parametrize("before,accepted,kept", [
    ([("RO03", "")], ("RO03", "NC01"), True),  # seat 16 #3: "to Trader's Rest and then the Corrupted Entry Cave"
    ([("TW01", "")], ("TW01", "TW02"), True),  # seat 31 #224: "to the Ambush Site and on toward the Bandit Trail"
    ([("TW01", ""), ("TW01", "")], ("TW01", "TW02"), True),
    ([], ("TW01", "RO01"), False),
    ([("TW01", "RO01")], ("TW01", "RO01"), False),  # sent back for something else
    ([("TW04", "")], ("TW01", "RO01"), False),  # another place was named
])
def test_a_stop_that_a_draft_named_as_the_end_is_kept_for_this_turn(trip, monkeypatch, before, accepted, kept):
    """The reviewer asks for the goal beyond the stop; what the storyteller first took for the end stays the end."""
    import json
    import main
    from core.nql import event_xp
    from utils.capture.live_provider_call import LiveTurnScope

    def draft(move):
        way = dict(newLocation=move[0], **({"toward": move[1]} if move[1] else {}))
        return json.dumps(dict(narration="They go.", actions=[
            dict(action="transitionLocation", parameters=way), dict(action="updateTime", parameters=dict(timeEstimate=15))]))

    def check(parameters, *args, **options):
        return trip.yes(trip.plan(parameters["newLocation"], 15, parameters.get("toward", "")))

    monkeypatch.setattr(event_xp, "freeze", lambda *a, **kw: None)
    monkeypatch.setattr(main, "_build_dm_review_request", lambda history, *a, **kw: list(history))
    monkeypatch.setattr(main, "status_retrying", lambda *a: None)
    monkeypatch.setattr(main.status_manager, "update_status", lambda *a, **kw: None)
    monkeypatch.setattr(trip.handler, "pre_validate_transition", check)
    party = dict(module="The_Thornwood_Watch", partyMembers=[], partyNPCs=[],
                 worldConditions=dict(currentAreaId="TW001", currentLocationId="TW06"))
    nodes = {key: dict(location_name=key, area_id="TW001", area_name="Wood", location_data=dict(locationId=key, name=key))
             for key in ("TW06", "TW01", "TW02", "TW04", "RO01", "RO03", "NC01")}

    def review(scope, moves, stale=None, **more):
        """Whether the last of these drafts keeps its stop; every one before it is sent back."""
        drafts, verdicts = [draft(move) for move in moves], [False] * (len(moves) - 1) + [True]
        monkeypatch.setattr(main, "_get_live_ai_response", lambda *a, **kw: drafts.pop(0))
        monkeypatch.setattr(main, "validate_ai_response",
                            lambda text, *a, **kw: (True, text) if verdicts.pop(0) else (False, "Name the goal."))
        result = main._review_dm_candidate(
            stale, accepted_history=[dict(role="user", content="We go.")], player_input="We go.", party=party,
            validation_prompt="V", npc_voice_batch=None, invocation_claim=None, live_turn_scope=scope, path_manager=None,
            location_graph=None, campaign_end=False, turn_roster={}, player_turn=True,
            module_snapshot=dict(module_name="The_Thornwood_Watch", nodes=nodes, edges={}, read_errors=[]), **more)
        assert result["status"] == "accepted" and not drafts and not verdicts
        plan = result["approved_transition_plan"]
        assert (plan.destination_location_id, plan.goal_location_id) == accepted
        return plan.named_stop

    turn = LiveTurnScope()
    assert review(turn, [*before, accepted]) is kept
    # The travel records changed and the same turn is reviewed again: it still knows, although no draft names it anew.
    assert review(turn, [accepted], draft(accepted), correction_reason="The travel records changed.") is kept
    # The next turn does not, and neither does a review without a turn.
    assert review(LiveTurnScope(), [accepted]) is False and review(None, [accepted]) is False


def test_the_engine_alone_is_asked_about_the_rest_of_a_trip(shipped_ways, monkeypatch):
    """With no answer from the engine the move check asks a model; the rest of a trip never does."""
    import json
    from core.ai import action_handler as handler, transition_validator
    from core.nql import travel
    game = shipped_ways
    game.load("The_Thornwood_Watch")
    _after(game, "TW06", _TO_DEN)
    asked = []
    monkeypatch.setattr(travel, "engine_route", lambda *a, **k: None)
    monkeypatch.setattr(transition_validator, "validate_transition_request", lambda *a, **k: (asked.append("model"), dict(approved=True))[1])
    party = json.loads(Path("party_tracker.json").read_text())
    party["worldConditions"].update(currentLocation="Wolf's Den Cave", currentArea="The Thornwood")
    move = (dict(newLocation="RO06"), party, [], None, None)
    answer = handler.pre_validate_transition(*move, return_plan=True, engine_only=True)
    assert (answer.approved, answer.reason_code, asked) == (False, "engine_unavailable", [])
    handler.pre_validate_transition(*move, return_plan=True)
    assert asked == ["model"]


@pytest.fixture
def under_way(shipped_ways, monkeypatch):
    """The party at the Bandit Trail on its way to the Command Post; Gareth and Kael came along, Kira is a member."""
    import json
    from types import SimpleNamespace
    from core.ai import action_handler as handler
    from core.nql import occupants
    from utils.path_encounter_analyzer import build_active_module_snapshot

    shipped_ways.load("The_Thornwood_Watch")
    _after(shipped_ways, "TW02", _TO_GATE)
    game = SimpleNamespace(handler=handler, snapshot=build_active_module_snapshot("The_Thornwood_Watch", roster=False))
    game.people = {who: dict(id="occ:" + who, name=who.title(), kind="person", attitude="friendly")
                   for who in ("gareth", "kael", "kira", "elen")}
    game.record = dict(module="The_Thornwood_Watch", locationId="TW02", occupantIds=["occ:gareth", "occ:kael"], goal="RO01")
    game.party = dict(json.loads(Path("party_tracker.json").read_text()), lastMoveEscorts=game.record,
                      partyNPCs=[dict(name="Kira", occupantId="occ:kira")])
    game.party["worldConditions"].update(currentLocation="Bandit Trail", currentArea="The Thornwood")
    monkeypatch.setattr(occupants, "present_people", lambda party, **kw: list(game.people.values()))
    game.move = lambda new, toward=None: dict(
        action="transitionLocation", parameters=dict(newLocation=new, **({"toward": toward} if toward else {})))
    game.escort = lambda who, place: dict(action="moveOccupant", parameters=dict(occupantId="occ:" + who, locationId=place))
    game.clock = dict(action="updateTime", parameters=dict(timeEstimate=5))
    game.draft = lambda *actions: json.dumps(dict(narration="They go.", actions=list(actions)))
    game.fill = lambda *actions, **more: handler.carry_trip_into_draft(list(actions), game.party, game.snapshot, **more)
    return game


def test_a_move_on_the_way_brings_along_who_came_and_names_the_goal(under_way):
    import copy
    game = under_way
    move, escort, clock = game.move, game.escort, game.clock
    both = [escort("gareth", "TW01"), escort("kael", "TW01")]
    draft = [move("TW01"), clock]
    before = copy.deepcopy(draft)
    assert game.fill(*draft) == [move("TW01", "RO01"), clock, *both] and draft == before
    # A complete draft is the very same one, whichever order it is in; a goal of its own stays.
    for whole in ([move("TW01", "RO01"), both[1], clock, both[0]], [move("TW01", "RO06"), *both]):
        assert game.handler.carry_trip_into_draft(
            whole, game.party, game.snapshot, named={"occ:gareth", "occ:kael"}) is whole
    # A draft that names the stop itself as its goal ends the trip there; the people still come along.
    assert game.fill(move("TW01", "TW01")) == [move("TW01"), *both]
    # Off the way, and at the goal, people come along and no goal is named.
    assert game.fill(move("TW05")) == [move("TW05"), escort("gareth", "TW05"), escort("kael", "TW05")]
    game.record["goal"] = "TW01"
    assert game.fill(move("TW01")) == [move("TW01"), *both]
    # On the way, but the engine stops the party before it gets there: this draft will be sent back as it is.
    game.record["goal"] = "NC04"
    assert game.fill(move("TW05"))[0] == move("TW05", "NC04")
    assert game.fill(move("NC02"))[0] == move("NC02")


def test_nobody_is_brought_along_who_stays_is_named_or_cannot_go(under_way):
    import json
    game = under_way
    move, escort = game.move, game.escort
    alone = [move("TW01", "RO01")]
    # What a reviewer has seen in a draft of this turn is not put in again.
    seen = game.handler.trip_entries(game.draft(move("TW01", "RO01"), escort("gareth", "TW01"), game.clock))
    assert seen == {"RO01", "occ:gareth"}
    assert game.fill(move("TW01"), judged=seen) == [move("TW01"), escort("kael", "TW01")]
    # Whom the draft itself names, for whatever it does with them, is left to it.
    named = game.handler.named_occupants(game.draft(
        move("TW01"), escort("kael", "RO03"), dict(action="updatePartyNPCs", parameters=dict(npc=dict(occupantId="occ:gareth")))))
    assert named == {"occ:gareth", "occ:kael"} and game.fill(*alone, named=named)[1:] == []
    for broken in (None, "", "[]", "{}", '{"actions": 3}', '{"actions": [3, null, {"action": "moveOccupant"}]}'):
        assert game.handler.named_occupants(broken) == game.handler.trip_entries(broken) == set()
    # Hostile now, at 0 HP, gone, or a member of the party by now.
    game.people["gareth"]["attitude"] = "hostile"
    Path("characters/kael.json").write_text(json.dumps(dict(name="Kael", hitPoints=0)))
    assert game.fill(*alone) == alone
    Path("characters/kael.json").write_text(json.dumps(dict(name="Kael", hitPoints=4)))
    assert game.fill(*alone) == [*alone, escort("kael", "TW01")]
    del game.people["kael"]
    game.people["gareth"]["attitude"] = "friendly"
    game.party["partyNPCs"].append(dict(name="Gareth", occupantId="occ:gareth"))
    assert game.fill(*alone) == alone


@pytest.mark.parametrize("record", ["nobody", "elsewhere", "none"])
def test_when_nobody_came_along_only_surplus_entries_go(under_way, record):
    """A member of the party needs no entry, and `toward` names nothing when it is the stop itself."""
    game = under_way
    move, escort, clock = game.move, game.escort, game.clock
    if record == "none":
        del game.party["lastMoveEscorts"]
    elif record == "nobody":
        del game.record["goal"]
        game.record["occupantIds"] = []
    else:
        game.record["locationId"] = "TW05"
    plain = [move("TW01"), clock]
    assert game.handler.carry_trip_into_draft(plain, game.party, game.snapshot) is plain
    assert game.fill(move("TW01", "TW01"), escort("kira", "TW01"), clock, escort("elen", "TW01")) == [
        *plain, escort("elen", "TW01")]
    elsewhere = [move("TW01"), escort("kira", "RO03")]  # the order check answers this one
    assert game.handler.carry_trip_into_draft(elsewhere, game.party, game.snapshot) is elsewhere


@pytest.fixture
def reviewed(under_way, monkeypatch):
    """Whole reviews: `run(scope, drafts, verdicts)` gives the accepted actions, the plan and the drafts the reviewer saw."""
    import json
    import main
    from core.nql import event_xp

    game = under_way
    outcome = game.handler.TransitionPrevalidationOutcome
    game.routes, game.astray, game.unread, game.stop_notes, game.facts, game.read = {}, set(), [], [], [], []
    game.left_notes, game.lead_notes = [], []
    game.engine_check = game.handler.pre_validate_transition

    def check(parameters, *args, **options):
        new, goal = parameters["newLocation"], parameters.get("toward", "")
        if (new, goal) in game.astray:
            return outcome(False, "not_toward_goal", facts=dict(goal_name=goal))
        if new in game.routes:
            return outcome(False, "intermediate_stop", facts=dict(player_goal_id=goal or new),
                           intermediate_destination_id=game.routes[new])
        return outcome(True, "approved", plan=game.handler.ApprovedTransitionPlan(
            origin_location_id="TW02", destination_location_id=new, module_name="The_Thornwood_Watch", path=("TW02", new),
            topology_identity="t", evidence_identity="e", authority="engine", travel_minutes=5, goal_location_id=goal))

    monkeypatch.setattr(event_xp, "freeze", lambda *a, **kw: None)
    game.reads = lambda history, *a, **kw: list(history)
    monkeypatch.setattr(main, "_build_dm_review_request", lambda *a, **kw: game.reads(*a, **kw))
    monkeypatch.setattr(main, "_escort_refusal", lambda *a: None)
    monkeypatch.setattr(main, "status_retrying", lambda *a: None)
    monkeypatch.setattr(main.status_manager, "update_status", lambda *a, **kw: None)
    monkeypatch.setattr(game.handler, "pre_validate_transition", check)

    def run(scope, drafts, verdicts, category=None, player_turn=True, history=None, campaign_end=False):
        left, answers, seen = [d if isinstance(d, str) else game.draft(*d) for d in drafts], list(verdicts), []

        def judge(text, *args, **kw):
            seen.append(json.loads(text)["actions"])
            assert kw["normalization"]["candidate"] == text  # what the real reviewer reads
            game.unread.append(kw.get("words_unread", False))
            game.read.append(main._MOVE_WORDS_LINE if game.unread[-1] else json.loads(text)["narration"])
            game.stop_notes.append(kw.get("stop_note"))
            game.left_notes.append(kw.get("left_note"))
            game.lead_notes.append(kw.get("lead_note"))
            game.facts.append(kw.get("transition_facts"))
            return (True, text) if answers.pop(0) else (False, "Something is wrong.", category)

        monkeypatch.setattr(main, "_get_live_ai_response", lambda *a, **kw: left.pop(0))
        monkeypatch.setattr(main, "validate_ai_response", judge)
        result = main._review_dm_candidate(
            None, accepted_history=history or [dict(role="user", content="We go on.")], player_input="We go on.",
            party=game.party, validation_prompt="V", npc_voice_batch=None, invocation_claim=None, live_turn_scope=scope,
            path_manager=None, location_graph=None, campaign_end=campaign_end, turn_roster={}, player_turn=player_turn,
            module_snapshot=game.snapshot)
        assert not left and not answers
        return result, json.loads(result["candidate"])["actions"] if "candidate" in result else None, seen

    game.run, game.main = run, main
    return game


@pytest.mark.parametrize("case", [
    "approved", "no move", "local transfer", "local removal", "travel", "action_order",
    "party", "absent", "unknown", "wrong type", "malformed", "order", "order then other", "order with help",
    "local model", "automatic",
])
def test_first_step_only_after_order_refusal_of_projected_move(reviewed, monkeypatch, case):
    """Replay 368. Check both outgoing packets, including a fresh input on the same scope."""
    import json
    from types import SimpleNamespace
    from utils.capture.live_provider_call import LiveTurnScope

    game, main = reviewed, reviewed.main
    if case == "local model":
        import model_config
        monkeypatch.setattr(model_config, "MODEL_PROVIDER", "lmstudio")
    move = game.move("TW05")
    local = case in ("local transfer", "local removal")
    start = [] if case == "no move" else [move]
    if local:
        start.insert(0, dict(action="transferItem" if case == "local transfer" else "updatePartyNPCs",
                             parameters={"operation": "remove"}))
    drafts = [game.draft(*start)]
    verdicts = []
    if case == "malformed":
        verdicts.append(dict(valid=0, reason="Try again.", category="order"))
    elif case != "approved":
        if not local:
            refusal = dict(valid=False, reason="Order the steps.")
            if case != "absent":
                refusal["category"] = {
                    "unknown": "Order", "wrong type": ["order"], "order then other": "order",
                    "order with help": "order", "automatic": "order", "local model": "order",
                }.get(case, case)
            verdicts.append(refusal)
        drafts.append(game.draft())
    if case == "order then other":
        verdicts.append(dict(valid=False, reason="Try once more.", category="other"))
        drafts.append(game.draft())
    ok = dict(valid=True, reason="Good.", category="order")
    verdicts.extend([ok, ok])
    drafts.append(game.draft())
    packets = []

    def send(task, *args, **kwargs):
        assert task in ("T067", "T065")
        packets.append((task, kwargs["messages"]))
        text = drafts.pop(0) if task == "T067" else json.dumps(verdicts.pop(0))
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))], sent_messages=None)

    monkeypatch.setattr(main, "_ask_who_comes_along", lambda *a: None)
    monkeypatch.setattr(main, "capture_and_fanout", send)
    monkeypatch.setattr(main, "_current_state_note", lambda: None)
    history = [dict(role="user", content="We go on.")]
    scope = LiveTurnScope()
    help_note = dict(role="system", content="Private retry fact.")
    if case == "order with help":
        monkeypatch.setattr(main, "_turn_retry_note", lambda *a: help_note["content"])
    for _ in range(2):
        result = main._review_dm_candidate(
            None, accepted_history=history, player_input="We go on.", party=game.party, validation_prompt="V",
            npc_voice_batch=None, invocation_claim=None, live_turn_scope=scope, path_manager=None,
            location_graph=None, module_snapshot=game.snapshot, campaign_end=False, turn_roster={}, player_turn=case != "automatic")
        assert result["status"] == "accepted"
    assert not drafts and not verdicts and history == [dict(role="user", content="We go on.")]
    note = dict(role="system", content=(
        "Follow the player's first step over conflicting corrections or companion suggestions. "
        "If a step comes before travel, resolve only that step from the current sheets and ask if ready to go. "
        "A promise to go later is only intent. "
        "If travel comes first, move with the current party and required escorts and defer later requests."
    ))
    if local:
        assert [task for task, _ in packets[:2]] == ["T067", "T067"]
    if case == "malformed":
        assert packets[1] == packets[2] and packets[1][0] == "T065"
    for i, (task, messages) in enumerate(packets):
        expected = case in ("order", "order then other", "order with help", "local model") and 2 <= i < len(packets) - 2
        assert messages.count(note) == int(expected)
        if case == "order with help":
            assert messages[-2 if expected else -1] == help_note
        if expected:
            assert [m for m in messages if m["role"] == "system"][-1] == note
            if task == "T065" and case != "order with help":
                assert messages[-4 if case == "local model" else -3] == note
            else:
                assert messages[-1] == note


def test_the_reviewer_sees_a_standard_item_by_its_name(reviewed):
    """replay93: with its id the reviewer refused the gift 3 of 3 times."""
    import shutil
    items = Path("modules/The_Thornwood_Watch/module_items.json")
    shutil.copy(Path(__file__).resolve().parents[1] / items, items)
    none = dict(gold=0, silver=0, copper=0)
    take = lambda **item: dict(action="acquireItem", parameters=dict(characterName="Pip", quantity=1, price=none, **item))
    potion = take(itemName="Potion of Healing", kind="consumable")
    horn = take(catalogId="itemdef:module/thornwood_watch/signal_horn")
    result, accepted, seen = reviewed.run(None, [[take(catalogId="itemdef:srd/potion_of_healing"), horn]], [True])
    assert result["status"] == "accepted" and accepted == [potion, horn] and seen == [accepted]
    # An unknown id never reaches the reviewer; the draft that follows it does.
    unknown = take(catalogId="itemdef:srd/potion_of_mending")
    assert reviewed.run(None, [[unknown], [potion]], [True])[1:] == ([potion], [[potion]])


def test_the_reviewer_sees_the_whole_move_and_leaving_somebody_out_then_means_it(reviewed, monkeypatch):
    from core.npc import party_guardian
    from utils.capture.live_provider_call import LiveTurnScope
    game = reviewed
    move, escort, clock = game.move, game.escort, game.clock
    whole = [move("TW01", "RO01"), clock, escort("gareth", "TW01"), escort("kael", "TW01")]
    turn = LiveTurnScope()
    result, accepted, seen = game.run(turn, [[move("TW01"), clock]], [True])
    assert accepted == whole and seen == [whole]
    # The storyteller took this stop for the end, so the trip is not carried past it.
    assert result["approved_transition_plan"].named_stop is True
    assert game.run(LiveTurnScope(), [[move("TW01", "RO01"), clock]], [True])[0]["approved_transition_plan"].named_stop is False
    # Refused with both; the next draft has Kael alone: Gareth stays, for the rest of this turn.
    kael = [move("TW01", "RO01"), escort("kael", "TW01"), clock]
    turn = LiveTurnScope()
    assert game.run(turn, [[move("TW01"), clock], kael], [False, True])[1] == [move("TW01", "RO01"), clock, escort("kael", "TW01")]
    assert game.run(turn, [kael], [True])[1][2:] == [escort("kael", "TW01")]
    assert game.run(LiveTurnScope(), [kael], [True])[1][2:] == [escort("kael", "TW01"), escort("gareth", "TW01")]
    # The reviewer of the party's membership counts as well.
    monkeypatch.setattr(party_guardian, "review_party_membership", Mock(side_effect=[(False, "Something is wrong."), (True, "")]))
    assert game.run(LiveTurnScope(), [[move("TW01"), clock], kael], [True])[1][2:] == [escort("kael", "TW01")]


_NOTE = dict(action="updatePlot", parameters=dict(plotPointId="PP002", newStatus="in progress", plotImpact="They reach Elen."))


def test_a_draft_no_reviewer_saw_does_not_leave_anybody_behind(reviewed):
    from utils.capture.live_provider_call import LiveTurnScope
    game = reviewed
    move, escort, clock = game.move, game.escort, game.clock
    game.routes["RO01"] = "TW01"  # the engine stops the way to the Command Post at the Ambush Site
    _, accepted, seen = game.run(LiveTurnScope(), [[move("RO01"), clock, _NOTE], [move("TW01", "RO01"), clock]], [True])
    assert accepted == seen[0] == [move("TW01", "RO01"), clock, escort("gareth", "TW01"), escort("kael", "TW01")]


def test_the_check_of_a_finished_part_goes_back_once_before_any_review(reviewed, monkeypatch):
    import main
    from utils import completed_scenes
    from utils.capture.live_provider_call import LiveTurnScope
    game = reviewed
    asked = []
    monkeypatch.setattr(completed_scenes, "spent_checks", lambda *a: asked.append(a) or {("skill:athletics", 12): "Mend the mill"})
    roll = lambda dc: dict(action="rollCheck", parameters=dict(characterName="Pip", stat="skill:athletics", dc=dc))  # noqa: E731
    # The reviewer never sees the first draft; without the check, the next one stands.
    _, accepted, seen = game.run(LiveTurnScope(), [[roll(12)], [game.clock]], [True])
    assert accepted == [game.clock] and seen == [[game.clock]] and asked == [("The Thornwood Watch", "TW02")]
    # Asked again, the storyteller means another deed. A check of any other number is not touched.
    assert game.run(LiveTurnScope(), [[roll(12)], [roll(12)]], [True])[2] == [[roll(12)]]
    assert game.run(LiveTurnScope(), [[roll(13)]], [True])[1] == [roll(13)]
    # The turn never fails on it: the last draft goes to the reviewer as it is.
    last = main._DM_REVIEW_REJECTION_LIMIT - 1
    assert game.run(LiveTurnScope(), [[game.clock]] * last + [[roll(12)]], [False] * last + [True])[1] == [roll(12)]


def test_a_reply_that_changes_the_party_cancels_its_move_and_brings_nobody(reviewed, monkeypatch):
    import main
    from core.npc import party_guardian
    from utils.capture.live_provider_call import LiveTurnScope
    game = reviewed
    part = dict(action="updatePartyNPCs", parameters=dict(operation="remove", npc=dict(occupantId="occ:kira", name="Kira")))
    monkeypatch.setattr(main, "_party_change_refusal", lambda *a: None)
    monkeypatch.setattr(party_guardian, "review_party_membership", lambda *a, **kw: (True, ""))
    assert game.run(LiveTurnScope(), [[game.move("TW01"), part]], [True], player_turn=False)[1] == [part]


_IF_NOT = ("Otherwise this is no adventure of this game yet: if the player has taken on this job, answer with createNewModule for "
           "it as the sole action; if not, keep the party where it is and answer the player. Return the complete corrected JSON.")
_NO_MODULE = ("The previous structured response was rejected before mutation: module 'Saltmere' is not a module id; the joined "
              "module ids are: The_Glass_Orchard, The_Three_Cold_Forges. ")
_NOT_REACHED = ("Do not move the party or narrate an arrival there. Tell the player that place cannot be reached yet, keep the "
                "party where it is, and invite the next action. Return the complete corrected JSON.")


@pytest.fixture
def last_day(reviewed, monkeypatch):
    """The last evening of an adventure nobody ships; Saltmere is only a rumour. `game.told`: the corrections sent back."""
    import json
    from core.generators.module_stitcher import ModuleStitcher
    game = reviewed
    game.books = Path("modules/world_registry.json")
    game.books.parent.mkdir(parents=True, exist_ok=True)
    game.books.write_text(json.dumps(dict(modules={"The_Three_Cold_Forges": {}, "The_Glass_Orchard": {}, "The_Shut_Door": {}})))
    monkeypatch.setattr(ModuleStitcher, "is_joined_registry_module",
                        staticmethod(lambda registry, key: key != "The_Shut_Door"))
    game.told, game.rejected = [], []
    # The Orchard was never played: its places stand only in the creator's own files.
    game.orchard = Path("modules/The_Glass_Orchard/areas/GO001_BU.json")
    game.orchard.parent.mkdir(parents=True)
    game.orchard.write_text(json.dumps(dict(areaId="GO001", areaName="The Orchard", locations=[
        dict(locationId="GO07", name="Cider Press")])))
    game.party["module"] = "The_Three_Cold_Forges"

    def reads(history, rejected, feedback, *args, **kw):
        if feedback:
            game.told.append(feedback[-1]["reason"])
            game.rejected.append(json.loads(rejected)["actions"])
        return list(history)

    game.reads = reads
    game.switch = lambda module: dict(action="updatePartyTracker", parameters=dict(module=module))
    game.making = [dict(action="createNewModule", parameters=dict(narrative="Saltmere, and the lamps under its water."))]
    absent = game.handler.TransitionPrevalidationOutcome(
        False, "destination_absent", facts=dict(requested_destination_id="Saltmere"))
    game.absent = lambda place="Saltmere", code="destination_absent": monkeypatch.setattr(
        game.handler, "pre_validate_transition", lambda *a, **kw: type(absent)(
            False, code, facts=dict(requested_destination_id=place) if place else {}))

    def play(*drafts, seen=(True,), over=True):
        from utils.capture.live_provider_call import LiveTurnScope
        game.told.clear(), game.rejected.clear()
        return game.run(LiveTurnScope(), list(drafts), list(seen), campaign_end=over)

    game.play = play
    return game


def test_the_next_job_after_the_end_leads_to_its_making(last_day):
    """replay193: told only that the place cannot be reached, the storyteller refused a job the player had just taken on."""
    game = last_day
    travel, note = [game.switch("Saltmere"), game.clock], dict(action="updatePlot", parameters=dict(plotPointId="SQ001"))
    # Whatever stands beside the switch: a right shape would not help this draft.
    for wrong in (travel, travel[:1], [note, *travel], [*travel, note]):
        _, accepted, seen = game.play(wrong, game.making)
        assert accepted == game.making and seen == [game.making]
        assert game.told == [_NO_MODULE + "If the player means one of these, use its id. " + _IF_NOT]
    # The adventure is not over: today's words, and the shape is spoken of first.
    game.play(travel, [game.clock], over=False)
    assert game.told == [_NO_MODULE + _NOT_REACHED]
    game.play([note, *travel], [game.clock], over=False)
    assert game.told == ["Cross-module movement must appear once and first, followed only by its updateTime. Return corrected JSON."]
    # Installed and not joined to this world: it can be neither reached nor made.
    game.play([game.switch("The_Shut_Door"), game.clock], [game.clock])
    assert game.told[0].endswith(_NOT_REACHED) and "createNewModule" not in game.told[0]


def test_a_move_to_the_next_job_gets_one_second_try(last_day):
    game = last_day
    astray = [game.move("Saltmere"), game.clock]
    words = ("The previous structured response was rejected before anything was shown: 'Saltmere' is no place of this adventure. "
             "If the player means a place of this adventure, use its id. " + _IF_NOT)
    game.absent()
    assert game.play(astray, game.making)[1] == game.making
    assert game.told == [words] and game.rejected[0][0] == game.move("Saltmere")
    # Once: then the engine asks the player, as it does while an adventure runs.
    asked = game.play(astray, astray, seen=())
    assert game.told == [words] and asked[1] == [] and "Where exactly do you want to go?" in asked[0]["candidate"]
    same = lambda **how: game.play(astray, seen=(), **how)[0]["candidate"] == asked[0]["candidate"] and not game.told  # noqa: E731
    assert same(over=False)
    # Another adventure of this game, joined or not, a broken place and no place at all: the engine's question.
    for place, code in [("The Glass Orchard", "destination_absent"), ("the glass orchard", "destination_absent"),
                        ("The_Shut_Door", "destination_absent"), ("GO07", "destination_absent"),
                        ("Cider Press", "destination_absent"),
                        ("Saltmere", "destination_invalid"), (None, "destination_absent")]:
        game.absent(place, code)
        assert same()
    game.absent()
    # Once the Orchard is played, its places stand in the live files.
    game.orchard.rename(game.orchard.with_name("GO001.json"))
    game.absent("GO07")
    assert same()
    game.absent()
    assert game.play(astray, game.making)[1] == game.making and game.told == [words]
    # A file of it is broken, or all are gone: nobody can say that Saltmere is not there.
    game.orchard.with_name("GO002.json").write_text("{")
    assert same()
    game.orchard.with_name("GO002.json").unlink()
    game.orchard.with_name("GO001.json").unlink()
    assert same()
    for unread in ("{", "[]"):
        game.books.write_text(unread)
        assert same()


def test_the_second_try_never_costs_the_player_the_turn(last_day):
    game = last_day
    astray = [game.move("Saltmere"), game.clock]
    game.absent()
    last = game.main._DM_REVIEW_REJECTION_LIMIT - 1
    asked = game.play(*[[game.clock]] * last, astray, seen=[False] * last)[0]
    assert asked["status"] == "accepted" and "Where exactly do you want to go?" in asked["candidate"]
    assert game.play(*[[game.clock]] * (last - 1), astray, game.making, seen=[False] * (last - 1) + [True])[1] == game.making


def test_while_the_next_adventure_is_being_made_no_other_is_asked_for(last_day, monkeypatch):
    from utils import build_job
    game = last_day
    monkeypatch.setattr(build_job, "open_build_id", lambda: "b1")
    game.play([game.switch("Saltmere"), game.clock], [game.clock])
    assert game.told == [_NO_MODULE + _NOT_REACHED]
    game.absent()
    assert game.play([game.move("Saltmere"), game.clock], seen=())[1] == [] and not game.told


def test_a_world_that_builds_nothing_in_play_keeps_the_words(last_day, monkeypatch):
    from utils import provider_gateway
    game = last_day
    monkeypatch.setattr(provider_gateway, "in_play_builds_allowed", lambda: False)
    game.play([game.switch("Saltmere"), game.clock], [game.clock])
    assert game.told == [_NO_MODULE + _NOT_REACHED]
    game.absent()
    assert game.play([game.move("Saltmere"), game.clock], seen=())[1] == [] and not game.told


@pytest.fixture
def smithy(reviewed, monkeypatch):
    """The first of three cold forges, in an adventure nobody ships: Brunna and Odrik stand here, Hild at the second."""
    from core.npc import party_guardian
    from core.nql import occupants
    game = reviewed
    module, place = "The_Three_Cold_Forges", "loc:The_Three_Cold_Forges/%s"
    game.party.update(module=module, partyNPCs=[], lastMoveEscorts=None,
                      worldConditions=dict(currentLocationId="KD01", currentAreaId="KD001"))
    game.ident = lambda who, at="KD01": "occ:%s/%s/%s" % (module, at, who.lower())
    person = lambda who, at, **more: dict(dict(id=game.ident(who, at), name=who, kind="person", count=1, location=place % at), **more)
    game.world = dict(occupants=[person("Brunna", "KD01"), person("Odrik", "KD01"), person("Hild", "KD02"),
                                 person("Anvil hound", "KD01", kind="monster")])
    game.recorded = lambda *a, **kw: game.world
    monkeypatch.setattr(occupants, "party_world", lambda *a, **kw: game.recorded(*a, **kw))
    game.guardian = party_guardian.review_party_membership
    monkeypatch.setattr(party_guardian, "review_party_membership", lambda *a, **kw: (True, ""))
    game.join = lambda who, at="KD01", **more: dict(action="updatePartyNPCs", parameters=dict(dict(
        operation="add", occupantId=game.ident(who, at), npc=dict(name=who, **{"class": "Smith"})), **more))
    return game


def test_who_joins_joins_on_a_turn_without_a_trip(smithy):
    """Seat 37: "I take the trail to Trader's Rest, and may Kira come along?" She said yes, the party had not left yet,
    and the reviewer demanded the trip; she was lost. Here: "On to the second forge. Brunna, come with me." """
    from utils.capture.live_provider_call import LiveTurnScope
    game, join = smithy, smithy.join
    for draft in ([join("Brunna")], [join("Brunna"), join("Odrik")]):
        result, accepted, seen = game.run(LiveTurnScope(), [draft], [False], "travel")
        assert result["status"] == "accepted" and accepted == draft and seen == [draft]
    # Every other refusal of the same draft stands.
    again = [[join("Brunna")], [join("Brunna")]]
    for category in ("order", "action_order", "party", "missing_action", "other", None):
        assert len(game.run(LiveTurnScope(), again, [False, True], category)[2]) == 2
    assert len(game.run(None, again, [False, True], "travel", player_turn=False)[2]) == 2
    # So does one beside an action that the reviewer has to judge.
    check = dict(action="rollCheck", parameters=dict(characterName="Pip", stat="skill:persuasion", dc=12, reason="asking"))
    assert game.run(LiveTurnScope(), [[join("Brunna"), check], [join("Brunna")]], [False, True], "travel")[2][1] == [join("Brunna")]


def test_the_guardian_never_gets_the_rulebook(smithy, monkeypatch, tmp_path):
    """After a turn with an item or a move the history is read from disk again, and no message is the object it was."""
    import json
    import shutil
    from types import SimpleNamespace
    import main
    import model_config
    from core.npc import party_guardian
    from utils.capture import multi_model_capture
    from utils.capture.live_provider_call import LiveTurnScope
    from utils.prompt_blocks import load_prompt
    for name in ("system_prompt.txt", "validation/party_guardian_prompt.txt"):
        Path("prompts", name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(Path(__file__).resolve().parents[1] / "prompts" / name, Path("prompts", name))
    packets = []

    def answer(*args, messages, **kw):
        packets.append(json.loads(messages[1]["content"]))
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"valid": true}'))])

    monkeypatch.setattr(party_guardian, "review_party_membership", smithy.guardian)
    monkeypatch.setattr(multi_model_capture, "capture_and_fanout", answer)
    rulebook = load_prompt("prompts/system_prompt.txt")
    # All else stays, also a player who types the rulebook's first words.
    told = [dict(role="system", content="WORLD STATE CONTEXT: three forges, all cold."), dict(role="user", content=rulebook[:80]),
            dict(role="assistant", content="Brunna looks up from her anvil.")]
    whole, saved = main.ensure_main_system_prompt(told, rulebook), tmp_path / "history.json"
    saved.write_text(json.dumps(whole))
    loaded = main._reload_conversation_history_if_safe(whole, str(saved))
    twice = [told[0], whole[0], *told[1:], loaded[0]]  # nor two of them, wherever they stand
    # Gemini gets the history as it is.
    for provider, history in (("openai", whole), ("openai", loaded), ("openai", told), ("openai", twice), ("lmstudio", loaded),
                              ("claude", loaded), ("gemini", loaded)):
        monkeypatch.setattr(model_config, "get_provider", lambda provider=provider: provider)
        kept = json.loads(json.dumps(history))
        assert smithy.run(LiveTurnScope(), [[smithy.join("Brunna")]], [True], history=history)[1] == [smithy.join("Brunna")]
        assert packets.pop()["accepted_history"] == (kept if provider == "gemini" else told) and not packets
        assert history == kept  # the game's own is untouched


@pytest.mark.parametrize("case", ["a check", "the clock", "a quest", "an item", "nothing", "somebody leaves", "not here",
                                  "nobody we know", "a creature", "gone", "new", "twice", "no record", "a broken record"])
def test_the_demand_for_the_trip_stands_beside_anything_else(smithy, case):
    import json
    import main
    from core.combat.invocation import InvocationSupersededError
    game, join = smithy, smithy.join
    other = lambda kind, **parameters: dict(action=kind, parameters=parameters)
    draft = {
        "a check": [join("Brunna"), other("rollCheck", stat="skill:persuasion", dc=12)],
        "the clock": [join("Brunna"), other("updateTime", timeEstimate=5)],
        "a quest": [join("Brunna"), other("updatePlot", plotPointId="SQ001", newStatus="completed")],
        "an item": [join("Brunna"), other("acquireItem", characterName="Tamsin", itemName="Torch")],
        "nothing": [], "somebody leaves": [join("Brunna", operation="remove")], "not here": [join("Hild", "KD02")],
        "nobody we know": [join("Ketil")], "a creature": [join("Anvil hound")], "new": [join("Ketil", occupantId="new")],
        "twice": [join("Brunna"), join("Brunna")],
    }.get(case, [join("Brunna")])
    if case == "gone":
        game.world["occupants"][0]["count"] = 0
    if case == "no record":
        game.world = None
    if case == "a broken record":
        game.recorded = Mock(side_effect=ValueError("record"))
    assert main._joins_and_stays(json.loads(json.dumps(draft)), game.party, {}) is False
    game.recorded = Mock(side_effect=InvocationSupersededError("gone"))
    with pytest.raises(InvocationSupersededError):
        main._joins_and_stays([join("Brunna")], game.party, {})


def test_joining_and_moving_in_one_draft_is_what_it_was(smithy):
    """The player's own move keeps the move; a join before it is sent back; off the player's turn O1 cancels the move,
    the reviewer is told, and its refusal stands."""
    from utils.capture.live_provider_call import LiveTurnScope
    game, join, move, clock = smithy, smithy.join("Brunna"), smithy.move("KD02"), smithy.clock
    result, accepted, seen = game.run(LiveTurnScope(), [[move, clock, join]], [True])
    assert accepted == [move, clock] == seen[0] and result["movement"] == dict(droppedActionTypes=["updatePartyNPCs"])
    assert game.run(LiveTurnScope(), [[join, move, clock], [join]], [True])[2] == [[join]]
    seen = game.run(None, [[move, join], [join]], [False, True], "travel", player_turn=False)[2]
    assert seen == [[join], [join]]
    # A move to where the party stands is none.
    assert game.run(LiveTurnScope(), [[smithy.move("KD01"), join]], [False], "travel")[1] == [join]


def test_the_trip_that_cannot_be_read_leaves_the_draft_as_it_was(reviewed, monkeypatch):
    from core.combat.invocation import InvocationSupersededError
    from core.nql import occupants
    from utils.capture.live_provider_call import LiveTurnScope
    game = reviewed
    draft = [game.move("TW01"), game.clock]
    monkeypatch.setattr(occupants, "present_people", Mock(side_effect=ValueError("record")))
    assert game.run(LiveTurnScope(), [draft], [True])[1] == draft
    monkeypatch.setattr(occupants, "present_people", Mock(side_effect=InvocationSupersededError("gone")))
    with pytest.raises(InvocationSupersededError):
        game.run(LiveTurnScope(), [draft], [True])


def test_a_move_to_where_the_party_stands_goes_on_along_the_trip(reviewed, monkeypatch):
    import main
    from utils.capture.live_provider_call import LiveTurnScope
    game = reviewed
    move, escort, clock = game.move, game.escort, game.clock
    people = [escort("gareth", "RO01"), escort("kael", "RO01")]
    # To the goal that the draft names, with whom it meant to bring here.
    result, accepted, _ = game.run(LiveTurnScope(), [[move("TW02", "RO01"), clock]], [True])
    assert accepted == [move("RO01"), clock, *people] and result["approved_transition_plan"].named_stop is False
    onward = game.handler.next_stop_of_trip([move("TW02", "NC01"), escort("elen", "TW02"), escort("kael", "RO03"), clock], game.party)
    assert onward == [move("NC01"), escort("elen", "NC01"), escort("kael", "RO03"), clock]
    # Such a draft is a move like any other: a quest note that only repeats the record goes. With anything a move
    # cannot carry it is something done here, as before.
    monkeypatch.setattr(main.quest_record, "repeats_status", lambda *a: True)
    note, thing = (dict(action=kind, parameters={}) for kind in ("updatePlot", "setOccupantAttitude"))
    assert game.run(LiveTurnScope(), [[move("TW02", "RO01"), clock, note]], [True])[1] == accepted
    assert game.run(LiveTurnScope(), [[move("TW02", "RO01"), clock, thing]], [True])[1] == [clock, thing]
    # "I stay here and search the wagons": the trip under way alone never makes a move of it.
    for stays in (move("TW02"), move("TW02", "TW02")):
        assert game.handler.next_stop_of_trip([stays, clock], game.party) is None
        assert game.run(LiveTurnScope(), [[stays, clock]], [True])[1] == [clock]
    # The engine stops the party on the way.
    game.routes["RO01"] = "RO06"
    game.people.clear()
    assert game.run(LiveTurnScope(), [[move("TW02", "RO01"), clock]], [True])[1] == [move("RO06", "RO01"), clock]
    # Once the reviewer has refused that, the same draft is what it always was: no move.
    assert game.run(LiveTurnScope(), [[move("TW02", "RO01"), clock]] * 2, [False, True])[1] == [clock]
    # No stop on the way: no move either.
    for stop in ("", "TW02"):
        game.routes["RO01"] = stop
        assert game.run(LiveTurnScope(), [[move("TW02", "RO01"), clock]], [True])[1] == [clock]


def _seen(game, *drafts):
    """These moves as engine_stop_of_move leaves them, each as (stop, toward, whom it takes along)."""
    out = []
    for draft in drafts:
        staged = game.handler.engine_stop_of_move(draft, game.party, game.snapshot)
        assert [row["action"] for row in staged] == [row["action"] for row in draft]
        out.append((staged[0]["parameters"]["newLocation"], staged[0]["parameters"].get("toward"),
                    [row["parameters"]["occupantId"] for row in staged if row["action"] == "moveOccupant"
                     and row["parameters"]["locationId"] == staged[0]["parameters"]["newLocation"]]))
    return out


def test_the_engine_finds_the_stop_for_the_place_a_draft_names(under_way):
    import copy
    game = under_way
    move, escort, clock = game.move, game.escort, game.clock
    far = [move("NC05"), escort("elen", "NC05"), clock]
    before = copy.deepcopy(far)
    # The Stronghold comes first on the way to the Nexus; a hop beyond it that leads there is no better.
    assert _seen(game, far, [move("NC02", "NC05")], [move("NC05", "NC05")]) == [
        ("TW05", "NC05", ["occ:elen"]), ("TW05", "NC05", []), ("TW05", "NC05", [])] and far == before
    # What the engine already lets the party do is the very same draft, and so is what it cannot answer.
    for plain in ([move("TW05"), clock], [move("TW05", "NC05")], [move("TW05", "TW05")], [move("TW02", "NC05")], [move("XX")],
                  [move(None)], [move("XX", "NC05")]):
        assert game.handler.engine_stop_of_move(plain, game.party, game.snapshot) is plain
    # A quest note may tell of the place named: the route check answers that draft.
    noted = [move("NC05"), _NOTE]
    assert game.handler.engine_stop_of_move(noted, game.party, game.snapshot) is noted


def test_a_stop_beside_the_way_stays_as_the_storyteller_wrote_it(under_way):
    """Seat 40: "first go to the East Tower and fix its bell, then we head out to the ambush site". The engine put its own
    stop in the place of the East Tower, and the turn was lost. Only the reviewer can tell that from a wrong guess."""
    game = under_way
    move, escort = game.move, game.escort
    assert _seen(game, [move("TW05", "RO01"), escort("gareth", "TW05")], [move("TW05", "TW03")]) == [
        ("TW05", "RO01", ["occ:gareth"]), ("TW05", "TW03", [])]
    # The engine stops the party on the way to that stop: this turn it is on its way there.
    assert _seen(game, [move("NC02", "RO01"), escort("gareth", "NC02")]) == [("TW05", "NC02", ["occ:gareth"])]
    # No place, no place the party can go to, and where it stands: the trip ends at the place the draft names.
    assert _seen(game, [move("TW05", "the mill")], [move("TW05", 7)], [move("TW05", "TW02")]) == [("TW05", "TW05", [])] * 3
    # Older history and saves may hold any `toward`: it is read, and it never sends a draft back.
    for old in ("RO01", "XX", "", None, 7):
        moved = game.handler.carry_trip_into_draft(game.handler.engine_stop_of_move(
            [dict(action="transitionLocation", parameters=dict(newLocation="TW05", toward=old))], game.party, game.snapshot),
            game.party, game.snapshot)
        assert game.handler.pre_validate_transition(
            moved[0]["parameters"], game.party, [], None, None, return_plan=True, engine_only=True, own_stop=True).approved


@pytest.mark.parametrize("said,time", [(40, 40), (3, 25)])
def test_a_journey_to_another_module_keeps_its_longer_time_in_the_review(reviewed, monkeypatch, said, time):
    """Between two modules the engine's time is the least; only inside one it is the only one."""
    import main
    from core.nql import travel
    from utils.capture.live_provider_call import LiveTurnScope
    game = reviewed
    facts = dict(party_now_module="The_Thornwood_Watch", party_now_location_id="TW02", destination_location_id="A01")
    monkeypatch.setattr(game.handler, "resolve_cross_module_target_projection", lambda *a, **kw: {})
    monkeypatch.setattr(main, "_module_switch_facts", lambda *a: dict(facts))
    monkeypatch.setattr(travel, "crossing", lambda *a: dict(minutes=25, join="j", clock_action=None))
    draft = [dict(action="updatePartyTracker", parameters=dict(module="Keep_of_Doom")),
             dict(action="updateTime", parameters=dict(timeEstimate=said))]
    _, accepted, seen = game.run(LiveTurnScope(), [draft], [True])
    assert seen == [accepted] == [[draft[0], dict(action="updateTime", parameters=dict(timeEstimate=time))]]


def test_first_there_then_on_a_whole_round(reviewed, shipped_ways, monkeypatch):
    """The first draft is shown as written with one note; refused as a wrong guess, the next one goes the engine's way.
    The next turn goes on to the goal."""
    from utils.capture.live_provider_call import LiveTurnScope
    game = reviewed
    move, escort, clock = game.move, game.escort, game.clock
    monkeypatch.setattr(game.handler, "pre_validate_transition", game.engine_check)
    along = lambda place: [escort("gareth", place), escort("kael", place)]
    result, accepted, seen = game.run(LiveTurnScope(), [[move("TW05", "RO01"), clock]], [True])
    assert accepted == seen[0] and accepted[0] == move("TW05", "RO01") and accepted[2:] == along("TW05")
    assert game.stop_notes == [
        "Engine note for this review. Bandit Stronghold does not lie on the way to Rangers' Command Post, the place in "
        "`toward`: the way there leads to North Tower Overlook first. The game can go to Bandit Stronghold now and keep "
        "Rangers' Command Post as the goal of the trip. This is right when the player's line asks for Bandit Stronghold "
        "first, or for the way by Bandit Stronghold: then the move is complete as it stands. When the player's line only "
        "asks for Rangers' Command Post, the stop is a wrong guess: reject the draft and name North Tower Overlook as the stop."]
    plan = result["approved_transition_plan"]
    assert (plan.destination_location_id, plan.goal_location_id, plan.goal_location_name) == ("TW05", "RO01", "Rangers' Command Post")
    assert "on_shortest_path_to_goal" not in game.facts[0] and game.facts[0]["goal_location_id"] == "RO01"
    # Nothing carries the party on past the place it asked for.
    assert plan.named_stop and game.handler.carry_on_past_known_stop(plan, accepted, game.party) == (plan, accepted)
    # The storyteller had guessed: its next draft lies on the way, so there is no note on it.
    game.stop_notes.clear()
    drafts = [[move("TW05", "RO01"), clock], [move("RO06", "RO01"), clock, *along("RO06")]]
    result, accepted, seen = game.run(LiveTurnScope(), drafts, [False, True], "travel")
    assert accepted[0] == move("RO06", "RO01") and [bool(note) for note in game.stop_notes] == [True, False]
    assert result["approved_transition_plan"].leads_first == ""
    # The next turn, at the first place: "We go on." names nothing, and the goal is still the goal.
    _after(shipped_ways, "TW05", _TO_GATE)
    game.party["worldConditions"].update(currentLocationId="TW05", currentLocation="Bandit Stronghold")
    game.record.update(locationId="TW05", goal=plan.goal_location_id)
    game.stop_notes.clear()
    _, accepted, _ = game.run(LiveTurnScope(), [[move("TW02"), clock]], [True])
    assert accepted[0] == move("TW02", "RO01") and game.stop_notes == [None]


def test_the_goal_of_a_trip_is_not_filled_in_beyond_a_stop_beside_the_way(under_way):
    """The player turns off to another place: that ends the trip, unless the storyteller says that it goes on."""
    assert under_way.fill(under_way.move("TW05"))[0] == under_way.move("TW05")


@pytest.fixture
def forge_vale(tmp_path):
    """The folder of an adventure nobody ships: a hall, an old well house and a first smithy beside it, the third
    smithy behind the crossroads."""
    import json
    folder = tmp_path / "written" / "The_Three_Cold_Forges"
    (folder / "areas").mkdir(parents=True)
    rooms = [("KH01", "Gather Hall", ["KW01", "KS01", "KX01"]), ("KW01", "Old Well House", ["KH01"]),
             ("KS01", "Ashhand Smithy", ["KH01"]), ("KX01", "Snowy Crossroads", ["KH01", "KS03"]),
             ("KS03", "Stonebrow Smithy", ["KX01"])]
    (folder / "areas/KV001_BU.json").write_text(json.dumps(dict(
        areaId="KV001", areaName="Forge Vale", recommendedLevel=1, locations=[
            dict(locationId=key, name=name, type="place", description="", connectivity=ways, areaConnectivity=[],
                 areaConnectivityId=[], doors=[], monsters=[], npcs=[]) for key, name, ways in rooms])))
    (folder / "module_plot_BU.json").write_text(json.dumps(dict(plotPoints=[])))
    (folder / "module_declaration.json").write_text("{}")
    return folder


@pytest.mark.parametrize("goal,first", [("KS03", "Snowy Crossroads"), ("KS01", "Ashhand Smithy")])
def test_first_the_well_house_then_a_smithy(reviewed, shipped_ways, forge_vale, monkeypatch, goal, first):
    from utils.capture.live_provider_call import LiveTurnScope
    from utils.path_encounter_analyzer import build_active_module_snapshot
    game = reviewed
    monkeypatch.setattr(game.handler, "pre_validate_transition", game.engine_check)
    shipped_ways.load("The_Three_Cold_Forges", forge_vale)
    _after(shipped_ways, "KH01", [(place, "KH01") for place in ("KW01", "KS01", "KX01")])
    game.snapshot = build_active_module_snapshot("The_Three_Cold_Forges", roster=False)
    game.party.update(module="The_Three_Cold_Forges", partyNPCs=[], lastMoveEscorts=None, worldConditions=dict(
        currentLocationId="KH01", currentLocation="Gather Hall", currentAreaId="KV001", currentArea="Forge Vale"))
    draft = [game.move("KW01", goal), game.clock]
    result, accepted, seen = game.run(LiveTurnScope(), [draft], [True])
    assert accepted == seen[0] and accepted[0] == draft[0] and result["approved_transition_plan"].goal_location_id == goal
    note = game.stop_notes[0]
    assert "Old Well House does not lie on the way to" in note and note.endswith(
        "reject the draft and name %s as the stop." % first)


@pytest.mark.parametrize("closed,stop", [(["road:C01:C08"], "B07"), ([], "C08")])
def test_the_engine_own_stop_is_always_on_the_way(shipped_ways, monkeypatch, closed, stop):
    """Seat 36 at the Outer Courtyard: the fewest steps to the Secret Forest Path lead through a passage nobody has
    found. The game named the Keeper's Cottage as the stop and then refused that very move."""
    import json
    from core.ai import action_handler as handler
    from core.nql import travel
    from utils.path_encounter_analyzer import build_active_module_snapshot

    game = shipped_ways
    game.load("Keep_of_Doom")
    _after(game, "C01", [("B07", "C01")])
    party = json.loads(Path("party_tracker.json").read_text())
    party["worldConditions"].update(currentLocation="Outer Courtyard", currentArea="Keep")
    route = travel.engine_route
    halt = lambda module, origin, destination, path, **kw: (
        dict(verdict="approved", stops=1, ticks=60, minutes=1) if destination == stop else
        dict(verdict="halt", stop=stop, hostiles=[]) if destination == "B08" else route(module, origin, destination, path, **kw))
    monkeypatch.setattr(travel, "engine_route", halt)
    snapshot = build_active_module_snapshot("Keep_of_Doom", roster=False)
    ask = lambda **q: handler.pre_validate_transition(q, party, [], None, None, return_plan=True, engine_only=True, module_snapshot=snapshot)
    far = ask(newLocation="B08")
    assert (far.reason_code, far.intermediate_destination_id) == ("intermediate_stop", stop)
    there = ask(newLocation=stop, toward="B08")
    assert there.approved and there.plan.goal_location_id == "B08"
    draft = [dict(action="transitionLocation", parameters=dict(newLocation="B08"))]
    assert handler.engine_stop_of_move(draft, party, snapshot)[0]["parameters"] == dict(newLocation=stop, toward="B08")
    # Any other place that does not lead there still does not.
    assert ask(newLocation="C02", toward="B08").reason_code == "not_toward_goal"
    # Shown as written, only that other place gets the reviewer's note: it names the engine's own stop.
    shown = lambda place: handler.pre_validate_transition(
        dict(newLocation=place, toward="B08"), party, [], None, None, return_plan=True, module_snapshot=snapshot, own_stop=True).plan
    assert shown(stop).leads_first == "" and not shown(stop).named_stop
    assert shown("C02").leads_first == snapshot["nodes"][stop]["location_name"] and shown("C02").named_stop


def test_a_trip_in_an_adventure_nobody_wrote_yet(shipped_ways, tmp_path, monkeypatch):
    """The rule reads ids and typed fields only: a made-up module, one line of four places, one keeper at a post."""
    import json
    from types import SimpleNamespace
    from core.ai import action_handler as handler
    from core.nql import occupants
    from utils.path_encounter_analyzer import build_active_module_snapshot

    module, source = "The_Salt_Road", tmp_path / "written"
    (source / "areas").mkdir(parents=True)
    names = dict(SR01="Pan House", SR02="Causeway", SR03="Toll Gate", SR04="Lamp Tower")
    keys, people = list(names), dict(SR01=["Maren the Salter"], SR03=["Keeper Odo"])
    ways = {key: [keys[n] for n in (at - 1, at + 1) if 0 <= n < 4] for at, key in enumerate(keys)}
    rooms = [dict(locationId=key, name=name, type="road", description=name, connectivity=ways[key], areaConnectivity=[],
                  areaConnectivityId=[], monsters=[], npcs=[dict(name=who, disposition="friendly") for who in people.get(key, [])],
                  coordinates="X%dY1" % at) for at, (key, name) in enumerate(names.items(), 1)]
    (source / "areas" / "SR001_BU.json").write_text(json.dumps(dict(
        areaId="SR001", areaName="Salt Road", areaType="wilderness", locations=rooms, map=dict(
            mapId="M", mapName="Salt Road", totalRooms=4, rooms=[
                dict(id=room["locationId"], type="road", connections=room["connectivity"], coordinates=room["coordinates"],
                     name=room["name"]) for room in rooms]))))
    (source / "module_plot_BU.json").write_text(json.dumps(dict(plotTitle="Salt", mainObjective="Light the lamp.", plotPoints=[])))
    declared = [dict(name=who, home=key, appearances=[key], aliases=[], identity="same_mobile_person",
                     **(dict(recruitable=False) if key == "SR03" else {})) for key, row in people.items() for who in row]
    (source / "module_declaration.json").write_text(json.dumps(dict(
        format="neq-module-declaration", version=1, module=module, beings=declared)))
    shipped_ways.load(module, source)
    maren, odo = "occ:%s/SR01/maren_the_salter" % module, "occ:%s/SR03/keeper_odo" % module
    here = [dict(id=maren, name="Maren the Salter", kind="person", attitude="friendly"),
            dict(id=odo, name="Keeper Odo", kind="person", attitude="friendly")]
    monkeypatch.setattr(occupants, "present_people", lambda party, **kw: here)

    def go(at, moves, came, place, **more):
        _after(shipped_ways, at, moves)
        party = dict(json.loads(Path("party_tracker.json").read_text()), partyNPCs=[],
                     lastMoveEscorts=dict(module=module, locationId=at, occupantIds=came))
        party["worldConditions"].update(currentLocation=names[at], currentArea="Salt Road")
        game = SimpleNamespace(party=party, snapshot=build_active_module_snapshot(module, roster=False))
        draft = [dict(action="transitionLocation", parameters=dict(newLocation=place, **more))]
        staged = handler.engine_stop_of_move(draft, game.party, game.snapshot)
        world = dict(occupants=[dict(who, count=1, location="loc:%s/%s" % (module, at)) for who in here])
        return handler.carry_trip_into_draft(staged, game.party, game.snapshot), handler.last_move_escort_sentence(party, world)

    def moved(stop, goal, *who):
        return [dict(action="transitionLocation", parameters=dict(newLocation=stop, **(dict(toward=goal) if goal else {})))] + [
            dict(action="moveOccupant", parameters=dict(occupantId=one, locationId=stop)) for one in who]

    line = " With you since your last move, not party members: "
    # Far away: the engine's first stop, the goal, and Maren, who came along to the Causeway without a trip under way.
    assert go("SR02", [("SR01", "SR02")], [maren], "SR04") == (moved("SR03", "SR04", maren), line + "%s (Maren the Salter)." % maren)
    assert occupants.own_posts() == {odo: "loc:%s/SR03" % module}
    # At the Toll Gate the keeper is home and stays; from anywhere else they come along like everybody.
    walked = [("SR01", "SR02"), ("SR02", "SR03")]
    assert go("SR03", walked, [maren, odo], "SR04") == (moved("SR04", None, maren), line + "%s (Maren the Salter)." % maren)
    assert go("SR03", walked, [odo], "SR04") == (moved("SR04", None), "")
    assert go("SR02", [*walked, ("SR03", "SR02")], [odo], "SR01") == (moved("SR01", None, odo), line + "%s (Keeper Odo)." % odo)


@pytest.mark.parametrize("here,moves,place,came,named,along", [
    # Screen 240, "Ask the Hart to lead us to the Nexus by its hidden way.": the draft took only the Hart.
    ("NC03", _TO_HOLLOW, "NC05", ["thane", "hart"], ["hart"], ["hart", "thane"]),
    # Screen 249, "Go to the Blighted Thornbriar Grove to look for easier fights.": it took nobody.
    ("NC05", [*_TO_HOLLOW, ("NC03", "NC05")], "NC02", ["hart"], [], ["hart"]),
])
def test_nobody_is_forgotten_on_a_move_without_a_goal_beyond_it(under_way, shipped_ways, here, moves, place, came, named, along):
    """Seat 37, #1072 and #1099: both were listed as "with you since your last move" and stayed behind without a word."""
    game = under_way
    _after(shipped_ways, here, [*_TO_GATE, *moves])
    game.people = {who: dict(id="occ:" + who, name=who.title(), kind="person", attitude="friendly") for who in ("thane", "hart")}
    game.party["worldConditions"]["currentLocationId"] = here
    game.party["lastMoveEscorts"] = dict(module="The_Thornwood_Watch", locationId=here, occupantIds=["occ:" + who for who in came])
    draft = [game.move(place), game.clock, *(game.escort(who, place) for who in named)]
    filled = game.fill(*draft, named={"occ:" + who for who in named})
    assert filled == [game.move(place), game.clock, *(game.escort(who, place) for who in along)]


def test_who_is_left_behind_stays_behind_on_the_next_move(under_way):
    """The record names only who came along on the last move, so nobody left at a place is fetched from there later."""
    import json
    game = under_way
    move, escort, handler = game.move, game.escort, game.handler
    # "Gareth, you wait here": an entry that leaves somebody where they stand says so and is done with it.
    stays = game.draft(move("TW01"), escort("gareth", "TW02"), game.clock)
    left = game.fill(*json.loads(stays)["actions"], named=handler.named_occupants(stays))
    assert left == [move("TW01", "RO01"), game.clock, escort("kael", "TW01")]
    receipt = dict(escort=True, status="committed", occupant_id="occ:kael")
    Path("party_tracker.json").write_text(json.dumps(game.party))
    handler._record_last_move_escorts(dict(
        module_name="The_Thornwood_Watch", destination_location_id="TW01",
        deferred_actions=dict(actions=[dict(family="moveOccupant", receipt=receipt)])))
    game.party = json.loads(Path("party_tracker.json").read_text())
    assert game.party["lastMoveEscorts"]["occupantIds"] == ["occ:kael"]
    game.party["worldConditions"]["currentLocationId"] = "TW01"
    # Gareth is present in this list, and still nobody who came along on the last move.
    assert game.fill(move("TW02")) == [move("TW02"), escort("kael", "TW02")]
    # Somebody who is not here is not told to stay: that entry is left for the order check.
    absent = [move("TW02"), escort("sila", "TW01"), escort("kael", "TW02")]
    assert game.handler.carry_trip_into_draft(absent, game.party, game.snapshot, named={"occ:kael"}) is absent


def test_posts_that_cannot_be_read_keep_nobody_home(under_way, monkeypatch):
    from core.nql import occupants
    game = under_way
    monkeypatch.setattr(occupants, "own_posts", Mock(side_effect=OSError("gone")))
    assert game.fill(game.move("TW01"))[1:] == [game.escort("gareth", "TW01"), game.escort("kael", "TW01")]
    monkeypatch.setattr(occupants, "own_posts", lambda: {"occ:gareth": "loc:The_Thornwood_Watch/TW02", "occ:kael": "loc:The_Thornwood_Watch/RO01"})
    assert game.fill(game.move("TW01"))[1:] == [game.escort("kael", "TW01")]


@pytest.mark.parametrize("shown", ["nothing", "damage from a check", "something settled first"])
def test_words_shown_before_the_move_are_sent_back_with_a_wrong_stop(reviewed, monkeypatch, shown):
    """The player reads such a draft as it is; every other draft is held back and the arrival is told after the move."""
    from core.managers import check_damage
    from core.nql import event_xp
    from utils.capture.live_provider_call import LiveTurnScope
    game = reviewed
    move, clock = game.move, game.clock
    game.people.clear()
    game.routes["RO01"] = "TW01"
    peace, first = dict(action="setOccupantAttitude", parameters={}), []
    if shown == "damage from a check":
        # The storyteller has read of the damage, the reviewer not yet.
        monkeypatch.setattr(check_damage, "live_packet", lambda: {"rows": [{"checkId": "check-1"}], "T067": True})
    elif shown == "something settled first":
        first = [peace]
        monkeypatch.setattr(event_xp, "settled_before_travel", lambda actions, origin: int(actions[0] == peace))
    drafts = [[*first, move("RO01"), clock]] + [[*first, move("TW01", "RO01"), clock]] * (shown != "nothing")
    _, accepted, seen = game.run(LiveTurnScope(), drafts, [True], player_turn=shown != "something settled first")
    assert accepted == [*first, move("TW01", "RO01"), clock] and seen == [accepted]


@pytest.mark.parametrize("case", ["a plain move", "damage from a check", "something settled first", "not the player's turn", "no move"])
def test_the_reviewer_is_told_when_nobody_reads_the_words_of_a_move(reviewed, monkeypatch, case):
    """T013, T063 and T064 tell a plain move; the words of every other draft are shown, so they are judged."""
    import main
    from core.managers import check_damage
    from core.nql import event_xp
    from utils.capture.live_provider_call import LiveTurnScope
    game = reviewed
    game.people.clear()
    peace = dict(action="setOccupantAttitude", parameters={})
    draft = [game.move("TW01", "RO01"), game.clock]
    if case == "damage from a check":
        # The storyteller has read of the damage, the reviewer not yet.
        monkeypatch.setattr(check_damage, "live_packet", lambda: {"rows": [{"checkId": "check-1"}], "T067": True})
    elif case == "something settled first":
        draft = [peace, *draft]
        monkeypatch.setattr(event_xp, "settled_before_travel", lambda actions, origin: int(actions[0] == peace))
    elif case == "no move":
        draft = [game.clock]
    unread = case == "a plain move"
    scope = LiveTurnScope(languages_note="LR")
    result, accepted, _ = game.run(scope, [draft, draft], [False, True], player_turn=case != "not the player's turn")
    # Who can speak is only of use to a reviewer that reads what is said.
    mine = "LR" if case != "not the player's turn" else None
    assert game.lead_notes == [None if unread else mine, mine]
    # The same steps again after a refusal: the reviewer reads the draft's own words, and still no player does.
    assert accepted == draft and game.unread == [unread, False] and result["words_unread"] is unread
    if not unread:  # words that the player is shown are read each time, as before
        assert len(game.run(LiveTurnScope(), [draft] * 3, [False, False, True], player_turn=case != "not the player's turn")[2]) == 3
    context = main._dm_review_context(result, [], "We go on.", party_snapshot={}, campaign_end=False)
    assert context["words_unread"] is unread and context["candidate"] == result["candidate"]


def _saying(words, *actions):
    import json
    return json.dumps(dict(narration=words, actions=list(actions)))


@pytest.mark.parametrize("turn", ["companions", "somebody who cannot come"])
def test_the_same_move_again_is_read_with_its_own_words(reviewed, turn):
    """Two real turns that were lost: the reviewer asked five and four times for words that
    stood in the draft, and read "You set out." each time (seat 41, 762 to 772; kit 124, BIND-NEW-1)."""
    import json
    from utils.capture.live_provider_call import LiveTurnScope
    game = reviewed
    move, escort = game.move, game.escort
    clock = lambda minutes: dict(action="updateTime", parameters=dict(timeEstimate=minutes))  # noqa: E731
    if turn == "companions":
        del game.record["goal"]
        game.party["partyNPCs"] = [dict(name="Gareth", occupantId="occ:gareth"), dict(name="Kael", occupantId="occ:kael")]
        drafts = [_saying("You leave the trail behind.", move("TW05"), clock(12)),
                  _saying("You set off, with Gareth to your left and Kael to your right.", move("TW05"), clock(12))]
        steps = [move("TW05"), clock(5)]
    else:
        both = [escort("kael", "TW05"), escort("gareth", "TW05")]
        drafts = [_saying("Kael and Gareth lift Malarok between them.", move("TW05", "RO01"), clock(8), *both),
                  # The time is left out and the people stand the other way round: the same steps.
                  _saying("Malarok stays behind, bound. Kael and Gareth go with you.", move("TW05", "RO01"), *both[::-1])]
        steps = [move("TW05", "RO01"), clock(5), *both]
    result, accepted, seen = game.run(LiveTurnScope(), drafts, [False, True], category="travel")
    order = lambda rows: sorted(map(str, rows))  # noqa: E731
    assert [order(rows) for rows in seen] == [order(steps)] * 2 and order(accepted) == order(steps)
    assert game.read == ["You set out.", json.loads(drafts[1])["narration"]] and result["words_unread"] is True


def test_which_moves_count_as_the_same(reviewed):
    from utils.capture.live_provider_call import LiveTurnScope
    game = reviewed
    game.people.clear()
    goal = game.record.pop("goal")
    move, clock, line = game.move, game.clock, "You set out."
    record = lambda text: dict(action="updatePlot", parameters=dict(  # noqa: E731
        plotPointId="PP002", newStatus="completed", plotImpact=text))
    east, west = [move("TW05", "TW05"), clock], [move("TW01"), clock]
    turn = LiveTurnScope()
    # Another place is another move, and only the first review of a move reads the line.
    game.run(turn, [_saying("One.", *east), _saying("Two.", *west), _saying("Three.", *east), _saying("Four.", *west)],
             [False, False, False, True])
    assert game.read == [line, line, "Three.", "Four."]
    # Another review of the same turn still knows them; the next turn does not.
    game.read.clear()
    game.run(turn, [_saying("Five.", *east)], [True])
    game.run(LiveTurnScope(), [_saying("Six.", *east)], [True])
    game.run(None, [_saying("Seven.", *east), _saying("Eight.", *east)], [False, True])
    game.run(None, [_saying("Nine.", *east)], [True])
    assert game.read == ["Five.", line, line, "Eight.", line]
    # A move written as a change of the party's record is the same move.
    game.read.clear()
    tracker = dict(action="updatePartyTracker", parameters=dict(currentLocationId="TW01", currentLocation="Ambush Site"))
    seen = game.run(LiveTurnScope(), [_saying("By name.", *west), _saying("By the record.", tracker, clock)], [False, True])[2]
    assert seen == [west, west] and game.read == [line, "By the record."]
    # An accepted move is not remembered.
    game.read.clear()
    game.run(turn := LiveTurnScope(), [_saying("Ten.", *west)], [True])
    game.run(turn, [_saying("Eleven.", *west)], [True])
    assert game.read == [line, line] and not turn.refused_moves
    steps = game.main._move_steps
    assert steps([*west, record("One text.")]) == steps([record("Another text."), *west]) != steps(west)
    sheet = lambda who, text: [dict(action="updateCharacterInfo", parameters=dict(characterName=who, changes=text))]  # noqa: E731
    assert steps(sheet("Pip", "One text.")) == steps(sheet("Pip", "Another text.")) != steps(sheet("Kira", "One text."))
    assert steps([dict(action="updateTime")]) == steps([dict(action="updateTime", parameters=None)])
    # The steps are those the reviewer read: with a goal that the engine put in only once, it is another move.
    game.record["goal"], turn = goal, LiveTurnScope()
    game.read.clear()
    seen = game.run(turn, [_saying(words, *west) for words in ("Twelve.", "Thirteen.", "Fourteen.")], [False, False, True])[2]
    assert [rows[0] for rows in seen] == [move("TW01", goal), move("TW01"), move("TW01")] and game.read == [line, line, "Fourteen."]


def test_a_draft_the_reviewer_has_read_word_for_word_goes_back_without_a_review(reviewed, monkeypatch):
    """It counts as a try, and the storyteller gets the reason that was given before."""
    from dataclasses import replace
    from utils.capture.live_provider_call import LiveTurnScope
    game = reviewed
    game.people.clear()
    del game.record["goal"]
    rows, asked = [game.move("TW05"), game.clock], []
    game.reads = lambda history, latest, feedback, *a, **kw: asked.append(
        [row["reason"] for row in feedback]) or list(history)
    same, other = _saying("You go east.", *rows), _saying("You go east at last.", *rows)
    # Read as the line, read as it is, not read, and the new words are read again.
    result, _, seen = game.run(LiveTurnScope(), [same, same, same, other], [False, False, True], category="travel")
    assert result["status"] == "accepted" and len(seen) == 3
    assert game.read == ["You set out.", "You go east.", "You go east at last."]
    assert [len(reasons) for reasons in asked] == [0, 1, 2, 3] and len(set(asked[-1])) == 1
    # Nor does it read its line twice when that is all the draft says.
    game.read.clear()
    game.run(LiveTurnScope(), [_saying("You set out.", *rows)] * 2 + [other], [False, True], category="travel")
    assert game.read == ["You set out.", "You go east at last."]
    # The same draft beside other travel facts, or another note of the engine, is another text.
    check, times = game.handler.pre_validate_transition, iter(range(9))
    with monkeypatch.context() as patch:
        patch.setattr(game.handler, "pre_validate_transition", lambda *a, **kw: replace(check(*a, **kw), facts=dict(tide=next(times))))
        assert len(game.run(LiveTurnScope(), [same] * 3, [False, False, True])[2]) == 3
    with monkeypatch.context() as patch:
        patch.setattr(game.main, "_beside_the_way", lambda *a: "Note %d" % next(times))
        assert len(game.run(LiveTurnScope(), [same] * 3, [False, False, True])[2]) == 3
    # Five tries end the turn, read or not; nobody has moved.
    game.read.clear()
    result, _, seen = game.run(LiveTurnScope(), [same] * 5, [False, False], category="travel")
    assert result == dict(status="review_exhausted", player_message="You have not set off yet; you are still at Bandit Trail.")
    assert game.read == ["You set out.", "You go east."]


@pytest.mark.parametrize("provider", ["openai", "lmstudio"])
def test_the_reviewer_reads_one_line_in_place_of_the_words_of_a_move(tmp_path, monkeypatch, restored_scene, provider):
    """Only the reviewer's copy of the draft changes: the accepted draft keeps its words, and so does one that goes back."""
    import json
    from types import SimpleNamespace
    import main
    import model_config

    assemble = main._assemble_validation_messages
    _scene_inputs(restored_scene[0], "Old_World", "R", monkeypatch)
    monkeypatch.setattr(main, "_assemble_validation_messages", assemble)
    monkeypatch.setattr(model_config, "MODEL_PROVIDER", provider)
    sent, verdict = [], dict(valid=True, reason="Good.", category="none")

    def answer(task, *args, **kw):
        assert task == "T065"
        sent.append(kw["messages"])
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(verdict)))])

    monkeypatch.setattr(main, "capture_and_fanout", answer)
    rows = [dict(action="transitionLocation", parameters=dict(newLocation="R02", toward="R09")),
            dict(action="moveOccupant", parameters=dict(occupantId="occ:Old_World/R01/smith", locationId="R02"))]
    draft = json.dumps(dict(narration="You pass the ford and reach the mill.", actions=rows))
    normal = dict(candidate=draft, original_response=draft, fixed_response=draft, structure_message="")
    party = dict(module="Old_World", partyMembers=[], partyNPCs=[],
                 worldConditions=dict(currentAreaId="R", currentLocationId=restored_scene[0]["locationId"]))

    def review(**told):
        return main.validate_ai_response(draft, "To the mill.", "Validate", [], party, normalization=normal,
                                         module_snapshot=dict(module_name="Old_World", nodes={}), campaign_end=False, **told)

    assert review() == review(words_unread=True) == (True, draft)
    verdict.update(valid=False, reason="The smith stays.", category="travel")
    assert review(words_unread=True)[:2] == (False, "The smith stays.")
    plain, lined, _ = sent
    at = -2 if provider == "lmstudio" else -1
    assert plain[at] == dict(role="assistant", content=draft) and lined[at]["role"] == "assistant"
    assert json.loads(lined[at]["content"]) == dict(narration="You set out.", actions=rows)
    lined[at] = plain[at]
    assert lined == plain and "reach the mill" not in json.dumps(sent[2])
    # The notes on a stop beside the way and on who is left behind stand directly before the player's line, after every other one.
    review(lead_note="LEADS", stop_note="STOP", left_note="NOTE")
    noted = [message["content"] for message in sent[3]]
    end = noted.index("NOTE")
    assert sent[3][end]["role"] == "system" and noted[end - 2:end] == ["LEADS", "STOP"] and noted[end + 1] == "To the mill." and noted[end + 2] == draft


_LEFT = (
    "Engine note for this review. This draft leaves these people where they are: %s. If the storyteller's own words below "
    "have one of them go along with the party, reject the draft, category travel, and say that this person's moveOccupant to "
    "the stop is missing. A person who stays, sees the party off, points the way or declines is right as it is. Judge nothing "
    "else in these words; the player will not see them. The storyteller's words: %s")


def test_the_reviewer_hears_whom_a_move_leaves_behind(three_forges):
    """The replayed text (kit 250), in an invented adventure: only people who stand here, and not those who go along anyway."""
    import json
    from utils import quest_leads
    game = three_forges
    occ = lambda place, key: "occ:Three_Cold_Forges/%s/%s" % (place, key)  # noqa: E731
    words = "Oda walks with you, 100% sure of the way."

    def note(named=(), party_npcs=(), here="V02", stands=None, **changes):
        game.stand(here, [("V01", here)])
        party = json.loads(Path("party_tracker.json").read_text())
        Path("party_tracker.json").write_text(json.dumps(dict(party, partyNPCs=list(party_npcs))))
        rows = [dict(id=occ(place, key), name=name, kind=kind, attitude=attitude, location="loc:Three_Cold_Forges/" + place, count=1)
                for place, key, name, kind, attitude in (
                    ("V02", "oda", "Reeve Oda Brack", "person", "friendly"),
                    ("V02", "tarn", "Tarn Hollis, a charcoal burner", "person", "indifferent"),
                    ("V02", "hob", "Hob the Thief", "person", "hostile"),
                    ("V02", "rat", "Coal Rat", "creatures", "indifferent"),
                    ("V03", "wilma", "Wilma Stonebrow", "person", "friendly"))]
        for row in rows:
            row.update(changes.get(row["id"].rsplit("/", 1)[1], {}))
        live = dict(game.live, occupants=rows)
        if stands:
            live["characters"] = [dict(c, location=stands) for c in live["characters"]]
        Path("live_state.json").write_text(json.dumps(live))
        return quest_leads.left_behind("Three Cold Forges", set(named), words)

    both = _LEFT % ("Reeve Oda Brack; Tarn Hollis, a charcoal burner", words)
    assert note() == both
    assert note(named=[occ("V02", "oda")]) == _LEFT % ("Tarn Hollis, a charcoal burner", words)
    assert note(named=[occ("V02", "oda"), occ("V02", "tarn")]) is None
    # Gone from here, or an enemy by now.
    assert note(oda=dict(count=0), tarn=dict(attitude="hostile")) is None
    # A companion has a second record of their own here (seat 44), or is here by the id itself.
    tarn, only_oda = dict(name="Tarn Hollis"), _LEFT % ("Reeve Oda Brack", words)
    assert note(party_npcs=[tarn]) == note(party_npcs=[dict(name="T.", occupantId=occ("V02", "tarn"))]) == only_oda
    assert note(party_npcs=[dict(name="reeve oda brack")]) == _LEFT % ("Tarn Hollis, a charcoal burner", words)
    assert note(party_npcs=[dict(name="Tarn")]) == both  # another person, who shares a first name
    assert note(party_npcs=[None, dict(name=None), dict()]) == both
    assert note(here="V03") == _LEFT % ("Wilma Stonebrow", words)
    # The engine has the party somewhere else, or there are no records: no note.
    assert note(stands="loc:Three_Cold_Forges/V01") is None
    Path("live_state.json").write_text("{}")
    assert quest_leads.left_behind("Three Cold Forges", set(), words) is None


def _smiths(monkeypatch, game, *rows, here="V02"):
    """The records of an adventure with three smithies: (home, last part, where they stand now[, changes])."""
    import json
    from core.nql import occupants
    monkeypatch.setattr(occupants, "request", lambda *a, **kw: None)  # read from the file alone
    game.stand(here, [("V01", here)])
    people = [{**dict(id="occ:Three_Cold_Forges/%s/%s" % (home, key), name=key.title(), kind="person", attitude="friendly",
                      location="loc:Three_Cold_Forges/" + now, count=1), **dict(*more)} for home, key, now, *more in rows]
    Path("live_state.json").write_text(json.dumps(dict(game.live, occupants=people)))


_BORIN = ("V03", "borin", "V02")  # of the third smithy, on the road with the party


@pytest.mark.parametrize("rows, written, action, want", [
    ([_BORIN], "V02/borin", "moveOccupant", "V03/borin"),
    ([_BORIN], "V02/borin", "resolveOccupant", "V03/borin"),
    ([_BORIN], "V02/borin", "setOccupantAttitude", "V03/borin"),
    ([_BORIN], "V02/borin", "returnOccupant", "V03/borin"),
    ([_BORIN], "V02/borin", "updatePartyNPCs", "V03/borin"),
    ([_BORIN], " V99/borin", "moveOccupant", "V03/borin"),  # a place that is none
    # An id on record is always the one meant, wherever they stand.
    ([_BORIN], "V03/borin", "moveOccupant", None),
    ([_BORIN, ("V01", "borin", "V01")], "V01/borin", "resolveOccupant", None),
    # Another smith of that name: at home elsewhere they are no matter, here the engine does not choose.
    ([_BORIN, ("V01", "borin", "V01")], "V02/borin", "resolveOccupant", "V03/borin"),
    ([_BORIN, ("V01", "borin", "V02")], "V02/borin", "moveOccupant", None),
    ([_BORIN, ("M01", "borin", "V02", dict(kind="creatures"))], "V02/borin", "moveOccupant", None),
    # Nobody here: only a move may mean somebody elsewhere, and only the one there is.
    ([("V03", "borin", "V01")], "V02/borin", "moveOccupant", "V03/borin"),
    ([("V03", "borin", "V01")], "V02/borin", "resolveOccupant", None),
    ([("V03", "borin", "V01"), ("V01", "borin", "V03")], "V02/borin", "moveOccupant", None),
    # One of that name died here. The other, here or in another room, is not taken for them.
    ([("V01", "borin", "V02", dict(count=0)), _BORIN], "V02/borin", "resolveOccupant", None),
    ([("V01", "borin", "V02", dict(count=0)), ("V03", "borin", "V01")], "V02/borin", "moveOccupant", None),
    # Gone, a creature, another last part, no records.
    ([("V03", "borin", "V02", dict(count=0))], "V02/borin", "moveOccupant", None),
    ([("V03", "borin", "V02", dict(kind="creatures"))], "V02/borin", "moveOccupant", None),
    ([_BORIN], "V02/bori", "moveOccupant", None),
    ([], "V02/borin", "moveOccupant", None),
])
def test_a_person_away_from_home_is_found_by_the_last_part_of_the_id(three_forges, monkeypatch, rows, written, action, want):
    import json
    from core.nql import occupants
    _smiths(monkeypatch, three_forges, *rows)
    occ = lambda text: "occ:Three_Cold_Forges/" + text.strip()  # noqa: E731
    acts = [dict(action=action, parameters=dict(occupantId=written.replace("V", "occ:Three_Cold_Forges/V"))), "x", dict(action="updateTime", parameters=None)]
    found = occupants.recorded_ids(acts, "Three Cold Forges", "V02")
    assert found == ({occ(written): occ(want)} if want else {})
    before = json.dumps(acts)
    occupants.with_ids(acts, found)
    assert acts[0]["parameters"]["occupantId"].strip() == occ(want or written) and (want or json.dumps(acts) == before)


def test_the_author_s_own_second_room_of_somebody_is_not_somebody_else(three_forges, monkeypatch):
    """The author places the Borin of the third smithy in the second one too. Then V02/borin is that one, and never the
    other Borin who stands there; resolveOccupant finds them by it already."""
    from core.nql import occupants
    from utils import quest_record
    occ = lambda text: "occ:Three_Cold_Forges/" + text  # noqa: E731
    acts = [dict(action="moveOccupant", parameters=dict(occupantId=occ("V02/borin"), locationId="V01"))]
    monkeypatch.setattr(quest_record, "declared_people", lambda *a, **kw: {("V02", "borin"): occ("V03/borin")})
    for home, want in (("V03", {occ("V02/borin"): occ("V03/borin")}), ("V01", {})):
        _smiths(monkeypatch, three_forges, (home, "borin", "V02"))
        assert occupants.recorded_ids(acts, three_forges.module, "V02") == want


def test_the_ids_of_a_fight_are_read_alike_and_nothing_else_is(three_forges, monkeypatch):
    from core.nql import occupants
    _smiths(monkeypatch, three_forges, _BORIN)
    right, wrong = "occ:Three_Cold_Forges/V03/borin", "occ:Three_Cold_Forges/V02/borin"
    acts = [dict(action="createEncounter", parameters=dict(occupantIds={"npc:0": wrong, "monster:0": 3}, npcs=[wrong])),
            dict(action="moveOccupant", parameters=dict(occupantId="occ:Another_World/V02/borin", locationId=wrong)),
            dict(action="moveOccupant", parameters=dict(occupantId="borin", locationId="V01"))]
    ids = occupants.recorded_ids(acts, three_forges.module, "V02")
    assert ids == {wrong: right}
    occupants.with_ids(acts, ids)
    assert acts[0]["parameters"] == dict(occupantIds={"npc:0": right, "monster:0": 3}, npcs=[wrong])
    assert [act["parameters"]["occupantId"] for act in acts[1:]] == ["occ:Another_World/V02/borin", "borin"]
    for broken in (None, {}, [None, 3], [dict(action="moveOccupant")], [dict(parameters=dict(occupantIds=[]))]):
        assert occupants.recorded_ids(broken, three_forges.module, "V02") == {}


@pytest.fixture
def bex_on_the_road(reviewed, monkeypatch):
    """Seat 48, screen 065: Bex of the Trader's Rest stands with the party somewhere else."""
    from types import SimpleNamespace
    from core.nql import occupants
    game = reviewed
    del game.record["goal"], game.record["occupantIds"]
    occ = "occ:The_Thornwood_Watch/%s/caravan_guard_bex"
    live = dict(occupants=[dict(id=occ % "RO03", name="Caravan Guard Bex", kind="person", attitude="indifferent",
                                location="loc:The_Thornwood_Watch/TW02", count=1)])
    monkeypatch.setattr(occupants, "party_world", lambda *a, **kw: live)
    along = lambda place: dict(action="moveOccupant", parameters=dict(occupantId=occ % place, locationId="TW05"))  # noqa: E731
    return SimpleNamespace(game=game, live=live, right=along("RO03"), wrong=along("TW02"),
                           go=[game.move("TW05"), game.clock])


def test_a_reviewer_who_asks_for_an_id_that_is_none_gets_it_and_she_comes_along(bex_on_the_road):
    """The reviewer sent the right id back and asked for one with the place where she stood. It is shown that one; what the
    game books is the record's. Before, the engine refused it, and Bex stayed behind."""
    import json
    import main
    from utils.capture.live_provider_call import LiveTurnScope
    bex, turn = bex_on_the_road, LiveTurnScope()
    drafts = [_saying("Bex comes with you.", *bex.go, row) for row in (bex.right, bex.wrong)]
    result, accepted, seen = bex.game.run(turn, drafts, [False, True], category="travel")
    assert result["status"] == "accepted" and accepted == [*bex.go, bex.right]
    assert seen == [[*bex.go, bex.right], [*bex.go, bex.wrong]]
    # The words of that second draft were not shown before: it is no repeated move.
    assert bex.game.unread == [True, True]
    # Only the row that takes her along is shown so: what else names her keeps the id on record.
    heart = lambda row: dict(action="setOccupantAttitude", parameters=dict(  # noqa: E731
        occupantId=row["parameters"]["occupantId"], attitude="friendly"))
    data = json.dumps(dict(narration="x", actions=[bex.right, heart(bex.right)]))
    ids = {row["parameters"]["occupantId"]: bex.wrong["parameters"]["occupantId"] for row in [bex.right]}
    assert json.loads(main._as_asked_for(data, ids))["actions"] == [bex.wrong, heart(bex.right)]
    assert main._as_asked_for(data, {}) is data
    # The same turn reviewed once more still knows it; the next turn begins anew.
    assert bex.game.run(turn, drafts[1:], [True])[2] == [[*bex.go, bex.wrong]]
    assert bex.game.run(LiveTurnScope(), drafts[1:], [True])[1:] == ([*bex.go, bex.right], [[*bex.go, bex.right]])


def test_a_draft_with_a_wrong_id_is_reviewed_with_the_one_on_record(bex_on_the_road, monkeypatch):
    import main
    from core.nql import occupants
    from utils.capture.live_provider_call import LiveTurnScope
    bex, draft = bex_on_the_road, None
    draft = bex.game.draft(*bex.go, bex.wrong)
    assert bex.game.run(LiveTurnScope(), [draft], [True])[1:] == ([*bex.go, bex.right], [[*bex.go, bex.right]])
    # The right id, no action, no JSON, a key twice: the very same text, and nobody reads the records for nothing.
    for text in (bex.game.draft(*bex.go, bex.right), bex.game.draft(), "They go.", "[]", "null",
                 draft.replace('"narration"', '"narration": "x", "narration"')):
        assert main._people_by_record(text, bex.game.party) == (text, {})
    # Records that cannot be read leave the draft as it was, and the turn goes on.
    monkeypatch.setattr(occupants, "party_world", Mock(side_effect=OSError("broken")))
    assert main._people_by_record(draft, bex.game.party) == (draft, {})
    assert bex.game.run(LiveTurnScope(), [draft], [True])[1] == [*bex.go, bex.wrong]


def test_half_an_emoji_in_that_note_does_not_stop_the_request(three_forges):
    """JSON may carry half an emoji, and the client cannot write it: only that half goes, from the words and from a name."""
    import json
    import httpx
    import openai
    from utils import quest_leads
    game = three_forges
    game.stand("V02", [("V01", "V02")])
    party = json.loads(Path("party_tracker.json").read_text())
    Path("party_tracker.json").write_text(json.dumps(dict(party, partyNPCs=[dict(name="Tarn \ud83dHollis")])))
    people = [dict(id="occ:Three_Cold_Forges/V02/" + key, name=name, kind="person", attitude="friendly",
                   location="loc:Three_Cold_Forges/V02", count=1)
              for key, name in (("oda", "Reeve \ude00Oda Br\u00e4ck"), ("tarn", "Tarn Hollis, a charcoal burner"))]
    Path("live_state.json").write_text(json.dumps(dict(game.live, occupants=people)))
    words = json.loads('"Oda \\ud83d\u201cwaits\u201d, 100% \\ud83d\\udd25\\ud83d"')
    note = quest_leads.left_behind(game.module, set(), words)
    assert note == _LEFT % ("Reeve Oda Br\u00e4ck", "Oda \u201cwaits\u201d, 100% \U0001f525")
    written = []

    def serve(request):
        written.append(json.loads(request.content)["messages"][0]["content"])
        return httpx.Response(200, json=dict(id="1", object="chat.completion", created=0, model="m", choices=[]))

    with openai.OpenAI(api_key="x", max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(serve))) as client:
        send = lambda text: client.chat.completions.create(model="m", messages=[dict(role="system", content=text)])  # noqa: E731
        send(note)
        with pytest.raises(UnicodeEncodeError):
            send(words)  # as it stood in the draft
    assert written == [note]


def _on_a_local_model(monkeypatch):
    import model_config
    from core.ai import who_comes_along
    monkeypatch.setattr(model_config, "MODEL_PROVIDER", "lmstudio")
    monkeypatch.setattr(who_comes_along, "ask", Mock(side_effect=AssertionError("a local model gets the note")))


def test_the_note_on_those_left_behind_goes_with_the_unread_words_alone(reviewed, monkeypatch):
    """Seat 47, screen 100: Mara went along in the words, and no action moved her."""
    from utils import quest_leads
    from utils.capture.live_provider_call import LiveTurnScope
    game = reviewed
    move, escort, clock = game.move, game.escort, game.clock
    del game.record["goal"], game.record["occupantIds"]
    asked = []
    _on_a_local_model(monkeypatch)
    monkeypatch.setattr(quest_leads, "left_behind", lambda module, named, words: asked.append((module, named, words)) or (
        None if "occ:elen" in named else "LEFT"))
    first = _saying("Elen comes with you.", move("TW05"), clock)
    mended = _saying("Elen walks beside you.", move("TW05"), escort("elen", "TW05"))
    result, accepted, _ = game.run(LiveTurnScope(), [first, mended], [False, True], category="travel")
    assert result["status"] == "accepted" and escort("elen", "TW05") in accepted
    assert game.left_notes == ["LEFT", None] and game.unread == [True, True]
    assert asked == [(game.party["module"], set(), "Elen comes with you."), (game.party["module"], {"occ:elen"}, "Elen walks beside you.")]
    # The same steps again are read with their own words, and a draft without a move always is: no note.
    for drafts, verdicts, notes in (([first, first.replace("comes", "goes")], [False, True], ["LEFT", None]),
                                    ([_saying("Elen nods.", clock)], [True], [None])):
        game.left_notes.clear()
        game.run(LiveTurnScope(), drafts, verdicts, category="travel")
        assert game.left_notes == notes
    # Records that cannot be read cost the note and not the turn.
    monkeypatch.setattr(quest_leads, "left_behind", Mock(side_effect=ValueError("broken")))
    game.left_notes.clear()
    assert game.run(LiveTurnScope(), [first], [True])[0]["status"] == "accepted" and game.left_notes == [None]


def _forge_people(monkeypatch, game):
    """The village of the three smithies: Oda and Tarn stand at the second one, where the party is."""
    import json
    from core.nql import occupants
    _smiths(monkeypatch, game, ("V02", "oda", "V02"), ("V02", "tarn", "V02"), ("V02", "hob", "V02", dict(attitude="hostile")),
            ("V03", "wilma", "V03"), ("V01", "borin", "V02"))
    people = {row["name"].lower(): row for row in json.loads(Path("live_state.json").read_text())["occupants"]}
    monkeypatch.setattr(occupants, "present_people", lambda party, **kw: [p for p in people.values() if p["location"].endswith("V02")])
    party = json.loads(Path("party_tracker.json").read_text())
    return people, {name: row["id"] for name, row in people.items()}, dict(party, partyNPCs=[])


def test_the_words_are_asked_about_those_left_and_those_taken_along(three_forges, monkeypatch):
    from utils import quest_leads
    _, ids, _ = _forge_people(monkeypatch, three_forges)
    who = lambda named=(), tow=(): quest_leads.who_to_ask("Three Cold Forges", set(named), list(tow))  # noqa: E731
    oda, tarn, borin = ((ids[name], name.title()) for name in ("oda", "tarn", "borin"))
    assert who() == [oda, tarn, borin]
    # Those in tow come last, and whom the storyteller's own actions name is settled.
    assert who(tow=[ids["oda"]]) == [tarn, borin, oda] and who(named=[ids["oda"]], tow=[ids["borin"]]) == [tarn, borin]
    assert who(named=[ids[name] for name in ("oda", "tarn", "borin")]) == []
    assert who(tow=["occ:Three_Cold_Forges/V09/nobody"]) == [oda, tarn, borin]
    Path("live_state.json").write_text("{}")
    assert who(tow=[ids["oda"]]) == []


def test_the_engine_does_what_the_words_say_of_who_comes(three_forges, monkeypatch):
    import json
    from core.ai import action_handler as handler
    from core.nql import occupants
    people, ids, party = _forge_people(monkeypatch, three_forges)
    refused = {}
    monkeypatch.setattr(occupants, "escort_problem", lambda entry, *a, **kw: refused.get(entry["occupantId"]))
    move, clock = dict(action="transitionLocation", parameters=dict(newLocation="V03")), dict(action="updateTime", parameters=dict(timeEstimate=5))
    row = lambda name, place="V03": dict(action="moveOccupant", parameters=dict(occupantId=ids[name], locationId=place))  # noqa: E731

    def go(rows, named=(), **said):
        draft = [move, clock, *rows]
        done = handler.with_who_comes_along(draft, party, {ids[name]: word for name, word in said.items()}, {ids[n] for n in named})
        assert draft == [move, clock, *rows]
        return "same" if done is draft else done[2:]

    assert go([], oda="comes", tarn="stays", borin="notSaid") == [row("oda")]
    assert go([], oda="comes", borin="comes") == [row("oda"), row("borin")]
    assert go([], oda="stays", tarn="notSaid") == "same" == go([])
    # In tow: the engine's own entry goes when they stay, and is never doubled when they come.
    assert go([row("oda"), row("tarn")], oda="stays", tarn="comes") == [row("tarn")]
    assert go([row("oda")], oda="comes") == go([row("oda")], oda="notSaid") == "same"
    # What the storyteller's own actions say of somebody stands, whatever the words are taken for.
    assert go([row("oda")], named=["oda"], oda="stays") == go([row("oda", "V01")], oda="comes") == go([], named=["oda"], oda="comes") == "same"
    # An enemy, somebody who is not here, somebody the engine does not let go, one at 0 HP, a member of the party.
    assert go([], hob="comes", wilma="comes") == "same"
    refused[ids["oda"]] = "cannot leave"
    assert go([], oda="comes", tarn="comes") == [row("tarn")]
    refused.clear()
    Path("characters/tarn.json").write_text(json.dumps(dict(name="Tarn", hitPoints=0)))
    assert go([], tarn="comes") == "same"
    party["partyNPCs"] = [dict(name="Oda", occupantId=ids["oda"])]
    assert go([], oda="comes") == "same"


def test_an_answer_on_who_comes_is_read_by_its_fields():
    import json
    from core.ai.who_comes_along import read
    say = lambda *rows: json.dumps(dict(alongside=[dict(id=i, answer=a) for i, a in rows]))  # noqa: E731
    assert read(say(("a", "comes"), ("b", "stays")), ["a", "b", "c"]) == dict(a="comes", b="stays")
    assert read(say(("a", "comes"), ("a", "stays"), ("x", "comes"), ("b", "perhaps")), ["a", "b"]) == {}
    assert read(say(("a", "comes"), ("a", "comes")), ["a"]) == dict(a="comes")


@pytest.fixture
def asked_along(reviewed, monkeypatch):
    """Whole reviews on a service: `asked` holds the passages that went out, `says` the answer to each."""
    import json
    from core.ai import who_comes_along
    from core.nql import occupants
    from utils import quest_leads
    from utils.capture import live_provider_call as live
    game = reviewed
    game.asked, game.says, game.wait = [], {}, None

    def send(provider, scope, question):
        question = json.loads(question)
        game.asked.append((question["passage"], [person["id"] for person in question["people"]]))
        if game.wait is not None:
            game.wait.wait(20)
        return dict(game.says.get(question["passage"], {}))

    def people(module, named, tow, **kw):
        return [("occ:" + who, who) for who in game.people if "occ:" + who not in {*named, *tow, "occ:kira"}] + [(i, i) for i in tow]

    monkeypatch.setattr(who_comes_along, "_send", send)
    monkeypatch.setattr(quest_leads, "who_to_ask", people)
    monkeypatch.setattr(occupants, "escort_problem", lambda *a, **kw: None)
    turn = live.open_live_turn_scope()
    game.turn = turn
    yield game
    live.close_live_turn_scope(turn)


def test_who_comes_by_the_words_comes_without_a_second_draft(asked_along):
    """Seat 47, screen 100: Mara went along in the words, and no action moved her."""
    import json
    game = asked_along
    move, escort, clock = game.move, game.escort, game.clock
    del game.record["goal"], game.record["occupantIds"]
    text = _saying("Elen comes with you.", move("TW05"), clock)
    game.says["Elen comes with you."] = {"occ:elen": "comes", "occ:gareth": "notSaid", "occ:kael": "stays"}
    result, accepted, seen = game.run(game.turn, [text], [True])
    assert result["status"] == "accepted" and accepted == [move("TW05"), clock, escort("elen", "TW05")]
    # The reviewer read the draft without it and got no note; one question went out.
    assert seen == [[move("TW05"), clock]] and game.left_notes == [None]
    assert game.asked == [("Elen comes with you.", ["occ:gareth", "occ:kael", "occ:elen"])]
    assert json.loads(result["candidate"])["narration"] == "Elen comes with you."
    # Read once more in the same turn, she is in the draft: nothing is doubled.
    assert game.run(game.turn, [result["candidate"]], [True])[1] == accepted


def test_who_stays_by_the_words_is_not_taken_along(asked_along):
    game = asked_along
    move, escort, clock = game.move, game.escort, game.clock
    text = _saying("Gareth sits down and waits.", move("TW01"), clock)
    game.says["Gareth sits down and waits."] = {"occ:gareth": "stays", "occ:kael": "notSaid"}
    _, accepted, seen = game.run(game.turn, [text], [True])
    assert accepted == [move("TW01", "RO01"), clock, escort("kael", "TW01")]
    assert seen[0][2:] == [escort("gareth", "TW01"), escort("kael", "TW01")]
    assert game.asked == [("Gareth sits down and waits.", ["occ:elen", "occ:gareth", "occ:kael"])]
    # The storyteller's own entry for him is not asked about, and stands.
    game.asked.clear()
    own = _saying("Gareth sits down and waits.", move("TW01"), escort("gareth", "TW01"), clock)
    assert escort("gareth", "TW01") in game.run(game.turn, [own], [True])[1]
    assert game.asked == [("Gareth sits down and waits.", ["occ:elen", "occ:kael"])]


def test_the_same_words_are_asked_about_once_and_other_words_anew(asked_along):
    game = asked_along
    move, escort, clock = game.move, game.escort, game.clock
    del game.record["goal"], game.record["occupantIds"]
    first, other = _saying("Elen comes.", move("TW05"), clock), _saying("Elen waves.", move("TW05"), clock)
    game.says.update({"Elen comes.": {"occ:elen": "comes"}, "Elen waves.": {"occ:elen": "stays"}})
    # An answer for words that were sent back does not count for the next draft.
    _, accepted, _ = game.run(game.turn, [first, other], [False, True], category="order")
    assert accepted == [move("TW05"), clock] and [words for words, _ in game.asked] == ["Elen comes.", "Elen waves."]
    # The same words again in this turn: the answer is there.
    assert game.run(game.turn, [first], [True])[1] == [move("TW05"), clock, escort("elen", "TW05")] and len(game.asked) == 2
    # No move, nobody to ask about, no words: no question.
    game.run(game.turn, [_saying("Elen nods.", clock)], [True])
    game.run(game.turn, [_saying("", move("TW05"), clock)], [True])
    game.people.clear()
    game.run(game.turn, [_saying("You go.", move("TW05"), clock)], [True])
    assert len(game.asked) == 2


def test_no_answer_on_who_comes_costs_the_turn_nothing(asked_along, monkeypatch):
    import threading
    from core.ai import action_handler, who_comes_along
    from utils import quest_leads
    game = asked_along
    move, clock = game.move, game.clock
    del game.record["goal"], game.record["occupantIds"]
    plain = [move("TW05"), clock]
    says = lambda words: _saying(words, *plain)  # noqa: E731
    game.wait = threading.Event()
    monkeypatch.setattr(who_comes_along, "AFTER_REVIEW_SECONDS", 0.05)
    assert game.run(game.turn, [says("Slow.")], [True])[1] == plain
    game.wait.set()
    game.wait = None
    monkeypatch.setattr(who_comes_along, "_send", Mock(side_effect=RuntimeError("no service")))
    assert game.run(game.turn, [says("Broken.")], [True])[1] == plain
    monkeypatch.setattr(who_comes_along, "_send", lambda *a: {"occ:elen": "comes"})
    monkeypatch.setattr(who_comes_along, "AFTER_REVIEW_SECONDS", 5)
    monkeypatch.setattr(action_handler, "with_who_comes_along", Mock(side_effect=ValueError("broken")))
    assert game.run(game.turn, [says("The records are broken.")], [True])[1] == plain
    monkeypatch.setattr(quest_leads, "who_to_ask", Mock(side_effect=ValueError("broken")))
    assert game.run(game.turn, [says("Nobody can be read.")], [True])[1] == plain


def test_a_question_on_who_comes_that_cannot_start_holds_nobody_up(asked_along, monkeypatch):
    import threading
    from core.ai import who_comes_along
    from utils.capture import live_provider_call as live
    game = asked_along
    move, clock = game.move, game.clock
    del game.record["goal"], game.record["occupantIds"]
    begun = []

    def start(self):
        begun.append(self.name)
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patch:
        patch.setattr(who_comes_along.threading, "Thread", type("Thread", (threading.Thread,), dict(start=start)))
        result, accepted, _ = game.run(game.turn, [_saying("Elen comes.", move("TW05"), clock)], [True])
    assert begun == ["who-comes-along"] and result["status"] == "accepted"
    assert accepted == [move("TW05"), clock] and not game.asked
    # A Load, a Reset or the end of the turn waits for nobody.
    game.turn.request_supersession("reset")
    ending = threading.Thread(target=live.close_live_turn_scope, args=(game.turn,), daemon=True)
    ending.start()
    assert game.turn.quiescent.wait(5)


def test_a_draft_that_ends_the_trip_at_its_stop_is_believed(reviewed):
    """NQL's case A: "we go only as far as the Ambush Site", and the same draft again after a refusal."""
    from utils.capture.live_provider_call import LiveTurnScope
    game = reviewed
    move, escort, clock = game.move, game.escort, game.clock
    end, both = [move("TW01", "TW01"), clock], [escort("gareth", "TW01"), escort("kael", "TW01")]
    result, accepted, seen = game.run(LiveTurnScope(), [end], [True])
    assert accepted == [move("TW01"), clock, *both] and seen == [accepted]
    assert result["approved_transition_plan"].goal_location_id == ""
    # Once it has been the end in this turn, a goal that a later draft adds does not lead past it.
    result, accepted, seen = game.run(LiveTurnScope(), [end, [move("TW01", "RO01"), *both, clock]], [False, True])
    assert seen[0][0] == move("TW01") and accepted[0] == move("TW01", "RO01")
    assert result["approved_transition_plan"].named_stop is True


def test_a_move_the_engine_stops_earlier_keeps_its_own_goal(reviewed):
    """NQL's case B: the correction names the place this draft went to, not the goal of the trip before it."""
    from utils.capture.live_provider_call import LiveTurnScope
    game = reviewed
    move, clock = game.move, game.clock
    game.people.clear()
    game.record["goal"] = "RO03"
    game.routes["RO01"] = "TW01"
    assert game.fill(move("RO01"), clock) == [move("RO01"), clock]
    told = []
    build = game.reads
    game.reads = lambda history, *a, **kw: told.append(str(a[:2])) or build(history)
    accepted = game.run(LiveTurnScope(), [[move("RO01"), clock, _NOTE], [move("TW01", "RO01"), clock]], [True])[1]
    assert accepted == [move("TW01", "RO01"), clock]
    assert "toward = RO01" in told[-1] and "RO03" not in told[-1]
    # Without a quest note nothing is sent back: the engine's stop goes into the draft.
    told.clear()
    assert game.run(LiveTurnScope(), [[move("RO01"), clock]], [True])[1] == accepted and "toward = RO01" not in str(told)


def test_who_leaves_the_party_at_a_stop_is_not_taken_along_again(helper_game):
    """Gareth came along, joined the party at the stop and was sent away there: they no longer count as brought along."""
    import json
    game = helper_game
    gareth = dict(name="Ranger Gareth", role="Ranger", occupantId=game.ids["gareth"])
    place = game.party["worldConditions"]["currentLocationId"]
    record = dict(module=game.module, locationId=place, occupantIds=[game.ids["gareth"], "occ:kael"], goal="RO01")
    left = dict(record, occupantIds=["occ:kael"])

    def change(rows, asked, record=record):
        party = dict(json.loads(json.dumps(game.party)), partyNPCs=rows)
        if record is not None:
            party["lastMoveEscorts"] = record
        Path("party_tracker.json").write_text(json.dumps(party))
        kind = game.handler.update_party_npcs(party, asked, turn_roster=rows, request_id="r")["kind"]
        saved = json.loads(Path("party_tracker.json").read_text())
        assert saved == party
        return kind, saved.get("lastMoveEscorts")

    goodbye = dict(operation="remove", occupantId=game.ids["gareth"], lifecycleContext=dict(reason="Go home."))
    assert change([gareth], goodbye) == ("leave", left)
    # Who joins keeps the entry, and a refused goodbye changes nothing; no record, nothing written.
    assert change([], game.add("gareth", tag=False)) == ("join", record)
    assert change([], goodbye) == ("correction", record)
    assert change([gareth], goodbye, record=None) == ("leave", None)
    assert record["occupantIds"] == [game.ids["gareth"], "occ:kael"]


@pytest.mark.parametrize("known", [True, False])
def test_the_engine_says_itself_that_nobody_moved(reviewed, monkeypatch, known):
    import main
    from core.nql import occupants
    from utils.capture.live_provider_call import LiveTurnScope
    game = reviewed
    model = Mock()
    monkeypatch.setattr(main, "capture_and_fanout", model)
    visited = ["loc:The_Thornwood_Watch/TW02"] if known else []
    monkeypatch.setattr(occupants, "_load", lambda root: dict(map=dict(visited=visited)))
    drafts = [_saying("Try %d." % number, game.move("TW01"), game.clock) for number in range(5)]
    result, _, _ = game.run(LiveTurnScope(), drafts, [False] * 5, category="travel")
    assert result == dict(status="review_exhausted", player_message=(
        "You have not set off yet; you are still at Bandit Trail." if known
        else "The move didn't go through. You're still where you were."))
    model.assert_not_called()
    # A reply refused for another reason keeps the line of that reason.
    other = game.run(LiveTurnScope(), drafts, [False] * 5, category="roll")[0]
    assert other["generic_rejection"] is True and "set off" not in other["player_message"]


_KEEP_SECRETS = {("A03", "A06"), ("A05", "A06"), ("B02", "B08"), ("C01", "C08"), ("C07", "E01"), ("E04", "E06"), ("E06", "E04"), ("E06", "E07")}


def _held_back(game):
    """Every way of the map that the note leaves out, over all places."""
    from utils.path_encounter_analyzer import build_active_module_snapshot

    edges = build_active_module_snapshot(game.module, roster=False)["edges"]
    named = {here: game.stand(here) or "" for here in edges}
    return {(here, end) for here, ends in edges.items() for end in ends
            if end != here and "%s (" % game.areas[end][1]["name"] not in named[here]}, sum(map(len, edges.values()))


def test_the_authors_secret_ways_stay_secret_until_walked(shipped_ways):
    import json
    game = shipped_ways
    game.load("Keep_of_Doom")
    held, total = _held_back(game)
    assert held == _KEEP_SECRETS and total == 88
    # Hiding the chamber must not hide the way back or the reverse edge.
    ways = game.stand("E06", [("E05", "E06")])
    assert game.areas["E05"][1]["name"] in ways and game.areas["E07"][1]["name"] not in ways
    assert game.areas["E06"][1]["name"] in game.stand("E07")
    for start, end in sorted(_KEEP_SECRETS):
        name = game.areas[end][1]["name"]
        assert "%s (" % name in game.stand(start, [(end, start)])  # the way the party came
        assert "%s (" % name in game.stand(start, [(start, end), (end, "A01"), ("A01", start)])  # walked before
    # A move over several stops may pass a secret way unseen: it is not given away as the way back.
    held_now = {(a, b) for a, b in _KEEP_SECRETS for start in game.areas
                if "%s (" % game.areas[b][1]["name"] in (game.stand(a, [(start, a)]) or "") and start != b}
    assert held_now == set()
    # A game begun before the list: the installed copy of the same adventure has it.
    path = game.folder / "module_declaration.json"
    said = json.loads(path.read_text())
    marks = said.pop("hiddenWays")
    path.write_text(json.dumps(said))
    assert _held_back(game)[0] == _KEEP_SECRETS
    # Another adventure under this name, or a list that cannot be read: a place beside a secret door says nothing at all,
    # any other place names every way. No list is short, so none denies an honest way.
    other = dict(said, start=dict(said["start"], locationId="A02"))
    for broken in (other, dict(said, hiddenWays=[*marks, "A01"]), dict(said, hiddenWays=[dict(marks[0], to=3)])):
        path.write_text(json.dumps(broken))
        held = _held_back(game)[0]
        assert held and _KEEP_SECRETS - held == {("B02", "B08")}  # that way has no door
        assert all(game.stand(here) is None for here in {here for here, _ in held})


def test_the_hollows_side_quests_show_before_anybody_names_them(shipped_ways):
    """The word "ready" as tried on the real model (replay66): both wait for the Hollow's own quest, not for their own start."""
    import json
    from utils import quest_leads, quest_record

    game = shipped_ways
    game.load("Keep_of_Doom")
    plot = json.loads((game.folder / "module_plot.json").read_text())
    word = dict(unstarted="not started", started="in progress", completed="completed")

    def side(**status):
        game.stand("A01")
        for key, _, entry in quest_record.entries(plot):
            entry.update(status=word[status.get(key, "unstarted")], ready=True, open=[], bypassed=False)
        game.live["quests"] = [dict(id="quest:Keep_of_Doom/" + key, status=status.get(key, "unstarted"))
                               for key, _, _ in quest_record.entries(plot)]
        Path("live_state.json").write_text(json.dumps(game.live))
        return [line for line in quest_leads.leads(game.module, plot) if line.startswith("Side quest: ")]

    shade, cellar = "Side quest: Ask Old Tommen about the shade on the moor.", "Side quest: Help Cira with the trouble in the cellar."
    assert side() == []
    assert [line.split(". Head")[0] + "." for line in side(PP001="started")] == [shade, cellar]
    assert [line.split(". Head")[0] + "." for line in side(PP001="started", SQ001="completed")] == [cellar]


def test_morvath_trusts_who_tells_him_of_the_concern_for_elen():
    """Word for word the sentence tried on the real model (replay66 and replay72). A game already begun keeps its own room."""
    import json
    rooms = json.loads((Path(__file__).parents[1] / "modules/Keep_of_Doom/areas/G001_BU.json").read_bytes())["locations"]
    said, = [room["dmInstructions"] for room in rooms if room["locationId"] == "B07"]
    assert ("but he speaks in riddles that require Insight checks (DC 14) to fully understand. When the party tells Morvath "
            "plainly of their concern for Elen, he trusts them: without a check he tells them that he sent her on toward the "
            "keep and warns them of its curse, and the DM closes his quest (SQ004) with updatePlot in that same response. Of "
            "the ward he still speaks in riddles. The three awakened shrubs") in said


def test_the_hollow_tells_no_ways_until_the_way_the_hart_shows_is_walked(shipped_ways):
    """SQ005: healed, it guides the party to the Nexus by a hidden way. The Grove's own way there is no secret."""
    import json
    game = shipped_ways
    game.load("The_Thornwood_Watch")
    held, total = _held_back(game)
    assert held == {("NC03", "NC01"), ("NC03", "NC04"), ("NC03", "NC05")} and total == 42
    came = [("NC01", "NC03")]
    assert game.stand("NC03") is None and game.stand("NC03", came) is None
    assert "The Corrupted Nexus (8 minutes" in game.stand("NC02")
    # Walked once, in either direction, the list is back with that way in it.
    known = "Corrupted Entry Cave (5 minutes, the way the party came), Doomed Explorer's Camp (5 minutes)"
    for walk in ([("NC03", "NC05"), ("NC05", "NC02"), ("NC02", "NC01")], [("NC05", "NC03"), ("NC03", "NC01")]):
        assert game.stand("NC03", walk + came) == known + " and The Corrupted Nexus (8 minutes)"
    # A game begun before the list: the installed copy has the mark too. A list of its own without a sound mark: the
    # way is only hidden, as in the Keep.
    path = game.folder / "module_declaration.json"
    said = json.loads(path.read_text())
    (mark,) = said.pop("hiddenWays")
    path.write_text(json.dumps(said))
    assert game.stand("NC03", came) is None
    plain = {key: mark[key] for key in ("from", "to")}
    for row in (plain, *(dict(plain, quiet=wrong) for wrong in (False, None, 1, "true", [True]))):
        path.write_text(json.dumps(dict(said, hiddenWays=[row])))
        assert game.stand("NC03", came) == known.replace("came), ", "came) and "), row
    path.write_text(json.dumps(dict(said, hiddenWays=[mark])))
    # Nobody is stuck: over named ways alone, every place can be reached from every other. The Hollow names none and
    # denies none.
    named = {here: game.stand(here) for here in game.areas}
    named["NC03"] = game.stand("NC03", [("NC03", "NC05"), ("NC05", "NC03")])
    for start in game.areas:
        seen, todo = {start}, [start]
        while todo:
            text = named[todo.pop()]
            new = {key for key, (_, room) in game.areas.items() if room["name"] + " (" in text} - seen
            seen |= new
            todo += new
        assert seen == set(game.areas), start


def test_ways_of_an_adventure_without_the_list_follow_its_doors(waypoint_game):
    game = waypoint_game
    ford, gate, vault = game.areas["A001"][1], game.areas["B001"][0], game.areas["A001"][2]

    def ways():
        game.lines()
        return game.module.ways("Old World")

    assert ways() == "Ford (5 minutes) and Hidden Vault (5 minutes)"  # a name is not read for its meaning
    vault["doors"] = [dict(name="Panel", type="secret", locked=False)]
    assert ways() is None  # the door does not say which way is the secret one: no list, rather than a short one
    trip = [dict(id="journal:Old_World/1/" + kind, kind=kind, place="loc:Old_World/" + end, tick=1)
            for kind, end in (("departure", "A03"), ("arrival", "A01"))]
    game.live["journal"]["entries"] = trip
    assert ways() == "Hidden Vault (5 minutes, the way the party came) and Ford (5 minutes)"
    game.live["journal"]["entries"] = []
    vault["doors"] = [dict(name="Iron door", type="heavy", locked=True)]
    assert ways() == "Ford (5 minutes) and Hidden Vault (5 minutes)"  # a locked way is named; the lock stands on it
    game.stand("A02", "A001")
    assert ways() == "Camp (5 minutes) and Old Gate (30 minutes)"
    gate["name"] = "Camp"
    assert ways() is None  # a name that means two places is not told
    ford["doors"] = [dict(name="Panel", type="hidden", locked=False)]
    gate["name"] = "Old Gate"
    assert ways() is None


def test_turn_notes_keep_the_ways_on_a_roll_unless_a_check_failed(monkeypatch):
    import main
    from utils import quest_leads, quest_parts, quest_record
    from utils.capture.live_provider_call import LiveProviderSuperseded

    asked = []
    monkeypatch.setattr(quest_record, "module_plot", lambda m, **kw: {})
    monkeypatch.setattr(quest_leads, "notes", lambda m, plot: ("S", "R"))
    monkeypatch.setattr(quest_leads, "ways", lambda m: asked.append(m) or _GROVE)
    party = dict(module="Old World")
    assert main._turn_lead_notes(party, settles_roll=False, check_failed=False, campaign_end=False) == ("S " + _WAYS_STORY, "R " + _WAYS_REVIEW)
    assert main._turn_lead_notes(party, settles_roll=True, check_failed=False, campaign_end=False) == (_WAYS_STORY, _WAYS_REVIEW)
    assert main._turn_ways(party, check_failed=False, campaign_end=False) == _GROVE and asked == ["Old World"] * 3
    # A failed check: none of the three readers has the ways, and the map is not read.
    assert main._turn_lead_notes(party, settles_roll=True, check_failed=True, campaign_end=False) is None
    assert main._turn_ways(party, check_failed=True, campaign_end=False) is None and len(asked) == 3
    assert main._turn_lead_notes(party, settles_roll=False, check_failed=False, campaign_end=True) is None
    assert main._turn_ways(party, check_failed=False, campaign_end=True) is None and len(asked) == 3

    def fail(error):
        def read(*args):
            raise error
        monkeypatch.setattr(quest_leads, "ways", read)

    # Who is here stands last, on the same turns as the ways.
    monkeypatch.setattr(quest_leads, "who", lambda m: ("W" + m, "V"))
    for roll, start in ((False, ("S ", "R ")), (True, ("", ""))):
        assert main._turn_lead_notes(party, settles_roll=roll, check_failed=False, campaign_end=False) == (
            start[0] + _WAYS_STORY + " WOld_World", start[1] + _WAYS_REVIEW + " V")
    # The parts of quests come after that, on the same turns.
    monkeypatch.setattr(quest_parts, "notes", lambda m: ("P" + m, "Q"))
    assert main._turn_lead_notes(party, settles_roll=True, check_failed=False, campaign_end=False) == (
        _WAYS_STORY + " WOld_World POld_World", _WAYS_REVIEW + " V Q")
    assert main._turn_lead_notes(party, settles_roll=True, check_failed=True, campaign_end=False) is None
    assert main._turn_lead_notes(party, settles_roll=False, check_failed=False, campaign_end=True) is None
    monkeypatch.setattr(quest_leads, "who", lambda m: None)
    monkeypatch.setattr(quest_parts, "notes", lambda m: None)

    fail(IndexError("x"))
    assert main._turn_lead_notes(party, settles_roll=False, check_failed=False, campaign_end=False) == ("S", "R")
    fail(LiveProviderSuperseded("a load"))
    with pytest.raises(LiveProviderSuperseded):
        main._turn_ways(party, check_failed=False, campaign_end=False)


@pytest.mark.parametrize("case,want", [
    ("passed", False), ("failed", True), ("no_dc", False), ("declined", False), ("engine_down", False),
    ("companion_failed_then_passed", True), ("failed_then_companion_passed", True), ("companion_passed", False)])
def test_a_turn_knows_that_one_of_its_checks_failed(check_world, monkeypatch, case, want):
    """By the typed result, through the real settle path; the same for a turn told again after a crash."""
    success = dict(passed=True, failed=False, companion_failed_then_passed=True, failed_then_companion_passed=False,
                   companion_passed=True).get(case)
    companion = dict(companion_failed_then_passed=False, failed_then_companion_passed=True, companion_passed=True).get(case)
    score = checks_runtime.checks.CheckResult
    results = dict(Mira=score(case != "engine_down", "perception", "Mira", success=success),
                   Kira=score(True, "perception", "Kira", success=companion))
    monkeypatch.setattr(checks_runtime, "_resolve_character", lambda name: (
        name, "npc" if name == "Kira" else "player", "sheet.json", dict(name=name)))
    monkeypatch.setattr(checks_runtime.checks, "resolve", lambda sheet, *a, **kw: results[sheet["name"]])
    # Lines that say the opposite: nothing may read them.
    monkeypatch.setattr(checks_runtime.checks, "describe", lambda r: "%s: %s" % (r.character, "fails" if r.success else "succeeds"))
    checks_state.add_pending(dict(characterName="Mira", stat="perception", faces=1, dc=None if case == "no_dc" else 12))

    def ask_companion():
        told = checks_runtime.stage_roll_check(dict(characterName="Kira", stat="skill:perception", dc=12))
        assert told == dict(resolved="Kira: %s" % ("fails" if companion else "succeeds"))  # scored at once

    if companion is not None and case != "failed_then_companion_passed":
        ask_companion()
    if case == "declined":
        from core.ai import roll_answer
        monkeypatch.setattr(roll_answer, "read_roll_answer", lambda payload: dict(kind="decline"))
    assert checks_runtime.settle_pending_rolls("I leave it." if case == "declined" else "", [])["settled"]
    if case == "failed_then_companion_passed":
        ask_companion()
    assert not checks_state.failed_for_turn(4)  # not told to a turn yet
    for _ in range(2):
        assert checks_runtime.check_results_note(4)
        assert checks_state.failed_for_turn(4) is want
        assert not checks_state.failed_for_turn(5) and not checks_state.failed_for_turn(None)
    assert checks_runtime.check_results_note(5) == "" and not checks_state.failed_for_turn(5)
    assert "resultsFailed" not in checks_state.load_checks_state()


@pytest.mark.parametrize("success", [False, True])
def test_a_check_the_engine_settles_for_the_player_marks_its_turn_too(check_world, monkeypatch, success):
    """A roll that a condition fails without a die, and one the storyteller gives to the engine."""
    from types import SimpleNamespace as Box
    result = checks_runtime.checks.CheckResult(True, "skill:perception", "Mira", success=success)
    monkeypatch.setattr(checks_runtime.checks, "resolve", lambda *a, **kw: result)
    monkeypatch.setattr(checks_runtime.checks, "describe", lambda r: "scored")
    monkeypatch.setattr(checks_runtime.checks, "net_mode", lambda *a: Box(mode="fail", reason=None))
    for turn, roller in enumerate(("player", "engine")):
        checks_runtime.stage_roll_check(dict(characterName="Mira", stat="skill:perception", dc=12, roller=roller))
        assert checks_state.consume_results(turn) == ["scored"]
        assert checks_state.failed_for_turn(turn) is not success


@pytest.mark.parametrize("cancelled", [False, True])
def test_a_failed_check_with_damage_marks_its_turn(check_world, cancelled):
    entry = dict(characterName="Mira", stat="skill:athletics", dc=13, mode=None)
    assert checks_state.arm_damage("d1", dict(stage="armed", waits=False, entry=entry))
    assert checks_state.complete_damage_score("d1", "Mira Athletics", dict(faces=[3]))
    if cancelled:
        checks_state.cancel_damage("d1", "lease_busy")
    assert checks_state.consume_results(2) == ["Mira Athletics"] and checks_state.failed_for_turn(2)
    assert checks_state.consume_results(3) == [] and not checks_state.failed_for_turn(3)
    # Passed: no damage is drawn and nothing is marked.
    assert checks_state.arm_damage("d2", dict(stage="armed", waits=False, entry=entry))
    assert checks_state.complete_damage_score("d2", "Mira Athletics", None)
    assert checks_state.consume_results(3) == ["Mira Athletics"] and not checks_state.failed_for_turn(3)


_WON_LINE = 'Last turn the check "searching the bedding and debris" succeeded (Investigation 14 against DC 11); that result stands.'


@pytest.fixture
def won_world(check_world, tmp_path, monkeypatch):
    """Pip and Scout Kira in the den, and someone who is not with them. ``roll`` scores a check through the
    real staging, and for the player the real answer; only the dice and the stored totals are given."""
    import json
    from types import SimpleNamespace as Box

    monkeypatch.chdir(tmp_path)
    (tmp_path / "characters").mkdir()
    for name in ("Pip", "Scout Kira", "Bandit Rusk"):
        (tmp_path / "characters" / (name.lower().replace(" ", "_") + ".json")).write_text(json.dumps(
            dict(name=name, hitPoints=9, maxHitPoints=9)))
    party = dict(module="Old_World", partyMembers=["Pip"], partyNPCs=[dict(name="Scout Kira")],
                 worldConditions=dict(currentLocationId="R01", currentAreaId="R", activeCombatEncounter=""))
    checks = checks_runtime.checks
    scored = {}

    def go(place):
        party["worldConditions"]["currentLocationId"] = place
        Path("party_tracker.json").write_text(json.dumps(party))

    def roll(reason="searching the bedding and debris", who="Pip", total=14, dc=11, stat="skill:investigation", typed=True):
        scored.update(total=total, dc=dc, success=None if dc is None else total >= dc)
        ask = dict(characterName=who, stat=stat, reason=reason, **({} if dc is None else dict(dc=dc)),
                   **({} if typed else dict(roller="engine")))
        if checks_runtime.stage_roll_check(ask).get("pending"):
            assert checks_runtime.settle_pending_rolls("9", [])["settled"]

    monkeypatch.setattr(checks_runtime, "_resolve_character", lambda name: (
        name, "player" if name == "Pip" else "npc", "sheet.json", dict(name=name)))
    monkeypatch.setattr(checks, "net_mode", lambda *a: Box(mode="normal", reason=None, sources=[], dice=[]))
    monkeypatch.setattr(checks, "resolve", lambda sheet, stat, **kw: checks.CheckResult(
        True, stat, sheet["name"], faces=[9], kept=9, bonus=5, margin=0, **scored))
    go("R01")

    def line(turn):
        """The note of this turn is built, and again as after a crash; then what its reviewer hears."""
        checks_runtime.check_results_note(turn)
        first = checks_runtime.won_before_line(turn)
        checks_runtime.check_results_note(turn)
        assert checks_runtime.won_before_line(turn) == first
        return first

    return Box(roll=roll, go=go, line=line)


@pytest.mark.parametrize("who, typed", [("Pip", True), ("Pip", False), ("Scout Kira", False)])
def test_a_won_check_stands_for_the_turn_after_it_was_told(won_world, who, typed):
    won_world.roll(who=who, typed=typed)
    assert checks_runtime.won_before_line(4) == ""
    assert won_world.line(4) == ""  # this turn is told the result itself
    assert won_world.line(5) == _WON_LINE
    # Nobody else's review hears it: not one before the note, not one after the reply.
    assert [checks_runtime.won_before_line(turn) for turn in (4, 6, None)] == [""] * 3
    assert won_world.line(6) == "" and won_world.line(7) == ""
    assert not {"wonBefore", "wonResults"} & set(checks_state.load_checks_state())


def test_a_check_won_in_that_turn_is_the_next_one(won_world):
    won_world.roll()
    assert won_world.line(4) == ""
    won_world.roll("reading the slate", total=12, dc=10, stat="check:intelligence")
    assert won_world.line(5) == _WON_LINE
    assert won_world.line(6) == (
        'Last turn the check "reading the slate" succeeded (Intelligence 12 against DC 10); that result stands.')
    assert won_world.line(7) == ""


def test_only_the_partys_own_won_checks_are_told(won_world):
    won_world.roll(total=10)                       # failed
    won_world.roll(dc=None)                        # nothing to win
    won_world.roll(who="Bandit Rusk", typed=False)  # not in the party
    won_world.roll(reason="")
    assert won_world.line(1) == "" and won_world.line(2) == ""


@pytest.mark.parametrize("waits, again, rolled", [
    (None, "advantage", "advantage"), ("advantage", None, "advantage"), ("advantage", "advantage", "advantage"),
    ("advantage", "disadvantage", "disadvantage"), (None, None, None)])
@pytest.mark.parametrize("moves", [True, False])
def test_a_hazards_roll_asked_again_elsewhere_is_scored(won_world, monkeypatch, moves, waits, again, rolled):
    """A hazard's damage is bound to its place, and there nobody is any more: the roll itself must not be lost (#2577)."""
    from core.managers import check_damage

    ask = dict(characterName="Pip", stat="check:strength", dc=13, reason="lifting the beam")
    entry = dict(ask, mode=waits, netMode="normal", faces=1, sources=[], damageCheckId="d1")
    assert checks_state.arm_damage("d1", dict(
        stage="armed", waits=True, actor=check_damage.target("Pip")[0], place=["Old_World", "R01"], entry=entry,
        stakes=dict(count=1, sides=4, damageType="piercing"), hazardId="spikes"))
    if moves:
        won_world.go("R02")
    checks_runtime.stage_roll_check(dict(ask, **({"mode": again} if again else {})))
    checks_state.consume_results(1)
    waiting, = checks_state.pending_checks()
    assert waiting["mode"] == rolled and ("damageCheckId" in waiting) is not moves
    assert checks_state.load_checks_state()["damageChecks"]["d1"]["stage"] == ("closed" if moves else "armed")
    checks = checks_runtime.checks
    monkeypatch.setattr(checks, "resolve", lambda sheet, stat, **kw: checks.CheckResult(
        True, stat, "Pip", faces=[9], kept=9, bonus=5, margin=1, total=14, dc=13, success=True))
    assert checks_runtime.settle_pending_rolls("9", [])["settled"]
    assert checks_state.pending_checks() == [] and len(checks_state.consume_results(2)) == 1


@pytest.mark.parametrize("mode, again", [(None, None), (None, "advantage"), ("advantage", None), ("advantage", "advantage")])
@pytest.mark.parametrize("hazard", ["spikes", "thorns"])
def test_a_hazards_roll_left_behind_does_not_swallow_the_next_hazards(won_world, monkeypatch, hazard, mode, again):
    """The party goes on without rolling, and a hazard there asks for the same check: that one is scored, once (#2577)."""
    from core.managers import check_damage

    def arm(check_id, place, hazard_id, mode):
        entry = dict(characterName="Pip", stat="save:dexterity", dc=13, mode=mode, netMode="normal", faces=1, sources=[],
                     reason="crossing", damageCheckId=check_id)
        return checks_state.arm_damage(check_id, dict(
            stage="armed", waits=True, actor=check_damage.target("Pip")[0], place=["Old_World", place], entry=entry,
            stakes=dict(count=1, sides=4, damageType="piercing"), hazardId=hazard_id))
    assert arm("d1", "R01", "spikes", mode)
    won_world.go("R02")
    assert arm("d2", "R02", hazard, again)
    waiting, = checks_state.pending_checks()
    old, new = (checks_state.load_checks_state()["damageChecks"][k] for k in ("d1", "d2"))
    assert (waiting["damageCheckId"], waiting["mode"]) == ("d2", again)
    assert (old["stage"], old["dropReason"], new["stage"]) == ("closed", "left", "armed")
    checks = checks_runtime.checks
    monkeypatch.setattr(checks, "resolve", lambda sheet, stat, **kw: checks.CheckResult(
        True, stat, "Pip", faces=[9], kept=9, bonus=5, margin=1, total=14, dc=13, success=True))
    assert checks_runtime.settle_pending_rolls("9", [])["settled"]
    assert checks_state.pending_checks() == [] and len(checks_state.consume_results(1)) == 1


def test_two_won_checks_are_two_sentences(won_world):
    won_world.roll(who="Scout Kira", typed=False, total=16)
    won_world.roll(total=3)
    won_world.roll("holding the breath of the den", stat="save:constitution", total=15, dc=12)
    won_world.roll(who="Scout Kira", typed=False, total=16)
    won_world.line(1)
    assert won_world.line(2) == (
        _WON_LINE.replace("14", "16") + ' Last turn the check "holding the breath of the den" succeeded '
        "(Constitution saving throw 15 against DC 12); that result stands.")


@pytest.mark.parametrize("who, total, told", [("Pip", 14, True), ("Scout Kira", 14, True), ("Pip", 3, False)])
def test_a_check_won_against_a_hazard_is_told_too(won_world, monkeypatch, who, total, told):
    from core.managers import check_damage

    won_world.roll(total=total)
    for turn in (1, 2, 3):
        won_world.line(turn)
    entry = dict(characterName=who, stat="skill:investigation", dc=11, mode=None, reason="searching the bedding and debris")
    assert checks_state.arm_damage("h1", dict(
        stage="armed", waits=False, actor=check_damage.target(who)[0], place=["Old_World", "R01"], entry=entry,
        stakes=dict(count=1, sides=4, damageType="piercing"), hazardId="spikes"))
    monkeypatch.setattr(check_damage, "_apply", lambda check_id: None)
    assert check_damage._score("h1")["settled"]
    assert won_world.line(4) == "" and won_world.line(5) == (_WON_LINE if told else "")


def test_damage_reminder_uses_booked_result_in_both_requests_and_not_after_load(won_world, monkeypatch):
    import json
    import main
    from core.managers import check_damage
    from utils.capture import live_provider_call

    monkeypatch.setattr(checks_runtime, "LAST_NOTE", "")
    monkeypatch.setattr(main, "_current_state_note", lambda: None)
    won_world.roll(total=3)
    path = Path(checks_state.CHECKS_STATE_PATH)
    sheet = Path("characters/pip.json")
    saved = path.read_bytes(), sheet.read_bytes()
    entry = dict(characterName="Pip", stat="skill:investigation", dc=11, mode=None, reason="opening the sluice")
    assert checks_state.arm_damage("h1", dict(
        stage="armed", waits=False, actor=check_damage.target("Pip")[0], place=["Old_World", "R01"], entry=entry,
        stakes=dict(count=1, sides=4, damageType="piercing"), hazardId="sluice"))
    assert check_damage._score("h1")["settled"]
    assert json.loads(sheet.read_bytes())["hitPoints"] < 9

    class Sent(BaseException):
        pass

    def capture(task, *args, **kw):
        raise Sent(task, kw["messages"])

    monkeypatch.setattr(main, "capture_and_fanout", capture)
    reminder = dict(role="system", content="Engine note: the damage for check result 2 has already been "
                    "taken from the sheet. Do not take it again.")
    for loaded in (False, True):
        if loaded:
            path.write_bytes(saved[0])
            sheet.write_bytes(saved[1])
        scope = live_provider_call.LiveTurnScope()
        monkeypatch.setattr(live_provider_call, "_active_scope", scope)
        note = checks_runtime.check_results_note(1)
        content = "Go on." + note
        rows = checks_state.damage_for_turn(1)
        assert bool(rows) is not loaded
        if rows:
            scope.check_damage_packet = dict(checkNote=note.lstrip("\n"), turnContent=content, rows=rows)
        history = [dict(role="system", content="Rules"), dict(role="user", content=content)]
        draft = json.dumps(dict(narration="Here.", actions=[]))
        normal = dict(candidate=draft, original_response=draft, fixed_response=draft, structure_message="")
        with pytest.raises(Sent) as story:
            main._get_live_ai_response(history, lead_note="Lead")
        with pytest.raises(Sent) as review:
            main.validate_ai_response(draft, "Go on.", "Validate", [], json.loads(Path("party_tracker.json").read_bytes()),
                                      normalization=normal, module_snapshot=dict(module_name="Old_World", nodes={}),
                                      campaign_end=False, lead_note="Lead")
        for sent, task in ((story, "T067"), (review, "T065")):
            called, messages = sent.value.args
            assert called == task
            assert messages.count(reminder) == (0 if loaded else 1)
            assert (messages[-1] == reminder) is not loaded
        assert history == [dict(role="system", content="Rules"), dict(role="user", content=content)]


@pytest.mark.parametrize("effect,expected", [("unhurt", False), ("unconscious", True)])
def test_damage_reminder_only_for_actual_loss_on_the_paired_turn(monkeypatch, effect, expected):
    from core.managers import check_damage

    packet = dict(checkNote="Scores\n", turnContent="Scores\n", rows=[dict(result=1, effect=effect)])
    monkeypatch.setattr(check_damage, "live_packet", lambda: packet)
    messages = [dict(role="user", content="Scores\n")]
    _, note = check_damage.live_receipt_and_reminder(messages, "T067")
    assert bool(note) is expected
    assert not check_damage.live_receipt_and_reminder([], "T067")[1]
    packet["told"] = True
    assert not check_damage.live_receipt_and_reminder(messages, "T067")[1]


def test_leaving_the_place_and_a_fight_end_a_won_check(won_world):
    won_world.roll()
    won_world.line(1)
    won_world.line(2)
    won_world.go("R02")
    assert checks_runtime.won_before_line(2) == ""
    won_world.go("R01")  # a move that was not made: it was never spent
    assert checks_runtime.won_before_line(2) == _WON_LINE
    checks_state.spend_standing_checks()
    assert checks_runtime.won_before_line(2) == ""
    # A fight in the reply that was told the result, with another check scored just before it.
    won_world.roll()
    won_world.line(3)
    won_world.roll()
    checks_state.spend_standing_checks()
    assert checks_runtime.check_results_note(4) and won_world.line(4) == "" and won_world.line(5) == ""
    before = Path(checks_state.CHECKS_STATE_PATH).stat().st_mtime_ns
    checks_state.spend_standing_checks()
    assert Path(checks_state.CHECKS_STATE_PATH).stat().st_mtime_ns == before


def test_a_load_brings_back_what_its_save_held(won_world):
    import json

    path = Path(checks_state.CHECKS_STATE_PATH)
    won_world.roll()
    won_world.line(1)
    saved = path.read_bytes()
    assert won_world.line(2) == _WON_LINE and won_world.line(3) == ""
    path.write_bytes(saved)
    assert won_world.line(2) == _WON_LINE
    # A save from before this record knows the result's line only.
    old = json.loads(saved)
    del old["delivered"]["won"]
    path.write_text(json.dumps(old))
    assert won_world.line(2) == "" and won_world.line(3) == ""


_HERE_END = (" achieved is done and needs no check again. If the story has undone it since, or the player now tries something "
             "else, the usual check rules apply, even when the skill and the DC are the same.")
_HERE_SEARCH = '"searching the bedding and debris" (Investigation 14 against DC 11)'
_HERE_LINE = "Won earlier at this place, by the game's own record: " + _HERE_SEARCH + ". What this check" + _HERE_END


def test_a_deed_done_stays_done_at_its_place(won_world):
    here = checks_runtime.won_here_line
    won_world.roll()
    assert here(4) == ""  # scored, and no turn was told it yet
    assert won_world.line(4) == "" and here(4) == ""  # the turn that is told the result
    assert won_world.line(5) == _WON_LINE and here(5) == ""  # one sentence for one check
    for turn in (6, 7, 30):
        assert won_world.line(turn) == "" and here(turn) == _HERE_LINE
    won_world.go("R02")
    assert here(30) == ""
    won_world.go("R01")
    checks_state.spend_standing_checks()  # a fight does not undo it
    assert here(30) == _HERE_LINE
    won_world.roll("reading the slate", who="Scout Kira", typed=False, total=12, dc=10, stat="check:intelligence")
    assert here(30) == _HERE_LINE
    won_world.line(31), won_world.line(32), won_world.line(33)
    assert here(33) == _HERE_LINE.replace(". What this check", '; "reading the slate" (Intelligence 12 against DC 10). What these checks')
    # A later failure for the same words takes nothing away; a later win takes the older one's place, as the newest.
    won_world.roll(total=3)
    assert here(33).count(_HERE_SEARCH) == 1
    won_world.roll(total=18)
    for turn in (34, 35, 36):
        won_world.line(turn)
    assert here(36).index("reading the slate") < here(36).index("(Investigation 18 against DC 11)") and _HERE_SEARCH not in here(36)


@pytest.mark.parametrize("stat, kept", [
    ("skill:investigation", True), ("skill:animal-handling", True), ("check:strength", True), ("skill:stealth", False),
    ("skill:perception", False), ("skill:insight", False), ("save:wisdom", False), ("initiative", False)])
def test_what_holds_for_the_moment_is_not_kept_for_the_place(won_world, stat, kept):
    won_world.roll(stat=stat)
    won_world.line(1)
    assert "that result stands" in won_world.line(2)
    won_world.line(3)
    assert bool(checks_runtime.won_here_line(3)) is kept is bool(checks_state.load_checks_state().get("placeWon"))


def test_a_place_keeps_its_newest_won_checks(won_world):
    won_world.roll("opening the first door")
    won_world.go("R02")
    for number in range(9):
        won_world.roll(f"lifting stone {number}")
    for turn in (1, 2, 3):
        won_world.line(turn)
    line = checks_runtime.won_here_line(3)
    assert "stone 0" not in line and [line.count(f"lifting stone {number}\"") for number in range(1, 9)] == [1] * 8
    won_world.go("R01")
    assert "opening the first door" in checks_runtime.won_here_line(3)


def test_an_older_save_has_no_deeds_and_a_load_brings_back_its_own(won_world):
    import json

    path = Path(checks_state.CHECKS_STATE_PATH)
    assert checks_runtime.won_here_line(1) == "" and checks_runtime.won_notes("Old_World", "SQ001", ["R01"]) == []
    checks_state.add_result("a line from an older build")
    assert "placeWon" not in json.loads(path.read_text()) and checks_runtime.won_here_line(1) == ""
    saved = path.read_bytes()
    won_world.roll()
    for turn in (1, 2, 3):
        won_world.line(turn)
    assert checks_runtime.won_here_line(3) == _HERE_LINE
    path.write_bytes(saved)
    assert checks_runtime.won_here_line(3) == ""


def test_the_journal_reads_a_won_check_where_it_happened_in_the_log(won_world, monkeypatch):
    import copy
    import json
    from utils import quest_player_formatter

    def log(*texts):
        entries = [dict(kind="note" if i else "started", text=text) for i, text in enumerate(texts)]
        Path("live_state.json").write_text(json.dumps(dict(format="nql-live-state", quests=[
            dict(id="quest:Old_World/SQ001", status="started", log=entries), dict(id="quest:Old_World/SQ002", status="unstarted")])))
        return entries

    party = json.loads(Path("party_tracker.json").read_text())
    party["worldConditions"]["currentLocation"] = "The Den"
    Path("party_tracker.json").write_text(json.dumps(party))
    log()
    won_world.roll("lifting the bar")
    log("The bell is broken.")
    won_world.roll("hanging the clapper", who="Scout Kira", typed=False)
    won_world.roll("ringing it")
    entries = log("The bell is broken.", "It rings.")
    den = lambda what: dict(kind="note", text=f"Done at The Den, by a check the party won: {what}.")
    quest = dict(id="SQ001", title="The Bell", description="Mend it.", status="in progress", log=entries, involvedLocations=["R01"])
    quests = dict(SQ001=quest, SQ002=dict(quest, id="SQ002", log=[]), SQ003=dict(quest, status="completed"),
                  SQ004=dict(quest, involvedLocations=["R02"]), PP001=dict(quest, id="PP001", involvedLocations=None))
    before = copy.deepcopy(quests)
    told = quest_player_formatter._with_won_checks("Old_World", quests)
    assert told["SQ001"] == dict(quest, log=[
        den("lifting the bar"), entries[0], den("hanging the clapper"), den("ringing it"), entries[1]])
    assert [row["text"] for row in told["SQ002"]["log"]] == [
        den(what)["text"] for what in ("lifting the bar", "hanging the clapper", "ringing it")]
    assert all(told[name] is quests[name] for name in ("SQ003", "SQ004", "PP001")) and quests == before
    assert quest_player_formatter._with_won_checks("Another_World", quests) == before
    # The writer's request has the notes; the saved journal and its digest are those of the plot.
    sent = []
    monkeypatch.setattr(quest_player_formatter, "format_quest_batch", lambda batch: sent.append(batch) or {k: "Text." for k in batch})
    plot = dict(plotPoints=[dict(quests["PP001"], sideQuests=[quest])])
    built = quest_player_formatter._build_player_quests("Old_World", plot, "digest")
    assert sent[0]["SQ001"] == told["SQ001"] and built["sourceDigest"] == "digest"
    assert built["quests"]["PP001"]["sideQuests"]["SQ001"]["playerDescription"] == "Text."
    # An unreadable record leaves the journal as it was.
    monkeypatch.setattr(checks_state, "load_checks_state", Mock(side_effect=OSError("x")))
    assert quest_player_formatter._with_won_checks("Old_World", quests) is quests
    assert checks_runtime.won_here_line(3) == ""


@pytest.mark.parametrize("reason, told", [
    ("carefully searching the bedding and debris",) * 2, ("Bring Gareth out: a last try!",) * 2,
    ("SEARCHING THE DEN. (The badge?)",) * 2, ("die Truhe \u00f6ffnen",) * 2,
    ('searching for "Sila" and \u201cKael\u201d', "searching for 'Sila' and 'Kael'"),
    ("searching the den\r\nand\tthe  heap\x07\u2028again", "searching the den and the heap again"),
    ("searching " + "the heap " * 20 + "again", "searching" + " the heap" * 12),
    ("a" * 119 + " b c", "a" * 119), ("a" * 118 + " b c", "a" * 118 + " b"), ("a" * 130, "a" * 120),
    (" \n ", None), ("\x00", None)])
def test_the_reason_of_a_won_check_is_quoted_and_never_read(won_world, reason, told):
    won_world.roll(reason, who="Scout Kira", typed=False)
    won_world.line(1)
    assert told is None or len(told) <= 120
    assert won_world.line(2) == ("" if told is None else _WON_LINE.replace("searching the bedding and debris", told))


@pytest.mark.parametrize("history, heard", [([], False), (["one"], True), (["one", "two"], False)])
def test_the_reviewer_hears_a_won_check_after_the_plot_record(won_world, restored_scene, monkeypatch, history, heard):
    import json
    import main

    won_world.go("R01")
    won_world.roll()
    won_world.line(0)
    won_world.line(1)
    assemble = main._assemble_validation_messages
    _scene_inputs(restored_scene[0], "Old_World", "R", monkeypatch)
    monkeypatch.setattr(main, "_assemble_validation_messages", assemble)

    class Sent(BaseException):
        pass

    def capture(task, *args, **kw):
        assert task == "T065"
        raise Sent(kw["messages"])

    monkeypatch.setattr(main, "capture_and_fanout", capture)
    draft = json.dumps(dict(narration="Here.", actions=[]))
    normal = dict(candidate=draft, original_response=draft, fixed_response=draft, structure_message="")
    party = json.loads(Path("party_tracker.json").read_text())
    talk = [message for reply in history for message in (
        dict(role="user", content="Dungeon Master Note: x Player: Go on."), dict(role="assistant", content=reply))]
    with pytest.raises(Sent) as sent:
        main.validate_ai_response(draft, "I take the slate.", "Validate", talk, party, normalization=normal,
                                  module_snapshot=dict(module_name="Old_World", nodes={}), campaign_end=False)
    messages = sent.value.args[0]
    at = [i for i, message in enumerate(messages) if "that result stands" in message["content"]]
    assert len(at) == heard
    if heard:
        assert messages[at[0]] == dict(role="system", content=_WON_LINE)
        assert messages[at[0] - 1]["content"].startswith("Canonical plot data for the current module follows.")
        assert messages[at[0] + 1]["content"].startswith("Canonical location records for this review follow.")


def _voice_packet(ident="kira", name="Scout Kira", evidence=None):
    return dict(npc=dict(id=ident, name=name), mode="OUT_OF_COMBAT", beat=dict(id="beat", relationshipEvidence=evidence),
                relationship=dict(counterpartyId="pip"), scene=dict(module="M", locationId="NC02"),
                working=dict(currentGoal="", openQuestion="", moodTags=[], expiresAfterTurn=None))


def test_companion_request_ends_with_the_ways_and_a_new_list_asks_again(monkeypatch):
    import copy
    from types import SimpleNamespace as Box
    from utils.capture import live_provider_call as live

    monkeypatch.setattr(voice_service, "validate_packet", copy.deepcopy)
    monkeypatch.setattr(voice_service, "validate_thought_response", lambda raw, packet: dict(
        thought="t", say="s", do="d", want="w", affinityEvent=None))
    monkeypatch.setattr(voice_service.model_config, "get_provider", lambda: "openai")
    monkeypatch.setattr(voice_service.model_config, "COMPANION_DIARY_ENABLED", False, raising=False)
    sent = []

    def capture(task, fn, **kw):
        sent.append(kw["messages"])
        if len(sent) == 1:
            raise ValueError("a first reply that breaks the contract")
        return Box(model="m", usage=None, choices=[Box(message=Box(content="{}"))])

    service = voice_service.NpcVoiceService(capture_fn=capture)
    scope = live.LiveTurnScope()
    monkeypatch.setattr(live, "get_live_turn_scope", lambda: scope)

    def ask(packets, **ways):
        sent.clear()
        handle = service.dispatch_batch(packets, parent_scope=scope, completion_required=True, **ways)
        assert len(handle.collect_to_completion(lambda *a: None).results) == len(packets)
        return sent[:]

    kira, gareth = _voice_packet(evidence=dict(summary="Pip helped.")), _voice_packet("gareth", "Ranger Gareth")
    line = dict(role="user", content=_WAYS_KIRA)
    first, again, classified = ask([kira], ways=_GROVE)
    assert first[-1] == again[-1] == line and len(again) == len(first) + 1  # the retry has it too, still last
    assert line not in classified  # the small relationship question does not
    assert ask([kira], ways=_GROVE) == []  # the same beat and list: the kept answer
    sent.append(None)  # no failing first reply from here on
    monkeypatch.setattr(voice_service, "_classification_prompt_text", lambda: "C")
    other = service._cache_key(kira, "openai", None, _CAVE)
    assert len({other, service._cache_key(kira, "openai", None, _GROVE), service._cache_key(kira, "openai")}) == 3
    plain = voice_service.build_messages(gareth)
    assert voice_service.build_messages(gareth, ways=None) == plain and "ways" not in service._cache_key(kira, "openai")
    assert voice_service.build_messages(gareth, ways=_GROVE) == plain + [
        dict(role="user", content=_WAYS_KIRA.replace("Scout Kira", "Ranger Gareth"))]


@pytest.mark.parametrize("ways", [None, _GROVE])
def test_every_dispatch_of_the_companion_stage_carries_the_ways(monkeypatch, ways):
    """Without old memories, and after a memory search that worked, found nothing to use, or failed."""
    from core.npc import episode_recall
    from utils.capture import live_provider_call as live

    scope = live.LiveTurnScope()
    monkeypatch.setattr(live, "get_live_turn_scope", lambda: scope)
    monkeypatch.setattr(voice_context, "validate_packet", lambda packet: packet)
    packet = dict(_voice_packet(), context={})
    monkeypatch.setattr(voice_context, "build_ooc_packets_for_turn", lambda **kw: [packet])

    def fail(*args, **kw):
        raise ValueError("no search")

    want = dict(ways=ways) if ways else {}
    for memories, search in ((None, None), (({}, "NC02"), lambda *a, **kw: {}), (({}, "NC02"), lambda *a, **kw: None),
                             (({}, "NC02"), fail)):
        monkeypatch.setattr(voice_context.PreparedOocVoiceHandle, "_recall_candidates", lambda self, packets: memories)
        monkeypatch.setattr(episode_recall, "select_recalled_episodes", search)
        service = Mock()
        handle = voice_context.run_ooc_voice_stage(
            party_tracker_data=dict(module="M", partyNPCs=[dict(name="Scout Kira")]), player_name="Pip", raw_input="Which way?",
            location_data={}, conversation_prefix=[], path_manager=None, service=service, relationship_store=Mock(),
            **(dict(ways=ways) if ways else {}))
        handle.collect(lambda *a: None)
        (sent,) = service.dispatch_batch.call_args_list
        assert sent.kwargs == dict(parent_scope=scope, completion_required=True, **want)
    # The rarer ways into the same call: no authority for a search, no thread for it, its time limit.
    source = ast.parse(Path(voice_context.__file__).read_text(encoding="utf-8"))
    stage = next(n for n in source.body if isinstance(n, ast.ClassDef) and n.name == "PreparedOocVoiceHandle")
    calls = [n for n in ast.walk(stage) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "dispatch_batch"]
    assert len(calls) == 7 and all(ast.unparse(c.keywords[-1]) == "**self._ways" for c in calls)


def test_player_turn_gives_the_companions_the_same_ways():
    """The game loop's own statements for the companion call."""
    tree = ast.parse((Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8"))
    loop = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_main_game_loop")
    block = next(n.body for n in ast.walk(loop) if isinstance(n, ast.Try)
                 and any(ast.unparse(s).startswith("npc_voice_batch = run_ooc_voice_stage(") for s in n.body))
    code = compile(ast.Module([s for s in block if not isinstance(s, ast.ImportFrom)], []), "voice", "exec")
    for ends, listed, failed in ((False, _GROVE, False), (False, None, True), (True, None, False)):
        stage, ways = Mock(), Mock(return_value=listed)
        party = dict(module="Old World")
        exec(code, dict(run_ooc_voice_stage=stage, _turn_ways=ways, project=lambda m, l: l, party_tracker_data=party,
                        module_creation_prompt="New" if ends else "", should_inject_creation_prompt=False,
                        player_name_actual="Pip", user_input_text="Which way?", location_data={}, path_manager=None,
                        conversation_history=[1], check_continuation=False, check_failed=failed, companion_voices_enabled=True))
        ways.assert_called_once_with(party, check_failed=failed, campaign_end=ends)
        assert stage.call_args.kwargs.get("ways", "none given") == (listed or "none given")
    # The mark is read for the turn the results were just handed to.
    turn = [ast.unparse(s) for n in ast.walk(loop) if hasattr(n, "body") and isinstance(n.body, list) for s in n.body]
    told = next(i for i, t in enumerate(turn) if t.startswith("check_note = check_results_note(check_turn"))
    assert "check_failed = failed_for_turn(check_turn)" in turn[told:told + 5]


def test_only_a_local_open_independent_puzzle_gives_its_end(tmp_path):
    import json
    from core.nql import event_xp
    from core.generators.module_generator import location_declaration_schema

    folder, module = _levelled_forges(tmp_path, puzzles=("minor", "standard"))
    path = folder / "module_declaration.json"
    data = json.loads(path.read_text())
    live = dict(format="nql-live-state", occupants=[])
    party = dict(module=module, worldConditions=dict(currentLocationId="A02"))
    origin = lambda paid: event_xp._origin(tmp_path, party, live, paid)
    before = origin({})
    assert before.with_puzzle_ends(None) is None
    first, second = data["puzzles"]
    first["solvedWhen"] = "the first flue draws"
    second["solvedWhen"] = "all three fires burn"
    data["puzzles"].append(dict(second, id="remote", locationId="A01", solvedWhen="a distant gate opens"))
    path.write_text(json.dumps(data))
    here = origin({})
    assert here.context() == before.context() and here == before
    one = 'Engine note: the puzzle "The flue 0" here is open. It is solved when the first flue draws, and not before.'
    two = 'Engine note: the puzzle "The flue 1" here is open. It is solved when all three fires burn, and not before.'
    assert here.with_puzzle_ends("Earlier.") == "Earlier. " + one + " " + two
    done = {event_xp._puzzle_key(module, "PZ0"): dict(source="puzzle", xp=0)}
    assert origin(done).with_puzzle_ends(None) == two
    done[event_xp._puzzle_key(module, "PZ1")] = dict(source="puzzle", xp=0)
    assert origin(done).with_puzzle_ends("Earlier.") == "Earlier."
    data["puzzles"].append(dict(first))
    path.write_text(json.dumps(data))
    assert origin({}).with_puzzle_ends(None) == two  # neither duplicate gets through
    for links in (False, True):
        assert "solvedWhen" not in location_declaration_schema(include_item_links=links)["puzzles"]["items"]["properties"]


def test_a_linked_puzzle_loads_without_using_the_authored_end(tmp_path):
    import json
    from core.nql import event_xp
    from core.validation.module_hazards import read_puzzles

    folder, module = _levelled_forges(tmp_path, puzzles=("hound",))
    path = folder / "module_declaration.json"
    data = json.loads(path.read_text())
    data["puzzles"][0]["solvedWhen"] = "the hound leaves"
    path.write_text(json.dumps(data))
    assert read_puzzles(folder) == (tuple(data["puzzles"]), ())
    place = f"loc:{module}/B01"
    oid = f"occ:{module}/B01/slag_hound"
    rows = {oid: dict(location=place, kind="creatures", type="slag_hound")}
    puzzles = event_xp._puzzles(tmp_path, module, place, rows, {}, {"slag_hound": 1})
    linked, = puzzles
    assert linked.linked_id == oid and linked.price == 50 and not linked.solved
    assert event_xp.Origin(module, place, (), (), puzzles).with_puzzle_ends(None) is None


def test_invalid_optional_puzzle_end_does_not_remove_the_puzzle(tmp_path):
    import json
    from core.validation.module_hazards import read_puzzles

    folder, _ = _levelled_forges(tmp_path)
    path = folder / "module_declaration.json"
    data = json.loads(path.read_text())
    before = read_puzzles(folder)
    for value in (None, 2, "", "a\nb", "x" * 241):
        data["puzzles"][0]["solvedWhen"] = value
        path.write_text(json.dumps(data))
        assert read_puzzles(folder) == before
    data["puzzles"][0]["xpTier"] = "invalid"
    path.write_text(json.dumps(data))
    assert not read_puzzles(folder)[0]


def test_t026_still_drops_a_puzzle_with_an_unrequested_end():
    from core.generators.module_generator import capture_location_declarations

    rooms = [dict(locationId="B01", monsters=[dict(name="Slag Hound")])]
    slot = dict(kind="monster", index=0, resolution="standDown")
    for reward in (dict(xpTier="minor"), dict(rewardSlot=slot), dict(rewardSlot=slot, xpTier="minor")):
        row = dict(id="flue", locationId="B01", label="Flue", **reward)
        assert len(capture_location_declarations("K001", rooms, dict(puzzles=[row]))) == 1
        for value in (None, "the flue draws"):
            extra = dict(row, solvedWhen=value)
            assert capture_location_declarations("K001", rooms, dict(puzzles=[extra])) == []


def test_puzzle_end_appends_only_to_the_two_request_notes(monkeypatch, restored_scene):
    import json
    import main
    import model_config
    from core.nql.event_xp import Origin, Puzzle

    assemble = main._assemble_validation_messages
    _scene_inputs(restored_scene[0], "Old_World", "R", monkeypatch)
    monkeypatch.setattr(main, "_assemble_validation_messages", assemble)
    monkeypatch.setattr(main, "_current_state_note", lambda: None)
    monkeypatch.setattr(model_config, "MODEL_PROVIDER", "openai")
    draft = json.dumps(dict(narration="Here.", actions=[]))
    normal = dict(candidate=draft, original_response=draft, fixed_response=draft, structure_message="")
    party = dict(module="Old_World", partyMembers=[], partyNPCs=[],
                 worldConditions=dict(currentAreaId="R", currentLocationId="R01"))
    history = [dict(role="system", content="Rules"), dict(role="user", content="Wait")]
    before = json.dumps(history)
    sent = []

    class Sent(BaseException):
        pass

    def capture(task, *args, **kwargs):
        sent.append((task, kwargs["messages"]))
        raise Sent

    monkeypatch.setattr(main, "capture_and_fanout", capture)

    def requests(end, label="Forges"):
        sent.clear()
        puzzles = (Puzzle("a", label, False, 50, solved_when=end),
                   Puzzle("b", "Seal", True, 0, solved_when=end),
                   Puzzle("c", "Guard", False, 50, "hound", "standDown", end))
        origin = Origin("Old_World", "loc:Old_World/R01", (), (), puzzles)
        with pytest.raises(Sent):
            main._get_live_ai_response(history, detached_context={"status": Mock()}, event_origin=origin, lead_note="S")
        with pytest.raises(Sent):
            main.validate_ai_response(draft, "Wait", "Validate", [], party, normalization=normal,
                                      module_snapshot=dict(module_name="Old_World", nodes={}), campaign_end=False,
                                      event_origin=origin, lead_note="R")
        assert json.dumps(history) == before
        assert [task for task, _ in sent] == ["T067", "T065"]
        return [messages for _, messages in sent]

    def wire(pair):
        return json.dumps(pair, ensure_ascii=False).encode("utf-8")

    baseline = requests("")
    for end in ("\ud800", "\x00\t\x81", "\u202e", "a\u2028b", "\u2026" * 81):
        assert wire(requests(end)) == wire(baseline)
    for label in ("Flue\ud800", "\x00", "A\u2028B", "\u2026" * 34):
        assert wire(requests("all flames burn", label)) == wire(requests("", label))
    for messages, index in zip(requests("all flames burn", "Flue\u2014A"), (-1, -3)):
        assert 'the puzzle "Flue--A" here is open.' in messages[index]["content"]

    story = ' Engine note: the puzzle "Forges" here is open. It is solved when all three fires burn, and not before.'
    review = (' Engine note: the puzzle "Forges" here is open. It counts as solved once all three fires burn, '
              'by any means that brings that about, and not before.')
    for end, cleaned in (("all three fires burn", "all three fires burn"),
                         ("\ud800all three\x00 fires burn", "all three fires burn"), ("\u2026" * 80, "." * 240)):
        expected = [list(messages) for messages in baseline]
        for messages, index, note, suffix in ((expected[0], -1, "S", story), (expected[1], -3, "R", review)):
            assert messages[index]["content"] == note
            messages[index] = dict(messages[index], content=note + suffix.replace("all three fires burn", cleaned))
        assert wire(requests(end)) == wire(expected)


def test_storyteller_note_is_the_last_message_of_its_request_only(tmp_path, monkeypatch):
    import copy
    import json
    import main
    from types import SimpleNamespace as Box
    from unittest.mock import Mock

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(main, "_current_state_note", lambda: None)
    sent = []

    class Sent(BaseException):
        pass

    def capture(task, *args, **kw):
        sent.append(kw["messages"])
        raise Sent

    monkeypatch.setattr(main, "capture_and_fanout", capture)
    history = [dict(role="system", content="Rules"), dict(role="user", content="Hello."),
               dict(role="assistant", content="Hi."), dict(role="user", content="Where to?")]
    before = copy.deepcopy(history)
    # An event block goes before the player's words, not between them and the note.
    event = Box(context=lambda: "EVENT", puzzles=(), reward_note="")
    for origin in (None, event):
        sent.clear()
        for note in ({}, dict(lead_note=None), dict(lead_note=_STORY_K1)):
            with pytest.raises(Sent):
                main._get_live_ai_response(history, detached_context={"status": Mock()}, event_origin=origin, **note)
        plain, none, noted = sent
        assert plain == none and noted == plain + [dict(role="user", content=_STORY_K1)]
        if origin:
            assert [m["content"] for m in plain if m["content"] in ("EVENT", "Where to?")] == ["EVENT", "Where to?"]
    # The call log names the note of its own entry; its message list is the copy made before the note.
    reply = Box(model="m", choices=[Box(message=Box(content='{"narration": "North.", "actions": []}'))],
                usage=Box(prompt_tokens=1, completion_tokens=1, total_tokens=2))
    monkeypatch.setattr(main, "capture_and_fanout", lambda *args, **kw: reply)
    for note in ({}, dict(lead_note=_STORY_K1)):
        main._get_live_ai_response(history, detached_context={"status": Mock()}, **note)
    rows = [json.loads(line) for line in Path("debug/api_captures/api_calls_master.jsonl").read_text().splitlines()]
    assert [row["endpoint"] for row in rows] == ["main_dm"] * 2
    assert "lead_note" not in rows[0]["metadata"] and rows[1]["metadata"].pop("lead_note") == _STORY_K1
    assert rows[0]["request"] == rows[1]["request"] and rows[0]["metadata"].keys() == rows[1]["metadata"].keys()
    assert history == before


@pytest.mark.parametrize("provider", ["openai", "lmstudio"])
def test_reviewer_note_sits_before_the_players_words_and_the_draft(tmp_path, monkeypatch, restored_scene, provider):
    """And the deeds done at this place after it, as the last words of the engine."""
    import json
    import main
    import model_config

    assemble = main._assemble_validation_messages
    _scene_inputs(restored_scene[0], "Old_World", "R", monkeypatch)
    voice = dict(role="system", content="VOICE")

    def with_voice(*args, **kw):
        messages = assemble(*args, **kw)
        at = max(i for i, m in enumerate(messages) if m["content"] == "Wait")
        return messages[:at] + [voice] + messages[at:]

    monkeypatch.setattr(main, "_assemble_validation_messages", with_voice)
    monkeypatch.setattr(model_config, "MODEL_PROVIDER", provider)
    sent = []

    class Sent(BaseException):
        pass

    def capture(task, *args, **kw):
        assert task == "T065"
        sent.append(kw["messages"])
        raise Sent

    monkeypatch.setattr(main, "capture_and_fanout", capture)
    draft = json.dumps(dict(narration="Here.", actions=[]))
    normal = dict(candidate=draft, original_response=draft, fixed_response=draft, structure_message="")
    party = dict(module="Old_World", partyMembers=[], partyNPCs=[],
                 worldConditions=dict(currentAreaId="R", currentLocationId=restored_scene[0]["locationId"]))
    for note in ({}, dict(lead_note=None), dict(lead_note=_REVIEW_R4B)):
        with pytest.raises(Sent):
            main.validate_ai_response(draft, "Wait", "Validate", [], party, normalization=normal,
                                      module_snapshot=dict(module_name="Old_World", nodes={}), campaign_end=False, **note)
    plain, none, noted = sent
    tail = 3 if provider == "lmstudio" else 2
    assert plain == none and plain[-tail - 1] == voice and [m["content"] for m in plain[-tail:]][:2] == ["Wait", draft]
    assert noted == plain[:-tail] + [dict(role="system", content=_REVIEW_R4B)] + plain[-tail:]
    monkeypatch.setattr(checks_runtime, "current_place", lambda: ("Old_World", "R01"))
    checks_state.add_result("x", won=dict(stat="skill:investigation", total=14, dc=11, place=["Old_World", "R01"],
                                          reason="searching the bedding and debris"))
    for turn in (-3, -2, -1):
        checks_state.consume_results(turn)
    for note in ({}, dict(lead_note=_REVIEW_R4B)):
        with pytest.raises(Sent):
            main.validate_ai_response(draft, "Wait", "Validate", [], party, normalization=normal,
                                      module_snapshot=dict(module_name="Old_World", nodes={}), campaign_end=False, **note)
    deeds = [dict(role="system", content=_HERE_LINE)]
    assert sent[3:] == [plain[:-tail] + deeds + plain[-tail:], noted[:-tail] + deeds + noted[-tail:]]


@pytest.mark.parametrize("player_turn", [True, False])
def test_every_draft_and_review_of_one_turn_carries_the_same_frozen_leads(monkeypatch, player_turn):
    """Only the player's own turn; a follow-up in the same scope (after a fight, on arrival) has none."""
    import json
    import main
    from core.nql import event_xp
    from utils.capture.live_provider_call import LiveTurnScope

    drafts, reviews = [], []
    draft = json.dumps(dict(narration="Here.", actions=[dict(action="updateTime", parameters=dict(timeEstimate=5))]))
    monkeypatch.setattr(event_xp, "freeze", lambda *a, **kw: None)
    monkeypatch.setattr(main, "_build_dm_review_request", lambda history, *a, **kw: list(history))
    monkeypatch.setattr(main, "_get_live_ai_response", lambda history, **kw: drafts.append(kw) or draft)
    monkeypatch.setattr(main, "status_retrying", lambda *a: None)
    monkeypatch.setattr(main.status_manager, "update_status", lambda *a, **kw: None)

    def review(*args, **kw):
        reviews.append(kw)
        return (False, "Say it again.") if len(reviews) < 3 else (True, args[0])

    monkeypatch.setattr(main, "validate_ai_response", review)
    scope = LiveTurnScope()
    assert scope.lead_notes is None and scope.languages_note is None
    scope.lead_notes, scope.morning_notes, scope.languages_note = ("S", "R"), ("MS", "MR"), "LR"
    party = dict(module="Old_World", partyMembers=[], partyNPCs=[],
                 worldConditions=dict(currentAreaId="R", currentLocationId="R01"))
    history = [dict(role="user", content="Where to?")]
    result = main._review_dm_candidate(
        None, accepted_history=history, player_input="Where to?", party=party, validation_prompt="V",
        npc_voice_batch=None, invocation_claim=None, live_turn_scope=scope, path_manager=None, location_graph=None,
        module_snapshot=dict(module_name="Old_World", nodes={}, edges={}, read_errors=[]), campaign_end=False,
        turn_roster={}, player_turn=player_turn)
    assert result["status"] == "accepted" and len(drafts) == len(reviews) == 3
    # The languages are for the reviewer alone, and stand last.
    want = ("S MS", "R MR LR") if player_turn else (None, None)
    assert {(a.get("lead_note"), b.get("lead_note")) for a, b in zip(drafts, reviews)} == {want}
    assert history == [dict(role="user", content="Where to?")] and '"S"' not in json.dumps(result, default=str)


def test_player_turn_freezes_its_leads_before_the_review():
    """The game loop's own statement, run with each kind of turn."""
    from types import SimpleNamespace as Box

    tree = ast.parse((Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8"))
    loop = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_main_game_loop")
    block = next(n.body for n in ast.walk(loop) if isinstance(n, ast.Try)
                 and any("live_turn_scope.lead_notes" in ast.unparse(s).split("=")[0] for s in n.body))
    texts = [ast.unparse(s) for s in block]
    freeze = next(i for i, t in enumerate(texts) if t.startswith("live_turn_scope.lead_notes"))
    review = next(i for i, t in enumerate(texts) if t.startswith("review_result = _review_dm_candidate("))
    assert freeze + 1 < review and "player_turn=True" in texts[review]
    code = compile(ast.Module([block[freeze]], []), "freeze", "exec")
    plain = dict(kept_result=False, check_note="", check_failed=False, module_creation_prompt="", should_inject_creation_prompt=False)
    for change, rolls, ends in (({}, False, False), (dict(kept_result=True), True, False),
                                (dict(kept_result=True, check_failed=True), True, False),
                                (dict(check_note="\nCHECK RESULTS"), True, False),
                                (dict(module_creation_prompt="New"), False, True),
                                (dict(should_inject_creation_prompt=True), False, True)):
        env = dict(plain, live_turn_scope=Box(), party_tracker_data="party",
                   _turn_lead_notes=lambda party, **kw: (party, kw)) | change
        exec(code, env)
        assert env["live_turn_scope"].lead_notes == (
            "party", dict(settles_roll=rolls, check_failed=env["check_failed"], campaign_end=ends))
        env["_turn_morning_notes"] = lambda party, **kw: (party, kw)
        exec(compile(ast.Module([block[freeze + 1]], []), "freeze", "exec"), env)
        assert env["live_turn_scope"].morning_notes == ("party", dict(settles_roll=rolls, campaign_end=ends))
        env["_turn_languages_note"] = lambda party, **kw: (party, kw)
        exec(compile(ast.Module([block[freeze + 2]], []), "freeze", "exec"), env)
        assert env["live_turn_scope"].languages_note == ("party", dict(campaign_end=ends))


@pytest.fixture
def leaving_the_ossuary(tmp_path, monkeypatch):
    """The party has left E06; its departure (T016, T015, the commit) is still open. Returns (run, area, journal)."""
    import json
    import shutil
    from types import SimpleNamespace as Box
    from core.ai import action_handler, adv_summary

    root = Path(__file__).parents[1]
    shutil.copytree(root / "schemas", tmp_path / "schemas")
    area = tmp_path / "modules/Keep_of_Doom/areas/TCD001.json"
    area.parent.mkdir(parents=True)
    shipped = (root / "modules/Keep_of_Doom/areas/TCD001_BU.json").read_bytes()
    assert shipped.count(b"the walls and decor of the chamber") == 1  # a game begun before 1.2.49 has the accent
    area.write_bytes(shipped.replace(b"the walls and decor of the chamber", b"the walls and d\\u00e9cor of the chamber"))
    monkeypatch.chdir(tmp_path)
    entry = dict(date="1492 Springmonth 1", time="13:31:00", location="Forgotten Ossuary", summary=None, id="e")
    action_handler._write_location_transition_checkpoint(dict(
        version=2, kind="current_transition", operation_id="op", origin_area_id="TCD001", origin_location_id="E06",
        destination_location_id="E07", destination_location_name="Relic Chamber", deferred_actions=dict(actions=[]),
        departure_summary=dict(status="pending", text=None),
        departure_commit=dict(status="pending", area_path="modules/Keep_of_Doom/areas/TCD001.json",
                              journal_entry_index=0, journal_entry_after=entry)))
    party = dict(module="Keep_of_Doom", worldConditions=dict(year=1492, month="Springmonth", day=1, time="13:31:00"))
    Path("party_tracker.json").write_text(json.dumps(party))
    context = dict(origin_history_segment=[], origin_party_tracker=party, origin_location_info=dict(name="Forgotten Ossuary"))

    def run(word, summary="They left."):
        asked = []

        def reply(task, _call, messages=None, **kw):
            asked.append(task)
            if task == "T016":
                text = summary
            else:
                sent = messages[0]["content"].split("Current Location JSON:")[1].lstrip()
                text = json.dumps(json.JSONDecoder().raw_decode(sent)[0])
                assert text.count("d\\u00e9cor") == 1  # the prompt shows the author's word as an escape
                text = text.replace("d\\u00e9cor", word)
            return Box(choices=[Box(message=Box(content=text))])

        monkeypatch.setattr(adv_summary, "capture_and_fanout", reply)
        action_handler.resolve_current_transition_departure("op", context)
        return asked

    def read(path):
        return json.loads(Path(path).read_text(encoding="utf-8"))

    return run, lambda: next(l for l in read(area)["locations"] if l["locationId"] == "E06"), read


@pytest.mark.parametrize("word,stored", [
    ("d\\u00e9cor", "d\u00e9cor"),
    ("d\\u0000e9cor", "de9cor"),  # #2608: what stopped the live game, as far as the saved file shows it
    ("d\\u007fecor", "decor"),
    ("d\\u2019cor", "d'cor"),
    ("d\\u201ccor", 'd"cor'),
    ("d\\u2014cor", "d--cor"),
    ("de\\u0301cor", "d\u00e9cor"),
    ("d\u2019cor", "d'cor"),  # a raw character was always replaced before the reply is parsed
    ("d\\ud83dcor", "dcor"),  # half an emoji: no UTF-8 file can hold it
    ("d\\ud83d\\ude00cor", "d\U0001F600cor"),
])
def test_departure_commits_an_escaped_character(leaving_the_ossuary, word, stored):
    run, place, read = leaving_the_ossuary
    assert run(word, "The party\u2019s work \u2014 done.") == ["T016", "T015"]
    checkpoint = read("modules/conversation_history/pending_location_transition.json")
    assert checkpoint["phase"] == "departure_committed"
    assert place()["features"][0]["description"].endswith("and %s of the chamber." % stored)
    assert place() == checkpoint["departure_commit"]["area_owned_after"]
    assert [e["summary"] for e in read("journal.json")["entries"]] == ["The party's work -- done."]
    assert not Path("modules/conversation_history/pending_departure_summary.json").exists()
    assert run(word) == []  # a second resume asks nothing and writes nothing
    assert len(read("journal.json")["entries"]) == 1


@pytest.mark.parametrize("mark", ["'", "\u2019", "\u2014"])
def test_staged_storage_knows_a_sheet_with_a_raw_character(tmp_path, monkeypatch, mark):
    """#2608: the receipt went through the checkpoint, which cleans text; the sheet on disk did not."""
    import copy
    import json
    from core.ai import action_handler
    from core.managers.storage_manager import StorageManager
    from utils.encoding_utils import sanitize_text

    monkeypatch.chdir(tmp_path)
    before = dict(name="Marcus", classFeatures=["Hunter%ss Mark" % mark], equipment=["Rope", "Robe"])
    after = dict(before, equipment=["Robe"])
    sheet = Path("marcus.json")
    sheet.write_text(json.dumps(before, ensure_ascii=False), encoding="utf-8")
    action_handler._write_location_transition_checkpoint(dict(receipt=dict(
        storage=None, character=dict(path=str(sheet), before=before, after=after))))
    receipt = json.loads(Path(action_handler.PENDING_LOCATION_TRANSITION_FILE).read_text(encoding="utf-8"))["receipt"]
    changed = copy.deepcopy(receipt)
    changed["character"]["before"]["equipment"] = ["Rope"]
    assert StorageManager.apply_staged_operation(changed) == "blocked_conflict"  # a real change still stops it
    for _ in range(2):  # the second time it is recognized
        assert StorageManager.apply_staged_operation(receipt) == "committed"
    assert json.loads(sheet.read_text(encoding="utf-8")) == dict(
        after, classFeatures=[sanitize_text(before["classFeatures"][0])])


@pytest.mark.parametrize("name,story", [("The Keep", "Quiet \u2014 and cold."), ("Traveler\u2019s Hall", "Quiet.")])
def test_staged_hub_knows_a_hub_with_a_raw_character(tmp_path, monkeypatch, name, story):
    import json
    from core.managers import campaign_manager
    from utils.encoding_utils import sanitize_dict, sanitize_text

    monkeypatch.chdir(tmp_path)
    path = tmp_path / "modules/campaign.json"
    path.parent.mkdir()
    old = campaign_manager._default_campaign_data()
    old.update(hubs={name: dict(description=story)}, hubModule=name)
    path.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
    receipt = sanitize_dict(campaign_manager.prepare_hub_establishment(name, dict(description="New.")))
    for outcome in ("committed", "already_committed"):
        assert campaign_manager.apply_staged_hub_establishment(receipt) == outcome
    hubs = json.loads(path.read_text(encoding="utf-8"))["hubs"]
    assert hubs[sanitize_text(name)]["description"] == "New."


@pytest.mark.parametrize("weather", ["Cold fog \\u2014 rain", "Cold fog \u2014 rain", "Cold\\u0000 fog -- rain"])
def test_chosen_start_is_saved_with_any_character(tmp_path, monkeypatch, weather):
    """#2608: a built adventure without a declared entry; the setup asks for the same save until it reads back equal."""
    import shutil
    from types import SimpleNamespace as Box
    from utils import startup_wizard

    root = Path(__file__).parents[1]
    shutil.copytree(root / "schemas", tmp_path / "schemas")
    module = tmp_path / "modules/Keep_of_Doom"
    (module / "areas").mkdir(parents=True)
    for source in (root / "modules/Keep_of_Doom/areas").glob("*_BU.json"):
        shutil.copyfile(source, module / "areas" / source.name.replace("_BU", ""))
    shutil.copyfile(root / "modules/Keep_of_Doom/module_plot_BU.json", module / "module_plot.json")
    monkeypatch.chdir(tmp_path)
    reply = ('{"areaId": "TCD001", "areaName": "a", "locationId": "E06", "locationName": "l", "weather": "%s",'
             ' "politicalClimate": "Tense"}' % weather)
    asked = []
    monkeypatch.setattr(startup_wizard, "capture_and_fanout", lambda task, *a, **kw: asked.append(task) or Box(
        choices=[Box(message=Box(content=reply))]))

    def no_wait(*a, **kw):
        raise AssertionError("setup waits for a provider that answered")

    monkeypatch.setattr(startup_wizard, "_startup_provider_failure", no_wait)
    start = startup_wizard.get_ai_starting_location({"moduleName": "Keep_of_Doom"})
    assert asked == ["T093"] and start["weather"].replace("--", "-") == "Cold fog - rain"
    assert startup_wizard.update_party_tracker("Keep_of_Doom", "Vesper", starting_location=start) is True


def test_departure_commits_a_summary_with_half_an_emoji(leaving_the_ossuary):
    run, place, read = leaving_the_ossuary
    assert run("d\\u00e9cor", "They left \ud83dquietly \U0001F600.") == ["T016", "T015"]
    assert [e["summary"] for e in read("journal.json")["entries"]] == ["They left quietly \U0001F600."]
    assert run("d\\u00e9cor") == []


@pytest.mark.parametrize("text,saved", [
    ("a\ud83db", "ab"),
    ("a\ude00b", "ab"),
    ("e\ud83d\u0301", "\u00e9"),  # the accent joins its letter, so a second cleaning changes nothing
    ("\U0001F600 \U0001F468\u200d\U0001F469 \U0001F44D\U0001F3FD \u2694\ufe0f \ud7ff\ue000\ufffd",) * 2,
])
def test_file_writer_drops_only_half_an_emoji(tmp_path, text, saved):
    from utils.encoding_utils import safe_json_dump, safe_json_load, sanitize_text

    safe_json_dump({"text": [text]}, str(tmp_path / "x.json"))
    assert ('"%s"' % saved).encode() in (tmp_path / "x.json").read_bytes()
    assert safe_json_load(str(tmp_path / "x.json")) == {"text": [saved]}
    assert sanitize_text(saved) == saved


_NO_CREDIT = dict(disposition="completed", http_status=429, error_code="insufficient_quota", provider="openai")
_NO_NET = dict(disposition="reissue_limit", http_status=None, provider="openai", connection_class="no_connection")
_FIGHT_KEPT = "The fight is saved as it stands. "


@pytest.fixture
def refused_fight(tmp_path, monkeypatch):
    """The real fight loop in a typed fight of two; only the round itself is scripted."""
    import json
    import shutil
    from types import SimpleNamespace
    from core.managers import combat_manager as combat
    from utils.capture.live_provider_call import LiveProviderCompletedError
    from web import shared_state

    repo = Path(__file__).resolve().parents[1]
    monkeypatch.chdir(tmp_path)
    for name in ("data", "schemas", "prompts"):
        Path(name).symlink_to(repo / name)
    module = Path("modules/The_Thornwood_Watch")
    for name in ("areas", "monsters"):
        shutil.copytree(repo / module / name, module / name)
    for source in (module / "areas").glob("*_BU.json"):
        shutil.copy(source, source.with_name(source.name.replace("_BU", "")))
    for name in ("characters", "modules/encounters", "modules/conversation_history"):
        Path(name).mkdir(parents=True)
    Path("characters/pip.json").write_text(json.dumps({
        "name": "Pip", "type": "player", "character_type": "player", "character_role": "player", "level": 1,
        "race": "Orc", "class": "Fighter", "hitPoints": 12, "maxHitPoints": 12, "armorClass": 14,
        "abilities": dict.fromkeys(("strength", "dexterity", "constitution", "intelligence", "wisdom", "charisma"), 12),
        "status": "alive", "condition": "none", "equipment": [], "attacksAndSpellcasting": [],
        "experience_points": 0, "exp_required_for_next_level": 300}))
    ids = ["cmb-player-pip-1", "cmb-enemy-wolf-1"]
    party = {"module": "The_Thornwood_Watch", "partyMembers": ["Pip"], "partyNPCs": [], "worldConditions": {
        "year": 1492, "month": "Springmonth", "day": 1, "time": "09:00:00", "activeCombatEncounter": "RO01-E1",
        "currentLocation": "Rangers' Command Post", "currentLocationId": "RO01", "currentAreaId": "RO001"}}
    Path("party_tracker.json").write_text(json.dumps(party))
    Path("modules/conversation_history/combat_conversation_history.json").write_text(json.dumps([
        {"role": "system", "content": "Fight."}, {"role": "system", "content": "Current Combat Encounter: RO01-E1"},
        {"role": "assistant", "content": '{"combat_round": 1, "narration": "It growls.", "actions": []}'}]))
    path = Path("modules/encounters/encounter_RO01-E1.json")

    def first(actor):
        row = dict(status="alive", conditions=[], actions={"actionType": "", "target": ""}, armorClass=13,
                   currentHitPoints=12, maxHitPoints=12)
        path.write_text(json.dumps({"encounterId": "RO01-E1", "encounterSummary": "A wolf.", "creatures": [
            dict(row, name="Pip", type="player", combatantId=ids[0], faction="party", initiative=9),
            dict(row, name="Wolf", type="enemy", monsterType="wolf", combatantId=ids[1], faction="hostile", initiative=8),
        ], "sceneFacts": {"contractVersion": "typed-agentic-v1", "revision": 0, "participants": [
            dict(combatantId=key, sourceKind=kind, sourceRef=ref, displayName=name, participation="active",
                 initiativeEligible=True, persistence=kept) for key, kind, ref, name, kept in (
                (ids[0], "character", "characters/pip.json", "Pip", "canonical_character"),
                (ids[1], "monster", "modules/The_Thornwood_Watch/monsters/wolf.json", "Wolf", "encounter"))],
            "relations": [], "objectives": [], "disclosureGrants": []},
            "combatState": {"version": 1, "pipelineMode": "agentic", "revision": 0, "phase": "awaiting_actor",
                            "round": 1, "initiativeOrder": ids if actor == "Pip" else ids[::-1], "turnCursor": 0,
                            "actedThisRound": [], "pendingTurn": None, "pendingDelivery": None,
                            "activation": {"status": "active", "trackerActivated": True}}}))

    seen = SimpleNamespace(sent=[], events=[], reads=0)

    def play(answers, lines, start="Pip", first_line=None, envelope=_NO_CREDIT, box=True):
        """`answers` per round played: True refused, a name = that actor is next; then the loop is stopped."""
        first(start)
        answers, lines = iter(answers), iter(lines)

        def round_(where, actors, *args, **_kwargs):
            seen.sent.append((actors[0], args[2]))
            answer = next(answers, None)
            if answer is None:
                raise KeyboardInterrupt
            if answer is True:
                raise LiveProviderCompletedError("T096", dict(envelope))
            data = json.loads(path.read_text())
            data["combatState"].update(initiativeOrder=ids if answer == "Pip" else ids[::-1])
            path.write_text(json.dumps(data))
            return {"encounter": data, "narration": "Blows fall.", "events": []}

        def read(_prompt=""):
            seen.reads += 1
            return next(lines)

        monkeypatch.setattr(combat, "execute_agentic_turn", round_)
        monkeypatch.setattr(combat, "input", read, raising=False)
        monkeypatch.setattr(combat, "_display_combat_notice", lambda text: seen.events.append(text))
        monkeypatch.setattr(combat, "capture_and_fanout", lambda *a, **k: SimpleNamespace(usage=None, model="m", choices=[
            SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content='{"combat_round": 1, "narration": "It waits.", "actions": []}'))]))
        monkeypatch.setattr(shared_state, "has_player_output_sink", lambda: box)
        monkeypatch.setattr(shared_state, "emit_player_output", lambda event: event.get("type") != "input_suggestion"
                            or not seen.events.append((event["reason"], event["content"])))
        with pytest.raises(KeyboardInterrupt):
            combat.run_combat_simulation("RO01-E1", party, {"name": "Post", "locationId": "RO01"}, first_line=first_line)
        assert json.loads(path.read_text())["combatState"]["phase"] == "awaiting_actor"
        return seen

    seen.play, seen.ids = play, ids
    seen.start, seen.party, seen.path = first, party, path
    return seen


@pytest.mark.parametrize("confirm", [True, False])
def test_fight_reads_yield_only_while_offered(refused_fight, monkeypatch, confirm):
    import json
    from types import SimpleNamespace
    from core.ai import combat_agent
    from core.managers import combat_manager as combat
    from web import shared_state

    world = refused_fight
    world.start("Pip")
    sent, notices, answers = [], [], []
    def state():
        return json.loads(world.path.read_text())["combatState"]

    def read(_prompt):
        if not sent:
            return "Offer terms."
        assert len(answers) < 3
        notice = notices[-1]
        assert notice["type"] == "system" and notice["opening_action"] is True
        assert state()["pendingTurn"]["stage"] == "yield_pending"
        prefix, suffix = combat._HERO_YIELD_QUESTION.split("%s")
        code = notice["content"].removeprefix(prefix).removesuffix(suffix)
        assert combat._yield_control(code)
        answers.append(code)
        if len(answers) == 1:
            raise EOFError  # leave at the prompt, reopen this saved fight
        if len(answers) == 2:
            return answers[0]  # duplicate from a retired read
        return code if confirm else "Take cover."

    def request(task, _fn, **kwargs):
        if task == "T097":
            raise KeyboardInterrupt  # inspect the actual committed delivery
        assert task == "T096"
        sent.append(json.loads(kwargs["messages"][-1]["content"])["playerInput"])
        assert len(sent) <= 2
        content = {"stateVersion": 0, "intents": [
            dict(actorId=world.ids[0], mode="adjudicated", action="yield" if len(sent) == 1 else "defend"),
            dict(actorId=world.ids[1], mode="known", action="defend")]}
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(content)))])

    monkeypatch.setattr(combat, "input", read, raising=False)
    monkeypatch.setattr(combat, "capture_and_fanout", lambda *a, **k: SimpleNamespace(usage=None, model="m", choices=[
        SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content='{"combat_round": 1, "narration": "It waits.", "actions": []}'))]))
    monkeypatch.setattr(combat_agent, "capture_and_fanout", request)
    monkeypatch.setattr(shared_state, "_player_output_sink", lambda e: notices.append(e) or True)
    combat.run_combat_simulation("RO01-E1", world.party, {"name": "Post", "locationId": "RO01"})
    assert state()["pendingTurn"]["stage"] == "yield_pending"
    with pytest.raises(KeyboardInterrupt):
        combat.run_combat_simulation("RO01-E1", world.party, {"name": "Post", "locationId": "RO01"})
    assert len(set(answers)) == 3
    assert sent == ["Original player action: Offer terms."] + ([] if confirm else ["Original player action: Take cover."])
    delivery = state()["pendingDelivery"]
    assert delivery["historyInput"] == ("Offer terms." if confirm else "Take cover.")
    assert delivery["events"][0]["intent"]["action"] == ("yield" if confirm else "defend")
    assert not any(code in world.path.read_text() for code in answers)


def test_a_refused_action_stays_in_the_fight_and_the_next_line_counts(refused_fight):
    seen = refused_fight.play([True, True], ["I strike.", "I strike.", "I shove it."])
    told = [e for e in seen.events if isinstance(e, str)]
    assert seen.sent == [(seen.ids[0], "I strike."), (seen.ids[0], "I strike."), (seen.ids[0], "I shove it.")]
    assert seen.reads == 3  # no line is swallowed, none is sent without the player
    assert len(told) == 2 and set(told) == {
        "Account problem: your OpenAI account has run out of credit or reached its spending limit. Add credit on the "
        "OpenAI website. " + _FIGHT_KEPT + "Send your action again when you're ready."}
    assert [e for e in seen.events if e not in told] == [("lost_words", "I strike.")] * 2


def test_a_terminal_sends_the_kept_fight_line_on_enter(refused_fight, capsys):
    seen = refused_fight.play([True], ["I strike.", ""], box=False)
    assert seen.sent == [(seen.ids[0], "I strike.")] * 2
    assert "Press Enter to send it again, or type something else." in capsys.readouterr().out


@pytest.mark.parametrize("line,back", [("go on", []), ("I strike.", [("lost_words", "I strike.")])])
def test_a_refused_enemy_turn_waits_for_a_line_and_gives_it_back(refused_fight, line, back):
    # Nothing is sent again without the player, and their early words are not lost.
    seen = refused_fight.play([True, "Pip"], [line, "I dodge."], start="Wolf", envelope=_NO_NET)
    assert [actor for actor, _line in seen.sent] == [seen.ids[1], seen.ids[1], seen.ids[0]]
    assert seen.sent[-1][1] == "I dodge."
    assert seen.events == ["Couldn't reach OpenAI. Check your internet connection, then try again. " + _FIGHT_KEPT
                           + "Send 'go on' to continue the fight."] + back


@pytest.mark.parametrize("start,first_line,lines,sent,back", [
    ("Pip", "I strike.", [], ["I strike."], []),
    ("Pip", "go on", ["I dodge."], ["I dodge."], []),
    ("Wolf", "I strike.", ["I dodge."], [None, "I dodge."], [("lost_words", "I strike.")]),
])
def test_the_line_that_reopens_a_fight_is_the_action_or_comes_back(refused_fight, start, first_line, lines, sent, back):
    seen = refused_fight.play([] if start == "Pip" else ["Pip"], lines, start=start, first_line=first_line)
    assert [text if actor == seen.ids[0] else None for actor, text in seen.sent] == sent
    assert seen.events == back


@pytest.mark.parametrize("sends,refused,enemy,asked,back", [
    # The line that reopened the fight was played; the one after it was refused.
    (["I strike."], {2}, "", ["I strike.", "I dodge."], ["I dodge."]),
    # Refused twice in a row: the same line comes back, never the played one.
    (["I strike.", None], {2, 3}, "", ["I strike.", "I dodge.", "I dodge."], ["I dodge."] * 2),
    # The refused line is the very one that reopened the fight, once and twice.
    (["I strike."], {1}, "", ["I strike."], ["I strike."]),
    (["I strike.", None], {1, 2}, "", ["I strike."] * 2, ["I strike."] * 2),
    # The enemy's turn is refused: after the line was played, and before it could be.
    (["I strike."], {2}, "next", ["I strike.", "enemy"], []),
    (["I strike."], {1}, "first", ["enemy"], ["I strike."]),
])
@pytest.mark.parametrize("box", [True, False])
def test_an_older_fight_gives_back_only_the_line_that_did_not_count(refused_fight, monkeypatch, sends, refused, enemy, asked, back, box):
    """A fight from an old save, reopened by the game loop's own statements."""
    import json
    import textwrap
    from types import SimpleNamespace
    import main
    from core.managers import combat_manager as combat, initiative_tracker_ai
    from utils.capture.live_provider_call import LiveProviderCompletedError
    from web import shared_state

    refused_fight.play([], [], first_line="setup")  # writes the fight's files
    path = Path("modules/encounters/encounter_RO01-E1.json")
    fight = json.loads(path.read_text())
    del fight["sceneFacts"]
    fight["combatState"].update(pipelineMode="legacy", pendingTurn=None, pendingDelivery=None)
    if enemy:
        fight["creatures"][1]["initiative"] = 10
    path.write_text(json.dumps(fight))
    if enemy == "first":  # refused before its opening scene was kept: the enemy acts first
        Path("modules/conversation_history/combat_conversation_history.json").unlink()
    seen, given, told = [], [], []

    def provide(task, *_args, **kwargs):
        if task == "T045":
            text = kwargs["messages"][-1]["content"]
            seen.append(next((line for line in ("I strike.", "I dodge.") if line in text), "enemy"))
            if len(seen) in refused:
                raise LiveProviderCompletedError(task, dict(_NO_CREDIT))
        answer = dict(combat_round=2 if task == "T045" and enemy else 1, narration="Blows fall.", actions=[])
        if task == "T040":
            answer = dict(valid=True, feedback=dict(positive="Fine.", negative="", recommendation=""))
        return SimpleNamespace(usage=None, model="m", choices=[
            SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=json.dumps(answer)))])

    prompts = iter(["I dodge."])
    monkeypatch.setattr(combat, "capture_and_fanout", provide)
    monkeypatch.setattr(combat, "input", lambda _prompt="": next(prompts), raising=False)
    monkeypatch.setattr(initiative_tracker_ai, "generate_live_initiative_tracker", lambda *a, **k: None)
    monkeypatch.setattr(shared_state, "has_player_output_sink", lambda: box)
    monkeypatch.setattr(shared_state, "emit_player_output", lambda event: event.get("type") != "input_suggestion"
                        or not given.append(event["content"]))
    tree = ast.parse((Path(main.__file__)).read_text(encoding="utf-8"))
    loop = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_main_game_loop")
    reopen = next(n for n in ast.walk(loop) if isinstance(n, ast.If) and ast.unparse(n.test) == "live_encounter_id")
    env = dict(vars(main), companion_advancement=Mock(), main_system_prompt_text="Rules.",
               show_player_notice=lambda text, **_kwargs: told.append(text))
    monkeypatch.setattr(main, "show_player_notice", env["show_player_notice"])
    exec("def send(user_input_text, party_tracker_data, live_encounter_id='RO01-E1'):\n    held_offer = None\n    for _once in (0,):\n"
         + textwrap.indent("\n".join(ast.unparse(s) for s in reopen.body), " " * 8) + "\n    return held_offer", env)
    held = []
    for line in sends:
        kept = env["send"](line or (given + held)[-1], json.loads(Path("party_tracker.json").read_text()))
        held += [kept] if kept else []
        assert ("Send your action again" if back else "Send 'go on'") in told[-1]
    assert seen == asked
    # A page gets the line in its box; a terminal holds it for an empty Enter.
    assert (given, held) == ((back, []) if box else ([], back))


def _smithy_turn(tmp_path, scripted):
    import json
    from core.managers import combat_orchestrator as co

    def person(name, kind, where, **more):
        return dict({"name": name, "type": kind, "combatantId": where, "currentHitPoints": 9, "maxHitPoints": 9, "armorClass": 5,
                     "status": "alive", "faction": "party"}, **more)

    sheet = {"name": "Oda Ironhand", "class": "Cleric", "level": 1, "hitPoints": 9, "maxHitPoints": 30, "armorClass": 14,
             "status": "alive", "condition_affected": [], "equipment": [], "attacksAndSpellcasting": [],
             "abilities": dict.fromkeys(("strength", "dexterity", "constitution", "intelligence", "wisdom", "charisma"), 12),
             "spellcasting": {"ability": "wisdom", "spells": {"level1": ["Bless", "Cure Wounds"]},
                              "spellSlots": {"level1": {"current": 2, "max": 2}}}}
    fight, hero = tmp_path / "fight.json", tmp_path / "oda.json"
    hero.write_text(json.dumps(sheet))
    fight.write_text(json.dumps({"encounterId": "e", "round": 1, "combatState": {"pipelineMode": "agentic"}, "creatures": [
        person("Oda Ironhand", "player", "a", initiative=15, maxHitPoints=30),
        person("Bram Ashdown", "npc", "c", initiative=9),
        person("Slag Hound", "enemy", "b", initiative=3, faction="hostile")]}))

    def play(line):
        return co.execute_agentic_turn(
            str(fight), ["a", "c", "b"], {"Oda Ironhand": str(hero)}, {"Oda Ironhand": sheet}, line, intent_provider=scripted,
            narrator=lambda *a, **k: {"narration": "Told.", "coveredEventIds": [e["eventId"] for e in a[1]]})

    return play, fight, hero, sheet


@pytest.mark.parametrize("refusals,stopped,then", [
    (5, False, None), (30, True, "I throw my tongs."), (30, True, "go on"), (30, True, "I sing a blessing.")])
def test_six_refused_plans_end_the_players_turn_and_nothing_is_spent(tmp_path, refusals, stopped, then):
    """Three smithies: Oda throws her tongs, and the planner aims at somebody else who is not there each time."""
    import json
    from utils.capture.live_provider_call import LiveProviderCompletedError
    from utils.provider_errors import classify_provider_error, fight_refusal_line

    calls, refused = [], [refusals]

    def scripted(encounter, characters, pending, player_input, **kwargs):
        calls.append(player_input)
        mine = {"actorId": "a", "mode": "adjudicated", "action": "defend", "targets": [], "description": "Oda waits."}
        if len(calls) <= refused[0]:
            mine.update(targets=[{"combatantId": "nobody-%d" % len(calls), "hpDelta": -1}], resources=[
                {"owner": "Oda Ironhand", "kind": "spellSlot", "name": "level1", "delta": -1}])
        return {"stateVersion": encounter["combatState"]["revision"], "intents": [
            mine, *({"actorId": other, "mode": "known", "action": "defend"} for other in "cb")]}

    play, fight, hero, sheet = _smithy_turn(tmp_path, scripted)
    if not stopped:
        assert play("I throw my tongs.")["events"] and len(calls) == refusals + 1
        return
    with pytest.raises(LiveProviderCompletedError) as stop:
        play("I throw my tongs.")
    assert len(calls) == 6
    assert fight_refusal_line(classify_provider_error(stop.value), "combat") == (
        "The AI kept giving the same unusable answer for this fight, so the game stopped asking. The fight is saved as it "
        "stands. Send your action again when you're ready. If it happens again, try a simpler action.")
    saved = json.loads(fight.read_text())
    assert [c["currentHitPoints"] for c in saved["creatures"]] == [9, 9, 9]
    assert json.loads(hero.read_text()) == sheet
    pending = saved["combatState"]["pendingTurn"]
    assert pending["stage"] == "intent_pending" and not pending.get("events")
    # The same words, "go on" or another act: the fight goes on from there, with the player's own line kept.
    refused[0] = 0
    assert play(then)["events"] and len(calls) == 7
    assert calls[-1].startswith("Original player action: I throw my tongs.")
    assert calls[-1].endswith(then) and calls[-1].count("I throw my tongs.") == 1
    assert json.loads(fight.read_text())["combatState"]["pendingTurn"] is None
    assert json.loads(hero.read_text())["spellcasting"]["spellSlots"]["level1"]["current"] == 2


def test_stopped_roll_cannot_attach_to_a_replaced_answer(tmp_path):
    import json
    from core.managers import combat_transaction as ct

    ask = dict(playerInput="Heal.", dmRequest="Roll.", requestedRoll="2d8", requestedPhase="healing")
    fight = _pending_file(tmp_path, [ask, {"playerInput": "2 3"}])
    saved = json.loads(fight.read_text())["combatState"]["pendingTurn"]
    _pending_file(tmp_path, [ask, {"playerInput": "4 5"}])
    before = fight.read_bytes()
    with pytest.raises(ct.CombatPreconditionChanged):
        ct.keep_retry_faces(str(fight), saved, [[2, 3]], None, {})
    assert fight.read_bytes() == before


@pytest.mark.parametrize("answer", ["I rolled 2 and 3.", "2 3"])
@pytest.mark.parametrize("retry", [None, "go on", "Heal Bram instead."])
def test_stopped_healing_keeps_only_the_same_answers_dice(tmp_path, answer, retry):
    import json
    from core.managers.combat_orchestrator import CombatTurnPaused
    from utils.capture.live_provider_call import LiveProviderCompletedError

    calls = []
    ask = {"kind": "roll", "phase": "healing", "die": "2d8", "spellName": "Cure Wounds",
           "slotLevel": 1, "prompt": "Roll the healing dice."}

    def scripted(encounter, characters, pending, player_input, **kwargs):
        calls.append(player_input)
        target = "c" if retry == "Heal Bram instead." and len(calls) > 7 else "a"
        plan = dict(actorId="a", mode="adjudicated", action="cast", ability="Cure Wounds", targetId=target,
                    resources=[dict(owner="Oda Ironhand", kind="spellSlot", name="level1", delta=-1)])
        if 2 <= len(calls) <= 7:
            plan.update(playerRoll=dict(phase="healing", faces=[[2, 3]]),
                        targets=[dict(combatantId="missing-%d" % len(calls), hpDelta=6)])
        else:
            plan.update(requiresPlayerInput=dict(ask), targets=[dict(combatantId=target, hpDelta=6)]
                        if len(calls) == 8 and target == "a" else [])
        return {"stateVersion": encounter["combatState"]["revision"], "intents": [
            plan, *(dict(actorId=other, mode="known", action="defend") for other in "cb")]}

    play, fight, hero, sheet = _smithy_turn(tmp_path, scripted)
    with pytest.raises(CombatTurnPaused):
        play("I heal myself.")
    with pytest.raises(LiveProviderCompletedError):
        play(answer)
    assert len(calls) == 7 and json.loads(hero.read_text()) == sheet
    saved = json.loads(fight.read_text())
    assert saved["combatState"]["pendingTurn"]["playerExchanges"][-1]["retryFaces"] == [[2, 3]]
    fight.write_text(json.dumps(saved))
    if retry == "Heal Bram instead.":
        with pytest.raises(CombatTurnPaused) as pause:
            play(retry)
        assert pause.value.player_message == ask["prompt"] and json.loads(hero.read_text()) == sheet
    else:
        events = play(retry or answer)["events"]
        assert events[0]["intent"]["playerRoll"]["faces"] == [[2, 3]]
        assert json.loads(hero.read_text())["hitPoints"] == 15
    assert len(calls) == 8


@pytest.mark.parametrize("damaged", [
    {}, {"retryFaces": None}, {"retryFaces": "wrong"}, {"retryFaces": True},
    {"retryFaces": []}, {"retryFaces": [2, 3]}, {"retryFaces": [[2], [3]]},
    {"retryFaces": [[2]]}, {"retryFaces": [[2, 3, 4]]}, {"retryFaces": [[0, 3]]},
    {"retryFaces": [[2, 9]]}, {"retryFaces": [[True, 3]]}, {"retryFaces": [[2.0, 3]]},
])
def test_missing_or_damaged_retry_faces_allow_the_planners_checked_answer(tmp_path, damaged):
    import json
    from core.managers.combat_orchestrator import CombatTurnPaused
    from utils.capture.live_provider_call import LiveProviderCompletedError

    calls = []

    def scripted(encounter, characters, pending, player_input, **kwargs):
        calls.append(player_input)
        cast = dict(actorId="a", mode="adjudicated", action="cast", ability="Cure Wounds", targetId="a",
                    resources=[dict(owner="Oda Ironhand", kind="spellSlot", name="level1", delta=-1)])
        if len(calls) == 1:
            cast.update(targets=[], requiresPlayerInput=dict(kind="roll", phase="healing", die="2d8",
                        spellName="Cure Wounds", slotLevel=1, prompt="Roll the healing dice."))
        else:
            cast.update(playerRoll=dict(phase="healing", faces=[[2, 3]]),
                        targets=[dict(combatantId="missing" if len(calls) <= 3 else "a", hpDelta=6)])
        return {"stateVersion": encounter["combatState"]["revision"], "intents": [
            cast, *(dict(actorId=other, mode="known", action="defend") for other in "cb")]}

    play, fight, hero, sheet = _smithy_turn(tmp_path, scripted)
    with pytest.raises(CombatTurnPaused):
        play("I heal myself.")
    line = "I rolled 2 and 3."
    with pytest.raises(LiveProviderCompletedError):
        play(line)
    saved = json.loads(fight.read_text())
    answer = saved["combatState"]["pendingTurn"]["playerExchanges"][-1]
    assert answer.pop("retryFaces") == [[2, 3]]
    answer.update(damaged)
    fight.write_text(json.dumps(saved))
    assert play(line)["events"][0]["intent"]["playerRoll"]["faces"] == [[2, 3]]
    assert len(calls) == 4 and json.loads(hero.read_text())["hitPoints"] == sheet["hitPoints"] + 6


def test_a_new_stop_can_replace_only_damaged_retry_faces(tmp_path):
    import json
    from core.managers import combat_transaction as ct

    ask = dict(playerInput="Heal.", dmRequest="Roll.", requestedRoll="1d8+1d4", requestedPhase="healing")
    fight = _pending_file(tmp_path, [ask, {"playerInput": "5 2", "retryFaces": [[5], [5]]}])
    for faces in ([[5], [2]], [[3], [4]]):
        pending = json.loads(fight.read_text())["combatState"]["pendingTurn"]
        ct.keep_retry_faces(str(fight), pending, faces, None, {})
        assert _exchanges(fight)[-1]["retryFaces"] == [[5], [2]]


@pytest.mark.parametrize("fault", ["targets", "resources", "named"])
def test_other_actors_refusals_do_not_spend_the_players_six(tmp_path, fault):
    calls = []

    def scripted(encounter, characters, pending, player_input, **kwargs):
        calls.append(player_input)
        n = len(calls)
        hero = dict(actorId="a", mode="adjudicated", action="defend")
        foe = dict(actorId="b", mode="known", action="defend")
        if fault == "named" and 3 <= n <= 7:
            hero.update(targets=[dict(combatantId="missing-%d" % n, hpDelta=-1)])
        elif n <= 6:
            foe.update(mode="adjudicated", action="cast", ability="Scorching Ray", targetId="a",
                       description=str(n), targets=[dict(combatantId="a", hpDelta=-2)])
            if fault == "named" and n == 1:
                foe["targets"][0]["combatantId"] = "missing"
            elif fault == "resources":
                foe["resources"] = n
            else:
                foe["targets"] = True
        return {"stateVersion": encounter["combatState"]["revision"], "intents": [
            hero, dict(actorId="c", mode="known", action="defend"), foe]}

    play, _, _, _ = _smithy_turn(tmp_path, scripted)
    assert play("I defend.")["events"] and len(calls) == (8 if fault == "named" else 7)


@pytest.mark.parametrize("line", ["I strike.", "go on"])
def test_the_line_of_a_turn_that_ran_out_comes_back(refused_fight, line):
    from core.managers import combat_orchestrator as co

    stop = co._limit_envelope("repeated_failure", "T096", {"_request_provider": "openai"})
    seen = refused_fight.play([True, "Wolf"], ["I strike.", line], envelope=stop)
    assert seen.events[0].startswith("The AI kept giving the same unusable answer") and seen.events[1:] == [("lost_words", "I strike.")]
    assert [text for actor, text in seen.sent if actor == seen.ids[0]] == ["I strike.", line]


def test_the_games_own_bound_still_leaves_the_fight_for_a_go_on(refused_fight):
    from utils.capture.live_provider_call import LiveProviderCompletedError

    with pytest.raises(LiveProviderCompletedError):
        refused_fight.play([True], ["I strike."], envelope={"disposition": "turn_call_ceiling", "provider": "openai"})


@pytest.mark.parametrize("hosted", [False, True])
def test_no_fight_or_level_up_refusal_sends_the_player_to_load(monkeypatch, hosted):
    from utils import provider_errors as errors

    monkeypatch.setattr(errors, "_through_gateway", lambda provider: hosted)
    categories = tuple(errors._ACCOUNT_REFUSALS) + ("turn_call_ceiling", "repeated_failure", "unknown", None)
    classes = (None, "no_connection", "rate_limited", "service_error", "no_answer", "bad_key", "out_of_quota")
    for moment, tail in (("combat", "end your action again"), ("combat_go_on", "end 'go on' to continue the fight")):
        for category in categories:
            for kind in classes:
                line = errors.fight_refusal_line(dict(category=category, provider="openai", connection_class=kind), moment)
                assert tail in line and "is saved as it stands" in line and "load your game" not in line
    for kind in classes:
        for category in tuple(errors._ACCOUNT_REFUSALS) + ("turn_call_ceiling",):
            line = errors.provider_refusal_line(dict(category=category, provider="openai", connection_class=kind), "level_up")
            assert "level-up has not been applied" in line and "resend" not in line and "send your action" not in line


def test_a_missing_connection_is_named_in_a_turn():
    from utils import provider_errors as errors

    refusal = dict(category="reissue_limit", provider="openai", connection_class="no_connection")
    line = errors.provider_refusal_line(refusal, "turn")
    assert line.startswith("Couldn't reach OpenAI. Check your internet connection, then try again.")
    other = errors.provider_refusal_line(dict(refusal, connection_class="service_error"), "turn")
    assert other.startswith("Your turn didn\u2019t go through.")


def test_a_retry_notice_promises_only_the_try_that_runs():
    from utils.provider_errors import player_exits_notice

    line = player_exits_notice()
    assert line.startswith("Your turn is safe and the game is trying again.") and "keep retrying" not in line


def test_a_mended_part_shows_in_its_own_room(restored_scene):
    """Of three bridges the first is mended: its room says so while the quest goes on. In a game that began before
    the quest had parts, the finished quest shows it."""
    import json
    from utils import completed_scenes
    room, live, folder, plot = restored_scene
    side = plot["plotPoints"][0]["sideQuests"][0]
    scenes = side.pop("completedScenes")
    side["parts"] = [dict(id="old", label="Mend the old bridge", completedScenes=scenes), dict(id="new", label="Mend the new bridge")]
    (folder / "module_plot_BU.json").write_text(json.dumps(plot))
    shown = lambda: completed_scenes.project("Old World", room) is not room  # noqa: E731
    record = lambda **states: Path("live_state.json").write_text(json.dumps(dict(live, quests=[  # noqa: E731
        dict(id="quest:Old_World/SQ001" + ("." + key if key != "all" else ""), status=status) for key, status in states.items()])))
    for whole, expected in (("completed", True), ("started", False)):
        record(all=whole)
        assert shown() is expected
    played = Path("modules/Old_World/module_plot.json")
    played.write_text(json.dumps(plot))
    for states, expected in ((dict(all="started", old="completed", new="unstarted"), True),
                             (dict(all="started", old="unstarted", new="completed"), False),
                             (dict(all="completed", old="failed", new="completed"), False)):
        record(**states)
        assert shown() is expected


def test_a_part_that_names_nothing_real_is_reported(tmp_path):
    import json
    from core.validation.validate_module_files import ModuleValidator
    from utils import quest_parts
    root = Path(__file__).resolve().parents[1]
    good = [dict(id="upper", label="Mend the upper forge", done=dict(checks=[dict(locationId="R01", stat="skill:athletics", dc=12)])),
            dict(id="hide", label="Hand over the hide", done=dict(handedOver=[dict(itemKey="hide", locationId="R01")], found=["hide"])),
            dict(id="thief", label="Deal with the thief", done=dict(resolved=[dict(locationId="R01", occupant="thief")])),
            dict(id="lock", label="Open the coke store", done=dict(solved=["coke"], visited=["R01"])),
            dict(id="gate", label="Mend the gate forge")]
    folder = tmp_path / "Three_Cold_Forges"
    (folder / "areas").mkdir(parents=True)
    room = dict(locationId="R01", npcs=[dict(name="Thief")])
    (folder / "areas/R001_BU.json").write_text(json.dumps(dict(areaId="R001", locations=[room])))
    (folder / "module_items.json").write_text(json.dumps(dict(
        format="neq-module-items", version=1, namespace="three_cold_forges", items=[
            dict(itemKey=key, name=key, description="", kind=kind, magical=False, consumable=False, equipment=None)
            for key, kind in (("hide", "miscellaneous"), ("coal", "gear"))])))
    (folder / "module_declaration.json").write_text(json.dumps(dict(puzzles=[dict(id="coke")])))

    def errors(parts, **more):
        side = dict(id="SQ001", title="Three", description="x", involvedLocations=["R01"], status="not started", plotImpact="", **more)
        side.update({} if parts is None else dict(parts=parts))
        (folder / "module_plot_BU.json").write_text(json.dumps(dict(plotTitle="A", mainObjective="B", plotPoints=[dict(
            id="PP001", title="One", description="x", location="R001", nextPoints=[], status="not started", plotImpact="",
            sideQuests=[side])])))
        validator = ModuleValidator(folder, root / "schemas")
        validator.load_schemas()
        assert validator.validate_file(folder / "module_plot_BU.json", "plot") == (True, None)
        validator.validate_typed_facts()
        return validator.results["typed_facts"]["errors"]

    assert errors(good) == []
    for index, done, word in ((0, dict(checks=[dict(locationId="R09", stat="skill:athletics", dc=12)]), "'R09'"),
                              (0, dict(checks=[dict(locationId="R01", stat="skill:perception", dc=12)]), "checks"),
                              (0, dict(checks=[dict(locationId="R01", stat="skill:athletics", dc="12")]), "checks"),
                              (0, dict(checks=[dict(locationId="R01", stat="skill:athletics", dc=12, needs=["hide", "coat"])]), "'coat'"),
                              (0, dict(checks=[dict(locationId="R01", stat="skill:athletics", dc=12, needs=[])]), "`needs`"),
                              (0, dict(checks=[dict(locationId="R01", stat="skill:athletics", dc=12, needs="hide")]), "`needs`"),
                              (0, dict(checks=[dict(locationId="R01", stat="skill:athletics", dc=12, needs=["hide"]),
                                               dict(locationId="R01", stat="skill:arcana", dc=12)]), "the same things"),
                              (1, dict(found=["coat"]), "'coat'"), (1, dict(found=["coal"]), "'coal'"), (1, dict(handedOver=[dict(itemKey="coat", locationId="R01")]), "'coat'"),
                              (2, dict(resolved=[dict(locationId="R01", occupant="nobody")]), "'nobody'"),
                              (3, dict(solved=["other"]), "'other'"), (3, dict(visited="R01"), "visited"),
                              (3, dict(heard=["x"]), "heard"), (4, [], "nothing"), (4, None, "nothing")):
        (fault,) = errors([dict(row, done=done) if at == index else row for at, row in enumerate(good)])
        assert fault.startswith("SQ001.%s: " % good[index]["id"]) and word in fault
    for place in ("R09", ["R01"], {"room": "R01"}, 5, None):  # a model writes this field
        (fault,) = quest_parts.faults(dict(plotPoints=[dict(id="PP001", parts=[dict(good[4], locationId=place)])]), {"R01": room}, dict, (), ())
        assert fault == "PP001.gate: place %r is not a location" % (place,)
    assert errors([dict(good[4], locationId="R01")]) == [] and errors([dict(good[4], locationId="R09")]) == ["SQ001.gate: place 'R09' is not a location"]
    fuelled = [dict(good[0], done=dict(checks=[dict(locationId="R01", stat="skill:athletics", dc=12, needs=["hide"]),
                                               dict(locationId="R01", stat="skill:arcana", dc=12, needs=["hide"])]))]
    assert errors(fuelled) == []  # what the check needs is a thing of the module
    assert errors([]) == ["SQ001: parts are not usable"]
    assert errors(good[:1]) == []  # a quest may be one deed
    assert errors(good[-1:], tells=["R01"]) == []  # a search says where the party can hear of its goal
    for told, word in ((["R09"], "'R09'"), ([], "not usable"), (["R01", "R01"], "not usable"), ("R01", "not usable")):
        (fault,) = errors(good[-1:], tells=told)
        assert fault.startswith("SQ001: ") and word in fault
    assert errors(None, tells=["R09"]) == ["SQ001: place 'R09' in `tells` is not a location"]  # also without parts
    (fault,) = errors(good[:1], tells=["R01"])
    assert "is where the quest leads" in fault
    schema = json.loads((root / "schemas/plot_schema.json").read_text())["properties"]["plotPoints"]["items"]["properties"]
    assert schema["parts"] == schema["sideQuests"]["items"]["properties"]["parts"]
    from jsonschema import Draft7Validator
    Draft7Validator(schema["parts"]).validate(good + [dict(fuelled[0], id="coal")])
    assert quest_parts.read(dict(parts=good)) == good


def test_two_deeds_that_want_the_end_of_the_same_smith_are_reported(tmp_path):
    """A person ends only once: whoever wants the same end later would wait for somebody who is gone."""
    import json
    from core.validation.validate_module_files import ModuleValidator

    folder = tmp_path / "Three_Cold_Forges"
    (folder / "areas").mkdir(parents=True)
    rooms = [dict(locationId="R01", npcs=[dict(name="Tolm Ash, smith"), dict(name="Bram")]), dict(locationId="R02", npcs=[dict(name="Tolm")])]
    (folder / "areas/R001_BU.json").write_text(json.dumps(dict(areaId="R001", locations=rooms)))
    talk = lambda *ends: dict(resolved=[dict(locationId=room, occupant=name) for room, name in ends])  # noqa: E731
    home, second, bram = ("R01", "tolm_ash_smith"), ("R02", "tolm"), ("R01", "bram")

    def errors(*steps, beings=True, own=None):
        (folder / "module_declaration.json").write_text(json.dumps(dict(beings=[dict(
            name="Tolm Ash, smith", home="R01", appearances=["R01", "R02"], names=dict(R02="Tolm"))] if beings else [])))
        listed = lambda ways: dict(parts=[dict(id="deed%d" % k, label="Talk to somebody", done=done) for k, done in enumerate(ways)])  # noqa: E731
        points = [dict(dict(id="PP00%d" % n, sideQuests=[]), **(dict(completion=dict(version=1, **step)) if isinstance(step, dict) else listed(step)))
                  for n, step in enumerate(steps, 1)]
        points[0].update(completion=dict(version=1, **own)) if own else None
        (folder / "module_plot_BU.json").write_text(json.dumps(dict(plotPoints=points)))
        validator = ModuleValidator(folder, Path(__file__).resolve().parents[1] / "schemas")
        validator.validate_typed_facts()
        return validator.results["typed_facts"].get("errors", [])

    twice = "%s: the end of occ:Three_Cold_Forges/R01/tolm_ash_smith is the deed of %s too, and it can happen only once"
    assert errors([talk(home)], [talk(second)]) == [twice % ("PP002.deed0", "PP001.deed0")]
    assert errors([talk(home), talk(second)]) == [twice % ("PP001.deed1", "PP001.deed0")]
    assert errors(talk(home), [talk(second)]) == [twice % ("PP002.deed0", "PP001")]
    assert errors(talk(home, second), [talk(second)]) == [twice % ("PP002.deed0", "PP001")]  # one person under two names
    # A `completion` is met by any one of those it names, or by a visited place: the step does not need him.
    assert errors(talk(home, bram), [talk(second)]) == [] and errors(dict(talk(home), visited=["R02"]), [talk(second)]) == []
    assert errors([talk(home)], [talk(second)], beings=False) == []  # two people then
    # Another way to do it, somebody else, or two steps that the engine tells apart itself: nothing to report.
    assert errors([talk(home)], [dict(talk(second), visited=["R02"])]) == []
    assert errors([talk(home)], [talk(bram)], [talk(second, bram)]) == []
    assert errors(talk(home), talk(second), [talk(bram)]) == []
    assert errors([talk(home)], [talk(bram)], own=talk(second)) == []  # its `completion` is not used: it has parts
    assert errors([talk(bram)], [talk(bram)]) == ["PP002.deed0: the end of R01/bram is the deed of PP001.deed0 too, and it can happen only once"]
    (folder / "module_declaration.json").write_text("[")
    assert ModuleValidator(folder, folder)._people() == {}


# The creator writes the deeds of every quest (core/generators/quest_writer.py, T134) ---------------------------------
# An invented adventure: three smithies stand cold, and a hound of slag keeps the last one.

_FORGE_ROOMS = {
    "R001": ("Upper Town", [
        dict(locationId="A01", name="Town Gate", description="A gate.", dmInstructions="The party arrives here.", connectivity=["A02", "A03"], areaConnectivityId=[],
             npcs=[dict(name="Wena Holt", disposition="friendly")], monsters=[], dcChecks=["Wisdom (Perception) DC 12: Notice the cold chimneys."],
             plotHooks=["Wena Holt says that all three smithies stand cold."], lootTable=[], features=[]),
        dict(locationId="A02", name="North Smithy", description="A cold hearth.", dmInstructions="The flue is blocked.", connectivity=["A01"], areaConnectivityId=[],
             npcs=[dict(name="Tolm Ash", disposition="friendly")], monsters=[], dcChecks=["Strength (Athletics) DC 12: Clear the blocked flue."],
             plotHooks=[], lootTable=["a bent poker", "a brass bellows valve", "3 sp"], features=[]),
        dict(locationId="A03", name="South Smithy", description="A cold hearth and a torn bellows.", dmInstructions="The bellows are torn.", connectivity=["A01"], areaConnectivityId=["B01"],
             npcs=[dict(name="Bram Oke", disposition="friendly")], monsters=[], dcChecks=[], plotHooks=[], lootTable=[], features=[])]),
    "K001": ("Low Road", [
        dict(locationId="B01", name="Old Smithy", description="A hearth under slag.", dmInstructions="The hound guards it.", connectivity=[], areaConnectivityId=["A03"],
             npcs=[], monsters=[dict(name="Slag Hound", quantity=dict(min=1, max=1), disposition="hostile")], dcChecks=["Constitution DC 13: Bear the heat."],
             plotHooks=[], lootTable=[], features=[])]),
}


def _forge_deed(ident, label, where, **ways):
    return dict(dict(id=ident, label=label, locationId=where, after=[], checks=[], newCheck=None, needs=[], newThing=None, handedOver=[], gone=[],
                     beingThere=False), **ways)


def _forge_quest(ident, *deeds, text=None, title=None, search=False, tells=(), **ending):
    return dict(id=ident, text=text, title=title, deeds=list(deeds), doneWhen="Done when the smithies have what they need.", search=search, tells=list(tells), **ending)


def _forge_answer():
    """What a good answer looks like: a deed for each smithy, a thing to find and bring back, and the hound."""
    valve = dict(itemKey="Bellows Valve!", name="Brass bellows valve", description="A small brass valve.", lies="It lies between the spare parts.", loot=1)
    return {
        "PP001": _forge_quest("PP001", _forge_deed("north", "Clear the north smithy's flue", "A02", checks=["A02/skill:athletics/12"]),
                              _forge_deed("south", "Sew up the south smithy's bellows", "A03", newCheck=dict(stat="skill:sleight-of-hand", dc=12, does="Sew up the bellows; they hold air again.")),
                              _forge_deed("old", "Free the old smithy's hearth", "B01", newCheck=dict(stat="check:strength", dc=14, does="Break the slag off the hearth."))),
        "SQ001": _forge_quest("SQ001", _forge_deed("find", "Find the brass valve", "A02", newThing=valve),
                              _forge_deed("bring", "Bring the valve to Bram Oke", "A03", after=["find"], handedOver=["Bellows Valve!"]),
                              text="Bram Oke misses the brass valve of his bellows. He asks the party to look for it and to bring it back to him.",
                              tells=[dict(locationId="A01", line="Wena Holt saw Tolm Ash carry a brass valve into the North Smithy.")]),
        "PP002": _forge_quest("PP002", _forge_deed("hound", "Get past the slag hound", "B01", gone=["B01/slag_hound"]), ending="hound"),
    }


def _forge_files(folder, places=None):
    """The adventure's files as a build leaves them; ``places`` renames its ids, as a publication may."""
    import json

    (folder / "areas").mkdir(parents=True)
    plot = dict(plotTitle="Cold", mainObjective="Light the smithies.", plotPoints=[
        dict(id="PP001", title="Three Cold Smithies", description="All three smithies stand cold.", location="R001", nextPoints=["PP002"], status="not started", plotImpact="",
             sideQuests=[dict(id="SQ001", title="The Missing Valve", description="A valve is missing.", involvedLocations=["A02"], status="not started", plotImpact="")]),
        dict(id="PP002", title="The Slag Hound", description="A hound keeps the old smithy.", location="K001", nextPoints=[], status="not started", plotImpact="", sideQuests=[],
             completion=dict(version=1, impact="The hound is gone.", resolved=[dict(locationId="B01", occupant="slag_hound")]))])
    start = dict(module="Cold", partyMembers=[], partyNPCs=[], activeQuests=[], worldConditions=dict(
        year=1492, month="Firstmonth", day=1, time="08:00:00", weather="Clear", season="Winter", dayNightCycle="Day", moonPhase="New Moon",
        currentLocation="Town Gate", currentLocationId="A01", currentArea="Upper Town", currentAreaId="R001", majorEventsUnderway=[],
        politicalClimate="", activeEncounter="", activeCombatEncounter="", weatherConditions=""))
    files = {"module_plot.json": plot, "module_plot_BU.json": plot, "party_tracker.json": start, "module_context.json": {}}
    for ident, (name, rooms) in _FORGE_ROOMS.items():
        files["areas/%s.json" % ident] = files["areas/%s_BU.json" % ident] = dict(areaId=ident, areaName=name, locations=rooms)
    for name, document in files.items():
        text = json.dumps(document)
        for old, new in (places or {}).items():
            text = text.replace('"%s"' % old, '"%s"' % new)
        (folder / name).write_text(text)
    return folder


class _ForgeBuilder:
    """What the quest writer needs of a ModuleBuilder."""

    def __init__(self, name="Three_Cold_Forges"):
        import types

        self.config, self.quest_plan, self.scope = types.SimpleNamespace(module_name=name), None, object()

    def _provider_binding(self):
        return self.scope, None

    def declared_facts(self, out):
        import json

        rooms = json.loads((out / "party_tracker.json").read_text())["worldConditions"]
        return dict(format="neq-module-declaration", version=1, module=self.config.module_name, beings=[], gateways=[],
                    start=dict(areaId=rooms["currentAreaId"], locationId=rooms["currentLocationId"], source="entry"))


@pytest.fixture
def forge_writer(tmp_path, monkeypatch):
    """(plan, publish, sent, shown): the writer on the three smithies. ``plan(first, repair, last)`` answers its rounds with
    {quest id: quest}; `None` in place of one is a call without an answer."""
    import types

    from core.generators import module_declaration, quest_writer

    monkeypatch.chdir(tmp_path)
    (tmp_path / "modules").mkdir()
    folder = _forge_files(tmp_path / "work" / "Three_Cold_Forges")
    it = types.SimpleNamespace(folder=folder, builder=_ForgeBuilder(), sent=[], shown=[], parents=[], w=quest_writer, root=tmp_path)

    def plan(*rounds):
        def side_by_side(task, name, jobs, parent=None, on_beat=None):
            assert (task, name) == ("T134", "quest_deeds")
            it.parents.append(parent)
            answers, asked = rounds[len(it.sent)], []
            for schema, prompt in jobs:
                ids = schema["properties"]["quests"]["items"]["properties"]["id"]["enum"]
                asked.append((ids, prompt))
            it.sent.append(asked)
            on_beat(1, 1)
            if isinstance(answers, BaseException):
                raise answers
            return [answers and dict(quests=[answers[i] for i in ids if i in answers]) for ids, _ in asked]

        monkeypatch.setattr(module_declaration, "side_by_side", side_by_side)
        it.builder.quest_plan = quest_writer.plan_quests(it.builder, it.folder, lambda event: it.shown.append((event["stage_name"], event["percentage"])))
        return it.builder.quest_plan

    def publish(places=None, normalization=()):
        import json

        final = it.folder if places is None else _forge_files(tmp_path / "final" / "Three_Cold_Forges", places)
        if not (final / "module_declaration.json").exists():
            (final / "module_declaration.json").write_text(json.dumps(it.builder.declared_facts(final)))
        return final, quest_writer.publish_quests(it.builder, final, "Three_Cold_Forges", normalization)

    it.plan, it.publish = plan, publish
    return it


@pytest.fixture
def same_ids(forge_writer, monkeypatch):
    """Adventures that all use the ids of the three smithies, with their quests, checks and things. ``.install``: one that
    waits for the next start; ``.start``: a start of the game; ``.play``: one made in play, by the real publication."""
    import json
    import shutil
    import types

    from core.generators import module_builder, module_declaration, module_stitcher
    from utils import module_publish
    from utils.module_refresh_lock import module_refresh_lock

    assert forge_writer.plan(_forge_answer())
    source, written = forge_writer.publish()
    assert written == ["PP001", "SQ001", "PP002"] and (source / "module_items.json").exists()
    for path in (source / "areas").glob("R001*.json"):
        area = json.loads(path.read_text())
        area["locations"][0].update(dmInstructions="Upper Town (R001): on to B01, back by A02/A03. Not B011, xB01 or B01_x.", note="hoist-B01",
                                    seen="occ:Three_Cold_Forges/A02/tolm_ash")
        path.write_text(json.dumps(area))
    (forge_writer.root / "schemas").symlink_to(Path(__file__).resolve().parents[1] / "schemas")
    monkeypatch.setattr(module_declaration, "type_joining_module", lambda *a, **k: None)
    monkeypatch.setattr(module_stitcher.ModuleStitcher, "_validate_module_safety",
                        lambda *a, **k: module_stitcher.ModuleSafetyResult(module_stitcher.ModuleSafetyStatus.SAFE, ""))
    it = types.SimpleNamespace(modules=forge_writer.root / "modules", stitcher=module_stitcher, publishing=module_publish)
    (it.modules / "world_registry.json").write_text(json.dumps(dict(modules={}, areas={})))

    def files(name):
        return {path.relative_to(it.modules / name).as_posix(): path.read_text()
                for path in sorted((it.modules / name).rglob("*.json"))}

    def rooms(name):
        """Its ids by area, in the order of the three smithies."""
        found = {}
        for path, text in files(name).items():
            if path.startswith("areas/") and not path.endswith("_BU.json"):
                area = json.loads(text)
                found[area["areaName"]] = [area["areaId"], *(room["locationId"] for room in area["locations"])]
        return found["Upper Town"] + found["Low Road"]

    def carried(name):
        """Every file of the adventure is the one that was made, by its new ids."""
        new = dict(zip(rooms_made, rooms(name)))
        want = {}
        for path, text in made.items():
            for before, after in (("to B01,", "to @B01,"), ("(R001)", "(@R001)"), ("A02/A03.", "@A02/@A03."), ("/A02/", "/@A02/")):
                assert before in text or not path.startswith("areas/R001")
                text = text.replace(before, after)
            for old in new:
                text, path = text.replace('"%s"' % old, '"@%s"' % old), path.replace("areas/%s" % old, "areas/@%s" % old)
            for old in new:
                text, path = text.replace("@" + old, new[old]), path.replace("@" + old, new[old])
            want[path] = json.loads(text)
        have = {path: json.loads(text) for path, text in files(name).items()}
        assert have == want

    def play(name):
        builder = types.SimpleNamespace(creator_casting=object(), emit_module_declaration=lambda: False, report_undeclared_repeats=lambda *_: None)
        with module_refresh_lock() as held:
            assert held
            return module_publish.publish_module_atomic(
                name, lambda candidate, final: shutil.copytree(source, candidate, dirs_exist_ok=True), modules_dir=it.modules,
                prepare_registry_fn=module_builder._publication_step(
                    module_stitcher.ModuleStitcher().build_publication_registry_bytes, dict(builder=builder))).module_name

    def start():
        stitcher = module_stitcher.ModuleStitcher()
        return stitcher.scan_and_integrate_new_modules()

    def apart(*names):
        """All of them are joined, and no two share an area or a room."""
        registry = json.loads((it.modules / "world_registry.json").read_text())
        assert all(module_stitcher.ModuleStitcher.is_joined_registry_module(registry, name) for name in names)
        ids = [ident for name in names for ident in rooms(name)]
        assert len(ids) == len(set(ids)) == 6 * len(names)
        for name in names:
            carried(name)
        assert not [path.name for path in it.modules.iterdir() if path.name.startswith((".module_import_", ".module_build_"))]

    it.install = lambda name: shutil.copytree(source, it.modules / name)
    it.play, it.start, it.rooms, it.apart = play, start, rooms, apart
    it.install("Made")
    made, rooms_made = files("Made"), rooms("Made")
    shutil.rmtree(it.modules / "Made")
    return it


def test_an_adventure_made_in_play_is_kept_beside_two_that_wait_with_its_ids(same_ids):
    same_ids.install("One")
    same_ids.install("Two")
    assert same_ids.play("Three") == "Three"
    same_ids.apart("Three")
    assert not set(same_ids.rooms("Three")) & set(same_ids.rooms("One"))
    assert sorted(same_ids.start()) == ["One", "Two"]
    same_ids.apart("One", "Two", "Three")


def test_one_start_opens_all_the_adventures_that_wait_with_the_same_ids(same_ids):
    names = ["One", "Three", "Two"]
    for name in names:
        same_ids.install(name)
    assert same_ids.start() == names
    same_ids.apart(*names)
    assert same_ids.start() == []


def test_an_adventure_that_cannot_be_read_holds_up_no_other(same_ids):
    for name in ("Broken", "One", "Two"):
        same_ids.install(name)
    (same_ids.modules / "Broken/areas/K001.json").write_text("{")
    assert same_ids.play("Three") == "Three"
    assert same_ids.start() == ["One", "Two"]
    same_ids.apart("One", "Two", "Three")


def test_rooms_are_avoided_too_where_all_the_areas_of_a_waiting_adventure_are_known(same_ids):
    """Two has the areas of One and other rooms; Three has areas of its own and the rooms of Two."""
    same_ids.install("One")
    same_ids.install("Two")
    for path in [*(same_ids.modules / "Two").rglob("*.json")]:
        path.write_text(path.read_text().replace('"A0', '"C0').replace('"B0', '"D0'))
    two = same_ids.rooms("Two")
    assert two == ["R001", "C01", "C02", "C03", "K001", "D01"]
    from utils.module_refresh_lock import module_refresh_lock

    with module_refresh_lock():
        stitcher = same_ids.stitcher.ModuleStitcher()
        view = stitcher._registry_with_live_publication_identities(dict(modules={}, areas={}))
        view["areas"].pop("R001"), view["areas"].pop("K001")
        clash, why, others = stitcher._detect_legacy_publication_conflicts("Three", str(same_ids.modules / "Two"), view)
    assert clash and others == ("Two",) and "C01" in why
    assert same_ids.play("Three") == "Three"
    assert not set(same_ids.rooms("Three")) & {*two, *same_ids.rooms("One")}


def test_quests_find_their_things_before_the_texts_get_the_new_ids(forge_writer, same_ids):
    """The real step of an adventure made in play: what the quests quote is compared with the room as it was written."""
    import json
    import shutil

    from core.generators import module_builder
    from utils.module_refresh_lock import module_refresh_lock

    source = _forge_files(forge_writer.root / "again" / "Three_Cold_Forges")
    for path in (source / "areas").glob("R001*.json"):
        path.write_text(path.read_text().replace("a brass bellows valve", "a valve for the forge in B01"))
    forge_writer.folder, builder = source, forge_writer.builder
    del forge_writer.sent[:]
    assert forge_writer.plan(_forge_answer())

    def declare():
        folder = next(same_ids.modules.glob(".module_build_*/Three_Cold_Forges"))
        (folder / "module_declaration.json").write_text(json.dumps(builder.declared_facts(folder)))
        return True

    builder.emit_module_declaration, builder._location_declarations = declare, {"R001": []}
    builder.record_engine_verdict = builder.report_undeclared_repeats = lambda *_: None
    same_ids.install("One")
    (same_ids.modules / "One/module_items.json").unlink()  # the list of things of an adventure with this one's name
    with module_refresh_lock():
        same_ids.publishing.publish_module_atomic(
            "Three_Cold_Forges", lambda candidate, final: shutil.copytree(source, candidate, dirs_exist_ok=True), modules_dir=same_ids.modules,
            prepare_registry_fn=module_builder._publication_step(
                same_ids.stitcher.ModuleStitcher().build_publication_registry_bytes, dict(builder=builder)))
    ids = same_ids.rooms("Three_Cold_Forges")
    assert not set(ids) & set(same_ids.rooms("One"))
    room = _forge_read(same_ids.modules / "Three_Cold_Forges", "areas/%s.json" % ids[0])["locations"][1]
    assert room["locationId"] == ids[2] and [row["itemKey"] for row in room["lootItems"]]
    assert "a valve for the forge in" not in str(room["lootTable"])  # the thing took the place of its line
    assert "B01" not in json.dumps(_forge_read(same_ids.modules / "Three_Cold_Forges", "module_plot.json"))


def _levelled_forges(root, *, levels=(1, 3), puzzles=("standard",), quests=("R001",), hounds=(), person=None):
    """(the folder, its name): the three smithies as they are published. ``hounds``: rooms with one more hound; a hound pays 50 XP."""
    import json

    name = "Three_Cold_Forges"
    folder = _forge_files(root / "modules" / name)
    (root / "party_tracker.json").write_text("{}")
    (folder / "monsters").mkdir()
    (folder / "monsters/slag_hound.json").write_text(json.dumps(dict(name="Slag Hound", challengeRating=0.25)))
    for ident, level in zip(("R001", "K001"), levels):
        for path in (folder / "areas").glob(ident + "*.json"):
            area = json.loads(path.read_text())
            for room in area["locations"]:
                if room["locationId"] in hounds:
                    room["monsters"] = [dict(name="Slag Hound", quantity=dict(min=1, max=1))]
                if room["locationId"] == "B01" and person:
                    room["npcs"] = [dict(name="Ilse Coal", disposition=person)]
            path.write_text(json.dumps(dict(area, recommendedLevel=level)))
    for path in folder.glob("module_plot*.json"):
        plot = json.loads(path.read_text())
        for number, point in enumerate(plot["plotPoints"]):
            point["sideQuests"] = [dict(id="SQ%d%02d" % (number, n), title="A hammer", description="It is lost.", involvedLocations=[], status="not started", plotImpact="")
                                   for n in range(quests.count(point["location"]))]
        path.write_text(json.dumps(plot))
    rows = [dict(id="PZ%d" % n, locationId="A02", label="The flue %d" % n, xpTier=tier) if tier != "hound" else
            dict(id="PZ%d" % n, locationId="B01", label="The hound", rewardOccupant=dict(id="slag_hound", resolution="standDown")) for n, tier in enumerate(puzzles)]
    (folder / "module_declaration.json").write_text(json.dumps(dict(
        format="neq-module-declaration", version=1, module=name, beings=[], gateways=[], start=dict(areaId="R001", locationId="A01", source="entry"), puzzles=rows)))
    return folder, name


def _forge_pay(root, name):
    """What each foe pays to one, two and three heroes, and each side quest."""
    from core.nql import event_xp, quest_xp
    from utils import quest_record

    root = str(root)
    foes = {ident: [event_xp._price(seed, root, heads) for heads in (1, 2, 3)] for ident, seed in event_xp._subjects(root, name).items()}
    return foes, quest_xp._prices(root, name, {ident for ident, parent, _ in quest_record.entries(quest_record.authored_plot(root, name)) if parent})


@pytest.mark.parametrize("level, more", [
    (2, {}),  # 100 for the side quest and 200 for the puzzle: level 2 to the point
    (1, dict(puzzles=("minor",))),
    (2, dict(puzzles=("minor",), hounds=("A02", "A03"))),
    (1, dict(puzzles=("minor",), hounds=("A02",))),
    (1, dict(puzzles=("minor", "hound"), quests=("R001", "K001", "K001", "K001"))),  # what the second area pays comes too late
    (1, dict(puzzles=(), quests=("R001",) * 2)),
    (2, dict(puzzles=(), quests=("R001",) * 3)),
    (3, dict(puzzles=("milestone",))),  # 1200 XP: as it was written
    (2, dict(puzzles=("milestone",), levels=(1, 2))),  # never above what the adventure is made for
    (3, dict(levels=(3, 4))),  # 900 + 400, and level 4 is at 2700
    (4, dict(levels=(3, 4), quests=("R001",) * 8)),  # a side quest pays 200 there
])
def test_the_level_of_an_area_is_what_a_hero_can_have_there(tmp_path, monkeypatch, level, more):
    import json

    from core.generators.area_levels import write_area_levels

    monkeypatch.chdir(tmp_path)
    folder, name = _levelled_forges(tmp_path, person="hostile", **more)
    read = lambda: {path.relative_to(folder).as_posix(): json.loads(path.read_text()) for path in folder.rglob("*.json")}
    before, pay = read(), _forge_pay(tmp_path, name)
    first, second = more.get("levels", (1, 3))
    assert write_area_levels(folder, name) == ({} if level == second else dict(R001=first, K001=level))
    after = read()
    if level == second:
        assert after == before
        return
    assert after["areas/K001.json"]["recommendedLevel"] == after["areas/K001_BU.json"]["recommendedLevel"] == level
    assert after["module_declaration.json"].pop("payLevels") == dict(R001=first, K001=second)
    for path in ("areas/K001.json", "areas/K001_BU.json"):
        after[path]["recommendedLevel"] = second
    assert after == before  # not a foe, a check, a thing or a word is another
    assert _forge_pay(tmp_path, name) == pay  # and what they pay is the same
    assert write_area_levels(folder, name) == {}


def test_a_lower_level_on_an_area_takes_no_pay_away(tmp_path, monkeypatch):
    """Without the kept numbers the side quest would pay 100, and who has no rating 50."""
    import json

    from core.generators.area_levels import write_area_levels

    monkeypatch.chdir(tmp_path)
    folder, name = _levelled_forges(tmp_path, puzzles=("minor",), quests=("R001", "K001"), person="hostile", levels=(1, 3))
    assert write_area_levels(folder, name) == dict(R001=1, K001=1)
    foes, quests = _forge_pay(tmp_path, name)
    assert dict(quests)["SQ100"] == 200 and foes["occ:%s/B01/ilse_coal" % name][0] == 100
    declaration = json.loads((folder / "module_declaration.json").read_text())
    declaration.pop("payLevels")
    (folder / "module_declaration.json").write_text(json.dumps(declaration))
    foes, quests = _forge_pay(tmp_path, name)
    assert dict(quests)["SQ100"] == 100 and foes["occ:%s/B01/ilse_coal" % name][0] == 50


@pytest.mark.parametrize("person, level", [("hostile", 2), ("friendly", 1)])
def test_only_who_is_against_the_party_counts_for_the_level(tmp_path, monkeypatch, person, level):
    import json

    from core.generators.area_levels import write_area_levels

    monkeypatch.chdir(tmp_path)
    folder, name = _levelled_forges(tmp_path, puzzles=("minor",))
    declaration = json.loads((folder / "module_declaration.json").read_text())
    (folder / "module_declaration.json").write_text(json.dumps(dict(declaration, dispositions=[dict(location="A02", name="Tolm Ash", disposition=person, challengeRating=0.5)])))
    for path in (folder / "areas").glob("R001*.json"):
        path.write_text(path.read_text().replace('"name": "Tolm Ash", "disposition": "friendly"', '"name": "Tolm Ash", "disposition": "%s"' % person))
    assert write_area_levels(folder, name) == dict(R001=1, K001=level)


def test_a_fault_leaves_the_levels_as_they_were_written(tmp_path, monkeypatch):
    from core.generators import area_levels

    monkeypatch.chdir(tmp_path)
    folder, name = _levelled_forges(tmp_path, puzzles=("huge",))
    told = []
    monkeypatch.setattr(area_levels, "warning", lambda text, **_: told.append(text))
    before = {path: path.read_bytes() for path in folder.rglob("*.json")}
    assert area_levels.write_area_levels(folder, name) == {} and len(told) == 1
    assert {path: path.read_bytes() for path in folder.rglob("*.json")} == before


@pytest.mark.parametrize("case", [
    "missing", "wrong place", "wrong dc", "invalid", "two traps", "removed", "covered", "pair",
    "alarm", "other hazard", "no traps", "new report", "broken report", "write failed", "detector failed",
])
def test_a_trap_advisory_never_costs_the_smithies(same_ids, forge_writer, monkeypatch, case):
    import json
    import shutil
    import types

    from core.generators import module_builder, module_generator
    from core.validation.module_hazards import read_hazards
    from utils.module_refresh_lock import module_refresh_lock

    source, name = _levelled_forges(forge_writer.root / "trapped")
    trap = dict(name="Hot pipe", description="The hot pipe bursts.", detectDC=10, disableDC=11,
                triggerDC=13, damage="1d4 fire damage")
    if case == "alarm":
        trap.update(name="Alarm", description="A bell rings.", damage="None")
    for path in (source / "areas").glob("R001*.json"):
        area = json.loads(path.read_bytes())
        traps = [trap, dict(trap, name="Hot vent")] if case in ("pair", "two traps") else [trap]
        area["locations"][1]["traps"] = [] if case == "no traps" else traps
        path.write_text(json.dumps(area))
    hazard = dict(id="pipe", label="Pipe", locationId="B01" if case == "wrong place" else "A02",
                  check=dict(stats=["save:dexterity"], dc=12 if case == "wrong dc" else 13),
                  failureDamage=dict(count=1, sides=1 if case == "invalid" else 4, damageType="fire"))
    declaration = source / "module_declaration.json"
    if case == "other hazard":
        hazard.update(id="embers", label="Embers")
    rows = [] if case in ("missing", "alarm", "new report", "broken report", "write failed") else [hazard]
    if case == "pair":
        rows.append(dict(hazard, id="vent"))
    declaration.write_text(json.dumps(dict(json.loads(declaration.read_bytes()), hazards=rows)))
    if case == "removed":
        declaration.unlink()
    builder = types.SimpleNamespace(creator_casting=object(), emit_module_declaration=lambda: False, report_undeclared_repeats=lambda *_: None)

    report = source / "validation_report.json"
    prior = dict(issues=[], engine=dict(loaded="declared"), questAdvisories=[dict(questId="PP001")])
    if case != "new report":
        report.write_text("{" if case == "broken report" else json.dumps(prior))
    if case == "detector failed":
        def fail(*args):
            yield {"code": "partial"}
            raise RecursionError("private detail")

        monkeypatch.setattr(module_generator, "trap_hazards", fail)
    if case == "write failed":
        write = module_generator._write_typed_loot

        def fail_report(changes, *args):
            if any(path.name == report.name for path in changes):
                raise OSError("full")
            return write(changes, *args)

        monkeypatch.setattr(module_generator, "_write_typed_loot", fail_report)
    with module_refresh_lock():
        same_ids.publishing.publish_module_atomic(
            name, lambda candidate, final: shutil.copytree(source, candidate, dirs_exist_ok=True), modules_dir=same_ids.modules,
            prepare_registry_fn=module_builder._publication_step(None, dict(builder=builder)))

    final = same_ids.modules / name
    assert final.is_dir() and read_hazards(final) == read_hazards(source)
    assert _forge_read(final, "areas/R001.json")["locations"][1]["traps"] == area["locations"][1]["traps"]
    if case == "detector failed":
        assert _forge_read(final, report.name) == dict(prior, trapAdvisories=[
            dict(code="detectorFailed", detector="trap_hazards")])
    elif case in ("covered", "pair", "other hazard", "no traps", "broken report", "write failed"):
        assert (final / report.name).read_bytes() == report.read_bytes()
    else:
        expected = {} if case == "new report" else prior
        assert _forge_read(final, report.name) == dict(expected, trapAdvisories=[
            dict(code="missingTrapHazard", locationId="A02", triggerDC=13, missing=1)])
    if case in ("write failed", "broken report", "detector failed"):
        assert _forge_read(final, "areas/K001.json")["recommendedLevel"] == 2


@pytest.mark.parametrize("requests,stock,kept", [
    (["kiln_pin"], "here", [0]),
    (["Kiln-Pin"], "here", [0]),
    (["KILN_PIN"], "here", [0]),
    (["kiln-pin"], "duplicate", []),
    (["kiln-pin"], "none", []),
    (["kiln-pin"], "other room", []),
    (["kiln-pin"], "two units", []),
    (["kiln-pin", "KILN_PIN"], "here", []),
    (["kiln_pin", "kiln_pin"], "here", []),
    (["kiln-pin", "kiln_pin"], "here", [1]),
    (["kiln_pin", "kiln-pin"], "here", [0]),
    (["K\u0130LN-PIN"], "here", []),
    (["item-kiln-pin"], "here", []),
    (["kiln pin"], "here", []),
    (["kiln-pin"], "other batch", []),
])
def test_puzzle_identifier_at_publication(tmp_path, monkeypatch, requests, stock, kept):
    import json
    from core.generators import module_generator as maker

    monkeypatch.chdir(tmp_path)
    name = "Glassworks"
    folder = tmp_path / name
    (folder / "areas").mkdir(parents=True)
    rooms = [dict(locationId=loc, description="A kiln.", dmInstructions="A cold flue.",
                  lootTable=["Kiln pin"]) for loc in ("A01", "A02")]
    item = dict(itemKey="kiln_pin", name="Kiln pin", description="Glass.",
                kind="miscellaneous", magical=False, consumable=False, equipment=None)
    puzzles = [dict(id="PZ%d" % i, label="Valve %d" % i, locationId="A01", xpTier="minor",
                    rewardItemKey=key) for i, key in enumerate(requests)]
    slot = dict(locationId="A02" if stock == "other room" else "A01", itemKey="kiln_pin",
                quantity=2 if stock == "two units" else 1, lootTableIndex=0)
    batch = dict(puzzles=puzzles, itemDefinitions=[item] * (2 if stock == "duplicate" else 1),
                 lootPlacements=[] if stock == "none" else [slot])
    side = {"A001": maker.capture_location_declarations("A001", rooms, batch)}
    if stock == "other batch":
        side["B001"] = [side["A001"].pop()]
    area = dict(areaId="A001", areaName="Kilns", locations=rooms, recommendedLevel=1)
    (folder / "areas/A001_BU.json").write_text(json.dumps(area))
    base = dict(format="neq-module-declaration", version=1, module=name)
    decl = dict(base)
    if requests == ["Kiln-Pin"] and stock == "here":
        # Quest planning must still see the release's single source for a repair.
        from types import SimpleNamespace
        from core.generators import quest_writer
        plot = dict(plotPoints=[dict(id="P01", title="Vent", description="Vent the kiln.")])
        (folder / "module_plot.json").write_text(json.dumps(plot))
        builder = SimpleNamespace(config=SimpleNamespace(module_name=name), _location_declarations=side,
                                  declared_facts=lambda _: dict(base))
        preview = quest_writer._typed_copy(builder, folder, tmp_path / "preview")
        assert preview.lies == {"kiln_pin": ["A01"]}
    written = maker.publish_location_declarations(folder, name, decl, side, [], write_declaration=True)
    path = folder / "module_declaration.json"
    if not written:
        path.write_text(json.dumps(decl))
    assert len(decl["puzzles"]) == len(requests)
    assert decl.get("puzzleRewardItems", {}) == {"PZ%d" % i: "kiln_pin" for i in kept}
    assert "rewardItemCandidate" not in path.read_text()
    assert list(maker.puzzle_losses(folder, side, [])) == [
        dict(code="lostPuzzleItem", puzzleId="PZ%d" % i, locationId="A01")
        for i in range(len(requests)) if i not in kept]
    again = dict(base)
    maker.publish_location_declarations(folder, name, again, side, [])
    assert again == decl


@pytest.mark.parametrize("stage", ["capture", "roster", "publication", "eligibility", "linked", "dropped"])
@pytest.mark.parametrize("other,slotted", [
    ("Kiln-Pin", "KILN_PIN"), ("kiln_pin", "KILN_PIN"),
    ("Kiln-Pin", "kiln_pin"), (None, "KILN_PIN"),
])
def test_puzzle_identifier_after_slot_fallback(tmp_path, monkeypatch, stage, other, slotted):
    import json
    from core.generators import module_generator as maker
    from core.validation import module_hazards

    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "modules" / "Glassworks"
    (folder / "areas").mkdir(parents=True)
    room = dict(locationId="A01", description="A kiln.", dmInstructions="A cold flue.",
                lootTable=["Kiln pin"], monsters=[dict(name="Spindle", quantity=dict(min=1, max=1))],
                doors=[dict(locked=True, keyname="Kiln pin")])
    item = dict(itemKey="kiln_pin", name="Kiln pin", description="Glass.",
                kind="miscellaneous", magical=False, consumable=False, equipment=None)
    placed = dict(locationId="A01", itemKey="kiln_pin", quantity=1, lootTableIndex=0)
    valve = dict(id="PZ0", label="Valve", locationId="A01", xpTier="minor", rewardItemKey=other)
    slot = dict(kind="monster", index=9 if stage == "capture" else 0, resolution="terminal")
    flue = dict(valve, id="PZ1", label="Flue", rewardItemKey=slotted, rewardSlot=slot,
                xpTier=None if stage == "dropped" else "minor")
    batch = dict(puzzles=[valve, flue], itemDefinitions=[item], lootPlacements=[placed])
    side = {"A001": maker.capture_location_declarations("A001", [room], batch)}
    assert ("reward" in side["A001"][1]) == (stage != "capture")
    area = dict(areaId="A001", areaName="Kilns", locations=[room], recommendedLevel=1)
    if stage in ("roster", "publication"):
        room["monsters"] = []
    if stage == "roster":
        side = maker.retain_location_declarations(side, [area])
        assert "reward" not in side["A001"][1]
    if stage == "linked":
        (folder / "monsters").mkdir()
        (folder / "monsters/spindle.json").write_text('{"challengeRating": "1"}')
    (folder / "areas/A001_BU.json").write_text(json.dumps(area))
    (folder / "module_plot.json").write_text('{"plotPoints":[{"id":"PP001"}]}')
    reached = []
    validate = module_hazards.validate_puzzle_rewards

    def observe(path, module, rows, subjects):
        reached.extend(p["id"] for p in rows if "rewardOccupant" in p)
        return validate(path, module, rows, subjects)

    monkeypatch.setattr(module_hazards, "validate_puzzle_rewards", observe)
    decl = dict(format="neq-module-declaration", version=1, module=folder.name)
    assert maker.publish_location_declarations(folder, folder.name, decl, side, [], write_declaration=True)
    assert reached == (["PZ1"] if stage in ("eligibility", "linked", "dropped") else [])
    assert len(decl["puzzles"]) == (1 if stage == "dropped" else 2)
    assert any("rewardOccupant" in p for p in decl["puzzles"]) == (stage == "linked")
    # An exact claim still wins. A misspelled slot claim can only veto a
    # tentative link, and only if its puzzle survived independently.
    expected = {}
    if other == "kiln_pin" or (other and stage in ("linked", "dropped")):
        expected = {"PZ0": "kiln_pin"}
    elif slotted == "kiln_pin" and stage not in ("linked", "dropped"):
        expected = {"PZ1": "kiln_pin"}
    assert decl.get("puzzleRewardItems", {}) == expected
    assert "rewardItemClaim" not in (folder / "module_declaration.json").read_text()
    assert bool(list(maker.item_discovery(folder))) == (not expected)
    assert {r["puzzleId"] for r in maker.puzzle_losses(folder, side, []) if r["code"] == "lostPuzzleItem"} == {
        p["id"] for p in (valve, flue) if p["rewardItemKey"] and p["id"] not in expected
        and (p is valve or stage != "dropped")}
    again = dict(decl)
    maker.publish_location_declarations(folder, folder.name, again, side, [])
    assert again == decl


@pytest.mark.parametrize("case", ["kept", "invalid", "wrong key", "no reward", "lost", "lost link", "failure"])
def test_the_maker_reports_only_observed_puzzle_losses(tmp_path, monkeypatch, case):
    import json

    from core.generators import module_generator as maker
    from core.generators.area_levels import write_area_levels

    monkeypatch.chdir(tmp_path)
    folder, name = _levelled_forges(tmp_path, levels=(1, 1))
    room = dict(_FORGE_ROOMS["R001"][1][1], locationId="X02")
    puzzle = dict(id="PZ0", label="The flue", locationId="X02", xpTier="standard",
                  rewardItemKey={"kept": "iron_pin", "invalid": "Bad-Key", "wrong key": "tin_pin"}.get(case))
    if case == "lost link":
        puzzle["rewardSlot"] = dict(kind="npc", index=0, resolution="standDown")
    side = {"X001": maker.capture_location_declarations("X001", [room], dict(puzzles=[puzzle]))}
    assert len(side["X001"]) == 1 and "Bad-Key" not in str(side)
    path = folder / "module_declaration.json"
    final = json.loads(path.read_bytes())
    if case == "lost":
        final["puzzles"] = []
    if case in ("kept", "wrong key"):
        final["puzzleRewardItems"] = {"PZ0": "iron_pin"}
    path.write_text(json.dumps(final))
    report = folder / "validation_report.json"
    report.write_text('{"issues":[]}')
    if case == "failure":
        def fail(*args):
            yield dict(code="partial")
            raise RecursionError("private detail")

        monkeypatch.setattr(maker, "puzzle_losses", fail)
    before = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file() and p != report}
    assert write_area_levels(folder, name, normalization=[{"X02": "A02"}],
                             location_declarations=side) == {}
    assert {p: p.read_bytes() for p in folder.rglob("*") if p.is_file() and p != report} == before
    expected = dict(issues=[])
    if case == "failure":
        expected["puzzleAdvisories"] = [dict(code="detectorFailed", detector="puzzle_losses")]
    elif case not in ("kept", "no reward"):
        code = {"lost": "lostPuzzle", "lost link": "lostPuzzleOccupant"}.get(case, "lostPuzzleItem")
        expected["puzzleAdvisories"] = [dict(code=code, puzzleId="PZ0", locationId="A02")]
    assert json.loads(report.read_bytes()) == expected


@pytest.mark.parametrize("case", [
    "lock", "check", "gift", "both", "elsewhere", "pickup", "search", "feature", "reward",
    "other reward", "namesakes", "unlocked", "readable", "prose", "no stock", "failure",
    "declared", "wrong place", "duplicate", "checked", "wrong key", "auto", "two units", "catalog",
    "pickup only", "check needs pickup", "literal", "formula", "clash", "other module", "malformed",
])
def test_a_needed_thing_without_local_discovery_only_warns_the_author(tmp_path, monkeypatch, case):
    import json

    from core.generators import module_generator as maker
    from core.generators.area_levels import write_area_levels

    monkeypatch.chdir(tmp_path)
    folder, name = _levelled_forges(tmp_path, levels=(1, 1))
    pack = maker.item_pack(name)
    ring = dict(itemKey="iron_ring", name="Iron ring", description="A simple loop.",
                kind="miscellaneous", magical=False, consumable=False, equipment=None)
    pack["items"] = [ring, dict(ring, itemKey="other_ring", name="Iron ring" if case == "namesakes" else "Other ring")]
    (folder / "module_items.json").write_text(json.dumps(pack))
    if case == "clash":
        pack["items"][1]["name"] = "Key: Iron ring"
        (folder / "module_items.json").write_text(json.dumps(pack))
    for path in (folder / "areas").glob("R001*.json"):
        area = json.loads(path.read_bytes())
        start, stock = area["locations"][:2]
        stock["lootItems"] = [dict(itemKey="iron_ring", quantity=0 if case == "no stock" else 2 if case == "two units" else 1)]
        if case not in ("check", "gift", "readable", "catalog", "pickup only", "check needs pickup"):
            key = "Iron ring or the latch" if case == "prose" else "Iron ring"
            if case in ("literal", "formula", "clash"):
                key = "Key: Iron ring" if case != "formula" else "Passphrase: Iron ring"
            start["doors"] = [dict(locked=case != "unlocked", keyname=key)] * 2
        if case == "feature":
            stock["features"] = [dict(name="Iron ring", description="On the anvil.")]
        if case == "readable":
            stock["typedFacts"] = dict(version=1, readables=[dict(name="Iron ring", summary="A mark.")])
        path.write_text(json.dumps(area))
    path = folder / "module_plot_BU.json"
    plot = json.loads(path.read_bytes())
    check = dict(locationId="A02", stat="skill:investigation", dc=12)
    if case in ("check", "both"):
        done = dict(checks=[dict(check, needs=["iron_ring"])])
    elif case == "gift":
        done = dict(handedOver=[dict(locationId="A03", itemKey="iron_ring")])
    else:
        done = dict(checks=[check])
    part = dict(id="ring", label="Examine the forge", done=done)
    if case in ("pickup", "elsewhere", "pickup only"):
        part.update(locationId="A02" if case != "elsewhere" else "A03", done=dict(found=["iron_ring"]))
    if case == "check needs pickup":
        done.update(found=["iron_ring"], checks=[dict(check, needs=["iron_ring"])])
    if case == "search":
        done.update(found=["iron_ring"])
    plot["plotPoints"][0]["parts"] = [part]
    path.write_text(json.dumps(plot))
    if case in ("reward", "other reward"):
        path = folder / "module_declaration.json"
        decl = json.loads(path.read_bytes())
        decl["puzzleRewardItems"] = {"PZ0": "iron_ring" if case == "reward" else "other_ring"}
        path.write_text(json.dumps(decl))
    if case in ("declared", "wrong place", "duplicate", "checked", "wrong key", "auto", "two units", "catalog",
                "other module", "malformed"):
        path = folder / "module_declaration.json"
        decl = json.loads(path.read_bytes())
        cid = "itemdef:module/" + pack["namespace"] + "/iron_ring"
        if case == "catalog":
            decl["doorPairs"] = [dict(keyCatalogIds=[cid])]
        else:
            row = dict(locationId="A01" if case == "wrong place" else "A02",
                       catalogId=cid + ("x" if case == "wrong key" else ""),
                       concealment={"stat": "skill:perception", "dc": 14} if case == "checked" else {},
                       taken=case == "auto")
            decl["searchFinds"] = [row] * (2 if case == "duplicate" else 1)
            if case == "other module":
                decl["module"] = "Other"
            if case == "malformed":
                decl["searchFinds"].append(dict(row, catalogId=[], locationId="A01"))
        path.write_text(json.dumps(decl))
    if case == "failure":
        def fail(*args):
            yield dict(code="partial")
            raise RecursionError("private detail")

        monkeypatch.setattr(maker, "item_discovery", fail)
    report = folder / "validation_report.json"
    report.write_text('{"issues":[]}')
    before = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file() and p != report}
    assert write_area_levels(folder, name) == {}
    assert {p: p.read_bytes() for p in folder.rglob("*") if p.is_file() and p != report} == before
    expected = dict(issues=[])
    if case == "failure":
        expected["itemDiscoveryAdvisories"] = [dict(code="detectorFailed", detector="item_discovery")]
    elif case in ("lock", "elsewhere", "other reward", "check", "gift", "both", "pickup", "pickup only",
                  "wrong place", "duplicate", "checked", "wrong key", "auto", "two units", "catalog", "check needs pickup", "literal",
                  "other module", "malformed"):
        uses = {"check": ["check"], "gift": ["handedOver"], "both": ["check", "lockName"],
                "pickup": ["found", "lockName"], "elsewhere": ["found", "lockName"],
                "pickup only": ["found"], "catalog": ["doorKey"], "check needs pickup": ["check", "found"]}
        expected["itemDiscoveryAdvisories"] = [dict(code="missingItemDiscovery", locationId="A02",
                                                    itemKey="iron_ring", uses=uses.get(case, ["lockName"]), access="unverified")]
    assert json.loads(report.read_bytes()) == expected


def test_maker_placement_is_only_in_the_first_typed_room_request():
    import json
    from core.generators import location_generator as writer, module_generator as maker

    def schema(loot, provider="openai", placement=True):
        fmt, _ = writer._t026_request_options(provider, {}, {"type": "object", "required": ["locations"],
            "properties": {"locations": {"type": "array", "items": {"type": "string"}}}},
            1, include_declarations=True, include_loot=loot, include_placement=placement)
        return fmt["json_schema"]["schema"]["properties"]

    assert "lootPlacements" not in schema(False)
    slot = schema(True)["lootPlacements"]["items"]
    assert slot["required"][-1] == "placement"
    record = slot["properties"].pop("placement")
    assert record["required"] == ["shown", "holderRef", "beforeRemoval"]
    assert record["additionalProperties"] is False
    assert len(json.dumps(record, separators=(",", ":"))) == 327
    slot["required"].pop()
    assert slot == schema(True, "legacy")["lootPlacements"]["items"]
    assert slot == schema(True, placement=False)["lootPlacements"]["items"]
    assert len(maker.PLACEMENT_WORDS.encode("ascii")) == 538


@pytest.mark.parametrize("finale", [None, "A01"])
def test_maker_placement_only_opts_in_from_the_default_entry_point(monkeypatch, finale):
    import json
    import model_config
    from core.generators import location_generator as writer, module_generator as maker
    from utils import build_inputs

    class Captured(Exception):
        pass

    def intercept(task, _fn, **request):
        assert task == "T026"
        raise Captured(request)

    monkeypatch.setattr(writer, "capture_and_fanout", intercept)
    monkeypatch.setattr(build_inputs, "build_provider", lambda: "openai")
    monkeypatch.setattr(model_config, "resolve_callsite_config", lambda *_: {"model": "offline"})
    gen = writer.LocationGenerator.__new__(writer.LocationGenerator)
    gen.generation_schema = {"type": "object", "required": ["locations"],
                             "properties": {"locations": {"type": "array", "items": {"type": "string"}}}}
    area = dict(areaId="R001", areaName="Upper Town", locations=[dict(locationId="A01")])

    def first(story, direct):
        monkeypatch.setattr(build_inputs, "build_story_first", lambda: story)
        with pytest.raises(Captured) as call:
            if direct:
                gen.generate_location_batch(area, {}, {}, area["locations"], finale_location_id=finale, room_rules=object())
            else:
                gen.generate_locations(area, {}, {}, finale_location_id=finale)
        return call.value.args[0]

    story, fallback, default = first(True, True), first(True, False), first(False, False)
    assert json.dumps(story) == json.dumps(fallback)
    suffix = maker.PLACEMENT_WORDS
    message = default["messages"][-1]
    assert message["content"].endswith(suffix) and suffix not in story["messages"][-1]["content"]
    message["content"] = message["content"][:-len(suffix)]
    slot = default["response_format"]["json_schema"]["schema"]["properties"]["lootPlacements"]["items"]
    assert slot["required"].pop() == "placement"
    del slot["properties"]["placement"]
    assert json.dumps(story) == json.dumps(default)

    # A provider's typed code is decisive. Its message never is.
    from concurrent.futures import CancelledError
    from types import SimpleNamespace
    from core.ai import api_client

    for original, retry in (
            (SimpleNamespace(code="invalid_json_schema"), True),
            (SimpleNamespace(body={"error": {"code": "invalid_response_schema"}}), True),
            (None, False), (ConnectionError(), False),
            (SimpleNamespace(code="context_length_exceeded"), False),
            (SimpleNamespace(code="invalid_request_error"), False), (CancelledError(), False)):
        attempts = []

        def refuse(task, _fn, **request):
            attempts.append(request)
            if len(attempts) == 1:
                raise api_client.ProviderCallError("openai", "offline", task, original_error=original,
                                                   message="Invalid schema for response_format")
            raise Captured(request)

        monkeypatch.setattr(writer, "capture_and_fanout", refuse)
        if isinstance(original, CancelledError):
            with pytest.raises(api_client.ProviderCallError):
                first(False, False)
            assert len(attempts) == 1
            continue
        second = first(False, False)
        assert len(attempts) == 2 and attempts[0]["messages"][-1]["content"].endswith(suffix)
        assert (json.dumps(second) == json.dumps(story)) is retry
        assert ("lootPlacements" in second["response_format"]["json_schema"]["schema"]["properties"]) is retry


@pytest.mark.parametrize("case", [
    "ordinary", "absent", "invalid", "unreadable", "partial", "extra", "open", "reward", "given", "other",
    "checked", "something", "unknown", "negative", "bool", "missing holder", "blank holder", "new holder",
    "two units", "two sites", "two finds", "shared holder", "no need", "repaired", "remapped", "check", "check added",
    "live check", "no checks field", "null checks", "unreadable sidecar", "reader refused", "write failed",
    "discarded puzzle", "duplicated puzzle", "other room unknown", "unrelated puzzle", "late puzzle",
    "hazard", "late hazard", "trap", "locked door", "trapped door", "ordinary door", "readables", "leads", "locks",
    "declared door", "door and typed lock", "late locked door", "late trapped door",
    "needs", "handedOver", "found", "newThing", "bad deed", "other new thing", "final deed", "final check",
    "needs only", "wrong pickup", "missing pickup site", "final wrong pickup", "final handover", "competing claim",
    "conflict", "unknown neighbor", "unreadable neighbor", "other namespace", "first read failed",
    "across", "across dropped", "across normalized", "across blank", "across unknown", "across unrelated",
    "earlier reward", "unresolved new", "ambiguous new", "blank new", "duplicate alias",
])
def test_maker_placement_at_final_publication(tmp_path, monkeypatch, case):
    import copy
    import json
    from core.generators import module_generator as maker
    from core.generators.area_levels import write_area_levels
    from core.managers import search_here

    from utils import build_inputs

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(build_inputs, "build_story_first", lambda: False)
    folder, module = _levelled_forges(tmp_path, levels=(1, 1), puzzles=())
    area = _forge_read(folder, "areas/R001_BU.json")
    start, stock = area["locations"][:2]
    if case not in ("no need", "needs only", "final deed"):
        start["doors"] = [dict(locked=True, keyname="Copper hook")]
    stock.update(description="Cold hearth.", dmInstructions="Taking the hook rings the bell.",
                 features=[dict(name="Shelf", description="A recess behind it.")],
                 lootTable=["Copper hook"], dcChecks=["An unrelated check"] if case == "check" else [])
    if case in ("locked door", "trapped door", "declared door", "door and typed lock"):
        door = dict(name="Gate", description="Iron.", type="regular", locked=True, lockDC=15, breakDC=17,
                    keyname="Copper hook", trapped=case == "trapped door", trap="Dart" if case == "trapped door" else "")
        stock["doors"] = [door]
        if case == "door and typed lock":
            stock["typedFacts"] = dict(version=1, locks=[dict(name="Gate", lockDC=15)])
        if case == "declared door":
            start["doors"] = [dict(door)]
            start["connectivity"], stock["connectivity"] = ["A02"], ["A01"]
    record = dict(shown="hidden", holderRef=0, beforeRemoval="nothing")
    if case in ("open", "given", "other", "checked", "reward"):
        record.update(shown=case, holderRef=None, beforeRemoval=None)
    if case in ("something", "unknown"):
        record["beforeRemoval"] = "something" if case == "something" else None
    if case in ("negative", "bool", "missing holder"):
        record["holderRef"] = {"negative": -1, "bool": False, "missing holder": 1}[case]
    if case == "blank holder":
        stock["features"][0]["name"] = ""
    if case == "extra":
        record["extra"] = True
    if case == "partial":
        record.pop("beforeRemoval")
    if case in ("unreadable", "invalid"):
        record = None if case == "invalid" else "unreadable"
    item = dict(itemKey="copper_hook", name="Copper hook", description="A simple hook.",
                kind="miscellaneous", magical=False, consumable=False, equipment=None)
    slot = dict(locationId="A02", itemKey="copper_hook", quantity=2 if case == "two units" else 1, lootTableIndex=0)
    if case != "absent":
        slot["placement"] = record
    batch = dict(itemDefinitions=[item], lootPlacements=[slot])
    if case in ("two finds", "shared holder", "across unrelated"):
        stock["features"].append(dict(name="Rack", description="Spare tools."))
        second = dict(record, holderRef=1) if case != "shared holder" else dict(record, beforeRemoval="something")
        batch["itemDefinitions"].append(dict(item, itemKey="iron_hook", name="Iron hook"))
        batch["lootPlacements"].append(dict(slot, itemKey="iron_hook", lootTableIndex=1, placement=second))
        stock["lootTable"].append("Iron hook")
        start["doors"].append(dict(locked=True, keyname="Iron hook"))
    for suffix in (".json", "_BU.json"):
        (folder / "areas" / ("R001" + suffix)).write_text(json.dumps(area))
    source = copy.deepcopy(area)
    normalization = []
    if case == "remapped":
        source["areaId"] = "X001"
        source["locations"][1]["locationId"] = slot["locationId"] = "X02"
        normalization = [{"X001": "Y001", "X02": "Y02"}, {"Y001": "R001", "Y02": "A02"}]
    ident = source["areaId"]
    puzzle = dict(id="riddle", locationId="A02", label="Balance", xpTier="minor", rewardSlot=None,
                  rewardItemKey="copper_hook")
    hazard = dict(id="pin", locationId="A02", label="Pin", check=dict(stats=["skill:investigation"], dc=14),
                  failureDamage=dict(count=1, sides=4, damageType="piercing"))
    if case == "discarded puzzle":
        batch["puzzles"] = [dict(puzzle, xpTier=None)]
    if case == "duplicated puzzle":
        batch["puzzles"] = [puzzle, dict(puzzle, rewardItemKey=None)]
    if case in ("other room unknown", "unrelated puzzle"):
        batch["puzzles"] = [dict(puzzle, locationId="A01", rewardItemKey=None if case == "unrelated puzzle" else "other")]
    if case == "hazard":
        batch["hazards"] = [hazard]
    side = {ident: maker.capture_location_declarations(ident, source["locations"], batch, allow_placement=True)}
    assert "placement" not in side[ident][-1]["placements"][0]["row"]
    if case.startswith("across"):
        key = {"across normalized": "Copper-Hook", "across blank": "", "across unknown": "lost_key",
               "across unrelated": "iron_hook"}.get(case, "copper_hook")
        rows = [dict(puzzle, locationId="B01", rewardItemKey=key)]
        if case in ("across dropped", "across unrelated"):
            rows.append(dict(rows[0], rewardItemKey=None))
        side["K001"] = maker.capture_location_declarations(
            "K001", [dict(locationId="B01")], dict(puzzles=rows), allow_placement=True)
    if case == "earlier reward":
        claims = set()
        maker.remember_reward_claims(claims, dict(puzzles=[puzzle]))
        side["K001"] = maker.capture_location_declarations(
            "K001", [], {}, earlier_rewards=claims, allow_placement=True)
    if case in ("unresolved new", "ambiguous new", "blank new", "duplicate alias"):
        key = "" if case == "blank new" else "Unbound!"
        bindings = maker.FindBindings()
        deeds = [dict(newThing=dict(itemKey=key))] * (2 if case == "duplicate alias" else 1)
        maker.exclude_deed_claims(side, [dict(quests=[dict(deeds=deeds)])], bindings)
        if case == "duplicate alias":
            bindings.bind(key, "one")
        if case == "ambiguous new":
            bindings.bind(key, "one")
            bindings.bind(key, "two")
        bindings.start_round()
        bindings.bind(key, "one")
        bindings.apply(side)
    if case in ("needs", "handedOver", "found", "newThing", "bad deed", "other new thing", "wrong pickup",
                "missing pickup site", "competing claim", "needs only", "final deed"):
        deed = {case: ["copper_hook"], "locationId": "A02"}
        if case in ("needs", "needs only"):
            deed = dict(needs=["copper_hook"], locationId="A01")
        if case in ("wrong pickup", "final deed"):
            deed = dict(found=["copper_hook"], locationId="A01" if case == "wrong pickup" else "A02")
        if case == "missing pickup site":
            deed = dict(found=["copper_hook"])
        if case == "competing claim":
            deed = dict(locationId="A02", found=["copper_hook"], handedOver=["copper_hook"])
        if case == "newThing":
            deed = {"newThing": item}
        if case == "other new thing":
            deed = {"newThing": dict(item, itemKey="other_key"), "found": ["other_key"]}
        if case == "bad deed":
            deed = {"needs": ["unknown_key"]}
        maker.exclude_deed_claims(side, [dict(quests=[dict(deeds=[deed])])])
        maker.exclude_deed_claims(side, [dict(quests=[])])  # a rewrite cannot clear the veto
    if case == "first read failed":
        pack = folder.parent / "Neighbor" / "module_items.json"
        pack.parent.mkdir()
        pack.write_text(json.dumps(dict(maker.item_pack(module), items=[item])))
        read, denied = Path.read_bytes, []

        def once(path):
            if path.resolve() == pack.resolve() and not denied:
                denied.append(path)
                raise PermissionError
            return read(path)

        monkeypatch.setattr(Path, "read_bytes", once)
    side = maker.retain_location_declarations(json.loads(json.dumps(side)), [source])
    decl = _forge_read(folder, "module_declaration.json")
    assert maker.publish_location_declarations(folder, module, decl, side, normalization, write_declaration=True)
    assert "searchFinds" not in decl and "placement" not in json.dumps(decl)
    if case == "first read failed":
        assert len(denied) == 1
    if case in ("conflict", "unknown neighbor", "unreadable neighbor", "other namespace"):
        pack = folder.parent / "Neighbor" / "module_items.json"
        pack.parent.mkdir()
        owner = "Other" if case == "other namespace" else module
        pack.write_text("{" if case == "unknown neighbor" else json.dumps(dict(maker.item_pack(owner), items=[item])))
        if case == "unreadable neighbor":
            read = Path.read_bytes

            def refused(path):
                if path.resolve() == pack.resolve():
                    raise PermissionError
                return read(path)

            monkeypatch.setattr(Path, "read_bytes", refused)
    if case == "declared door":
        faces = [dict(locationId=a, to=b, doorIndex=0, methods=[dict(id="pick", stat="check:dexterity")])
                 for a, b in (("A01", "A02"), ("A02", "A01"))]
        decl["doorPairs"] = [dict(id="gate", faces=faces)]
        (folder / "module_declaration.json").write_text(json.dumps(decl))
    if case in ("late hazard", "late puzzle"):
        if case == "late hazard":
            decl["hazards"] = [hazard]
        else:
            decl["puzzles"] = [dict(id="late", locationId="A02", label="Latch", xpTier="minor")]
        (folder / "module_declaration.json").write_text(json.dumps(decl))
    if case in ("final deed", "final wrong pickup", "final check", "needs only", "final handover"):
        where = "A01" if case in ("final wrong pickup", "needs only", "final handover") else "A02"
        done = dict(found=["copper_hook"])
        if case in ("final check", "needs only"):
            done = dict(checks=[dict(stat="skill:investigation", locationId=where, dc=14, needs=["copper_hook"])])
        if case == "final handover":
            done = dict(handedOver=[dict(locationId=where, itemKey="copper_hook")])
        for path in folder.glob("module_plot*.json"):
            plot = json.loads(path.read_text())
            plot["plotPoints"][0]["parts"] = [dict(id="work", label="Inspect", locationId=where, done=done)]
            path.write_text(json.dumps(plot))
    if case == "unreadable sidecar":
        side[ident][0]["placements"][0]["discovery"] = None
    if case == "reader refused":
        monkeypatch.setattr(search_here, "read_declared_finds", lambda *_: {})
    if case == "write failed":
        write = maker._write_typed_loot

        def fail_find(changes, directory, path):
            if path is not None:
                raise OSError
            write(changes, directory, path)

        monkeypatch.setattr(maker, "_write_typed_loot", fail_find)
    for path in (folder / "areas").glob("R001*.json"):
        area = json.loads(path.read_bytes())
        stock = area["locations"][1]
        if case in ("late locked door", "late trapped door", "ordinary door"):
            stock["doors"] = [dict(locked=case == "late locked door", trapped=case == "late trapped door")]
        if case == "trap":
            stock["traps"] = [dict(triggerDC=14)]
        if case in ("readables", "leads", "locks"):
            stock["typedFacts"] = {case: [dict(check=dict(stat="skill:perception", dc=14))]}
        if case == "new holder":
            stock["features"][0]["name"] = "Bench"
        if case == "two sites":
            area["locations"][0]["lootItems"] = stock["lootItems"]
        if case == "repaired":
            stock["dmInstructions"] = "The shelf rings when touched."
        if case == "check added" or (case == "live check" and path.name == "R001.json"):
            stock["dcChecks"] = ["Roll first."]
        if case == "no checks field":
            stock.pop("dcChecks")
        if case == "null checks":
            stock["dcChecks"] = None
        path.write_text(json.dumps(area))
    before = {p: p.read_bytes() for p in folder.rglob("*.json")}
    assert write_area_levels(folder, module, normalization=normalization, location_declarations=side) == {}
    path = folder / "module_declaration.json"
    after = json.loads(path.read_bytes())
    if case in ("ordinary", "remapped", "other namespace", "ordinary door", "unrelated puzzle", "other new thing",
                "locked door", "trapped door", "declared door", "late locked door", "late trapped door",
                "needs", "found", "needs only", "final deed", "across unrelated"):
        cid = "itemdef:module/" + maker.item_pack(module)["namespace"] + "/copper_hook"
        row = dict(locationId="A02", catalogId=cid, concealment={}, taken=False)
        assert after == dict(decl, searchFinds=[row])
        assert search_here.declared(module) == {"A02": dict(row, name="Copper hook")}
        if case != "across unrelated":
            assert not list(maker.item_discovery(folder))
        before.pop(path)
    else:
        assert "searchFinds" not in after and search_here.declared(module) == {}
        if case != "no need":
            assert _forge_read(folder, "validation_report.json")["itemDiscoveryAdvisories"][0]["code"] == "missingItemDiscovery"
    assert all(p.read_bytes() == content for p, content in before.items())

    if case == "final deed":
        from core.ai.action_handler import process_action
        from utils import quest_parts, quest_record

        monkeypatch.setattr(checks_state, "CHECKS_STATE_PATH", "modules/checks_state.json")
        party = dict(module=module, partyMembers=["Alix"], partyNPCs=[],
                     worldConditions=dict(currentLocationId="A02", currentAreaId="R001", activeCombatEncounter=""))
        Path("party_tracker.json").write_text(json.dumps(party))
        Path("characters").mkdir(exist_ok=True)
        sheet = Path("characters/alix.json")
        sheet.write_text(json.dumps(dict(name="Alix", role="player", level=1, abilities=dict(intelligence=16),
                                         hitPoints=9, maxHitPoints=9, equipment=[], currency={}, experience_points=0)))
        part = _forge_read(folder, "module_plot.json")["plotPoints"][0]["parts"][0]

        def credit():
            return quest_parts.met(part, quest_parts.Seen(module, {}), quest_record._completion_met)

        assert credit() is None
        draft = json.dumps(dict(narration="You search.", actions=[search_here.ACTION]))
        result = search_here.begin(party, search_here.turn(party), draft, "I search.")
        assert result.name == "Copper hook"
        search_here.acknowledge(result)
        assert credit() is None and json.loads(sheet.read_bytes())["equipment"] == []
        process_action(dict(action="acquireItem", parameters=dict(characterName="Alix", catalogId=cid, quantity=1)),
                       party, {}, [])
        assert credit() == quest_parts.NOT_BY_CHECK and search_here.turn(party) is None
        acquired, = json.loads(sheet.read_bytes())["acquisitions"]
        assert acquired["catalogId"] == cid and acquired["quantity"] == 1


@pytest.mark.parametrize("case", ["unlinked", "linked", "different", "missing", "partial", "failed"])
def test_the_maker_reports_unjoined_names_without_deciding_identity(tmp_path, monkeypatch, case):
    import json

    from core.generators import module_generator
    from core.generators.area_levels import write_area_levels

    monkeypatch.chdir(tmp_path)
    folder, name = _levelled_forges(tmp_path)
    places = ["A01", "A02", "A03"] if case == "partial" else ["A01", "A02"]
    for path in (folder / "areas").glob("R001*.json"):
        area = json.loads(path.read_bytes())
        for room in area["locations"]:
            if room["locationId"] in places:
                other = case == "different" and room["locationId"] == "A02"
                room["npcs"] = [dict(name="Soot" if other else "Ember", role="Smith")]
        path.write_text(json.dumps(area))
    path = folder / "module_declaration.json"
    if case == "missing":
        path.unlink()
    if case in ("linked", "partial"):
        being = dict(name="Ember", home="A01", appearances=places[:2])
        path.write_text(json.dumps(dict(json.loads(path.read_bytes()), beings=[being])))
    if case == "failed":
        def fail(*args):
            yield dict(code="partial")
            raise RecursionError("private detail")

        monkeypatch.setattr(module_generator, "unlinked_appearances", fail)
    report = folder / "validation_report.json"
    prior = dict(issues=[], questAdvisories=[dict(questId="PP001")])
    report.write_text(json.dumps(prior))
    master = folder / "areas" / "R001_BU.json"
    before = json.loads(master.read_bytes())
    levels = write_area_levels(folder, name)
    assert levels == ({} if case == "missing" else {"R001": 1, "K001": 2})
    assert json.loads(master.read_bytes()) == before
    if case == "failed":
        prior["npcAdvisories"] = [dict(code="detectorFailed", detector="unlinked_appearances")]
    elif case in ("unlinked", "missing", "partial"):
        prior["npcAdvisories"] = [dict(code="unlinkedNpcName", name="Ember", locations=places,
                                       unlinked=["A03"] if case == "partial" else places)]
    assert json.loads(report.read_bytes()) == prior


@pytest.mark.parametrize("case", ["distinct", "unknown", "extra", "stale", "wrong room", "renamed", "ambiguous"])
def test_only_matching_distinct_namesakes_are_exempt_at_publication(same_ids, forge_writer, case):
    import json
    import shutil

    from core.generators import module_builder, npc_coherence
    from utils.module_refresh_lock import module_refresh_lock

    same_ids.install("First")  # Force both area and room IDs to change at publication.
    source, name = _levelled_forges(forge_writer.root / "namesakes")
    areas = {key: _forge_read(source, "areas/%s.json" % key) for key in ("R001", "K001")}
    for area in areas.values():
        area["locations"][0]["npcs"] = [dict(name="Ember", disposition="friendly")]
    packet = npc_coherence.build_coherence_packet(areas)
    ids = packet["groups"][0]["occurrenceIds"]
    answer = dict(decisions=[dict(canonicalName="Ember", classification="distinct_people_same_label",
                                  primaryOccurrenceId=ids[0], continuityReason="Two smiths.",
                                  repairs=[dict(occurrenceId=key, keepInRoster=True, description="",
                                                attitude="", dmInstructions="") for key in ids])])
    assert npc_coherence.validate_coherence_response(answer, packet) == (True, [])
    builder = module_builder.ModuleBuilder(module_builder.BuilderConfig(module_name=name, output_directory=str(source)))
    builder.creator_casting = object()
    builder.emit_module_declaration = lambda: False
    log = []
    builder.log = log.append
    if case != "unknown":
        builder.npc_identity_decisions = builder._identity_positions(answer, packet, areas)
    if case == "extra":
        areas["R001"]["locations"][1]["npcs"] = [dict(name="Ember", disposition="friendly")]
    if case == "stale":
        builder.npc_identity_decisions[0]["occurrences"][0]["locationIndex"] = 2
    if case == "wrong room":
        builder.npc_identity_decisions[0]["occurrences"][0]["locationId"] = "A02"
    if case == "renamed":
        for area in areas.values():
            area["locations"][0]["npcs"][0]["name"] = "Ash"
    if case == "ambiguous":
        areas["R001"]["locations"][0]["npcs"] *= 2
    for key, area in areas.items():
        for suffix in (".json", "_BU.json"):
            (source / "areas" / (key + suffix)).write_text(json.dumps(area))
    with module_refresh_lock():
        same_ids.publishing.publish_module_atomic(
            name, lambda candidate, final: shutil.copytree(source, candidate, dirs_exist_ok=True), modules_dir=same_ids.modules,
            prepare_registry_fn=module_builder._publication_step(same_ids.stitcher.ModuleStitcher().build_publication_registry_bytes, dict(builder=builder)))

    first, a, extra, _, second, b = same_ids.rooms(name)
    assert not {first, a, extra, second, b} & {"R001", "A01", "A02", "K001", "B01"}
    final = same_ids.modules / name
    assert _forge_read(final, "module_declaration.json")["beings"] == []
    report = final / "validation_report.json"
    rows = json.loads(report.read_bytes()).get("npcAdvisories", []) if report.exists() else []
    expected = {"distinct": [], "unknown": [a, b], "renamed": [a, b], "extra": [extra]}.get(case, [a])
    assert len(log) == len(rows) == int(bool(expected))
    if rows:
        assert rows[0]["code"] == "unlinkedNpcName"
        assert sorted(rows[0]["unlinked"]) == sorted(expected)


def test_the_levels_are_written_when_an_adventure_is_published_and_follow_its_ids(same_ids, forge_writer):
    import json
    import shutil
    import types

    from core.generators import module_builder
    from utils.module_refresh_lock import module_refresh_lock

    source, name = _levelled_forges(forge_writer.root / "levelled", puzzles=("minor",))
    builder = types.SimpleNamespace(creator_casting=object(), emit_module_declaration=lambda: False, report_undeclared_repeats=lambda *_: None)
    with module_refresh_lock():
        same_ids.publishing.publish_module_atomic(
            name, lambda candidate, final: shutil.copytree(source, candidate, dirs_exist_ok=True), modules_dir=same_ids.modules,
            prepare_registry_fn=module_builder._publication_step(same_ids.stitcher.ModuleStitcher().build_publication_registry_bytes, dict(builder=builder)))
    levels = lambda folder: [_forge_read(folder, "areas/%s.json" % same_ids.rooms(folder.name)[n])["recommendedLevel"] for n in (0, 4)]
    assert levels(same_ids.modules / name) == [1, 1]
    kept = _forge_read(same_ids.modules / name, "module_declaration.json")["payLevels"]
    assert kept == dict(zip((same_ids.rooms(name)[0], same_ids.rooms(name)[4]), (1, 3)))
    # Another start of the game, with one that has the same ids: it gets new ones, and its numbers go with them.
    shutil.copytree(same_ids.modules / name, same_ids.modules / "Late")
    assert same_ids.start() == ["Late"]
    late = same_ids.rooms("Late")
    assert late[0] != same_ids.rooms(name)[0]
    assert _forge_read(same_ids.modules / "Late", "module_declaration.json")["payLevels"] == {late[0]: 1, late[4]: 3}


def test_a_name_with_an_id_in_it_stays_the_name(same_ids):
    """The step of the story finds its enemy by an id that is made of the name."""
    import json

    from utils.roster_conversion import slug

    same_ids.install("One")
    same_ids.install("Two")
    for path in (same_ids.modules / "Two").rglob("*.json"):
        text = path.read_text().replace("Slag Hound", "Hound B01").replace("slag_hound", "hound_b01").replace("Tolm Ash", "Tolm of A02 Yard").replace("Bram Oke", "Hound B01 Keeper of A03")
        path.write_text(text.replace("The hound guards it.", "Hound B01 guards B01. Ask Tolm of A02 Yard in A02, or Hound B01 Keeper of A03."))
    assert same_ids.start() == ["One", "Two"]
    ids = same_ids.rooms("Two")
    folder = same_ids.modules / "Two"
    for name in ("%s.json", "%s_BU.json"):
        lair = _forge_read(folder, "areas/" + name % ids[4])["locations"][0]
        assert lair["monsters"][0]["name"] == "Hound B01"
        assert lair["dmInstructions"] == "Hound B01 guards %s. Ask Tolm of A02 Yard in %s, or Hound B01 Keeper of A03." % (ids[5], ids[2])
        assert _forge_read(folder, "areas/" + name % ids[0])["locations"][1]["npcs"][0]["name"] == "Tolm of A02 Yard"
    end = _forge_read(folder, "module_plot.json")["plotPoints"][1]
    assert '"%s"' % slug("Hound B01") in json.dumps(end) and "slag_hound" not in json.dumps(end)


@pytest.mark.parametrize("stop", ["before the first move", "between the two moves", "before the registry"])
def test_a_stop_in_the_middle_of_new_ids_loses_no_adventure(same_ids, monkeypatch, stop):
    class Stopped(BaseException):
        pass

    names = ["One", "Three", "Two"]
    for name in names:
        same_ids.install(name)
    move, write, moves = same_ids.publishing._replace_entry, same_ids.publishing._replace_exact_bytes, []

    def moving(source, target):
        moves.append(target)
        if len(moves) == {"before the first move": 1, "between the two moves": 2}.get(stop):
            raise Stopped()
        return move(source, target)

    def writing(path, data):
        if stop == "before the registry":
            raise Stopped()
        return write(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(same_ids.publishing, "_replace_entry", moving)
        patch.setattr(same_ids.publishing, "_replace_exact_bytes", writing)
        with pytest.raises(Stopped):
            same_ids.start()
    assert (same_ids.modules / "Three").exists() == (stop != "between the two moves")
    assert sorted(same_ids.start()) == ["Three", "Two"]
    same_ids.apart(*names)


@pytest.mark.parametrize("provider", ["openai", "lmstudio"])
def test_only_a_local_model_reads_the_form_in_words(forge_writer, monkeypatch, provider):
    import re

    from utils import build_inputs

    monkeypatch.setattr(build_inputs, "build_provider", lambda: provider)
    assert forge_writer.plan(_forge_answer())
    prompt = forge_writer.sent[0][0][1]
    assert prompt.count("Return ONLY one JSON object") == (provider == "lmstudio")
    if provider == "lmstudio":  # the form in words has the fields of the real one
        words, real = prompt[prompt.index("Return ONLY"):], forge_writer.w.answer_schema(_forge_adventure(forge_writer.root, ring=True), ["PP001", "PP002"])
        fields = lambda form: {key for name, part in form.get("properties", {}).items() for key in {name} | fields(part)} | {  # noqa: E731
            key for part in [form.get("items"), *form.get("anyOf", [])] if part for key in fields(part)}
        assert fields(real) == set(re.findall(r'"([a-zA-Z]+)":', words)) and "skill:persuasion, check:strength" in words


def _forge_read(folder, name):
    import json

    return json.loads((folder / name).read_text())


def test_each_of_three_smithies_gets_a_deed_of_its_own(forge_writer):
    from core.validation.validate_module_files import ModuleValidator

    before = {path: path.read_bytes() for path in forge_writer.folder.rglob("*.json")}
    assert forge_writer.plan(_forge_answer()) and len(forge_writer.sent) == 1
    assert {path: path.read_bytes() for path in forge_writer.folder.rglob("*.json")} == before  # asked on a copy, which is gone
    assert [path.name for path in forge_writer.folder.parent.iterdir()] == ["Three_Cold_Forges"]
    folder, written = forge_writer.publish()
    assert written == ["PP001", "SQ001", "PP002"]
    plot = _forge_read(folder, "module_plot.json")
    assert plot == _forge_read(folder, "module_plot_BU.json")
    first, second = plot["plotPoints"]
    assert first["doneWhen"] == "Done when the smithies have what they need." and first["description"] == "All three smithies stand cold."
    assert first["parts"] == [
        dict(id="d1", label="Clear the north smithy's flue", locationId="A02", done=dict(checks=[dict(locationId="A02", stat="skill:athletics", dc=12)])),
        dict(id="d2", label="Sew up the south smithy's bellows", locationId="A03", done=dict(checks=[dict(locationId="A03", stat="skill:sleight-of-hand", dc=12)])),
        dict(id="d3", label="Free the old smithy's hearth", locationId="B01", done=dict(checks=[dict(locationId="B01", stat="check:strength", dc=14)]))]
    side = first["sideQuests"][0]
    assert side["description"].startswith("Bram Oke misses") and side["parts"] == [
        dict(id="d1", label="Find the brass valve", locationId="A02", done=dict(found=["brass_bellows_valve"])),
        dict(id="d2", label="Bring the valve to Bram Oke", locationId="A03", after=["d1"], done=dict(handedOver=[dict(itemKey="brass_bellows_valve", locationId="A03")]))]
    assert second["parts"][0]["done"] == dict(resolved=[dict(locationId="B01", occupant="slag_hound", standsDown=True)])
    # The side quest belongs to the places of its deeds, and there the storyteller is told of it; a main step has none.
    from utils.plot_formatting import format_plot_for_ai
    assert side["involvedLocations"] == ["A02", "A03"] and not {"involvedLocations"} & {*first, *second}
    assert "    * The Missing Valve (SQ001) @A02, A03: Bram Oke misses" in format_plot_for_ai(
        dict(plot, plotPoints=[dict(first, status="in progress"), second]))
    for kind in ("", "_BU"):
        gate, north, south = _forge_read(folder, "areas/R001%s.json" % kind)["locations"]
        old, = _forge_read(folder, "areas/K001%s.json" % kind)["locations"]
        assert south["dcChecks"] == ["Dexterity (Sleight of Hand) DC 12: Sew up the bellows; they hold air again."]
        assert old["dcChecks"][1:] == ["Strength DC 14: Break the slag off the hearth."]
        # The typed thing takes the place of its plain line, and the room says where it lies.
        assert north["lootItems"] == [dict(itemKey="brass_bellows_valve", quantity=1)] and north["lootTable"] == ["a bent poker", "3 sp"]
        assert north["features"] == [dict(name="Brass bellows valve", description="It lies between the spare parts.")]
        assert gate["plotHooks"][1:] == ["Wena Holt saw Tolm Ash carry a brass valve into the North Smithy."]
    pack = _forge_read(folder, "module_items.json")
    assert [item["itemKey"] for item in pack["items"]] == ["brass_bellows_valve"] and pack["namespace"].startswith("creator_")
    validator = ModuleValidator(folder, Path(__file__).resolve().parents[1] / "schemas")
    validator.validate_typed_facts()
    assert validator.results["typed_facts"]["errors"] == [] and validator.results["typed_facts"]["passed"] == 1
    schema = _forge_read(Path(__file__).resolve().parents[1] / "schemas", "plot_schema.json")
    from jsonschema import Draft7Validator
    assert not [e.message for e in Draft7Validator(schema).iter_errors(plot) if "parts" in e.path or "doneWhen" in str(e.message)]


def test_a_side_quest_belongs_to_the_places_of_its_deeds(tmp_path):
    from core.generators import quest_writer as w

    def places(*deeds, **more):
        plot = dict(plotPoints=[dict(id="PP001", location="R001", sideQuests=[dict(id="SQ001", involvedLocations=["A01"])])])
        point, = w._write_plot(plot, dict(dict(quests=[_forge_quest(ident, *deeds) for ident in ("PP001", "SQ001") if deeds]), **more))["plotPoints"]
        assert "involvedLocations" not in point and point["location"] == "R001"
        return point["sideQuests"][0]["involvedLocations"]

    ask = _forge_deed("ask", "Ask Bram Oke", "A03", checks=["A03/skill:insight/10"])
    # Each once, in the order of the deeds, and where the game sees them done.
    assert places(ask, _forge_deed("hound", "See the hound gone", "A02", gone=["B01/slag_hound"]), dict(ask, label="Tell Bram Oke")) == ["A03", "B01"]
    # Without deeds it stays as its author wrote it.
    assert places() == places(said=dict(SQ001="Done when the hound is gone.")) == places(quests=[_forge_quest("SQ001")]) == ["A01"]


def test_only_what_is_wrong_is_asked_again_and_the_last_step_once_more(forge_writer):
    first, mended = _forge_answer(), _forge_answer()
    first["PP001"]["deeds"][0]["beingThere"] = True  # only form: mended here, not asked for again
    first["SQ001"]["deeds"][0]["checks"] = ["A02/skill:athletics/12"]  # belongs to the first step, and does the deed without the thing
    first["SQ001"]["deeds"][1]["locationId"] = "A01"
    first["SQ001"]["search"] = True
    first["PP002"]["deeds"][0].update(locationId="A01", gone=[], newCheck=dict(stat="skill:persuasion", dc=12, does="Ask for help."))  # not in the step's area
    mended["PP002"] = first["PP002"]
    answer = forge_writer.plan(first, mended, _forge_answer())
    ids = [[asked for asked, _ in turn] for turn in forge_writer.sent]
    assert ids == [[["PP001", "SQ001", "PP002"]], [["SQ001", "PP002"]], [["PP002"]]]
    again, last = forge_writer.sent[1][0][1], forge_writer.sent[2][0][1]
    wrong = again.split("WHAT IS WRONG:\n")[1].split("\n\n")[0].split("\n")
    assert wrong == [
        '- SQ001: deed "d1": it takes a thing, and another way beside it would do the deed without the thing; give it the thing alone, or one check alone',
        "- SQ001: it is a search, and fewer than two places other than its own tell the way",
        '- PP002: deed "d1": it lies in Upper Town, and this step of the story belongs to Low Road; find its deed there, and end the story elsewhere only with a thing handed over or with a check after another deed',
        "- PP002: the story ends with B01/slag_hound, and none of its deeds is the end of that one (gone)"]
    assert "WRITE THESE QUESTS, each of them once, whole and in the same form, and no other: SQ001, PP002" in again
    assert "- PP002: " in last and "- SQ001" not in last and last.endswith("and no other: PP002")
    assert [quest["id"] for quest in answer["quests"]] == ["PP001", "SQ001", "PP002"]
    # The line on the page moves in every round, and no round shows less than the one before.
    assert {name for name, _ in forge_writer.shown} == {"Writing what each quest asks for"}
    assert [percent for _, percent in forge_writer.shown] == [78, 79, 82, 83, 85, 86]


def test_what_stays_wrong_leaves_the_quest_as_it_was_written(forge_writer):
    bad = _forge_answer()
    bad["SQ001"]["deeds"][0]["newThing"] = None  # nothing to find, and so nothing to hand over
    answer = forge_writer.plan(bad, {})  # the repair says nothing
    assert [quest["id"] for quest in answer["quests"]] == ["PP001", "PP002"]
    folder, written = forge_writer.publish()
    plot = _forge_read(folder, "module_plot.json")
    side = plot["plotPoints"][0]["sideQuests"][0]
    assert written == ["PP001", "PP002"] and side == dict(id="SQ001", title="The Missing Valve", description="A valve is missing.", involvedLocations=["A02"], status="not started", plotImpact="")
    assert not (folder / "module_items.json").exists() and len(_forge_read(folder, "areas/R001.json")["locations"][0]["plotHooks"]) == 1


def test_without_a_repair_only_the_way_or_the_deed_that_is_wrong_goes(forge_writer):
    first = _forge_answer()
    first["SQ001"]["deeds"][0]["checks"] = ["A02/skill:athletics/12"]  # would do the deed without the valve
    first["PP001"]["deeds"][0].update(checks=[], newCheck=dict(stat="skill:nature", dc=12, does="Clear the flue."))
    first["PP002"]["deeds"].insert(0, _forge_deed("ask", "Ask the gate warden about it", "A01", newCheck=dict(stat="skill:persuasion", dc=12, does="Ask the warden.")))
    first["PP002"]["deeds"][1]["after"] = ["ask"]  # the first of the two lies in another step's area
    kept = {quest["id"]: quest["deeds"] for quest in forge_writer.plan(first, {})["quests"]}
    assert [deed["label"] for deed in kept["PP002"]] == ["Get past the slag hound"] and kept["PP002"][0]["after"] == []
    assert forge_writer.w.ways(kept["SQ001"][0]) == [("thing", "brass_bellows_valve")]


@pytest.mark.parametrize("change, kept", [
    (lambda quest: None, True),
    (lambda quest: quest.update(text="All three smithies stand cold, and nobody in the town knows how to light them."), False),
    (lambda quest: quest["deeds"][0].update(newThing=dict(itemKey="flint", name="Flint", description="A flint.", lies="It lies here.", loot=None)), False),
    (lambda quest: quest.update(doneWhen="When they burn."), False),
    (lambda quest: quest.update(doneWhen="Done when " + "x" * 290), True),
    (lambda quest: quest.update(doneWhen="Done when " + "x" * 291), False),
])
def test_a_main_step_without_a_usable_deed_keeps_its_sentence(forge_writer, change, kept):
    """Then the storyteller ends the step, and the sentence says when; unless it speaks of what will not be there."""
    answer = _forge_answer()
    answer["PP001"]["deeds"][0]["label"] = "Clear"  # too short, and no repair comes
    answer["SQ001"]["deeds"] = []  # a side quest has no such sentence
    answer["SQ001"]["text"] = None
    change(answer["PP001"])
    sentence = answer["PP001"]["doneWhen"] if kept else None
    assert forge_writer.plan(answer, {})["said"] == (dict(PP001=sentence) if kept else {})
    folder, written = forge_writer.publish()
    assert written == ["PP002"]
    first = _forge_read(folder, "module_plot.json")["plotPoints"][0]
    assert first.get("doneWhen") == sentence and "parts" not in first
    assert first["description"] == "All three smithies stand cold." and "doneWhen" not in first["sideQuests"][0]


@pytest.mark.parametrize("search", [True, False])
def test_a_search_says_where_the_party_can_hear_of_its_goal(forge_writer, search):
    """Only a search: the text of any other quest names its place. Never a place where the quest itself leads."""
    import json

    for name in ("module_plot.json", "module_plot_BU.json"):
        plot = _forge_read(forge_writer.folder, name)
        plot["plotPoints"][1]["completion"]["visited"] = ["A02"]  # T037 leads the step there too
        (forge_writer.folder / name).write_text(json.dumps(plot))
    answer = _forge_answer()
    told = [dict(locationId=room, line="Somebody carried it off.") for room in ("A01", "A02", "A03", "A01")]
    answer["PP002"].update(search=search, tells=told)
    answer["SQ001"]["search"] = search  # one place is left that can tell it
    assert forge_writer.plan(answer, answer)
    folder, _ = forge_writer.publish()
    first, last = _forge_read(folder, "module_plot.json")["plotPoints"]
    assert last["parts"] and last.get("tells") == (["A01", "A03"] if search else None)
    assert "tells" not in first and "tells" not in first["sideQuests"][0]


@pytest.mark.parametrize("omitted", [True, False])
def test_a_repaired_check_collision_is_only_reported(forge_writer, omitted):
    it, first, repair = forge_writer, _forge_answer(), _forge_answer()
    # A later answer supplies the same check as a quest that was already present.
    for answer in (first, repair):
        answer["PP002"]["deeds"].insert(0, _forge_deed(
            "bell", "Strike the bell", "B01", newCheck=dict(stat="check:strength", dc=14, does="Strike it.")))
    if omitted:
        first.pop("PP001")
    else:
        first["PP001"]["deeds"] = []
    assert it.plan(first, repair)
    assert len(it.sent) == 2
    folder, written = it.publish()
    assert len(written) == 3
    first, last = _forge_read(folder, "module_plot_BU.json")["plotPoints"]

    def dc(point, index):
        return point["parts"][index]["done"]["checks"][0]["dc"]

    assert dc(first, 2) == 14 and dc(last, 0) != 14
    codes = {row["code"] for row in _forge_read(folder, "validation_report.json")["questAdvisories"]}
    assert "proposedCheckCollision" in codes and "collidingCheck" not in codes


def test_a_shared_visit_is_reported_without_changing_either_step(forge_writer):
    it, answer = forge_writer, _forge_answer()
    for key in ("PP001", "PP002"):
        answer[key]["deeds"].insert(0, _forge_deed("reach", "Reach the old hearth", "B01", beingThere=True))
    assert it.plan(answer) and len(it.sent) == 1
    folder, _ = it.publish()
    assert all(q["parts"][0]["done"]["visited"] == ["B01"]
               for q in _forge_read(folder, "module_plot_BU.json")["plotPoints"])
    assert dict(code="sharedVisit", questId="PP002", earlier="PP001", locationId="B01") in (
        _forge_read(folder, "validation_report.json")["questAdvisories"])


def test_the_report_records_what_the_ordinary_repair_removed(forge_writer):
    it, first, second = forge_writer, _forge_answer(), _forge_answer()
    first["PP001"].update(search=True, tells=[])
    second["PP001"]["deeds"].pop()
    assert it.plan(first, second) and len(it.sent) == 2
    folder, _ = it.publish()
    assert len(_forge_read(folder, "module_plot.json")["plotPoints"][0]["parts"]) == 2
    codes = {row["code"] for row in _forge_read(folder, "validation_report.json")["questAdvisories"]}
    assert {"lostDeed", "changedCheck", "blockedSearchClue"} <= codes


@pytest.mark.parametrize("reachable", [True, False])
def test_only_an_unreachable_home_gets_an_absent_target_advisory(forge_writer, reachable):
    import json
    import types
    from utils import quest_parts, quest_record, roster_conversion

    it, first = forge_writer, _forge_answer()
    declared = it.builder.declared_facts(it.folder)
    declared["beings"] = [dict(name="Wena Holt", appearances=["A01", "A02"], home="A01", names=dict(A02="Tolm Ash"))]
    it.builder.declared_facts = lambda folder: declared
    if not reachable:
        for name in ("areas/R001.json", "areas/R001_BU.json"):
            town = _forge_read(it.folder, name)
            town["locations"].append(dict(town["locations"][0], locationId="A04", connectivity=[]))
            (it.folder / name).write_text(json.dumps(town))
        declared["beings"][0].update(appearances=["A04", "A02"], home="A04")
    first["PP001"]["deeds"][0].update(checks=[], gone=["A02/tolm_ash"])
    assert it.plan(first, first) and len(it.sent) == 1
    folder, written = it.publish()
    plot = _forge_read(folder, "module_plot_BU.json")
    assert written == ["PP001", "SQ001", "PP002"]
    assert len(plot["plotPoints"][0]["parts"]) == 3
    if not reachable:
        assert _forge_read(folder, "validation_report.json")["questAdvisories"] == [
            dict(questId="PP001", code="absentTarget", locationId="A02", occupant="tolm_ash")]
        return
    assert not (folder / "validation_report.json").exists()
    module = folder.name
    seen = types.SimpleNamespace(people=roster_conversion.declared_homes(declared["beings"], module),
                                 places={}, module=module, root=None)
    seen.places["loc:%s/A02" % module] = dict(resolved=[dict(id="occ:%s/A01/wena_holt" % module,
                                                           tally=[dict(outcome="departed", count=1)])])
    assert quest_parts.met(plot["plotPoints"][0]["parts"][0], seen, quest_record._completion_met) == -1


@pytest.mark.parametrize("broken_report", [False, True])
def test_a_hidden_clue_costs_neither_a_call_nor_a_deed(forge_writer, broken_report):
    it, answer = forge_writer, _forge_answer()
    # One of the two supposed clues is behind a hidden way.
    declared = it.builder.declared_facts(it.folder)
    declared["hiddenWays"] = [{"from": "A01", "to": "A02"}]
    it.builder.declared_facts = lambda folder: declared
    answer["PP002"].update(search=True, tells=[dict(locationId=place, line="Try the old smithy.")
                                               for place in ("A01", "A02")])
    assert it.plan(answer, answer, answer)
    assert len(it.sent) == 1
    if broken_report:
        (it.folder / "validation_report.json").write_text("{")
    folder, written = it.publish()
    assert written == ["PP001", "SQ001", "PP002"]
    last = _forge_read(folder, "module_plot.json")["plotPoints"][-1]
    assert last["parts"][0]["done"]["resolved"][0]["occupant"] == "slag_hound"
    if broken_report:
        assert (folder / "validation_report.json").read_text() == "{"
        return
    assert _forge_read(folder, "validation_report.json")["questAdvisories"] == [
        {"questId": "PP002", "code": "blockedSearchClue"}]


@pytest.mark.parametrize("hidden", [False, True])
def test_published_clues_are_checked_even_without_the_drafts(forge_writer, hidden):
    from utils import quest_parts

    it, answer = forge_writer, _forge_answer()
    if hidden:
        declared = it.builder.declared_facts(it.folder)
        declared["hiddenWays"] = [{"from": "A01", "to": "A02"}]
        it.builder.declared_facts = lambda folder: declared
    answer["PP002"].update(search=True, tells=[dict(locationId=place, line="Try the old smithy.")
                                               for place in ("A01", "A02")])
    assert it.plan(answer)
    del it.builder._quest_rounds
    folder, written = it.publish()
    assert written == ["PP001", "SQ001", "PP002"] and len(it.sent) == 1
    assert quest_parts.tellers(_forge_read(folder, "module_plot.json")["plotPoints"][1]) == ["A01", "A02"]
    if hidden:
        assert _forge_read(folder, "validation_report.json")["questAdvisories"] == [
            {"questId": "PP002", "code": "blockedSearchClue"}]
    else:
        assert not (folder / "validation_report.json").exists()


def test_the_author_checks_every_approach_and_every_local_pointer(tmp_path):
    from core.generators.quest_writer import progression_faults

    adv = _forge_adventure(tmp_path)
    first, last = adv.steps
    adv.declaration.update(arrivals=["PP001", "PP002"], hiddenWays=[{"from": "A03", "to": "B01"}])
    first.update(completion=dict(version=1, visited=["A03"]))
    last.update(completion=dict(version=1, visited=["B01"]))
    local = dict(destinationLocationId="A03", label="Examine the hearth", after=dict(visited=["A03"]), until=dict(visited=["B01"]))
    lead = dict(destinationLocationId="A03", label="Seek the smith", until=dict(visited=["A03"]))
    goal = dict(destinationLocationId="B01", label="Clear the slag", after=dict(visited=["B01"]))
    last.update(publicLead=dict(version=1, waypoints=[local, lead, goal]))

    def issues():
        return list(progression_faults("Forges", adv.plot, adv.rooms, adv.declaration))

    assert issues() == []
    first["completion"]["visited"].append("B01")
    assert issues() == [("PP002", "sharedArrival", "PP001", "B01")]
    first["completion"]["visited"].pop()
    adv.rooms["A02"]["areaConnectivityId"].append("B01")
    assert issues() == [("PP002", "bypassedArrival", "PP001", "B01")]
    adv.rooms["A02"]["areaConnectivityId"].clear()
    last["publicLead"]["waypoints"].remove(local)
    assert issues() == [("PP002", "leadGap", "A03")]
    goal.update(publicRoad=["A03", "B01"])
    assert ("PP002", "hiddenPublicRoad", "A03", "B01") in issues()


def test_an_existing_collision_and_hidden_road_are_only_reported(forge_writer):
    import json

    it = forge_writer
    plot = _forge_read(it.folder, "module_plot_BU.json")
    for point in plot["plotPoints"]:
        point["parts"] = [dict(id="d1", label="Clear the flue", locationId="A02",
                               done={"checks": [dict(locationId="A02", stat="skill:athletics", dc=12)]})]
    plot["plotPoints"][1]["publicLead"] = dict(version=1, waypoints=[
        dict(destinationLocationId="B01", label="Clear the slag", publicRoad=["A03", "B01"], after=dict(visited=["B01"]))])
    text = json.dumps(plot)
    for name in ("module_plot.json", "module_plot_BU.json"):
        (it.folder / name).write_text(text)
    declaration = it.builder.declared_facts(it.folder)
    declaration["hiddenWays"] = [{"from": "A03", "to": "B01"}]
    it.builder.declared_facts = lambda folder: declaration
    folder, result = it.publish()
    assert not result and not it.sent
    assert all((folder / name).read_text() == text for name in ("module_plot.json", "module_plot_BU.json"))
    codes = {row["code"] for row in _forge_read(folder, "validation_report.json")["questAdvisories"]}
    assert {"collidingCheck", "leadGap", "hiddenPublicRoad"} <= codes


@pytest.mark.parametrize("name", [
    "_quest_advisories", "progression_faults", "_arrival_faults", "_lead_gaps", "_road_faults",
    "_missing_deeds", "_shared_visits", "_absent_targets", "_check_collisions", "_lost_deeds", "_search_clues",
])
def test_a_failed_detector_loses_only_its_own_advisory(forge_writer, monkeypatch, name):
    from core.validation.validate_module_files import ModuleValidator

    def fail(*args):
        yield ("partial", "discard")
        raise RecursionError("private detail")

    it, answer = forge_writer, _forge_answer()
    declared = it.builder.declared_facts(it.folder)
    declared["hiddenWays"] = [{"from": "A01", "to": "A02"}]
    it.builder.declared_facts = lambda folder: declared
    answer["PP002"].update(search=True, tells=[dict(locationId=place, line="Try the old smithy.")
                                               for place in ("A01", "A02")])
    assert it.plan(answer)
    monkeypatch.setattr(it.w, name, fail)
    folder, written = it.publish()
    assert written == ["PP001", "SQ001", "PP002"] and len(it.sent) == 1
    failure = dict(code="detectorFailed", detector=name)
    expected = [failure]
    if name not in ("_quest_advisories", "_search_clues"):
        expected.append(dict(questId="PP002", code="blockedSearchClue"))
    assert _forge_read(folder, "validation_report.json")["questAdvisories"] == expected
    if name in ("progression_faults", "_arrival_faults", "_lead_gaps", "_road_faults"):
        validator = ModuleValidator(folder, Path(__file__).resolve().parents[1] / "schemas")
        validator.validate_typed_facts()
        assert failure in validator.passable_step_advisories
        assert "partial" not in str(validator.passable_step_advisories)


def test_a_long_quest_chain_keeps_the_same_cycle_cut():
    from utils import quest_record

    steps = [dict(id="Q%04d" % n, nextPoints=["Q%04d" % (n - 1)] if n else []) for n in range(1100)]
    plot = dict(plotPoints=steps)
    quests = quest_record.declare("Forges", plot, [])
    assert all(quests[step["id"]].requires == [quests[nxt["id"]].id] for step, nxt in zip(steps, steps[1:]))
    steps[0]["nextPoints"] = ["Q1099"]
    cyclic = quest_record.declare("Forges", plot, [])
    assert [q.requires for q in cyclic.values()] == [q.requires for q in quests.values()]
    assert cyclic["Q1099"].notes[-1] == "requirement Q0000 closes a cycle; left out"


def test_a_copy_that_cannot_be_deleted_costs_no_deed(forge_writer, monkeypatch):
    """Windows, while a scanner has one of its files open."""
    import os

    with monkeypatch.context() as held:
        held.setattr(os, "rmdir", Mock(side_effect=PermissionError("in use")))
        assert len(forge_writer.plan(_forge_answer())["quests"]) == 3
        assert os.rmdir.called
    assert forge_writer.publish()[1] == ["PP001", "SQ001", "PP002"]


@pytest.mark.parametrize("provider, rounds", [("openai", 2), ("lmstudio", 1)])
def test_a_local_model_that_says_nothing_is_not_asked_a_second_time(forge_writer, monkeypatch, provider, rounds):
    from utils import build_inputs

    monkeypatch.setattr(build_inputs, "build_provider", lambda: provider)
    assert bool(forge_writer.plan(None, _forge_answer())) == (rounds == 2) and len(forge_writer.sent) == rounds
    forge_writer.sent.clear()
    answer = _forge_answer()
    assert len(forge_writer.plan(dict(PP001=answer["PP001"]), answer)["quests"]) == 3 and len(forge_writer.sent) == 2


def test_a_sentence_alone_is_written_too(forge_writer):
    answer = dict(PP001=_forge_answer()["PP001"])
    answer["PP001"]["deeds"] = []
    assert forge_writer.plan(answer, {}, {})["quests"] == []
    folder, written = forge_writer.publish()
    assert written == [] and _forge_read(folder, "module_plot_BU.json")["plotPoints"][0]["doneWhen"].startswith("Done when ")


def test_one_quest_that_the_game_refuses_costs_no_other(forge_writer):
    """The declaration knows Tolm by a second name at the south smithy: his end would be the deed of two quests."""
    import json

    answer = _forge_answer()
    answer["PP001"]["deeds"][0].update(checks=[], gone=["A02/tolm_ash"])
    answer["SQ001"] = _forge_quest("SQ001", _forge_deed("bram", "Get Bram Oke out of the way", "A03", gone=["A03/bram_oke"]))
    assert len(forge_writer.plan(answer)["quests"]) == 3
    declaration = forge_writer.builder.declared_facts(forge_writer.folder)
    declaration["beings"] = [dict(name="Tolm Ash", home="A02", appearances=["A02", "A03"], aliases=["Bram Oke"])]
    (forge_writer.folder / "module_declaration.json").write_text(json.dumps(declaration))
    assert forge_writer.publish()[1] == ["PP001", "PP002"]


def test_an_adventure_without_a_usable_quest_is_not_touched(forge_writer):
    import json

    text = "A hound of slag keeps the old smithy, and nobody can light its hearth."
    answer = dict(PP002=dict(_forge_answer()["PP002"], text=text))
    assert forge_writer.plan(answer, {})
    for name in ("K001.json", "K001_BU.json"):
        area = _forge_read(forge_writer.folder, "areas/" + name)
        area["locations"][0]["monsters"] = []
        (forge_writer.folder / "areas" / name).write_text(json.dumps(area))
    before = {path: path.read_bytes() for path in forge_writer.folder.rglob("*.json")}
    assert forge_writer.publish()[1] == [] and {path: path.read_bytes() for path in before} == before
    forge_writer.builder.quest_plan["quests"][0]["text"] = None  # then its sentence still holds
    assert forge_writer.publish()[1] == []
    assert _forge_read(forge_writer.folder, "module_plot.json")["plotPoints"][1]["doneWhen"].startswith("Done when ")


def test_no_answer_and_a_broken_one_leave_the_adventure_as_it_is(forge_writer):
    before = {path: path.read_bytes() for path in forge_writer.folder.rglob("*.json")}
    assert forge_writer.plan(None, None, _forge_answer()) is None and len(forge_writer.sent) == 2  # the last step is not asked for alone then
    forge_writer.sent.clear()
    assert forge_writer.plan(RuntimeError("anything")) is None
    assert forge_writer.publish()[1] == []
    assert {path: path.read_bytes() for path in before} == before


@pytest.mark.parametrize("stop", ["LiveProviderSuperseded", "ReadOnlySaveStop", "ModuleCreationCancelledError", "BuildConnectionStopped"])
def test_a_stop_ends_the_build_and_is_not_swallowed_by_the_quests(forge_writer, stop):
    kind = next(k for k in forge_writer.w._stops() if k.__name__ == stop)
    raised = kind.__new__(kind)
    with pytest.raises(kind):
        forge_writer.plan(raised)
    assert [path.name for path in forge_writer.folder.parent.iterdir()] == ["Three_Cold_Forges"]


def test_the_quests_follow_the_ids_of_the_published_adventure(forge_writer):
    """The area ids and then the room ids may change when the adventure is published."""
    forge_writer.plan(_forge_answer())
    folder, written = forge_writer.publish(
        places=dict(R001="R002", A01="D01", A02="D02", A03="D03", B01="E01"),
        normalization=[dict(R001="R002"), dict(A01="D01", A02="D02", A03="D03", B01="E01")])
    first, second = _forge_read(folder, "module_plot.json")["plotPoints"]
    assert written == ["PP001", "SQ001", "PP002"]
    assert [(p["locationId"], p["done"]["checks"][0]["locationId"]) for p in first["parts"]] == [("D02", "D02"), ("D03", "D03"), ("E01", "E01")]
    assert first["sideQuests"][0]["parts"][1]["done"] == dict(handedOver=[dict(itemKey="brass_bellows_valve", locationId="D03")])
    assert second["parts"][0]["done"] == dict(resolved=[dict(locationId="E01", occupant="slag_hound", standsDown=True)])
    assert len(_forge_read(folder, "areas/R001.json")["locations"][0]["plotHooks"]) == 2


@pytest.mark.parametrize("case", ["unknown", "elsewhere", "disk"])
def test_the_quests_are_written_as_a_whole_or_not_at_all(forge_writer, monkeypatch, case):
    import os

    forge_writer.plan(_forge_answer())
    places = dict(B01="E01") if case == "elsewhere" else {}
    real, moved = os.replace, []

    def replace(source, target):
        moved.append(target)
        if case == "disk" and len(moved) == 3:
            raise OSError("the disk is full")
        return real(source, target)

    monkeypatch.setattr(os, "replace", replace)
    folder, written = forge_writer.publish(places=places, normalization=None if case == "unknown" else [])
    assert written == [] and (len(moved) > 3) == (case == "disk")  # what was moved is put back
    fresh = _forge_files(forge_writer.root / "fresh" / "Three_Cold_Forges", places)
    assert all((folder / path.relative_to(fresh)).read_bytes() == path.read_bytes() for path in fresh.rglob("*.json"))
    assert not (folder / "module_items.json").exists()


def test_a_line_that_moved_stays_and_a_taken_list_name_brings_no_new_thing(forge_writer):
    import json

    from core.generators.module_generator import item_pack

    forge_writer.plan(_forge_answer())
    for name in ("R001.json", "R001_BU.json"):
        area = _forge_read(forge_writer.folder, "areas/" + name)
        area["locations"][1]["lootTable"].pop(0)
        (forge_writer.folder / "areas" / name).write_text(json.dumps(area))
    neighbour = forge_writer.root / "modules" / "Other"
    neighbour.mkdir()
    (neighbour / "module_items.json").write_text(json.dumps(item_pack("Three_Cold_Forges")))
    folder, written = forge_writer.publish()
    assert written == ["PP001", "PP002"] and not (folder / "module_items.json").exists()
    (neighbour / "module_items.json").unlink()
    folder, written = forge_writer.publish()
    room = _forge_read(folder, "areas/R001.json")["locations"][1]
    assert "SQ001" in written and room["lootTable"] == ["a brass bellows valve", "3 sp"]  # the line has moved: it stays


@pytest.fixture
def forge_played(forge_writer, monkeypatch):
    """The three smithies with their deeds, begun on the real rules engine. ``ask()`` is the game's wait for the player:
    it asks how the places look later and answers when the work is over. ``hold`` stops it in the middle of its call."""
    import json
    import shutil
    import threading
    import types

    from core.generators import finished_places, module_declaration
    from core.nql import occupants
    from utils import completed_scenes, quest_record

    answer = _forge_answer()
    answer["PP002"]["deeds"].insert(0, _forge_deed("reach", "Reach the old smithy", "B01", beingThere=True))
    forge_writer.plan(answer)
    folder = shutil.move(forge_writer.publish()[0], forge_writer.root / "modules" / "Three_Cold_Forges")
    party = _forge_read(folder, "party_tracker.json")
    party.update(module="Three Cold Forges", partyMembers=["Mara"])
    Path("party_tracker.json").write_text(json.dumps(party))
    Path("characters").mkdir()
    Path("characters/mara.json").write_text(json.dumps(dict(name="Mara", level=1, experience_points=0, hitPoints=10, maxHitPoints=10, equipment=[], ammunition=[])))
    Path("modules/world_registry.json").write_text(json.dumps(dict(modules=dict(Three_Cold_Forges={}))))
    assert occupants.request(view=("loc:Three_Cold_Forges/A01",))["ok"]
    quest_record.quest_view("Three_Cold_Forges", create=True)
    it = types.SimpleNamespace(folder=folder, sent=[], hold=None, reached=threading.Event(), places=finished_places, record=quest_record,
                               file=folder / completed_scenes.PLACES_FILE, answers=lambda ids: {ident: {} for ident in ids})
    for name in ("_RUNNING", "_TRIED"):
        monkeypatch.setattr(finished_places, name, {})
    monkeypatch.setattr(finished_places, "_SETTLED", set())

    def side_by_side(task, name, jobs, parent=None, on_beat=None):
        assert (task, name, on_beat) == ("T134", "finished_places", None)
        asked = [(schema["properties"]["places"]["items"]["properties"]["id"]["enum"], prompt) for schema, prompt in jobs]
        it.sent.append(asked)
        it.reached.set()
        if it.hold is not None:
            assert it.hold.wait(20)
        out = []
        for ids, _ in asked:
            given = it.answers(ids)
            out.append(given and dict(places=[dict(dict(id=ident, text="%s, later." % ident, instructions="All is done at %s." % ident, featuresGone=[], toldGone=[], checksGone=[0]), **row)
                                              for ident, row in given.items()]))
        return out

    monkeypatch.setattr(module_declaration, "side_by_side", side_by_side)

    def ask(wait=True):
        work = finished_places.start("Three Cold Forges")
        if work is not None and wait:
            work.join(30)
            assert not work.is_alive() and not finished_places._RUNNING
        return work

    def look(ident):
        rooms = {room["locationId"]: room for area in ("R001", "K001") for room in _forge_read(folder, "areas/%s.json" % area)["locations"]}
        return completed_scenes.project("Three Cold Forges", rooms[ident])

    def done(key, status="completed"):
        assert quest_record.apply_update(dict(plotPointId=key, newStatus=status, plotImpact="It was done."), "turn:" + key, "Three_Cold_Forges")

    it.ask, it.look, it.done = ask, look, done
    it.read = lambda: json.loads(it.file.read_text())
    it.kept = lambda: [row["locationId"] for row in it.read()["places"]]
    return it


def test_the_places_of_a_new_adventure_learn_how_they_look_later(forge_played):
    """The words, the answer, and when it is shown: a place has deeds of several quests, and all of them must be done."""
    it, before = forge_played, forge_played.places.PLACES
    assert it.read() == dict(format="neq-finished-places", version=1, asked={}, places=[])
    old = {ident: it.look(ident) for ident in ("A01", "A02", "A03", "B01")}
    it.answers = lambda ids: dict(A02=dict(featuresGone=[0, 7], toldGone=[-1]), A03=dict(checksGone=[]), B01=dict(checksGone=[1, 0, 1]))
    it.ask()
    (ids, prompt), = it.sent[0]
    assert len(it.sent) == 1 and ids == ["A02", "A03", "B01"] and prompt.startswith(before + "\n\nQUESTS:\n")
    assert '{"title": "The Missing Valve", "text": "Bram Oke misses the brass valve of his bellows.' in prompt
    assert '"features": ["0: Brass bellows valve: It lies between the spare parts."]' in prompt
    assert '"checks": ["0: Constitution DC 13: Bear the heat.", "1: Strength DC 14: Break the slag off the hearth."], "who": ["Slag Hound"]' in prompt
    assert ('"deeds": [{"quest": "Three Cold Smithies", "deed": "Free the old smithy\'s hearth", "doneBy": ["a won check"]}, '
            '{"quest": "The Slag Hound", "deed": "Get past the slag hound", "doneBy": ["that one being gone from here: beaten, given up, left, joined the party or dead"]}]') in prompt
    assert '"deed": "Find the brass valve", "doneBy": ["taking the thing"]' in prompt
    assert '"deed": "Bring the valve to Bram Oke", "doneBy": ["handing it over here, where it stays"]' in prompt
    assert it.read()["asked"] == dict(A02=1, A03=1, B01=1) and it.read()["places"] == [
        dict(locationId="A02", after=["PP001.d1", "SQ001.d1"], description="A02, later.", dmInstructions="All is done at A02.", omit=dict(features=[0], dcChecks=[0])),
        dict(locationId="A03", after=["PP001.d2", "SQ001.d2"], description="A03, later.", dmInstructions="All is done at A03."),
        dict(locationId="B01", after=["PP001.d3", "PP002.d2"], description="B01, later.", dmInstructions="All is done at B01.", omit=dict(dcChecks=[0, 1]))]
    assert {ident: it.look(ident) for ident in old} == old  # nothing is done yet
    it.done("PP001", "in progress")
    it.done("PP001.d1")
    assert it.look("A02")["description"] == old["A02"]["description"]  # the valve still lies there
    it.done("SQ001", "in progress")
    it.done("SQ001.d1")
    assert it.look("A02") == dict(old["A02"], description="A02, later.", dmInstructions="All is done at A02.", features=[], dcChecks=[])
    it.done("SQ001.d2")
    assert it.look("A03") == old["A03"]  # the valve is back, the bellows are still torn
    assert it.look("B01") == old["B01"] and it.look("A01") == old["A01"]
    assert it.ask() is None and len(it.sent) == 1  # everything is there


def test_an_adventure_that_owes_nothing_is_never_asked(forge_played, monkeypatch):
    it = forge_played
    monkeypatch.setattr("utils.play_allowance.refuses_turn", lambda: True)
    assert it.ask() is None  # the player's allowance is used up
    monkeypatch.setattr("utils.play_allowance.refuses_turn", lambda: False)
    it.file.rename(it.folder / "elsewhere.txt")
    assert it.ask() is None and not it.sent
    assert it.look("A02")["description"] == "A cold hearth."


def test_a_place_without_an_answer_is_asked_for_again_at_the_next_start(forge_played):
    """What is missing, empty or not asked for costs the others nothing; three times is enough."""
    from utils.capture import live_provider_call

    it = forge_played
    it.answers = lambda ids: dict(A02=dict(text=" "), A03={})
    it.ask()
    assert it.kept() == ["A03"] and it.ask() is None  # not twice in one start
    it.answers = lambda ids: None
    for times in (2, 3):
        live_provider_call.bump_game_epoch("a test's Load")
        it.ask()
        assert [ids for ids, _ in it.sent[-1]] == [["A02", "B01"]] and it.read()["asked"] == dict(A02=times, A03=1, B01=times)
    live_provider_call.bump_game_epoch("a test's Load")
    it.ask()
    assert len(it.sent) == 3 and it.kept() == ["A03"] and it.look("A02")["description"] == "A cold hearth."


def test_a_long_adventure_is_asked_for_in_several_calls(forge_played, monkeypatch):
    monkeypatch.setattr(forge_played.places, "MOST_PLACES", 2)
    forge_played.ask()
    assert [ids for ids, _ in forge_played.sent[0]] == [["A02"], ["A03", "B01"]] and forge_played.kept() == ["A02", "A03", "B01"]


def test_a_local_model_gets_one_place_while_the_game_waits(forge_played, monkeypatch):
    """It answers the player's turns too: never beside the welcome, and never a second place in the same wait."""
    from utils import build_inputs
    from utils.capture import live_provider_call

    it = forge_played
    monkeypatch.setattr(build_inputs, "build_provider", lambda: "lmstudio")
    monkeypatch.setattr(live_provider_call, "get_active_welcome_scope", lambda: object())
    assert it.ask() is None
    monkeypatch.setattr(live_provider_call, "get_active_welcome_scope", lambda: None)
    it.answers = lambda ids: ids != ["A02"] and {ident: {} for ident in ids}  # no answer for one costs the next nothing
    for kept in ([], ["A03"], ["A03", "B01"]):
        it.ask()
        assert it.kept() == kept and [len(ids) for ids, _ in it.sent[-1]] == [1] and it.sent[-1][0][1].endswith(it.places.FORM)
    assert it.ask() is None and len(it.sent) == 3


@pytest.mark.parametrize("meanwhile", ["nothing", "moves", "saves", "loads", "restarts", "quits", "another adventure", "other deeds", "another writer"])
def test_the_work_beside_the_game_never_touches_the_players_state(forge_played, meanwhile):
    """While the call is out the player moves at once, saves, loads, quits or starts again. Every other file of the game is
    as the game itself left it, a save is whole, and the text is there as a whole or not at all."""
    import json
    import threading

    from updates.save_game_manager import SaveGameManager
    from utils.capture import live_provider_call

    it = forge_played
    state = lambda: {path: path.read_bytes() for path in it.folder.parents[1].rglob("*") if path.is_file() and path != it.file and "locks" not in str(path) and path.suffix != ".lock"}
    saves = SaveGameManager()
    made, said = saves.create_save_game("Before the first move.")
    assert made, said
    it.hold = threading.Event()
    work = it.ask(wait=False)
    assert it.reached.wait(20)
    owed = it.read()
    assert owed["asked"] == dict(A02=1, A03=1, B01=1) and not owed["places"]  # counted before it was sent
    assert it.ask(wait=False) is None  # one at a time
    if meanwhile == "moves":
        it.done("PP001", "in progress")
        for key in ("PP001.d3", "PP002.d2"):
            it.done(key)
        assert it.look("B01")["description"] == "A hearth under slag."
    elif meanwhile == "saves":
        made, said = saves.create_save_game("In the middle.")
        assert made, said
    elif meanwhile == "loads":
        it.done("PP001", "in progress")
        loaded, said = saves.restore_save_game(saves.list_save_games()[0]["save_folder"])
        assert loaded, said
        assert it.record.quest_view("Three_Cold_Forges")["PP001"]["status"] == "unstarted"
    elif meanwhile == "quits":
        threading.Timer(0.2, it.hold.set).start()
        live_provider_call.reap_episode_captures(stop=True)
        assert not it.places._RUNNING and it.read() == owed  # it was waited for
    elif meanwhile == "another adventure":
        plot = _forge_read(it.folder, "module_plot_BU.json")
        plot["plotPoints"][0]["parts"][0]["label"] = "Something else here"
        (it.folder / "module_plot_BU.json").write_text(json.dumps(plot))
    elif meanwhile == "other deeds":
        plot = _forge_read(it.folder, "module_plot_BU.json")
        del plot["plotPoints"][0]["parts"][2]
        (it.folder / "module_plot_BU.json").write_text(json.dumps(plot))
    elif meanwhile == "another writer":
        it.file.write_text(json.dumps(dict(owed, asked=dict(A02=3))))
    before, file = state(), it.file.read_bytes()
    if meanwhile == "restarts":  # the process is gone: nothing comes back, and the next one asks again
        it.places._RUNNING.clear()
        it.places._TRIED.clear()
        it.places._SETTLED.clear()
        held, it.hold = it.hold, None
        it.ask()
        assert it.kept() == ["A02", "A03", "B01"] and it.read()["asked"] == dict(A02=2, A03=2, B01=2)
        file = it.file.read_bytes()
        held.set()
        work.join(20)
        assert it.file.read_bytes() == file and state() == before
        return
    it.hold.set()
    work.join(20)
    assert not work.is_alive() and state() == before
    if meanwhile in ("nothing", "moves", "saves"):
        assert it.kept() == ["A02", "A03", "B01"]
        assert it.look("B01")["description"] == ("B01, later." if meanwhile == "moves" else "A hearth under slag.")
        loaded, said = saves.restore_save_game(saves.list_save_games()[0]["save_folder"])
        assert loaded, said
        assert it.kept() == ["A02", "A03", "B01"] and it.look("B01")["description"] == "A hearth under slag."
    else:
        assert it.file.read_bytes() == file  # too late for this game
        if meanwhile == "loads":
            it.hold = None
            it.ask()  # the loaded game asks for itself
            assert it.kept() == ["A02", "A03", "B01"]


def test_the_game_asks_while_it_waits_for_the_player_and_never_waits_itself():
    """The loop's own statements: right before the player's line, and a failure there costs nothing."""
    import types

    import main
    from core.generators import finished_places

    loop = next(n for n in ast.parse((Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8")).body
                if isinstance(n, ast.FunctionDef) and n.name == "_main_game_loop")
    body = next(n.body for n in ast.walk(loop) if isinstance(n, ast.While)
                and any(ast.unparse(s) == "from core.generators import finished_places" for s in n.body))
    first = next(i for i, s in enumerate(body) if ast.unparse(s) == "from core.generators import finished_places")
    code = compile(ast.Module(body[first:first + 3], []), "wait", "exec")
    for start in (Mock(), Mock(side_effect=OSError("gone"))):
        read = Mock(return_value="I go on.")
        own = dict(party_tracker_data=dict(module="Three Cold Forges"), input_prompt="> ",
                   companion_advancement=None, conversation_history=[])
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(finished_places, "start", start)
            exec(code, dict(own, _optional_turn_note=main._optional_turn_note, _read_ordinary_game_line=read))
        start.assert_called_once_with("Three Cold Forges")
        read.assert_called_once()
    # The hero is not changed while it is under way: it would write into the other hero's game.
    quiet = next(n for n in ast.parse((Path(__file__).parents[1] / "web/web_interface.py").read_text(encoding="utf-8")).body
                 if isinstance(n, ast.FunctionDef) and n.name == "_hero_quiet").body[-2:]
    for running, still in (({}, True), ({1: object()}, False)):
        for name in ("core.npc.companion_diary", "core.generators.finished_places"):
            seen = dict(sys=types.SimpleNamespace(modules={name: types.SimpleNamespace(_RUNNING=running)}))
            exec("def quiet():\n    " + "\n    ".join(map(ast.unparse, quiet)), seen)
            assert seen["quiet"]() is still


def test_the_work_waits_for_a_load_and_gives_up_in_the_end(forge_played, monkeypatch):
    """Load and Reset hold the lock while they change files: nothing is written then."""
    import time

    from utils.path_transaction_lock import path_transaction_lock

    it, old = forge_played, forge_played.file.read_bytes()
    monkeypatch.setattr(it.places, "LOCK_SECONDS", 0.3)
    with path_transaction_lock("party_tracker.json", suffix=".module-transition.lock", timeout_seconds=5) as held:
        assert held
        began = time.monotonic()
        it.ask()
        assert time.monotonic() - began >= 0.3 and it.file.read_bytes() == old and not it.sent
    assert not list(it.folder.glob(".finished-*"))


def test_a_load_right_before_the_write_still_comes_first(forge_played, monkeypatch):
    from utils import path_transaction_lock as locks
    from utils.capture import live_provider_call

    it, real = forge_played, locks.path_transaction_lock

    def loaded(*args, **more):
        if it.sent:
            live_provider_call.bump_game_epoch("a test's Load")
        return real(*args, **more)

    monkeypatch.setattr(locks, "path_transaction_lock", loaded)
    it.ask()
    assert len(it.sent) == 1 and not it.kept() and it.read()["asked"] == dict(A02=1, A03=1, B01=1)


@pytest.mark.parametrize("step", ["fsync", "replace"])
def test_a_write_that_breaks_leaves_the_old_file_whole(forge_played, monkeypatch, step):
    import threading

    it, seen = forge_played, []

    def full(*_):
        seen.append(it.read())
        raise OSError("no space left")

    it.hold = threading.Event()
    work = it.ask(wait=False)
    assert it.reached.wait(20)
    with monkeypatch.context() as broken:
        broken.setattr(it.places.os, step, full)
        it.hold.set()
        work.join(20)
    assert len(seen) == 1 and it.read() == seen[0] and not it.kept() and seen[0]["asked"] == dict(A02=1, A03=1, B01=1)
    assert not list(it.folder.glob(".finished-*"))


@pytest.mark.parametrize("fault", ["half", "form", "row", "twice", "deeds", "engine", "link"])
def test_a_text_that_does_not_fit_is_not_shown(forge_played, fault):
    import json

    it = forge_played
    it.ask()
    it.done("PP001", "in progress")
    for key in ("PP001.d3", "PP002.d2"):
        it.done(key)
    assert it.look("B01")["description"] == "B01, later."
    file = it.read()
    row = file["places"][2]
    if fault == "form":
        file["version"] = 2
    elif fault == "row":
        row["description"] = ""
    elif fault == "twice":
        file["places"].append(row)
    elif fault == "deeds":
        row["after"] = ["PP002.d2"]
    text = json.dumps(file)
    it.file.write_text(text[:len(text) // 2] if fault == "half" else text)
    if fault == "engine":
        Path("live_state.json").unlink()
    if fault == "link":
        it.file.rename(it.folder / "real.json")
        it.file.symlink_to(it.folder / "real.json")
    assert it.look("B01")["description"] == "A hearth under slag."


def _forge_adventure(tmp_path, **changed):
    """The adventure as the writer reads it. ``wena``: she is in two places; ``ring``: a thing and a puzzle are there."""
    import json

    from core.generators.quest_writer import Adventure

    folder = _forge_files(tmp_path / "read" / "Three_Cold_Forges")
    declaration = dict(beings=[], start=dict(areaId="R001", locationId="A01"))
    if changed.get("ring"):
        declaration.update(puzzles=[dict(id="P1", locationId="A03", label="The Oven Door", xpTier="minor")], puzzleRewardItems=dict(P1="oven_key"))
        (folder / "module_items.json").write_text(json.dumps(dict(items=[dict(itemKey="iron_ring", name="Iron ring"), dict(itemKey="oven_key", name="Oven key")])))
        area = _forge_read(folder, "areas/R001_BU.json")
        area["locations"][1]["lootItems"] = [dict(itemKey="iron_ring", quantity=1)]
        (folder / "areas/R001_BU.json").write_text(json.dumps(area))
    if changed.get("plot"):
        plot = _forge_read(folder, "module_plot_BU.json")
        changed["plot"](plot["plotPoints"])
        (folder / "module_plot_BU.json").write_text(json.dumps(plot))
    if changed.get("rooms"):
        for name in ("R001", "K001"):
            area = _forge_read(folder, "areas/%s_BU.json" % name)
            changed["rooms"]({room["locationId"]: room for room in area["locations"]})
            (folder / ("areas/%s_BU.json" % name)).write_text(json.dumps(area))
    declaration.update(changed.get("declared") or {})
    (folder / "module_declaration.json").write_text(json.dumps(declaration))
    return Adventure(folder)


def _forge_with_the_hounds_song(it, sheet):
    """The slag hound lets the party pass for a song (PZ1). ``sheet``: what stands in its sheet; None: it has none."""
    from core.generators.module_generator import capture_location_declarations

    song = dict(id="PZ1", locationId="B01", label="The Smiths' Song", xpTier="minor", rewardSlot=dict(kind="monster", index=0, resolution="standDown"))
    it.builder._location_declarations = {"K001": capture_location_declarations("K001", _FORGE_ROOMS["K001"][1], dict(puzzles=[song], hazards=[]))}
    if sheet == "a folder":
        (it.folder / "monsters/slag_hound.json").mkdir(parents=True)
    elif sheet is not None:
        (it.folder / "monsters/ash_rat.json").mkdir(parents=True)  # what is wrong with another sheet costs the hound nothing
        (it.folder / "monsters/slag_hound.json").write_text(sheet)


_HOUND = '{"name": "Slag Hound", "challengeRating": "1/2"}'


@pytest.mark.parametrize("sheet", [_HOUND, None, _HOUND[:20], '{"name": "Slag Hound"}', "[]", "a folder"], ids=["read", "missing", "half", "no rating", "a list", "a folder"])
def test_a_quest_does_not_learn_a_song_by_getting_past_the_hound(forge_writer, sheet):
    """A side quest to learn the smiths' song hung on the puzzle by which the hound lets the party pass, and a main step
    named the hound: reading the song did not close it. The repair asks for a way of its own; the first request says
    nothing of it. Without a sheet that can be read no puzzle is tied, and the adventure is made as before."""
    it, quests = forge_writer, _forge_answer()
    _forge_with_the_hounds_song(it, sheet)
    learn = _forge_quest("SQ001", _forge_deed("song", "Learn the smiths' song", "B01", solved=["PZ1"]))
    own = dict(stat="skill:history", dc=12, does="Read the song that is cut into the old hearth.")
    mended = _forge_quest("SQ001", _forge_deed("song", "Learn the smiths' song", "B01", newCheck=own))
    plan = it.plan(dict(quests, SQ001=learn), dict(SQ001=mended))
    song = next(quest for quest in plan["quests"] if quest["id"] == "SQ001")["deeds"][0]
    assert "The Smiths' Song" in it.sent[0][0][1] and "slag_hound" in it.sent[0][0][1] and "rewardOccupant" not in it.sent[0][0][1]
    assert len(plan["quests"]) == 3 and not list(it.folder.parent.glob(".quests-*"))
    if sheet == _HOUND:
        (ids, prompt), = it.sent[1]
        assert ids == ["SQ001"] and len(it.sent) == 2 and song["solved"] == [] and song["newCheck"]["stat"] == "skill:history"
        assert prompt.split("WHAT IS WRONG:\n")[1].split("\n\n")[0] == ("- SQ001: deed \"d1\": the puzzle PZ1 marks already the deed \"Get past the slag hound\" of PP002; "
                                                                     "give this deed a way of its own")
    else:
        assert len(it.sent) == 1 and song["solved"] == ["PZ1"]


@pytest.mark.parametrize("form", ["the hound and its song in one deed", "nobody names the hound", "a way of its own beside the song", "both quests name both"])
def test_the_song_of_the_hound_stays_where_it_is_right(forge_writer, form):
    it, quests = forge_writer, _forge_answer()
    _forge_with_the_hounds_song(it, _HOUND)
    hound, song = quests["PP002"]["deeds"][0], _forge_deed("song", "Learn the smiths' song", "B01", solved=["PZ1"])
    if form == "nobody names the hound":
        hound.update(gone=[], solved=["PZ1"])
        for path in it.folder.glob("module_plot*.json"):  # nor does the ending that the plot has typed
            path.write_text(path.read_text().replace('"occupant": "slag_hound"', '"occupant": "nobody"'))
    elif form == "a way of its own beside the song":
        quests["SQ001"] = _forge_quest("SQ001", dict(song, newCheck=dict(stat="skill:history", dc=12, does="Read the song in the hearth.")))
    else:
        hound.update(solved=["PZ1"])
    if form == "both quests name both":
        quests["SQ001"] = _forge_quest("SQ001", dict(song, gone=["B01/slag_hound"]))
        plan = it.plan(quests, {})
        assert [ids for ids, _ in it.sent[1]] == [["SQ001"]] and it.sent[1][0][1].count("marks already the deed") == 1
    else:
        plan = it.plan(quests)
    deeds = {quest["id"]: quest["deeds"][0] for quest in plan["quests"]}
    assert (deeds["PP002"].get("solved") or [], deeds["PP002"]["gone"]) == {
        "nobody names the hound": (["PZ1"], []), "a way of its own beside the song": ([], ["B01/slag_hound"])}.get(form, (["PZ1"], ["B01/slag_hound"]))
    if form == "a way of its own beside the song":
        assert deeds["SQ001"]["solved"] == [] and deeds["SQ001"]["newCheck"]


def test_a_way_in_another_place_costs_a_deed_nothing_that_has_one_of_its_own(tmp_path):
    from core.generators import quest_writer as w

    rat = dict(name="Soot Rat", quantity=dict(min=1, max=1), disposition="hostile")
    adv = _forge_adventure(tmp_path, ring=True, rooms=lambda rooms: "A01" in rooms and rooms["A01"].update(monsters=[rat]))

    def kept(**more):
        answer = _forge_answer()
        answer["PP001"]["deeds"][0].update(more)
        whole = w.joined(adv, [(list(answer), list(answer.values()))])
        assert [text for ident, text in w.faults(adv, whole) if ident == "PP001" and "is not at A02" in text]  # the editor is told first
        return {quest["id"]: quest["deeds"][0] for quest in w.usable(adv, whole)["quests"]}.get("PP001")

    own = _forge_answer()["PP001"]["deeds"][0]["checks"]
    deed = kept(checks=own + ["A01/skill:perception/12"], gone=["A01/soot_rat"])
    assert deed["checks"] == own and deed["gone"] == []
    assert kept(checks=["A01/skill:perception/12"], newCheck=None) is None
    assert kept(checks=["A01/skill:perception/12"], newCheck=None, beingThere=True) is None  # to be there is not the deed


def test_a_visit_in_the_wrong_area_is_told_both_faults(tmp_path):
    from core.generators import quest_writer as w

    adv, answer = _forge_adventure(tmp_path, ring=True), _forge_answer()
    assert not adv.home["PP001"]  # no typed ending: its place says only where it begins
    answer["PP001"].update(deeds=[_forge_deed("see", "See the old smithy", "B01", beingThere=True)])
    found = [text for ident, text in w.faults(adv, w.joined(adv, [(list(answer), list(answer.values()))])) if ident == "PP001"]
    assert "a step of the main story cannot be done by visits alone" in found and not [text for text in found if "it lies in" in text]
    answer = _forge_answer()
    for place, more in (("B01", []), ("A02", ['deed "d1": it lies in Upper Town, and this step of the story belongs to Low Road; find its deed there, and end the story elsewhere only with a thing handed over or with a check after another deed'])):
        answer["PP002"].update(deeds=[_forge_deed("see", "See the old smithy", place, beingThere=True)], ending="see")
        whole = w.joined(adv, [(list(answer), list(answer.values()))])
        found = [text for ident, text in w.faults(adv, whole) if ident == "PP002"]
        assert found[:1 + len(more)] == ["a step of the main story cannot be done by visits alone", *more] and len([text for text in found if "it lies in" in text]) == len(more)


@pytest.mark.parametrize("quest, change, said", [
    ("PP001", lambda q: q.update(deeds=[]), "has no deed"),
    ("PP001", lambda q: q.update(deeds=q["deeds"] * 5), "has more than 12 deeds"),
    ("PP001", lambda q: q.update(text="Too short."), "its text is too short or too long"),
    ("PP001", lambda q: q.update(doneWhen="When it is over."), 'doneWhen does not begin with "Done when"'),
    ("SQ001", lambda q: q["deeds"][0].update(newThing=None, beingThere=True, locationId="A01"), "the party begins there, so the deed would be done before the quest has begun"),
    ("PP001", lambda q: q["deeds"][0].update(label="Clear"), "the label must have 8 to 64 characters"),
    ("PP001", lambda q: [d.update(checks=[], newCheck=None, beingThere=True) for d in q["deeds"]], "a step of the main story cannot be done by visits alone"),
    ("PP001", lambda q: q["deeds"][0].update(locationId="A03"), "A02/skill:athletics/12 is not at A03"),
    ("PP001", lambda q: q["deeds"][0].update(checks=["A02/skill:arcana/12"]), "the place has no check A02/skill:arcana/12"),
    ("PP002", lambda q: q["deeds"][0].update(gone=["B01/nobody"]), "B01/nobody is nobody of this place"),
    ("PP002", lambda q: q["deeds"][0].update(gone=["A02/tolm_ash"]), "A02/tolm_ash is not at B01"),
    ("SQ001", lambda q: q["deeds"][0].update(newThing=None, found=["oven_key"]), "oven_key lies at A03, not here"),
    ("SQ001", lambda q: q["deeds"][0].update(newThing=None, found=["moon"]), "moon lies nowhere"),
    ("SQ001", lambda q: q["deeds"][1].update(handedOver=["moon"]), "nobody can get 'moon': it lies nowhere, and no deed adds it as newThing"),
    ("SQ001", lambda q: q["deeds"][1].update(handedOver=[], solved=["P9"]), "the puzzle P9 is not here"),
    ("SQ001", lambda q: q["deeds"][0].update(newThing=None, solved=["P1"]), "the puzzle P1 is not here"),
    ("SQ001", lambda q: q["tells"].append(dict(locationId="A01", line=" ")), "a line in tells is empty or too long"),
    ("SQ001", lambda q: q["tells"].append(dict(locationId="A01", line="Look in A02.")), "a line in tells names a place by its id instead of its name"),
    ("SQ001", lambda q: q.update(deeds=[dict(q["deeds"][0], newThing=None, checks=["A02/skill:athletics/12"])]), None),
])
def test_what_is_wrong_with_a_quest_is_named(tmp_path, quest, change, said):
    from core.generators import quest_writer as w

    adv, answer = _forge_adventure(tmp_path, ring=True), _forge_answer()
    everything = list(answer)
    change(answer[quest])
    whole = w.joined(adv, [(everything, list(answer.values()))])
    found = w.faults(adv, whole)
    if said is None:  # it marks a deed of the main step: this one gets a check of its own, in its own words
        assert found == [] and whole["quests"][1]["deeds"][0]["newCheck"] == dict(stat="skill:athletics", dc=11, does="Find the brass valve.")
    else:
        assert {ident for ident, _ in found} == {quest} and any(text.endswith(said) for _, text in found), found
        kept = {row["id"] for row in w.usable(adv, whole)["quests"]}
        assert kept == set(everything) - {quest}


_LIGHT = dict(newCheck=dict(stat="skill:arcana", dc=12, does="Light the great hearth."))


@pytest.mark.parametrize("change, said, kept", [
    (lambda q: q.update(ending=None), "ending names none of its deeds: give the id of the deed by which the goal of the adventure is reached", True),
    (lambda q: q["deeds"].append(_forge_deed("rest", "Rest at the hearth", "B01", after=["hound"], beingThere=True)), 'deed "d2" comes after the deed that ends the story', True),
    (lambda q: (q["deeds"].append(_forge_deed("see", "See the old smithy", "B01", beingThere=True)), q.update(ending="see")), "the story cannot end by being somewhere: ending needs a deed that is more than that", True),
    # An opponent whose end is the end of the story is not left standing: then the step stays as T037 wrote it.
    (lambda q: q["deeds"][0].update(gone=[], **_LIGHT), "the story ends with B01/slag_hound, and none of its deeds is the end of that one (gone)", False),
    # The party was in the town on the first day. A check there would count then; a thing is brought there only later.
    (lambda q: q["deeds"].append(_forge_deed("light", "Light the great hearth", "A02", **_LIGHT)), None, True),
    (lambda q: (q["deeds"].append(_forge_deed("light", "Light the great hearth", "A02", after=["hound"], **_LIGHT)), q.update(ending="light")), "", True),
    (lambda q: (q["deeds"].append(_forge_deed("ring", "Bring Bram Oke the iron ring", "A03", handedOver=["iron_ring"])), q.update(ending="ring")), "", True),
])
def test_the_last_main_step_ends_the_story(tmp_path, change, said, kept):
    from core.generators import quest_writer as w

    adv, answer = _forge_adventure(tmp_path, ring=True), _forge_answer()
    assert adv.ends_with() == ["B01/slag_hound"]
    change(answer["PP002"])
    whole = w.joined(adv, [(list(answer), list(answer.values()))])
    found = [text for ident, text in w.faults(adv, whole) if ident == "PP002"]
    if said is None:
        assert len(found) == 1 and found[0].startswith('deed "d2": it lies in Upper Town, and this step of the story belongs to Low Road')
    else:
        assert found == ([said] if said else [])
    good = {quest["id"]: quest for quest in w.usable(adv, whole)["quests"]}
    assert ("PP002" in good) == kept and {"PP001", "SQ001"} <= set(good)
    if kept:  # an ending that was only named wrongly is set by the game, and nothing comes after it
        last = good["PP002"]
        end = next(deed for deed in last["deeds"] if deed["id"] == last["ending"])
        assert end["label"] == (answer["PP002"]["deeds"][-1]["label"] if said == "" else "Get past the slag hound")
        assert not [deed for deed in last["deeds"] if end["id"] in deed["after"]]
        assert "ending" not in str(w._write_plot(dict(adv.plot), dict(quests=list(good.values()))))


def test_a_friend_is_not_the_end_of_the_story_and_an_opponent_is_met_where_t037_says(tmp_path):
    def ends(number, where, who, **changed):
        typed = dict(version=1, impact="Over.", resolved=[dict(locationId=where, occupant=who)])
        return _forge_adventure(tmp_path / str(number), plot=lambda points: points[1].update(completion=typed), **changed).ends_with()

    hound = lambda rooms: rooms.get("A02", {}).update(monsters=[dict(name="Slag Hound", quantity=dict(min=1, max=1), disposition="hostile")])  # noqa: E731
    assert ends(1, "A02", "tolm_ash") == [] and ends(2, "B01", "nobody") == []
    assert ends(3, "B01", "slag_hound", rooms=hound) == ["B01/slag_hound"]


def test_the_quest_editor_is_told_which_step_is_the_last(tmp_path):
    from core.generators import quest_writer as w

    adv = _forge_adventure(tmp_path)
    prompt = w.first_prompt(adv, ["PP002"])
    assert prompt.count('"kind": "the last main step"') == 1 and '"endsWith": ["B01/slag_hound"]' in prompt
    fields = lambda ids: set(w.answer_schema(adv, ids)["properties"]["quests"]["items"]["properties"])  # noqa: E731
    assert "ending" in fields(["PP002"]) and "ending" not in fields(["PP001", "SQ001"]) and "title" in fields(["PP001"])


@pytest.mark.parametrize("text, title, written", [
    (None, "The Cold Flue", "Three Cold Smithies"),
    ("The flue of the north smithy is blocked, and no fire burns under it.", "The Cold Flue", "The Cold Flue"),
    ("The flue of the north smithy is blocked, and no fire burns under it.", None, "Three Cold Smithies"),
    ("The flue of the north smithy is blocked, and no fire burns under it.", "x" * 81, "Three Cold Smithies"),
])
def test_a_quest_with_a_new_text_gets_a_title_that_fits_it(forge_writer, text, title, written):
    answer = _forge_answer()
    answer["PP001"].update(text=text, title=title)
    assert forge_writer.plan(answer)
    folder, _ = forge_writer.publish()
    first = _forge_read(folder, "module_plot.json")["plotPoints"][0]
    assert first["title"] == written and first["description"] == (text or "All three smithies stand cold.")


# The story-first creator on the same three smithies: side quests and treasure -----------------------------------------

def _forge_outline(threads=3, **last):
    """An outline of three beats in two areas, as T098 gives it."""
    def beat(number, area, before, **more):
        return dict(dict(id="B%03d" % number, title="Beat %d" % number, purpose="The party finds out why a smithy is cold.", areaRoleId=area, prerequisites=before,
                         playerApproaches=["Ask the smiths."], discoveries=[], consequences=["A hearth burns again."], isCrescendo=False, optionalTerminal=False, sceneScale="site"), **more)

    return dict(
        moduleTitle="Three Cold Smithies", conceptSummary="Three smithies stand cold, and the town cannot live without them.", storyPromise="The hearths burn again.",
        truthLog=[dict(id="T001", fact="A hound of slag keeps the last smithy.", visibleAtStart=False)],
        opposition=dict(name="Slag Hound", nature="A beast of slag", goal="To keep the old hearth.", method="It lies upon it.", whyNow="The hearth went out."),
        areas=[dict(roleId="AR%03d" % n, name="Area %d" % n, storyPurpose="Here stand the cold smithies of the town.", environment="town", dangerBand="Low",
                    foe=dict(creature="Slag Hound", beatId="B%03d" % (n + 1), guards="It keeps the warmth of the hearth for itself.")) for n in (1, 2)],
        beats=[beat(1, "AR001", []), beat(2, "AR001", ["B001"], isCrescendo=not last), beat(3, "AR002", ["B002"], **last)],
        sideThreads=[dict(id="S%03d" % n, title="Thread %d" % n, hook="Smith %d has lost a hammer and asks for it." % n, mainStoryPayoff="He lends the party his cart.", anchorBeatId="B%03d" % n) for n in range(1, threads + 1)],
        creatureBriefs=[_slag_hound()], continuityTreatment=[], openingWeather="Clear", openingPoliticalClimate="Calm")


def _two_heights():
    """The three smithies, where the second one is told as a height already, before the last."""
    outline = _forge_outline(3, isCrescendo=True)
    outline["beats"][1]["isCrescendo"] = True
    return outline


@pytest.mark.parametrize("heights, last, height", [
    ((3,), 3, 3), ((2, 3), 3, 3),
    ((2,), 3, 2), ((1, 2), 3, 2),  # a farewell comes after it: the fight stays where it was told
    ((2, 3), 2, 2), ((1, 2, 3), 0, 3)])
def test_the_last_fight_is_at_the_height_that_ends_the_story(heights, last, height):
    """``last``: the beat that no other follows; 0: none follows another."""
    from core.generators.story_first.compilers import the_height

    before = {3: {2: [1], 3: [2]}, 2: {3: [1], 2: [3]}, 0: {}}[last]
    beats = [dict(id="B00%d" % n, prerequisites=["B00%d" % to for to in before.get(n, [])], isCrescendo=n in heights, optionalTerminal=False) for n in (1, 2, 3)]
    assert the_height(beats) == "B00%d" % height


def test_every_step_of_the_making_means_the_same_last_fight(tmp_path, monkeypatch):
    """With two heights the first one had it, and the last smithy, which ends the story, was without."""
    def rooms(known):
        known["A02"]["npcs"] = [dict(name="Slag Hound", disposition="hostile")]

    def fight(answer):
        if '"B01"' in str(answer).replace("'", '"'):
            answer["combatFinale"] = [dict(roster="npcs", index=0, targetCR=1)]

    outline = _two_heights()
    done, sent = _forge_pipeline(tmp_path, monkeypatch, {}, {}, {}, _forge_advice(1, 2), rooms=rooms, outline=outline, answers=[fight, fight])
    assert [("Finale location ID: \"B01\"" in prompt, "Finale location ID:" in prompt) for prompt in sent["T026"]] == [(False, False), (True, True)]
    assert len(sent["T101"]) == 3 and 'CLIMAX LOCATION:\n"B01"' in sent["T102"][0]
    assert {room["locationId"] for area in done.areas for room in area["locations"] for npc in room["npcs"] if npc["name"] == "Slag Hound"} == {"B01"}
    assert (done.finale_choice["locationId"], done.finale_choice["roster"]) == ("B01", "npcs")


def test_the_advice_for_the_last_fight_is_kept_where_nobody_is_both(tmp_path, monkeypatch):
    done, _ = _forge_pipeline(tmp_path, monkeypatch, _forge_advice(1, 2, guards=()), rooms=lambda known: known["B01"].update(npcs=[]), outline=_two_heights())
    assert [room["locationId"] for area in done.areas for room in area["locations"] if "LEVEL GUIDANCE:" in room["dmInstructions"]] == ["B01"]


def _slag_hound(**other):
    return dict(dict(name="Slag Hound", concept="A hound made of slag and heat.", storyRole="It keeps the last smithy.", targetCR=1, requiresSubmergedMovement=False, requiresUnsupportedSense=False), **other)


def _forge_story(*answers, places=3, party=()):
    """(the accepted outline, the requests) when T098 gives these answers one after the other."""
    import json

    from core.generators.story_first.contracts import StorySeed
    from core.generators.story_first.execution import CompletionPayload
    from core.generators.story_first.stages import outline

    sent, left = [], [json.dumps(answer) for answer in answers]

    def gateway(request):
        sent.append(request.user_prompt)
        return CompletionPayload(raw=left.pop(0), finish_reason="stop")

    seed = StorySeed(seed_id="forge", concept="Three cold smithies.", module_controls=dict(numAreas=2, locationsPerArea=places, levelMin=1, levelMax=2), campaign_context=dict(partyNames=list(party)))
    return outline.run(seed=seed, blocklist=(), provider="openai", model="stub", model_options={}, gateway=gateway), sent


def test_too_few_side_quests_are_asked_for_once_and_cost_no_outline():
    accepted, sent = _forge_story(_forge_outline())
    assert len(sent) == 1 and "\nWrite 3 side threads. " in sent[0] and accepted.metrics["sideThreadCount"] == 3
    accepted, sent = _forge_story(_forge_outline(1), _forge_outline())
    assert len(sent) == 2 and '"expectation":"write 3 side threads"' in sent[1] and accepted.metrics["sideThreadCount"] == 3
    accepted, sent = _forge_story(_forge_outline(1), _forge_outline(2))  # asked once, not twice
    assert len(sent) == 2 and accepted.metrics["sideThreadCount"] == 2
    accepted, sent = _forge_story(_forge_outline(1), {}, {})  # what follows cannot be read: the first one is good enough
    assert len(sent) == 3 and accepted.metrics["sideThreadCount"] == 1 and accepted.evidence.result == "accepted"
    from core.generators.story_first.execution import StageExecutionError
    with pytest.raises(StageExecutionError):
        _forge_story({}, {}, {})


def test_every_area_has_a_foe_and_none_costs_an_outline():
    from core.generators.story_first.contracts import outline_schema

    assert "foe" in outline_schema()["properties"]["areas"]["items"]["required"]
    accepted, sent = _forge_story(_forge_outline())
    assert len(sent) == 1 and "\nEvery area has one foe: a creature of creatureBriefs that stands in the way of something" in sent[0]
    assert [(area["foe"]["creature"], area["foe"]["beatId"]) for area in accepted.value["areas"]] == [("Slag Hound", "B002"), ("Slag Hound", "B003")]
    strange = _forge_outline(1)
    strange["areas"][0]["foe"].update(creature=" Soot Rats ", beatId="B001")  # nobody briefed them, and the party begins there
    strange["areas"][1]["foe"].update(creature="slag hound", beatId="B002")  # that beat is in the other area
    accepted, sent = _forge_story(strange, _forge_outline())  # asked once, for both things
    assert len(sent) == 2 and '"expectation":"write 3 side threads"' in sent[1] and '"offending":"[\\"Soot Rats\\"]"' in sent[1]
    assert len(accepted.value["creatureBriefs"]) == 1
    accepted, sent = _forge_story(strange, strange)
    assert len(sent) == 2 and [(area["foe"]["creature"], area["foe"]["beatId"]) for area in accepted.value["areas"]] == [("Soot Rats", ""), ("Slag Hound", "")]
    hound, rats = accepted.value["creatureBriefs"]
    assert hound == _slag_hound(targetCR=0.25) and rats == _slag_hound(name="Soot Rats", concept="It keeps the warmth of the hearth for itself.", storyRole="It keeps the warmth of the hearth for itself.", targetCR=0.25)


@pytest.mark.parametrize("written, kept", [("B2", "B202"), ("B02", "B202"), ("B002", "B202"), ("B202", "B202"), ("B1", ""), ("B3", ""), ("B0", ""), ("B4", ""), ("B", ""), ("", ""), ("2", "")])
def test_the_second_beat_is_meant_by_its_number_before_it_has_an_id(written, kept):
    """In 13 of 13 recorded cases that beat was the one of the foe; no id of the outline is read so."""
    import json

    from core.generators.story_first.compilers import settle_foes

    out = json.loads(json.dumps(_forge_outline()).replace('"B00', '"B20'))
    out["areas"][0]["foe"]["beatId"] = written
    settle_foes(out, 1)
    assert out["areas"][0]["foe"]["beatId"] == kept and out["areas"][1]["foe"]["beatId"] == "B203"
    out["areas"][1]["foe"]["beatId"] = "B0"  # no beat, and not the last one
    settle_foes(out, 1)
    assert out["areas"][1]["foe"]["beatId"] == ""
    out = _forge_outline()
    out["beats"][1]["id"], out["beats"][2]["id"] = "B003", "B002"  # an id that is there is never a number
    out["areas"][1]["foe"]["beatId"] = "B002"
    settle_foes(out, 1)
    assert out["areas"][1]["foe"]["beatId"] == "B002"


def test_the_height_is_the_end_also_when_what_may_be_left_out_is_listed_after_it(tmp_path, monkeypatch):
    import copy

    out = _forge_optional()
    out["beats"][2]["prerequisites"] = ["B001"]  # it hangs at the first step, so nothing follows the height
    accepted, sent = _forge_story(out)
    assert len(sent) == 1 and [beat["id"] for beat in accepted.value["beats"]] == ["B001", "B002", "B003"]
    done, _ = _forge_pipeline(tmp_path, monkeypatch, _forge_advice(1, 2), outline=out)
    assert [point["id"] for point in done.plot["plotPoints"]] == ["PP001", "PP002"] and not done.plot["plotPoints"][1]["nextPoints"]
    assert sum(len(point["sideQuests"]) for point in done.plot["plotPoints"]) == 4
    second = copy.deepcopy(out)
    second["beats"][2]["optionalTerminal"] = False  # a second end is asked about, and it is that one that is named
    accepted, sent = _forge_story(second, out)
    assert len(sent) == 2 and '\\"B003\\"' in sent[1] and '\\"B002\\"' not in sent[1]


@pytest.mark.parametrize("heroes, rows", [
    (1, [(0.25, 0.5), (0.5, 1), (0.5, 1), (1, 2), (2, 2)]), (2, [(0.5, 1), (1, 1), (2, 2), (3, 3), (4, 4)]), (3, [(1, 1), (2, 2), (2, 3), (4, 4), (5, 5)])])
def test_a_foe_is_as_strong_as_its_place_and_the_party(heroes, rows):
    """(a foe on the way, the last one), for levels 1 to 5: Low for a hero alone, Moderate for more, High at the end."""
    from core.combat.boss_budget import HIGH_XP, LOW_XP, MODERATE_XP, rating_for

    assert [(rating_for(level, heroes), rating_for(level, heroes, last=True)) for level in range(1, 6)] == rows
    assert rating_for(0, heroes) is rating_for(21, heroes) is rating_for(None, heroes) is None
    assert len(LOW_XP) == len(MODERATE_XP) == len(HIGH_XP) and all(a < b < c for a, b, c in list(zip(LOW_XP, MODERATE_XP, HIGH_XP))[1:])
    assert all(rating_for(level, heroes) <= rating_for(level, heroes, last=True) for level in range(1, 21))


@pytest.mark.parametrize("party, hounds, rats, wolf", [((), 0.25, 0.5, 0.25), (("Mira", "Orrin"), 0.5, 1, 0.5), (("Mira", "Orrin", "Pell"), 1, 1, 1)])
def test_the_story_gets_its_foes_by_place_and_by_who_plays(party, hounds, rats, wolf):
    """Kit 189: the first foe of an adventure was of CR 1, and a hero of level 1 alone lost to it more often than won."""
    out = _forge_outline(isCrescendo=True)
    out["opposition"]["name"] = "The cold"
    out["areas"][1]["foe"]["creature"] = "Soot Rat"  # at B003, the height that ends the story
    out["creatureBriefs"] = [_slag_hound(targetCR=3), _slag_hound(name="Soot Rat", targetCR=0), _slag_hound(name="Wolf", targetCR=4), _slag_hound(name="Moth", targetCR=0.125)]
    ratings = lambda story: {brief["name"]: brief["targetCR"] for brief in _forge_story(story, party=party)[0].value["creatureBriefs"]}  # noqa: E731
    assert ratings(out) == {"Slag Hound": hounds, "Soot Rat": rats, "Wolf": wolf, "Moth": 0.125}  # the moth is nobody's foe, and may be weak
    out["opposition"]["name"] = "wolf"
    assert ratings(out)["Wolf"] == rats  # against whom the story is
    out["areas"][1]["foe"]["creature"] = "Slag Hound"
    assert ratings(out)["Slag Hound"] == hounds  # one sheet for both places: the easier one
    out["areas"][1]["foe"].update(creature="Soot Rat", beatId="")  # met somewhere on the way
    assert ratings(out)["Soot Rat"] == hounds


@pytest.mark.parametrize("met, rating", [(2, 0.5), (3, 0.25)])
def test_the_foe_of_the_height_stays_the_hard_one_when_a_farewell_follows(met, rating):
    """Not the one who is met at the farewell."""
    out = _forge_outline()  # B002 is the height, and B003 comes after it
    out["areas"][met - 2]["foe"]["creature"] = "Soot Rat"
    out["creatureBriefs"].append(_slag_hound(name="Soot Rat"))
    out["opposition"]["name"] = "The cold"
    assert out["areas"][met - 2]["foe"]["beatId"] == "B00%d" % met
    assert {brief["name"]: brief["targetCR"] for brief in _forge_story(out)[0].value["creatureBriefs"]}["Soot Rat"] == rating


def test_a_scene_that_may_be_left_out_does_not_take_the_last_fight_away():
    """Two roads to a height each; after the second one there is a scene that may be left out."""
    from core.generators.story_first.compilers import the_height

    beats = [dict(id="B00%d" % n, prerequisites=["B00%d" % to for to in before], isCrescendo=n in (2, 3), optionalTerminal=n == 4)
             for n, before in ((1, []), (2, [1]), (3, [1]), (4, [3]))]
    assert the_height(beats) == "B003"


@pytest.mark.parametrize("level, rating", [(1, 0.25), (2, 0.5), (3, 0.5), (4, 1), (5, 1), (8, 2), (20, 5)])
def test_a_foe_that_nobody_briefed_is_no_hard_one(level, rating):
    from core.generators.story_first.compilers import settle_foes

    out = dict(_forge_outline(), creatureBriefs=[])
    settle_foes(out, level)
    assert [(brief["name"], brief["targetCR"]) for brief in out["creatureBriefs"]] == [("Slag Hound", rating)]


@pytest.mark.parametrize("areas, places, count", [(1, 1, 1), (1, 3, 1), (1, 5, 2), (2, 3, 3), (2, 7, 3), (3, 3, 4), (10, 30, 4)])
def test_how_many_side_quests_an_adventure_gets(areas, places, count):
    from core.generators.story_first.stages.outline import side_thread_count

    assert side_thread_count(dict(numAreas=areas, locationsPerArea=places)) == count


def _forge_optional(threads=3, **more):
    """The three smithies, the second is the end, and the old one in the other area may be left out; a thread hangs there."""
    out = _forge_outline(threads, optionalTerminal=True, consequences=["The hound lies quiet."])
    out["beats"][1]["isCrescendo"] = True
    return dict(out, **more)


@pytest.mark.parametrize("change, threads, gone, at", [
    ({}, 3, True, "B001"),
    ({}, 2, False, "B004"),  # it is the third side quest itself
    (dict(prerequisites=["B003"]), 3, False, "B004"),  # nothing in its own area leads to it
    (dict(optionalTerminal=False), 3, False, "B004"), (dict(foe=True), 3, False, "B004")])
def test_a_side_story_that_is_told_twice_stays_once(change, threads, gone, at):
    import copy

    from core.generators.story_first.compilers import drop_spare_beats

    change = dict(change)
    out = _forge_outline(threads)
    out["beats"].insert(2, dict(out["beats"][1], id="B004", title="The hammer again", prerequisites=["B001"], isCrescendo=False, optionalTerminal=True))
    out["sideThreads"][1]["anchorBeatId"] = "B004"
    if change.pop("foe", None):
        out["areas"][0]["foe"]["beatId"] = "B004"
    out["beats"][2].update(change)
    before = copy.deepcopy(out)
    assert drop_spare_beats(out, 3) == (["B004"] if gone else [])
    assert [beat["id"] for beat in out["beats"]] == ["B001", "B002"] + ["B004"] * (not gone) + ["B003"]
    assert out["sideThreads"][1]["anchorBeatId"] == at and (gone or out == before)


@pytest.mark.parametrize("rows, gone, end", [
    # (beat, its area, what it follows, H: the height, ?: may be left out, ?H: both)
    ([(1, 1, "", ""), (2, 1, "1", ""), (3, 2, "2", "H"), (4, 1, "1", ""), (5, 1, "4", "?")], "", 3),  # 4 would lead nowhere
    ([(1, 1, "", ""), (2, 1, "1", ""), (3, 2, "24", "H"), (4, 1, "1", ""), (5, 1, "4", "?")], "5", 3),
    ([(1, 1, "", ""), (2, 2, "1", "H"), (3, 2, "2", "?")], "3", 2),  # only the end led to it
    ([(1, 1, "", ""), (2, 2, "1", "H"), (3, 2, "2", "?"), (4, 1, "1", "")], "", 2),  # without 3 there would be two ends
    ([(1, 1, "", ""), (2, 1, "1", ""), (3, 2, "2", "H"), (4, 1, "1", "?"), (5, 1, "2", "?")], "45", 3),  # two at once
    ([(1, 1, "", ""), (3, 2, "2", "H"), (2, 1, "1", "")], "", 3),  # the height is listed before a step that leads to it
    ([(1, 1, "", ""), (4, 1, "1", "?H"), (2, 1, "1", "H"), (3, 2, "2", "")], "", 3),  # a side scene that is called a height is not the end
    ([(1, 1, "", ""), (2, 1, "1", "H"), (3, 2, "2", ""), (4, 1, "1", "?")], "4", 3),  # nor is one that is only listed last
    ([(1, 1, "", ""), (3, 2, "2", ""), (2, 1, "1", "H")], "", 3),  # nor a height that the story goes on from
])
def test_no_form_of_a_right_outline_is_refused_for_its_side_scenes(rows, gone, end):
    import copy

    from core.generators.story_first.compilers import drop_spare_beats, the_end

    out = _forge_outline()
    form = out["beats"][0]
    out["beats"] = [dict(form, id="B00%d" % n, areaRoleId="AR00%d" % area, prerequisites=["B00" + to for to in follows], isCrescendo="H" in kind, optionalTerminal="?" in kind,
                         discoveries=["It is cold.", "Found at %d." % n]) for n, area, follows, kind in rows]
    for area in out["areas"]:
        area["foe"]["beatId"] = ""
    for number, thread in enumerate(out["sideThreads"]):
        thread["anchorBeatId"] = "B00%d" % (end if number == 2 else 1)
    assert the_end(beat for beat in out["beats"] if not beat["optionalTerminal"]) == "B00%d" % end
    kept = copy.deepcopy(out)
    assert drop_spare_beats(kept, 3) == ["B00" + n for n in gone]
    found = {beat["id"]: beat["discoveries"] for beat in kept["beats"]}
    for n, _, follows, _ in rows:
        if str(n) in gone:
            assert found["B00" + follows] == ["It is cold.", "Found at %s." % follows, "Found at %d." % n]
    accepted, sent = _forge_story(out)
    assert len(sent) == 1 and len(accepted.value["beats"]) == len(rows) - len(gone)
    assert all(thread["anchorBeatId"] != "B00%d" % end for thread in accepted.value["sideThreads"])


def test_the_outline_goes_on_without_the_side_story_told_twice():
    out = _forge_outline()
    out["beats"].append(dict(out["beats"][1], id="B004", prerequisites=["B001"], isCrescendo=False, optionalTerminal=True))
    out["beats"][2]["isCrescendo"] = True
    accepted, sent = _forge_story(out)
    assert len(sent) == 1 and accepted.metrics["beatCount"] == len(accepted.value["beats"]) == 3


def test_an_outline_with_a_step_that_may_be_left_out_is_right_as_it_is():
    """Two right outlines were refused three times each: a thread hangs at that step, or a step leads only to it."""
    accepted, sent = _forge_story(_forge_optional())
    assert len(sent) == 1 and [beat["id"] for beat in accepted.value["beats"]] == ["B001", "B002", "B003"]
    assert [thread["anchorBeatId"] for thread in accepted.value["sideThreads"]] == ["B001", "B001", "B003"]  # none at the last step
    only = _forge_optional()
    only["beats"][1]["isCrescendo"] = False
    only["beats"].append(dict(only["beats"][0], id="B004", areaRoleId="AR002", prerequisites=["B001"], isCrescendo=True))
    accepted, sent = _forge_story(only)
    assert len(sent) == 1 and len(accepted.value["beats"]) == 4
    assert len(_forge_story(_forge_optional(2))[1]) == 1  # it counts as one of the three
    assert len(_forge_story(_forge_optional(1), _forge_optional())[1]) == 2


def test_no_side_quest_begins_where_the_story_ends():
    out = _forge_outline(3)
    accepted, _ = _forge_story(out)
    assert [thread["anchorBeatId"] for thread in accepted.value["sideThreads"]] == ["B001", "B002", "B002"]  # the only step of its area: the one before
    out = _forge_outline(3)
    out["beats"][1]["areaRoleId"] = "AR002"
    out["sideThreads"][0]["anchorBeatId"] = "B003"
    accepted, _ = _forge_story(out)
    assert [thread["anchorBeatId"] for thread in accepted.value["sideThreads"]] == ["B002", "B002", "B002"]  # it stays in its area
    out["beats"][0]["areaRoleId"], out["areas"][0]["roleId"], out["beats"][1]["areaRoleId"] = "AR001", "AR001", "AR001"
    out["sideThreads"] = [dict(out["sideThreads"][0], id="S%03d" % n, anchorBeatId="B003") for n in (1, 2, 3)]
    out["beats"][2]["areaRoleId"] = "AR001"
    accepted, _ = _forge_story(out)
    assert [thread["anchorBeatId"] for thread in accepted.value["sideThreads"]] == ["B002", "B001", "B002"]  # not all at one step


def test_a_step_that_may_be_left_out_ends_as_a_side_quest_in_its_own_place(tmp_path, monkeypatch):
    """As a main step it would have to be done before the adventure is over. It lies in the other area, and its area was told of it."""
    from core.generators.story_first.compatibility import build_story_first_summary

    done, sent = _forge_pipeline(tmp_path, monkeypatch, _forge_advice(1, 2, guards=(), place="A02"), outline=_forge_optional(), rooms=lambda rooms: rooms["B01"].update(npcs=[]))
    first, last = done.plot["plotPoints"]
    assert (first["id"], first["nextPoints"], last["id"], last["nextPoints"]) == ("PP001", ("PP002",), "PP002", ()) and not last["sideQuests"]
    assert [(quest["id"], quest["involvedLocations"]) for quest in first["sideQuests"]] == [("SQ001", ("A01",)), ("SQ002", ("A01",)), ("SQ004", ("B01",)), ("SQ003", ("B01",))]
    made = first["sideQuests"][2]
    assert (made["title"], made["description"]) == ("Step 3", "A smithy waits for help.")  # T100's words for the player, not the author's note
    assert "Beat 3" not in sent["T026"][0].split('"beats"')[1] and "Beat 3" in sent["T026"][1]
    smithy = done.areas[1]["locations"][0]
    assert "[SQ004] Step 3: A smithy waits for help. Main-story payoff: The hound lies quiet." in smithy["plotHooks"]
    told = build_story_first_summary(outline=done.outline, plot=done.plot, areas=done.areas, monsters=done.monsters, entry=done.entry)
    assert "- Beat 3 [B003]: " in told and "- **Total Plot Points**: 2" in told


def test_a_step_that_does_not_fit_stays_a_main_step():
    from core.generators.story_first.compilers import optional_steps_to_side_quests

    beats = [dict(id="B%03d" % n, optionalTerminal=n == 3, prerequisites=["B001"] if n > 1 else [], isCrescendo=n == 4, purpose="An aim.", consequences=[]) for n in (1, 2, 3, 4)]
    ids = {beat["id"]: "PP" + beat["id"][1:] for beat in beats}

    def after(links, change=lambda beats: None):
        import copy

        story = copy.deepcopy(beats)
        change(story)
        plot = dict(plotPoints=[dict(id="PP%03d" % n, title="Step", description="Told.", location="A01", nextPoints=["PP%03d" % to for to in links.get(n, ())], sideQuests=[]) for n in (1, 2, 3, 4)])
        areas = [dict(locations=[dict(locationId="A01", plotHooks=[])])]
        new, told = optional_steps_to_side_quests(plot, areas, dict(beats=story), ids)
        assert len(told[0]["locations"][0]["plotHooks"]) == 4 - len(new["plotPoints"]) and not areas[0]["locations"][0]["plotHooks"]
        return [(point["id"], point["nextPoints"], len(point["sideQuests"])) for point in new["plotPoints"] if point["nextPoints"] or point["sideQuests"]], len(new["plotPoints"])

    assert after({1: (2, 3, 4), 2: (4,)}) == ([("PP001", ["PP002", "PP004"], 1), ("PP002", ["PP004"], 0)], 3)
    assert after({1: (2, 4), 2: (3,)})[1] == 4  # a main step would lead nowhere
    assert after({1: (2, 4), 2: (4,)})[1] == 4  # nothing leads to it: the story may begin there
    assert after({1: (2, 3), 3: (4,), 2: (4,)})[1] == 4  # it leads on
    assert after({1: (2, 3, 4), 2: (4,)}, lambda beats: beats[2].update(isCrescendo=True))[1] == 4  # a climax is never left out
    assert after({1: (2, 4), 2: (4,), 4: (3,)}) == ([("PP001", ["PP002", "PP004"], 0), ("PP002", ["PP004"], 1)], 3)  # not beside the last step
    assert after({1: (2, 4), 2: (4,), 4: (3, 2)})[1] == 4  # the last step leads on


@pytest.mark.parametrize("rows", [
    [(1, ()), (2, (1,)), (3, (2,)), (4, (2,))],  # both after the end
    [(1, ()), (2, (1,)), (3, (2,)), (4, (1,))],  # one after the end, one before it
    [(1, ()), (3, (2,)), (4, (2,)), (2, (1,))],  # both after the end, and told before it
    [(1, ()), (3, (1,)), (4, (1,)), (2, (1,))]])
def test_two_steps_that_may_be_left_out_hang_where_the_story_still_runs(rows):
    """Step 2 is the end, 3 and 4 may be left out. The one that was looked at second had been taken for the end."""
    from core.generators.story_first.compilers import optional_steps_to_side_quests

    beats = [dict(id="B%03d" % n, optionalTerminal=n > 2, prerequisites=["B%03d" % to for to in before], isCrescendo=n == 2, purpose="An aim.", consequences=[]) for n, before in rows]
    ids = {beat["id"]: "PP%03d" % number for number, beat in enumerate(beats, 1)}
    plot = dict(plotPoints=[dict(id=ids[beat["id"]], title=beat["id"], description="Told.", location="A01", sideQuests=[],
                                 nextPoints=[ids[later["id"]] for later in beats if beat["id"] in later["prerequisites"]]) for beat in beats])
    new, _ = optional_steps_to_side_quests(plot, [dict(locations=[dict(locationId="A01", plotHooks=[])])], dict(beats=beats), ids)
    first, last = new["plotPoints"]
    assert (first["title"], first["nextPoints"], last["title"], last["nextPoints"], last["sideQuests"]) == ("B001", [ids["B002"]], "B002", [], [])
    assert [(quest["id"], quest["title"]) for quest in first["sideQuests"]] == [("SQ001", "B003"), ("SQ002", "B004")]


def test_a_side_quest_belongs_to_one_area_and_its_use_is_the_storytellers():
    from core.generators.story_first.compilers import compile_side_thread_projection
    from core.generators.story_first.stages.location_fill import context_header

    longer = _forge_outline()
    longer["beats"][1]["isCrescendo"] = False
    longer["beats"].append(dict(longer["beats"][2], id="B004", prerequisites=["B003"], isCrescendo=True))
    accepted, _ = _forge_story(longer)
    hosts = dict(B001="A01", B002="A02", B003="B01", B004="B02")
    plots = dict(B001="PP001", B002="PP002", B003="PP003", B004="PP004")
    town = context_header(accepted, dict(areaId="AR001", locations=[dict(locationId="A01"), dict(locationId="A02")]), plots, hosts)
    road = context_header(accepted, dict(areaId="AR002", locations=[dict(locationId="B01")]), plots, hosts)
    assert [("Smith %d has lost" % n in town, "Smith %d has lost" % n in road) for n in (1, 2, 3)] == [(True, False), (True, False), (False, True)]
    quest = compile_side_thread_projection(accepted.value["sideThreads"][0], "SQ001")
    assert quest["description"] == "Smith 1 has lost a hammer and asks for it."
    assert quest["plotHook"] == "[SQ001] Thread 1: Smith 1 has lost a hammer and asks for it. Main-story payoff: He lends the party his cart."


def _forge_treasure(change=lambda rooms: None, levels=(1, 2)):
    """{place: what it was given} on the three smithies."""
    import copy

    from core.generators.story_first.compilers import place_treasure

    areas = [dict(areaId=ident, areaName=name, recommendedLevel=level, locations=copy.deepcopy(rooms)) for (ident, (name, rooms)), level in zip(_FORGE_ROOMS.items(), levels)]
    change({room["locationId"]: room for area in areas for room in area["locations"]})
    before = copy.deepcopy(areas)
    placed = place_treasure(areas, "A01")
    assert areas == before
    given = {}
    for old, new in zip(before, placed):
        for was, room in zip(old["locations"], new["locations"]):
            assert room["lootTable"][:len(was["lootTable"])] == was["lootTable"] and dict(room, lootTable=0) == dict(was, lootTable=0)
            if len(room["lootTable"]) > len(was["lootTable"]):
                given[room["locationId"]] = room["lootTable"][len(was["lootTable"]):]
    return given


_POTION = "Potion of Healing (restores 2d4 + 2 hit points)"


def test_each_area_has_coins_and_potions_and_no_smith_is_robbed():
    # Both smithies of the town belong to friendly smiths: its coins go to the hound's.
    given = _forge_treasure()
    assert given["A02"] == given["A03"] == [_POTION]
    assert sorted(given["B01"]) == sorted(["Purse with %d gold pieces" % gold for gold in (10, 15, 10, 20)] + [_POTION] * 2)
    given = _forge_treasure(lambda rooms: rooms["A03"].update(npcs=[]))
    assert given["A03"] == ["Purse with 15 gold pieces", "Purse with 10 gold pieces"] and given["A02"] == [_POTION] * 2
    assert given["B01"] == ["Purse with 20 gold pieces", "Purse with 10 gold pieces"] + [_POTION] * 2
    # Where the party begins there is none, and an adventure without a place for it is made all the same.
    assert "A01" not in _forge_treasure(lambda rooms: rooms["A01"].update(npcs=[], monsters=[dict(name="Rat", quantity=dict(min=1, max=1))]))
    friends = [dict(name="Tolm Ash", disposition="friendly")]
    given = _forge_treasure(lambda rooms: rooms["B01"].update(npcs=friends, monsters=[]))
    assert not [line for lines in given.values() for line in lines if line.startswith("Purse")] and len(given) == 3


def _form(schema):
    """The smallest value that a strict schema takes."""
    if "anyOf" in schema:
        return None
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "object":
        return {key: _form(schema["properties"][key]) for key in schema.get("required", ())}
    return {"array": [], "string": "Slag", "integer": 10, "number": 1, "boolean": False}[kind]


def _forge_advice(*levels, guards=("Slag Hound",), place="B01"):
    """An answer to T102 for the last smithy, where the hound is both a person and a creature."""
    return dict(repairs=[dict(locationId=place, dmInstructions="The hound guards it.", sameEntityGuards=[dict(name=name, switchWhen="The fight begins.") for name in guards],
                              levelGuidance=[dict(level=level, guidance="Use %d hound." % level) for level in levels])])


def _forge_pipeline(tmp_path, monkeypatch, *advice, rooms=lambda rooms: None, outline=None, sheet=lambda answer: answer, answers=None, party=(), ways=None, late=None, bind=None):
    """(the finished build, {task: its requests}): the whole story-first pipeline on the three smithies; T102 gives ``advice``, one after the other.
    With ``answers`` T026 is asked by the game itself: each takes what the rooms' call would answer, and changes or returns it, or raises.
    With ``late`` the steps after the rooms go through the game's own gateway: late(schema name, answer) sees what the line would bring."""
    import copy
    import json

    from core.generators.story_first.contracts import StorySeed
    from core.generators.story_first.execution import CompletionPayload
    from core.generators.story_first.pipeline import StoryFirstPipeline
    from utils import build_inputs

    monkeypatch.setattr(build_inputs, "build_provider", lambda: "openai")
    files = Path(__file__).resolve().parents[1] / "schemas"
    schemas = {key: json.loads((files / name).read_text()) for key, name in dict(
        map="map_schema.json", plot="plot_schema.json", location="loca_schema.json", locationfile="locationfile_schema.json", monster="mon_schema.json").items()}
    outline = outline or _forge_outline(3, isCrescendo=True)
    known = {room["locationId"]: copy.deepcopy(room) for _, rows in _FORGE_ROOMS.values() for room in rows}
    known["B01"]["npcs"] = [dict(name="Slag Hound", disposition="hostile")]
    if answers is not None:
        known["A02"]["monsters"] = [dict(name="Slag Hound", quantity=dict(min=1, max=1))]  # the foe of the first area, as T026 is told
    rooms(known)
    empty = dict(description="Ash and cinders.", dmInstructions="Nobody is here.", dcChecks=[], plotHooks=[], lootTable=[], features=[], npcs=[], monsters=[])
    links = ways or dict(L01=["L02", "L03"], L02=["L01"], L03=["L01"])
    beats = dict(AR001=dict(L01=["B001"], L02=["B002"]), AR002=dict(L01=["B003"]))
    binding = dict(
        areas=[dict(areaRoleId=area, areaName=name, areaDescription="Here stand the cold smithies of the town.", areaType="town", dangerLevel="Low", recommendedLevel=level, locationRoles=[
            dict(roleKey=key, name=place, type="smithy", storyPurpose="A smithy that stands cold.", connections=links[key], beatIds=beats[area].get(key, []), sceneScale="site") for key, place in zip(links, places)])
            for area, name, level, places in (("AR001", "Upper Town", 1, ("Town Gate", "North Smithy", "South Smithy")), ("AR002", "Low Road", 2, ("Old Smithy", "Slag Heap", "Ash Yard")))],
        crossAreaLinks=[dict(fromAreaRoleId="AR001", fromRoleKey="L03", toAreaRoleId="AR002", toRoleKey="L01", narrativeReason="The road leads down to it.")],
        beatAnchors=[dict(beatId=beat, areaRoleId=area, roleKey=key) for area, row in beats.items() for key, own in row.items() for beat in own])
    if bind:
        bind(binding)
    story = dict(plotTitle="Three Cold Smithies", mainObjective="Light the hearths again.", plotPoints=[dict(title="Step %d" % n, description="A smithy waits for help.", plotImpact="") for n in (1, 2, 3)])
    left, sent = list(advice), {}

    def gateway(request):
        sent.setdefault(request.task_id, []).append(request.user_prompt)
        if request.task_id == "T103":
            answer = _form(request.schema_copy())
            blow = _form(request.schema_copy()["properties"]["actions"]["items"])
            brief = json.JSONDecoder().raw_decode(request.user_prompt.split("BRIEF:\n", 1)[1])[0]
            answer.update(name="Slag Hound", challengeRating=brief["targetCR"], condition="Alive", dmGuidance="", actions=[dict(blow, name="Bite", damageDice="1d6", damageType="fire")])
            answer = sheet(answer)
        else:
            answer = dict(T098=outline, T099=binding, T100=story).get(request.task_id) or left.pop(0)
        if late and request.task_id not in ("T098", "T099", "T100"):
            from core.generators.story_first.execution import production_completion_gateway

            late(request.schema_name, answer)
            return production_completion_gateway(request)
        return CompletionPayload(raw=json.dumps(answer), finish_reason="stop")

    def batch(area_data, location_stubs, context_header, **_):
        sent.setdefault("T026", []).append(context_header)
        return dict(locations=[dict(
            {key: value for key, value in stub.items() if key not in ("beatIds", "storyPurpose")}, accessibility="Open", encounters=[], adventureSummary="", traps=[], doors=[], explorationState=dict(status="unvisited"),
            **{key: known.get(stub["locationId"], empty)[key] for key in ("description", "dmInstructions", "dcChecks", "plotHooks", "lootTable", "features", "monsters")},
            npcs=[dict(npc, description="Somebody of the forge.", attitude="worried") for npc in known.get(stub["locationId"], empty)["npcs"]]) for stub in location_stubs])

    def asked(task, _call, messages, **_):
        import re
        import types

        assert task == "T026"  # no room is so broken that a field of it is asked for alone
        prompt = messages[-1]["content"]
        stubs = json.JSONDecoder().raw_decode(prompt, re.search(r"\nContext[^\n]*:\n", prompt).end())[0]["locationStubs"]
        answer = batch({}, stubs, prompt)
        change = turns.pop(0) if turns else None
        answer = change(answer) or answer if change else answer
        return types.SimpleNamespace(choices=[types.SimpleNamespace(finish_reason="stop", message=types.SimpleNamespace(content=json.dumps(answer)))])

    turns = list(answers or ())
    if answers is not None:
        from core.generators import location_generator

        monkeypatch.setattr(location_generator, "capture_and_fanout", asked)
    pipeline = StoryFirstPipeline(candidate_dir=tmp_path, provider="openai", model="stub", schemas=schemas, blocklist=(), gateway=gateway, generate_batch=None if answers is not None else batch)
    seed = StorySeed(seed_id="forge", concept="Three cold smithies.", module_controls=dict(numAreas=2, locationsPerArea=3, levelMin=1, levelMax=2), campaign_context=dict(partyNames=list(party)) if party else {})
    return pipeline.run(seed), sent


def _ways(count, *more, first=1, row=True):
    """{place: its ways}: a row of ``count`` places, and the ways in ``more``."""
    names = ["L%02d" % number for number in range(first, first + count)]
    ways = {name: [] for name in names}
    for one, other in [*(zip(names, names[1:]) if row else ()), *(("L%02d" % a, "L%02d" % b) for a, b in more)]:
        ways[one].append(other)
        ways[other].append(one)
    return ways


def _drawn_map(ways):
    return dict(areas=[dict(areaRoleId="AR001", locationRoles=[dict(roleKey=key, connections=list(own)) for key, own in ways.items()])])


@pytest.mark.parametrize("ways, gone", [
    (_ways(5, (1, 5)), ["L01-L05"]),  # a ring of five
    (_ways(6, (21, 26), first=21), ["L21-L26"]),  # a ring of six would touch itself in the middle
    (_ways(3, (1, 3)), ["L01-L03"]),
    (_ways(12, (1, 5), (8, 12)), ["L01-L05", "L08-L12"]),
    (_ways(12, (3, 7), (5, 12)), ["L03-L07"]),  # the other ring, of eight, goes round an empty square
    (_ways(4, (1, 4)), None),  # four around a yard
    (_ways(6, *((1, other) for other in range(2, 7)), row=False), None),  # five ways from one place: each leads to the only door of a place
    (dict(_ways(5, (1, 5)), L05=["L04"]), None),  # one side does not know the way
])
def test_ways_that_no_grid_can_draw_are_left_out(ways, gone):
    from core.generators.story_first import compilers

    before = _drawn_map(ways)
    after, left_out = compilers.leave_out_undrawable_ways(before)
    assert before == _drawn_map(ways) and left_out == (dict(AR001=gone) if gone else {})
    if not gone:
        assert after == before
        return
    kept = {role["roleKey"]: role["connections"] for role in after["areas"][0]["locationRoles"]}
    compilers.compile_grid_embedding(kept)  # raises for a drawing that does not go, and for a place cut off
    assert list(kept) == list(ways)
    for one, own in ways.items():
        assert kept[one] == [other for other in own if "-".join(sorted((one, other))) not in gone]


def test_ways_to_the_only_door_of_a_place_do_not_use_up_the_search():
    """Two rings of five at the ends of a long road, whose places the author names last and out of order: its ways are the longest jumps."""
    from core.generators.story_first import compilers

    ways = _ways(20, (1, 5), (16, 20))
    names = list(ways)
    order = names[:5] + names[15:] + names[5:15:2] + names[6:15:2]
    _, left_out = compilers.leave_out_undrawable_ways(_drawn_map({name: ways[name] for name in order}))
    assert left_out == dict(AR001=["L01-L05", "L16-L20"])


def test_the_search_for_a_map_that_can_be_drawn_has_an_end(monkeypatch):
    from core.generators.story_first import compilers

    tried, draw = [], compilers.compile_grid_embedding
    monkeypatch.setattr(compilers, "compile_grid_embedding", lambda ways, *limit: tried.append(limit) or draw(ways, *limit))
    everywhere = _drawn_map(_ways(8, *((a, b) for a in range(1, 9) for b in range(a + 1, 9)), row=False))
    assert compilers.leave_out_undrawable_ways(everywhere) == (everywhere, {})
    assert tried == [()] + [(compilers._WAYS_STATES,)] * compilers._WAYS_TRIES


def test_a_map_that_no_grid_can_draw_is_not_asked_for_again(tmp_path, monkeypatch):
    from core.generators.story_first.stages import area_binding

    told = []
    monkeypatch.setattr(area_binding, "warning", lambda text, **_: told.append(text))
    three = dict(L01=["L02", "L03"], L02=["L01", "L03"], L03=["L02", "L01"])
    done, sent = _forge_pipeline(tmp_path, monkeypatch, _forge_advice(1, 2), ways=three)
    assert len(sent["T099"]) == 1 and len(told) == 2 and all("['L01-L03']" in text for text in told)
    for area in done.areas:
        assert [len(room["connectivity"]) for room in area["locations"]] == [1, 2, 1]


def _asked_at(*ways, home="Tolm Ash asks for his hammer here.", scale="site", hook="Tolm Ash has lost his hammer and asks for it.", name="Lean-to", beats=("L01", "L02"), rooms=6, beat=1):
    """(a map of one area, its outline): the main steps are at ``beats``, and L05 is the place where the smith asks."""
    outline = _forge_outline(1)
    outline["sideThreads"][0].update(hook=hook, anchorBeatId="B%03d" % beat)
    outline["beats"] = outline["beats"][:len(beats)]
    binding = _drawn_map(_ways(rooms, *ways, row=False))
    for role in binding["areas"][0]["locationRoles"]:
        role.update(name="Smithy " + role["roleKey"], storyPurpose="A cold smithy.", sceneScale="site")
    binding["areas"][0].update(areaName="Upper Town")
    binding["areas"][0]["locationRoles"][4].update(name=name, storyPurpose=home, sceneScale=scale)
    binding.update(crossAreaLinks=[], beatAnchors=[dict(beatId="B%03d" % n, areaRoleId="AR001", roleKey=key) for n, key in enumerate(beats, 1)])
    return binding, outline


# L01 - L02 is the way of the main steps; L05 lies beside L01, and L02 has the fork.
_BESIDE = ((1, 2), (1, 5), (2, 3), (2, 4), (4, 6))


@pytest.mark.parametrize("more", [
    {}, dict(home="A cold smithy.", name="Tolm Ash's Lean-to"),
    dict(beats=("L02", "L01"), beat=2), dict(hook="tolm ash asks for a hammer."),
    dict(hook="Wena Holt asks about Tolm Ash.", home="Tolm Ash comes by."),
    dict(hook="The Slag Hound lies on it.", home="The Slag Hound sleeps here."),
    dict(hook="Upper Town waits.", home="All of Upper Town meets here."),
])
def test_no_road_changes_on_the_words_of_a_hook_or_a_place(more):
    import copy

    from core.generators.story_first import compilers

    binding, outline = _asked_at(*_BESIDE, **more)
    before = copy.deepcopy(binding)
    assert compilers.askers_on_the_road(binding, outline) == (before, {})
    assert binding == before


def _with_asker(binding, outline, role="L05", area="AR001"):
    from core.generators.story_first import compilers

    return compilers.askers_on_the_road(binding, outline, homes={"S001": (area, role)})


@pytest.mark.parametrize("more, moved", [
    ({}, "L05 between L01 and L02"),
    (dict(hook="The old forge is cold.", home="A cold smithy."), "L05 between L01 and L02"),
    (dict(beats=("L02", "L01"), beat=2), "L05 between L01 and L02"),
    (dict(scale="confined"), None),
    (dict(beats=("L01", "L05")), None),
])
def test_the_road_goes_by_the_place_of_the_one_who_asks(more, moved):
    import copy

    binding, outline = _asked_at(*_BESIDE, **more)
    before = copy.deepcopy(binding)
    after, places = _with_asker(binding, outline)
    assert binding == before and places == (dict(S001=moved) if moved else {})
    if not moved:
        assert after == before
        return
    ways = {role["roleKey"]: set(role["connections"]) for role in after["areas"][0]["locationRoles"]}
    assert ways == dict(L01={"L05"}, L05={"L01", "L02"}, L02={"L05", "L03", "L04"}, L03={"L02"}, L04={"L02", "L06"}, L06={"L04"})
    assert _with_asker(after, outline) == (after, {})  # a build that is taken up again changes nothing


@pytest.mark.parametrize("ways, beats", [
    (((1, 2), (1, 5), (1, 3), (2, 4), (4, 6)), ("L01", "L02")),  # L01 is the only fork of the area
    (((1, 2), (1, 5), (2, 3), (2, 4), (1, 6), (6, 3)), ("L01", "L02")),  # a ring of four would become one of five, which no grid can draw
    (((1, 2), (1, 3), (1, 4), (4, 6), (4, 5)), ("L01", "L02")),  # too far from the road
])
def test_the_road_stays_where_the_area_would_lose_more(ways, beats):
    binding, outline = _asked_at(*ways, beats=beats)
    assert _with_asker(binding, outline) == (binding, {})
    assert _with_asker(binding, outline, role="L99") == (binding, {})


def test_two_who_ask_are_both_on_the_road():
    """At one place both are met; at two places the second change must not take the road away from the first."""
    from core.generators.story_first import compilers

    def ask(ways, second):
        binding, outline = _asked_at(*ways)
        outline["sideThreads"].append(dict(outline["sideThreads"][0], id="S002", hook="Wena Holt asks for a cart."))
        homes = {"S001": ("AR001", "L05"), "S002": ("AR001", second)}
        after, places = compilers.askers_on_the_road(binding, outline, homes=homes)
        roles = [(row["areaRoleId"], row["roleKey"]) for row in after["beatAnchors"]]
        ways = {("AR001", role["roleKey"]): {("AR001", key) for key in role["connections"]} for role in after["areas"][0]["locationRoles"]}
        return places, [key for _, key in compilers._the_road(ways, roles)]

    assert ask(_BESIDE, "L05") == (dict(S001="L05 between L01 and L02"), ["L01", "L05", "L02"])
    places, road = ask(((1, 2), (1, 5), (2, 3), (2, 4), (2, 6)), "L03")
    assert places == dict(S001="L05 between L01 and L02", S002="L03 between L02 and L05") and road == ["L01", "L05", "L03", "L02"]


def test_the_road_turns_off_after_the_step_that_the_quest_hangs_on():
    ways, beats = ((1, 2), (2, 3), (2, 5), (3, 4), (3, 6)), ("L01", "L02", "L03")
    for beat, between in ((1, "L05 between L02 and L01"), (2, "L05 between L02 and L03"), (3, "L05 between L02 and L03")):
        assert _with_asker(*_asked_at(*ways, beats=beats, beat=beat))[1] == dict(S001=between)
    binding, outline = _asked_at(*ways, beats=beats)
    assert _with_asker(binding, outline, role="L03") == (binding, {})
    binding, outline = _asked_at(*_BESIDE)
    outline["beats"][1].update(optionalTerminal=True, isCrescendo=False)  # no step of the main story leads to L02
    assert _with_asker(binding, outline) == (binding, {})


def _more_areas(binding, *links, home=None):
    """Two more areas of two places each, and the ways between areas: (area, place, area, place)."""
    for number in (2, 3):
        area = _drawn_map(_ways(2))["areas"][0]
        for role in area["locationRoles"]:
            role.update(name="Barn " + role["roleKey"], storyPurpose="Tolm Ash sleeps here." if home == (number, role["roleKey"]) else "A barn.", sceneScale="site")
        binding["areas"].append(dict(area, areaRoleId="AR%03d" % number, areaName="Low Road %d" % number))
    binding["crossAreaLinks"] = [dict(fromAreaRoleId="AR%03d" % a, fromRoleKey="L%02d" % b, toAreaRoleId="AR%03d" % c, toRoleKey="L%02d" % d) for a, b, c, d in links]


def test_only_the_ways_inside_the_area_of_the_quest_change():
    # The next step lies in the next area, beyond the way out at L01.
    binding, outline = _asked_at((1, 5), (1, 3), (3, 4), (3, 2), (4, 6))
    _more_areas(binding, (1, 1, 2, 1), (2, 2, 3, 1))
    binding["beatAnchors"][1].update(areaRoleId="AR002", roleKey="L01")
    assert _with_asker(binding, outline) == (binding, {})
    # They sleep in another area, beside its road; the quest is of this one.
    binding, outline = _asked_at((1, 2), (2, 3), (2, 4), (4, 6), (3, 5), home="A cold smithy.")
    _more_areas(binding, (1, 2, 2, 1), (2, 1, 3, 1), home=(3, "L02"))
    barns = binding["areas"][2]["locationRoles"]
    barns[0]["connections"].append("L03")
    for key, ways in (("L03", ["L01", "L04", "L05"]), ("L04", ["L03"]), ("L05", ["L03"])):
        barns.append(dict(barns[1], roleKey=key, storyPurpose="A barn.", connections=ways))
    outline["beats"].append(dict(outline["beats"][1], id="B003"))
    binding["beatAnchors"].append(dict(beatId="B003", areaRoleId="AR003", roleKey="L03"))
    assert _with_asker(binding, outline, area="AR003", role="L02") == (binding, {})


def test_the_new_road_leads_round_no_step_of_the_story():
    """The home has a second way out, to L04. By it L03 would be reached without L02."""
    from core.generators.story_first import compilers

    ways, beats = ((1, 2), (1, 4), (2, 3), (2, 5), (4, 5)), ("L04", "L02", "L03")
    binding, outline = _asked_at(*ways, beats=beats, rooms=5)
    assert _with_asker(binding, outline) == (binding, {})
    # A step that the story comes back to holds back only what comes after it.
    places = lambda *keys: [("AR001", key) for key in keys]
    row = {("AR001", key): {("AR001", other) for other in own} for key, own in _ways(4).items()}
    assert compilers._held_back(row, places("L01", "L02", "L04", "L02")) == {tuple(places("L02", "L04"))}
    assert compilers._held_back(row, places("L01", "L04", "L02")) == set()


def test_the_road_does_not_leave_a_place_that_it_passed():
    """L01 - L02 - L03 - L04 is as long as the way through the two other areas; a place more, and the road goes there."""
    ways, beats = ((1, 2), (2, 3), (3, 4), (4, 5), (3, 6)), ("L01", "L04", "L06")
    binding, outline = _asked_at(*ways, beats=beats, beat=2)
    assert _with_asker(binding, outline)[1] == dict(S001="L05 between L04 and L03")
    _more_areas(binding, (1, 1, 2, 1), (2, 1, 3, 1), (3, 1, 1, 4))
    assert _with_asker(binding, outline) == (binding, {})


def test_an_adventure_keeps_the_authored_roads_without_a_giver_binding(tmp_path, monkeypatch):
    """A side quest can stay off the main road, also on resuming the build."""
    outline = _forge_outline(1, isCrescendo=True)
    outline["sideThreads"][0].update(hook="Tolm Ash asks: who has seen the hammer of the South Smithy?")

    def _named(binding):
        binding["areas"][0]["locationRoles"][2]["storyPurpose"] = "Tolm Ash asks for his hammer here."
        binding["crossAreaLinks"][0]["fromRoleKey"] = "L02"  # else the way to the next area leads by L03

    def smiths(rooms):
        rooms["A02"]["npcs"], rooms["A03"]["npcs"] = rooms["A03"]["npcs"], rooms["A02"]["npcs"]

    # L02 - L01 - L03: no fork is lost, for there is none.
    done, sent = _forge_pipeline(tmp_path, monkeypatch, _forge_advice(1, 2), outline=outline, bind=_named, rooms=smiths)
    rooms = {room["locationId"]: room["connectivity"] for room in done.areas[0]["locations"]}
    assert len(sent["T099"]) == 1 and {key: sorted(own) for key, own in rooms.items()} == dict(A01=["A02", "A03"], A02=["A01"], A03=["A01"])
    assert done.areas[0]["locations"][2]["npcs"][0]["name"] == "Tolm Ash"
    again, sent = _forge_pipeline(tmp_path, monkeypatch, outline=outline)
    assert not sent and again.areas == done.areas


def test_a_person_in_two_places_stays_in_one_and_no_adventure_is_lost(tmp_path, monkeypatch):
    """All three tries of T101 fail: the first place keeps the smith, the climax the villain. The texts stay as they are."""
    def twice(rooms):
        rooms["A02"].update(npcs=[dict(name="Tolm Ash", disposition="friendly"), dict(name="Slag Hound", disposition="hostile")])
        rooms["A03"].update(npcs=[dict(name="tolm ash", disposition="friendly"), dict(name="Ilse Coal", disposition="friendly")])

    outline = _forge_outline(3, isCrescendo=True)
    outline["opposition"]["name"] = "Slag Hound"
    make = lambda: _forge_pipeline(tmp_path, monkeypatch, {}, {}, {}, _forge_advice(1, 2), rooms=twice, outline=outline)
    done, sent = make()
    rooms = {room["locationId"]: room for area in done.areas for room in area["locations"]}
    assert len(sent["T101"]) == 3 and {place: [npc["name"] for npc in room["npcs"]] for place, room in rooms.items() if room["npcs"]} == dict(A01=["Wena Holt"], A02=["Tolm Ash"], A03=["Ilse Coal"], B01=["Slag Hound"])
    again, sent = make()  # what was kept is taken up as it is
    assert not sent and again.areas == done.areas


def test_a_person_twice_in_the_same_place_is_there_once(tmp_path, monkeypatch):
    twice = lambda rooms: rooms["A02"].update(npcs=[dict(name="Tolm Ash", disposition="friendly")] * 2)
    done, _ = _forge_pipeline(tmp_path, monkeypatch, {}, {}, {}, _forge_advice(1, 2), rooms=twice)
    room = done.areas[0]["locations"][1]
    assert [npc["name"] for npc in room["npcs"]] == ["Tolm Ash"]


def test_a_creature_whose_sheet_is_refused_is_left_without_one(tmp_path, monkeypatch):
    """The fight makes it when it begins, as in every classic adventure."""
    make = lambda: _forge_pipeline(tmp_path, monkeypatch, _forge_advice(1, 2), sheet=lambda answer: dict(answer, actions=[]))
    done, sent = make()
    assert len(sent["T103"]) == 3 and done.monsters == () and done.areas[1]["locations"][0]["monsters"][0]["name"] == "Slag Hound"
    last = done.evidence[-1]
    assert (last.stage, last.result, last.attempts, len(last.failure_classes)) == ("creature_compile:slag_hound", "skipped", 3, 3)
    again, sent = make()
    assert not sent and again.areas == done.areas and again.monsters == ()


def test_two_creatures_never_share_a_file():
    from core.generators.story_first.stages.creature_compile import without_a_file_of_their_own

    assert without_a_file_of_their_own(["Slag Hound", "Soot Rat", "Slag-Hound", "???"]) == ["Slag-Hound", "???"]


def _forge_line(monkeypatch, *lost):
    """(late for _forge_pipeline, [what was sent]): the line to the model, below the game's own tries. ``lost`` = (whose call, "gone" or "cut")."""
    import json
    from types import SimpleNamespace

    import httpx
    import openai

    from core.ai import api_client
    from utils.capture import multi_model_capture

    step, how = lost or (None, None)
    brings, sent = dict(T088=dict(duplicateGroups=[])), []

    def line(messages, model, response_format=None, **_):
        name = response_format["json_schema"]["name"] if response_format else "T088"
        sent.append(name)
        if name == step:
            why = openai.APIConnectionError(request=httpx.Request("POST", "http://nobody")) if how == "gone" else api_client.TryWallReached(180)
            raise api_client.ProviderCallError("openai", model, original_error=why)
        return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=json.dumps(brings[name])))])

    monkeypatch.setattr(api_client, "create_completion", line)
    monkeypatch.setattr(multi_model_capture, "_route_p_wait", lambda *_: None)
    monkeypatch.setenv("NEQ_MULTI_MODEL_CAPTURE", "0")  # the real sender runs; a stand-in's answer is no record
    return brings.__setitem__, sent


def _forge_late(tmp_path, monkeypatch, *, merge=(), lost=None, rooms=lambda rooms: None, outline=None, **broken):
    """The whole build from the creator's entry point, with a finished story of the three smithies and T088 that finds ``merge``;
    ``broken`` = {late step: what stands in for it}; ``lost``: as in _forge_line, then the late steps are really sent.
    (the published folder, its rooms, its context) and with ``lost`` what was sent"""
    import json
    import shutil
    from types import SimpleNamespace

    from core.generators import module_builder, module_declaration, module_stitcher
    from core.generators.module_generator import CreatorCasting
    from core.generators.story_first import compatibility, pipeline
    from utils import build_inputs, npc_reconciler

    (tmp_path / "story").mkdir()
    late, sent = _forge_line(monkeypatch, *lost) if lost else (None, None)
    monkeypatch.setattr(build_inputs, "build_provider", lambda: "openai")
    whole, done = pipeline.StoryFirstPipeline, None

    class Finished:
        def __init__(self, candidate_dir, **_):
            self.work = candidate_dir / ".story_first"
            self.work.mkdir()
            (self.work / "strange.txt").write_text("Who wrote this?")

        def accept_outline(self, _):
            nonlocal done
            unread = [{}] if lost and "repair" in lost[0] else []  # T101's answer, which gets lost
            with monkeypatch.context() as real:
                real.setattr(pipeline, "StoryFirstPipeline", whole)
                done, _ = _forge_pipeline(tmp_path / "story", monkeypatch, *unread, _forge_advice(1, 2), rooms=rooms, outline=outline, late=late)
            return SimpleNamespace(value=done.outline)

        def run(self, _):
            return done

        def cleanup_workspace(self):
            if "cleanup" in broken:
                raise ValueError("story-first workspace contains an unexpected entry")
            (self.work / "strange.txt").unlink()
            self.work.rmdir()

    game = tmp_path / "game"
    shutil.copytree(Path(__file__).resolve().parents[1] / "schemas", game / "schemas")
    (game / "modules").mkdir()
    (game / "modules/world_registry.json").write_text(json.dumps(dict(modules={}, areas={})))
    monkeypatch.chdir(game)
    monkeypatch.setattr(pipeline, "StoryFirstPipeline", Finished)
    monkeypatch.setattr(build_inputs, "build_story_first", lambda: True)
    monkeypatch.setattr(CreatorCasting, "choose", lambda self, *a, **k: None)
    monkeypatch.setattr(module_declaration, "type_routes", lambda *a, **k: None)
    monkeypatch.setattr(module_declaration, "side_by_side", lambda task, name, jobs, **_: [None for _ in jobs])
    monkeypatch.setattr(module_stitcher.ModuleStitcher, "_ai_validate_content_safety",
                        lambda self, data: module_stitcher.ModuleSafetyResult(module_stitcher.ModuleSafetyStatus.SAFE, "fine"))
    if not lost:
        monkeypatch.setattr(npc_reconciler.NpcReconciler, "_ai_duplicate_groups", lambda self, _: list(merge))
    if "summary" in broken:
        monkeypatch.setattr(compatibility, "build_story_first_summary", broken["summary"])
    if "context" in broken:
        monkeypatch.setattr(compatibility, "validate_reconciled_context", broken["context"])
    if "write" in broken:
        monkeypatch.setattr(npc_reconciler.NpcReconciler, "_write_transaction_target", staticmethod(broken["write"]))
    ok, name = module_builder.ai_driven_module_creation(
        dict(narrative="Cold smithies.", module_name="Late Forges", num_areas=2, locations_per_area=3, level_range=dict(min=1, max=2), adventure_type="mixed", plot_themes="fire"),
        policy="toolkit", prepare_candidate=module_stitcher.ModuleStitcher().build_publication_registry_bytes)
    assert ok
    folder = game / "modules" / name
    areas = [json.loads(path.read_text()) for path in sorted((folder / "areas").glob("*.json"))]
    rooms = {room["locationId"]: room for area in areas for room in area["locations"]}
    start = _forge_read(folder, "party_tracker.json")["worldConditions"]
    plot = _forge_read(folder, "module_plot.json")
    # It can be played: its start, the place of every step and the creature of the last smithy are there.
    assert len(rooms) == 6 and start["currentLocationId"] in rooms and rooms[start["currentLocationId"]]["name"] == "Town Gate"
    assert [rooms[point["location"]]["name"] for point in plot["plotPoints"]] == ["Town Gate", "North Smithy", "Old Smithy"]
    assert (folder / "monsters/slag_hound.json").exists() == (not lost or "creature" not in lost[0])  # the fight makes a missing sheet itself
    context = _forge_read(folder, "module_context.json")
    # The files say the same as one another: each person of a room is one record, found by every name.
    for ident, room in rooms.items():
        names = [npc["name"] for npc in room["npcs"]]
        assert context["locations"][ident]["npcs"] == list(dict.fromkeys(names))
        for name in names:
            record, = [npc for npc in context["npcs"].values() if npc["name"] == name]
            assert any(place["location"] == ident for place in record["appears_in"])
    assert not [path for path in folder.rglob("*") if path.name.endswith(".pending")]
    return (folder, rooms, context, sent) if lost else (folder, rooms, context)


def _refuses(*_, **__):
    raise ValueError("it does not fit")


def test_a_late_step_that_goes_well_is_as_before(tmp_path, monkeypatch):
    folder, _, context = _forge_late(tmp_path, monkeypatch, merge=[["Tolm Ash", "Bram Oke"]])
    assert (folder / "MODULE_SUMMARY.md").exists() and not (folder / ".story_first").exists()
    assert "Bram Oke" in next(npc for npc in context["npcs"].values() if npc["name"] == "Tolm Ash")["aliases"]


@pytest.mark.parametrize("merge, name, home, places, aliases", [
    (["Tolm Ash", "Bram Oke"], "Tolm Ash", "North Smithy", ["North Smithy", "South Smithy"], ["Bram Oke"]),
    (["Slag Hound", "Tolm Ash"], "Tolm Ash", "Old Smithy", ["North Smithy", "Old Smithy"], ["Slag Hound"]),  # the villain is at home in the climax
    (None, None, None, None, None)])
@pytest.mark.parametrize("outline", [_forge_outline(3, isCrescendo=True), _two_heights()], ids=["one height", "two heights"])
def test_whom_the_creator_takes_for_one_person_the_game_keeps_once(tmp_path, monkeypatch, outline, merge, name, home, places, aliases):
    from utils.roster_conversion import declared_homes, slug

    folder, rooms, _ = _forge_late(tmp_path, monkeypatch, merge=[merge] if merge else [], outline=outline)
    beings = _forge_read(folder, "module_declaration.json")["beings"]
    if not merge:
        assert beings == []
        return
    ids = {room["name"]: ident for ident, room in rooms.items()}
    assert beings == [dict(name=name, home=ids[home], appearances=[ids[place] for place in places], aliases=aliases, identity="same_mobile_person")]
    one = "occ:%s/%s/%s" % (folder.name, ids[home], slug(name))
    assert declared_homes(beings, folder.name) == {(ids[place], slug(known)): one for place in places for known in [name, *aliases]}


@pytest.mark.parametrize("villain, lair, home", [("tolm ash ", "B01", "B01"), ("Tolm Ash", "A03", "A02"), ("Tolm Ash", None, "A02"), ("Slag Hound", "B01", "A02")])
def test_only_the_villain_is_at_home_in_the_climax_and_only_if_there(villain, lair, home):
    from types import SimpleNamespace as Box

    from core.generators.module_builder import ModuleBuilder

    seen = lambda *places: [dict(area="R001", location=place) for place in places]
    people = [dict(name="Tolm Ash", aliases=["T. Ash", "Tolm Ash"], appears_in=seen("A02", "B01")), dict(name="Bram Oke", aliases=["Old Bram"], appears_in=seen("A03")),
              dict(name="Wena Holt", aliases=["wena holt"], appears_in=seen("A02", "A03"))]
    rooms = {area: dict(locations=[dict(locationId=ident) for ident in own]) for area, own in dict(R001=["A02", "A03"], R002=["B01"]).items()}
    builder = Box(locations_data=rooms, context=Box(npcs=dict(enumerate(people))))
    one, = ModuleBuilder._people_made_one(builder, {"Tolm Ash", "T. Ash", "Bram Oke", "Old Bram", "Wena Holt"}, villain, lair)
    assert one["primaryOccurrenceId"] == home
    assert [(row["areaId"], row["locationIndex"], row["name"]) for row in one["occurrences"]] == [("R001", 0, "Tolm Ash"), ("R002", 0, "Tolm Ash")]


def test_people_who_could_not_be_made_one_are_not_declared_one(tmp_path, monkeypatch):
    folder, _, _ = _forge_late(tmp_path, monkeypatch, merge=[["Tolm Ash", "Bram Oke"]], write=_refuses)
    assert _forge_read(folder, "module_declaration.json")["beings"] == []


def _tolm_twice(rooms):
    rooms["A02"]["npcs"] = [dict(name="Tolm Ash", disposition="friendly")]
    rooms["A03"]["npcs"] = [dict(name="Tolm Ash", disposition="friendly")]


@pytest.mark.parametrize("how, tries", [("gone", 3), ("cut", 1)])  # the game's own tries of one call; none is added
@pytest.mark.parametrize("step", ["story_first_npc_placement_repair", "story_first_candidate_hardening", "story_first_module_creature", "T088"])
def test_a_line_lost_after_the_rooms_costs_no_adventure(tmp_path, monkeypatch, step, how, tries):
    folder, _, _, sent = _forge_late(tmp_path, monkeypatch, lost=(step, how), rooms=_tolm_twice if "repair" in step else lambda rooms: None)
    assert sent.count(step) == tries and {"story_first_candidate_hardening", "story_first_module_creature", "T088"} <= set(sent)
    assert _forge_read(folder, "module_declaration.json")


@pytest.mark.parametrize("how, sends", [("gone", 3), ("cut", 2)])
def test_the_other_creatures_do_not_wait_for_a_line_that_is_lost(tmp_path, monkeypatch, how, sends):
    """A dead line costs one creature its tries; an answer that was cut costs that creature alone."""
    outline = _forge_outline(3, isCrescendo=True)
    outline["creatureBriefs"] = [_slag_hound(), _slag_hound(name="Soot Rat")]
    late, sent = _forge_line(monkeypatch, "story_first_module_creature", how)
    done, _ = _forge_pipeline(tmp_path, monkeypatch, _forge_advice(1, 2), outline=outline, late=late,
                              rooms=lambda rooms: rooms["A03"].update(monsters=[dict(name="Soot Rat", quantity=dict(min=1, max=2))]))
    assert sent.count("story_first_module_creature") == sends and not done.monsters
    assert any(row["name"] == "Soot Rat" for area in done.areas for room in area["locations"] for row in room["monsters"])


@pytest.mark.parametrize("task, ends", [("T098", True), ("T099", True), ("T100", True), ("T101", False), ("T102", False), ("T103", False)])
def test_only_a_line_lost_before_the_rooms_stand_ends_the_build(monkeypatch, task, ends):
    from core.generators.story_first import execution
    from utils.openai_usage_tracker import module_build_usage_scope
    from utils.provider_errors import BuildConnectionStopped

    _forge_line(monkeypatch, "sheet", "gone")
    request = execution.StructuredRequest(stage="any", task_id=task, schema_name="sheet", provider="openai", model="stub", model_options={}, temperature=0.1, schema=dict(type="object"), system_prompt="s", user_prompt="u")
    with module_build_usage_scope() as build:
        build.connection.armed = True
        with pytest.raises(BuildConnectionStopped if ends else execution.GatewayFailure):
            execution.production_completion_gateway(request)
        assert build.connection.stopped_class == ("no_connection" if ends else None)


@pytest.mark.parametrize("step", ["summary", "cleanup"])
def test_no_file_beside_the_adventure_costs_the_adventure(tmp_path, monkeypatch, step):
    """The page for people cannot be written, or a strange file lies in the work folder."""
    folder, _, _ = _forge_late(tmp_path, monkeypatch, **{step: _refuses})
    assert (folder / "MODULE_SUMMARY.md").exists() == (step != "summary")


def test_the_makers_rebuilt_index_keeps_local_and_cross_area_roads(tmp_path):
    import json

    from core.validation.validate_module_files import ModuleValidator
    from utils.module_context import ModuleContext

    folder = _forge_files(tmp_path / "Three_Cold_Forges")
    area = _forge_read(folder, "areas/R001.json")
    area["locations"][2]["connectivity"].append("A01")
    (folder / "areas/R001.json").write_text(json.dumps(area))
    old = ModuleContext()
    old.locations["A03"] = {"connections": ["old"]}
    rebuilt = ModuleContext.from_artifacts(folder, base_context=old)
    assert rebuilt.locations["A03"]["connections"] == ["A01", "B01"]
    assert rebuilt.locations["B01"]["connections"] == ["A03"]
    assert old.locations["A03"]["connections"] == ["old"]
    rebuilt.save(folder / "module_context.json")
    validator = ModuleValidator(folder, "schemas")
    validator.validate_module_context()
    assert validator.results["module_context"]["passed"] == 1


def test_a_context_that_differs_is_made_anew_from_the_finished_files(tmp_path, monkeypatch):
    """T088 has taken two smiths for one. Both names are still found, and nothing half is left."""
    def differs(_, actual):
        for row in actual["locations"].values():
            row["connections"].clear()
        raise ValueError("reconciled context NPC identities drifted")

    _, rooms, context = _forge_late(tmp_path, monkeypatch, merge=[["Tolm Ash", "Bram Oke"]], context=differs)
    assert sorted(npc["name"] for room in rooms.values() for npc in room["npcs"]) == ["Slag Hound", "Tolm Ash", "Tolm Ash", "Wena Holt"]
    smith, = [npc for npc in context["npcs"].values() if npc["name"] == "Tolm Ash"]
    assert smith["aliases"] == ["Bram Oke", "Tolm Ash"] and len(smith["appears_in"]) == 2 and len(context["npcs"]) == 3
    assert all(set(row["connections"]) == {*rooms[ident]["connectivity"], *rooms[ident]["areaConnectivityId"]} for ident, row in context["locations"].items())


@pytest.mark.parametrize("good", [0, 1])
def test_names_that_could_not_be_written_stay_as_they_were(tmp_path, monkeypatch, good):
    """The disk takes ``good`` of T088's writes and none after it, not even the one that takes the first back."""
    from utils import npc_reconciler

    real, count = npc_reconciler.NpcReconciler._write_transaction_target, []

    def write(path, payload):
        count.append(path)
        if len(count) > good:
            raise OSError("no")
        return real(path, payload)

    _, rooms, context = _forge_late(tmp_path, monkeypatch, merge=[["Tolm Ash", "Bram Oke"]], write=write)
    assert len(count) > good
    assert sorted(npc["name"] for room in rooms.values() for npc in room["npcs"]) == ["Bram Oke", "Slag Hound", "Tolm Ash", "Wena Holt"] and len(context["npcs"]) == 4


def test_the_rooms_of_a_story_come_with_their_side_quests_and_treasure(tmp_path, monkeypatch):
    done, sent = _forge_pipeline(tmp_path, monkeypatch, _forge_advice(1, 2))
    rooms = {room["locationId"]: room for area in done.areas for room in area["locations"]}
    assert [["Smith %d has lost" % n in header for n in (1, 2, 3)] for header in sent["T026"]] == [[True, True, True], [False, False, False]]
    assert [hook for hook in rooms["A02"]["plotHooks"] if hook.startswith("[SQ003] Thread 3: ")] and "Purse with 15 gold pieces" in rooms["B01"]["lootTable"]
    assert sorted(line for room in rooms.values() for line in room["lootTable"] if line.startswith("Purse")) == ["Purse with %d gold pieces" % gold for gold in (10, 10, 15, 20)]
    assert rooms["A02"]["lootTable"] == ("a bent poker", "a brass bellows valve", "3 sp", _POTION) and not rooms["A01"]["lootTable"]
    quests = [quest for point in done.plot["plotPoints"] for quest in point["sideQuests"]]
    assert [(quest["id"], quest["description"], quest["involvedLocations"]) for quest in quests] == [
        ("SQ%03d" % n, "Smith %d has lost a hammer and asks for it." % n, (host,)) for n, host in ((1, "A01"), (2, "A02"), (3, "A02"))]


@pytest.mark.parametrize("level, most", [(1, "major"), (4, "major"), (None, "major"), (5, "milestone"), (9, "milestone")])
def test_no_puzzle_of_a_small_area_pays_more_than_a_major_one(tmp_path, level, most):
    """A made adventure for level 1 paid 1100 XP for its last puzzle. Both creators publish here; the ids may change on the way."""
    import json
    import types

    from core.generators.module_builder import ModuleBuilder
    from core.generators.module_generator import capture_location_declarations

    folder = _forge_files(tmp_path / "Three_Cold_Forges")
    rooms = {}
    for path in sorted((folder / "areas").glob("*.json")):
        area = json.loads(path.read_text())
        # The other area is of the other kind, so that each puzzle is measured by its own.
        area["recommendedLevel"] = level if area["areaId"] == "R001" else 1 if most == "milestone" else 5
        path.write_text(json.dumps(area))
        rooms[area["areaId"]] = area["locations"]
    assert sorted(rooms) == ["K001", "R001"]
    sizes = ("minor", "standard", "major", "milestone")
    rows = lambda area: dict(hazards=[], puzzles=[
        dict(id="%s_%s" % (area, size), locationId=rooms[area][0]["locationId"], label="A wheel", xpTier=size, rewardSlot=None) for size in sizes])
    sidecar = {"X" + area: capture_location_declarations(area, rooms[area], rows(area)) for area in rooms}
    # A wheel that is the way past the hound is paid as the hound. Without a sheet the hound has no worth, and the wheel's own size counts.
    hound = dict(id="hound_wheel", locationId="B01", label="The wheel", xpTier="milestone", rewardSlot=dict(kind="monster", index=0, resolution="terminal"))
    sidecar["XK001"] += capture_location_declarations("K001", rooms["K001"], dict(hazards=[], puzzles=[hound]))
    rated = level in (1, 9)
    if rated:
        (folder / "monsters").mkdir()
        (folder / "monsters/slag_hound.json").write_text(json.dumps(dict(name="Slag Hound", challengeRating=0.5)))
    # One was to be paid as a foe that is no longer there.
    sidecar["XR001"].append(dict(sidecar["XR001"][0], row=dict(id="lost", locationId=rooms["R001"][0]["locationId"], label="The lost hound"), fallbackXpTier="milestone",
                                 reward=dict(field="monsters", entry=dict(name="Nobody"), resolution="terminal")))
    builder = types.SimpleNamespace(config=types.SimpleNamespace(output_directory=folder, module_name="Three_Cold_Forges"),
                                    _location_declarations=sidecar, _location_declaration_normalization=[{"XR001": "R001", "XK001": "K001"}])
    declaration = {}
    ModuleBuilder._set_location_declarations(builder, declaration)
    paid = {row["id"]: row.get("xpTier") for row in declaration["puzzles"]}
    other = "major" if most == "milestone" else "milestone"
    assert paid == dict({"R001_" + size: size for size in sizes[:3]}, R001_milestone=most, lost=most,
                        **{"K001_" + size: size for size in sizes[:3]}, K001_milestone=other,
                        hound_wheel=None if rated else other)


def test_the_storytellers_advice_names_the_climax_and_a_refusal_its_reason(tmp_path, monkeypatch):
    """Three of seven builds lost a finished adventure because neither was said."""
    done, sent = _forge_pipeline(tmp_path, monkeypatch, _forge_advice(), _forge_advice(1, 1, guards=()), _forge_advice(2, 1))
    first, second, third = sent["T102"]
    assert first.startswith('LEVEL RANGE:\n{"min": 1, "max": 2}\nCLIMAX LOCATION:\n"B01"\nOVERLAPS:\n') and "FOCUSED CORRECTION" not in first
    assert '{"expectation":"exactly one entry for each level: 1, 2","invariant":"levelGuidance at B01, the climax location","offending":"no entries"}' in second and "sameEntityGuards at" not in second
    assert '"expectation":"exactly one entry for each name: Slag Hound","invariant":"sameEntityGuards at B01, the climax location","offending":"no entries"' in third and '"offending":"entries for 1, 1"' in third
    advice = done.areas[1]["locations"][0]["dmInstructions"]
    assert "so never instantiate both. Switch representations when: The fight begins." in advice and advice.endswith("\n\nLEVEL GUIDANCE:\nLevel 1: Use 1 hound.\nLevel 2: Use 2 hound.")


def test_only_the_climax_has_advice_for_each_level(tmp_path, monkeypatch):
    """A second room is asked about because its hound is a person as well: it gets its guard, and a level there is refused."""
    def tame(rooms):
        rooms["A03"].update(npcs=[dict(name="Slag Hound", disposition="friendly")], monsters=[dict(name="Slag Hound", quantity=dict(min=1, max=1), disposition="neutral")])
        rooms["B01"].update(npcs=[])

    both = lambda *levels: dict(repairs=_forge_advice(*levels, place="A03")["repairs"] + _forge_advice(1, 2, guards=())["repairs"])
    done, sent = _forge_pipeline(tmp_path, monkeypatch, both(1, 2), both(), rooms=tame)
    assert len(sent["T102"]) == 2 and '[{"expectation":"no entries","invariant":"levelGuidance at A03","offending":"entries for 1, 2"}]' in sent["T102"][1]
    assert "LEVEL GUIDANCE" not in done.areas[0]["locations"][2]["dmInstructions"] and "Switch representations when" in done.areas[0]["locations"][2]["dmInstructions"]


@pytest.mark.parametrize("both", [True, False])
def test_an_adventure_is_never_lost_over_missing_advice(tmp_path, monkeypatch, both):
    """All three tries fail: the build goes on with the rooms as they were accepted, and the game says by itself that the hound is one."""
    rooms = (lambda rooms: None) if both else (lambda rooms: rooms["B01"].update(npcs=[]))
    done, sent = _forge_pipeline(tmp_path, monkeypatch, _forge_advice(), {}, _forge_advice(1), rooms=rooms)
    assert len(sent["T102"]) == 3 and len(sent["T103"]) == 1 and done.monsters[0]["name"] == "Slag Hound"
    says = "\n\nSAME ENTITY: Slag Hound has both an NPC record and a creature record here; they are one entity, so never instantiate both."
    assert done.areas[1]["locations"][0]["dmInstructions"] == "The hound guards it." + (says if both else "")
    assert [room["dmInstructions"] for room in done.areas[0]["locations"]] == ["The party arrives here.", "The flue is blocked.", "The bellows are torn."]
    kept = next(item for item in done.evidence if item.stage == "candidate_hardening")
    assert (kept.result, kept.attempts, kept.failure_classes) == ("accepted", 3, ("semantic", "schema", "semantic"))


def _slips(answer):
    """The first area with what a room's writer may get wrong: the first room only what the game knows better, the second a creature and a hero."""
    gate, north, _ = answer["locations"]
    gate.update(dangerLevel="High", name="The Town Gate", adventureSummary="They came.", description="Caf\u00e9 of J\u00f8rn by the wei\u00dfe Gate.",
                npcs=[dict(gate["npcs"][0], name="Wounded Wena Holt")])
    north["monsters"].append(dict(name="Rust Rat", quantity=dict(min=1, max=2)))
    north["npcs"].append(dict(north["npcs"][0], name="Mira Vale"))
    answer["puzzles"] = [dict(id=ident, locationId=place, label="A " + ident, xpTier="minor") for ident, place in (("gate_lock", "A01"), ("flue_wheel", "A02"))]


@pytest.mark.parametrize("wished,every", [([5, 5, 5], 5), ([4, 4], 4), ([3, 7], 5), ([2, 3], 3), ([1, 1, 2], 1), ([1], 1), ([30] * 10, 30)])
def test_the_toolkit_page_makes_an_adventure_on_either_path(tmp_path, monkeypatch, wished, every):
    import ast
    import json
    import re
    import shutil
    import threading
    from types import SimpleNamespace

    from core.ai.module_creation_contract import TOOLKIT_MODULE_POLICY, ModuleCreationFailedError
    from core.generators import module_builder
    from utils import build_inputs

    root = Path(__file__).resolve().parents[1]
    page = (root / "web/templates/module_toolkit.html").read_text(encoding="utf-8")
    boxes = re.findall(r'min="(\d+)" max="(\d+)"', "".join(re.findall(r'<input[^>]*id="(?:locations-per-area|area-\$\{i\}-locations)"[^>]*>', page)))
    assert boxes == [(str(TOOLKIT_MODULE_POLICY.min_locations_per_area), str(TOOLKIT_MODULE_POLICY.max_locations_per_area))] * 2
    # What the page sends, through the page's own handler; the number for all areas stays at the page's 5.
    sent = dict(module_name="Page Forges", num_areas=len(wished), locations_per_area=5, per_area_locations=wished, narrative="Three cold smithies.")
    assert all(re.search(rf"heroWrite\('start_build', \{{[^;]*\b{key}: ", page) for key in sent)
    handler = next(node for node in ast.parse((root / "web/web_interface.py").read_text(encoding="utf-8")).body if getattr(node, "name", "") == "simulate_build_process")
    told, built = [], []
    game = dict(cancel_build_flag=threading.Event(), socketio=SimpleNamespace(emit=lambda name, data: told.append((name, data))), info=lambda *_: None, file_only=lambda *_, **__: None)
    exec(compile(ast.Module([handler], []), "web_interface", "exec"), game)

    def story(self, _, seed, provider):
        built.append(("story", seed.module_controls["numAreas"], seed.module_controls["locationsPerArea"]))
        raise ModuleCreationFailedError("far enough")

    def classic(self, _):
        built.append(("classic", self.config.num_areas, self.per_area_locations))
        raise ModuleCreationFailedError("far enough")

    shutil.copytree(root / "schemas", tmp_path / "schemas")
    (tmp_path / "modules").mkdir()
    (tmp_path / "modules/world_registry.json").write_text(json.dumps(dict(modules={}, areas={})))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(module_builder.ModuleBuilder, "_build_story_first_module", story)
    monkeypatch.setattr(module_builder.ModuleBuilder, "build_module", classic)
    monkeypatch.setattr(module_builder, "parse_narrative_to_module_params", lambda *_: dict(
        module_name="Other", num_areas=1, locations_per_area=1, level_range=dict(min=1, max=2), adventure_type="mixed", plot_themes="fire"))
    for story_first in (True, False):
        monkeypatch.setattr(build_inputs, "build_story_first", lambda: story_first)
        game["simulate_build_process"](dict(sent))
    assert built == [("story", len(wished), every), ("classic", len(wished), wished)]
    assert [data["error"] for name, data in told if name == "module_error"] == ["far enough"] * 2


def _forge_rooms(done):
    rooms = {room["locationId"]: room for area in done.areas for room in area["locations"]}
    gate = rooms["A01"]
    assert (gate["name"], gate["dangerLevel"], gate["adventureSummary"]) == ("Town Gate", "Low", "")
    assert gate["description"] == "Cafe of Jorn by the weisse Gate." and [npc["name"] for npc in gate["npcs"]] == ["Wena Holt"]
    assert [row["name"] for row in rooms["A02"]["monsters"]] == ["Slag Hound"] and [npc["name"] for npc in rooms["A02"]["npcs"]] == ["Tolm Ash"]
    return [packet["row"]["id"] for packets in done.location_declarations.values() for packet in packets if packet["kind"] == "puzzles"]


def test_a_room_with_a_stranger_is_asked_for_once_more_and_told_why(tmp_path, monkeypatch):
    """The checks after T026 threw a whole adventure away over one of these. Only the room in question is asked for again."""
    def accent(answer):
        answer["locations"][0]["monsters"][0]["name"] = "Sl\u00e1g Hound"

    done, sent = _forge_pipeline(tmp_path, monkeypatch, _forge_advice(1, 2), answers=[_slips, None, accent], party=["Mira Vale"])
    assert _forge_rooms(done) == ["gate_lock"] and len(sent["T026"]) == 3 and done.areas[1]["locations"][0]["monsters"][0]["name"] == "Slag Hound"
    first, again, last = sent["T026"]
    payload = again[again.index("Invalid locations and deterministic validation paths:"):]
    assert payload.count('"expectedLocationId"') == 1 and '"expectedLocationId": "A02"' in payload
    assert '"message": "\'Rust Rat\' is not in creatureBriefs; use only these names: Slag Hound"' in payload and '"path": "locations[1].monsters[1].name"' in payload
    assert '"message": "\'Mira Vale\' is a member of the party; give this person another name"' in payload and '"path": "locations[1].npcs[1].name"' in payload
    assert "Repair invalid" not in first + last


def test_no_adventure_is_lost_over_a_strangers_name(tmp_path, monkeypatch):
    """The second try is as bad, or no rooms at all, or no answer: the rooms stay, without the stranger and what hung on that room's list."""
    from core.ai.api_client import ProviderCallError
    from core.ai.module_creation_contract import ModuleCreationCancelledError
    from core.generators.location_generator import LocationBatchCapacityError

    def as_bad(answer):
        answer["locations"][0]["monsters"].append(dict(name="Rust Rat", quantity=dict(min=1, max=2)))

    def fails(error):
        def answer(_):
            raise error
        return answer

    for number, again in enumerate((as_bad, lambda _: dict(locations=[]), fails(LocationBatchCapacityError("full")), fails(ProviderCallError("openai", "stub", original_error=RuntimeError("down"))))):
        folder = tmp_path / str(number)
        folder.mkdir()
        done, sent = _forge_pipeline(folder, monkeypatch, _forge_advice(1, 2), answers=[_slips, again], party=["Mira Vale"])
        assert _forge_rooms(done) == ["gate_lock"] and len(sent["T026"]) == 3, number
    stop = ModuleCreationCancelledError("stop")
    for number, error in enumerate((stop, ProviderCallError("openai", "stub", original_error=stop))):
        folder = tmp_path / ("stop%d" % number)
        folder.mkdir()
        with pytest.raises(type(error)):  # the player's own stop is no failed try
            _forge_pipeline(folder, monkeypatch, answers=[_slips, fails(error)], party=["Mira Vale"])


_SMITH = "\u041a\u0443\u0437\u043d\u0435\u0446"


@pytest.mark.parametrize("field, words", [("name", "Wena " + _SMITH), ("room", _SMITH + ".")])
def test_a_room_in_other_letters_is_asked_for_once_more_and_never_emptied(tmp_path, monkeypatch, field, words):
    """Those letters had been dropped without a word: people called "?" and descriptions of dots."""
    import json

    from core.generators.story_first.pipeline import StoryFirstPipelineError

    def other(answer):
        gate = answer["locations"][0]
        gate["npcs"] = [dict(name=words if field == "name" else _SMITH, description="Somebody." if field == "name" else words, disposition="friendly", attitude="worried")]
        if field == "room":
            gate.update(description=words, dmInstructions=words)

    (tmp_path / "mended").mkdir()
    done, sent = _forge_pipeline(tmp_path / "mended", monkeypatch, _forge_advice(1, 2), answers=[other])
    gate = done.areas[0]["locations"][0]
    assert [npc["name"] for npc in gate["npcs"]] == ["Wena Holt"] and gate["description"].isascii() and len(sent["T026"]) == 3
    told = sent["T026"][1].split("Invalid locations and deterministic validation paths:")[1]
    assert json.dumps(f"use ASCII letters only, not {(words if field == 'name' else _SMITH)!r}") in told and '"path": "locations[0].npcs[0].name"' in told
    assert ('"path": "locations[0].description"' in told) == ('"path": "locations[0].dmInstructions"' in told) == (field == "room")
    (tmp_path / "left").mkdir()
    with pytest.raises(StoryFirstPipelineError):  # as it was before: the classic creator takes over
        _forge_pipeline(tmp_path / "left", monkeypatch, _forge_advice(1, 2), answers=[other, other])


@pytest.mark.parametrize("text, plain", [
    ("The hound\u2014big\u2014waits", "The hound-big-waits"), ("Jorn\u2019s \u201cinn\u201d\u2026", "Jorn's \"inn\"..."), ("a \u00bd mile", "a 1/2 mile"), ("2\u00d74 beams", "2 4 beams"),
    ("\u00de\u00f3rr Y\u0131lmaz of \u0141\u00f3d\u017a", "Thorr Yilmaz of Lodz"), ("Stra\u00dfe", "Strasse"), ("", ""), ("Wena " + _SMITH, None), ("\u4e09", None), ("\u0663 coins", None), ("\u2605", None)])
def test_a_text_is_made_plain_only_where_nothing_is_lost(text, plain):
    from core.generators.story_first.stages.location_fill import RoomRules, _plain

    assert _plain(dict(a=[text])) == dict(a=[text if plain is None else plain])
    rules = RoomRules(dict(creatureBriefs=[]), {})
    room = dict(locationId="A01", features=[dict(description=_plain(text))], npcs=[], monsters=[])
    assert rules.issues(room) == ([] if plain is not None else [("features[0].description", "use ASCII letters only, not %r" % text)])


def test_who_is_left_out_of_a_room_is_in_the_log(monkeypatch):
    from core.generators.story_first.stages import location_fill

    said = []
    monkeypatch.setattr(location_fill, "warning", lambda text, **_: said.append(text))
    rules = location_fill.RoomRules(dict(creatureBriefs=[dict(name="Marsh Wolf")]), dict(campaignContext=dict(partyNames=["Zo\u00eb"])))
    room = dict(locationId="A01", monsters=[dict(name="Marsh Wolves"), dict(name="marsh wolf")], npcs=[dict(name="Zoe"), dict(name="Oda")])
    assert [path for path, _ in rules.issues(room)] == ["monsters[0].name", "npcs[0].name"]
    assert rules.drop([room]) == {"A01"} and [row["name"] for row in room["monsters"] + room["npcs"]] == ["marsh wolf", "Oda"]
    assert said == ["T026: A01 goes on without these monsters: ['Marsh Wolves']", "T026: A01 goes on without these npcs: ['Zoe']"]
    said.clear()
    assert rules.drop([room]) == set() and not said


def test_the_rooms_are_told_of_the_foe_and_one_without_it_is_asked_for_once(tmp_path, monkeypatch):
    def nobody(answer):
        answer["locations"][-1 if len(answer["locations"]) == 1 else 1]["monsters"] = []

    for number, (again, told) in enumerate(((None, 3), (nobody, 3))):  # mended, or as bad: the game puts it in
        folder = tmp_path / str(number)
        folder.mkdir()
        done, sent = _forge_pipeline(folder, monkeypatch, _forge_advice(1, 2), answers=[nobody, again], rooms=lambda rooms: rooms["B01"].update(monsters=[dict(name="Slag Hound", quantity=dict(min=2, max=5))]))
        rooms = {room["locationId"]: room for area in done.areas for room in area["locations"]}
        assert [(row["name"], dict(row["quantity"])) for row in rooms["A02"]["monsters"]] == [("Slag Hound", dict(min=1, max=1))] and len(sent["T026"]) == told
        assert not rooms["A01"]["monsters"] and not rooms["A03"]["monsters"] and len(done.monsters) == 1
        assert [dict(row["quantity"]) for row in rooms["B01"]["monsters"]] == [dict(min=1, max=1)]  # 50 each: two are as hard as 200, and 100 for one hero of level 1
    first, again, last = sent["T026"]
    assert "\n\nTHE FOE OF THIS AREA: Slag Hound is met at A02; list it in monsters there. It keeps the warmth of the hearth for itself. The dmInstructions of that location say how" in first
    assert "At most 1 of the 3 locations of this area have monsters. Never more than 2 creatures in one place, and of one kind never more than: Slag Hound 1.\n\nGenerate detailed" in first and "Slag Hound is met at B01" in last and "THE FOE OF THIS AREA" in again
    assert '"foe"' not in first and '"message": "\'Slag Hound\' is the foe of this place; list it here"' in again and '"path": "locations[1].monsters"' in again


@pytest.mark.parametrize("places, foe, finale, most", [(3, 1, 9, 1), (5, 1, 9, 1), (5, 1, 4, 2), (5, 4, 4, 1), (6, 1, 9, 2), (6, 1, 4, 2), (9, 1, 4, 3), (2, 1, 9, 1)])
def test_the_rooms_are_told_how_many_of_them_have_creatures(places, foe, finale, most):
    from core.generators.story_first.stages.location_fill import _foe_words

    area = dict(locations=[dict(locationId="A%02d" % n) for n in range(places)])
    words = lambda foes: _foe_words(foes, area, "A%02d" % finale)
    assert "At most %d of the %d locations of this area have monsters.\n\n" % (most, places) in words({"A%02d" % foe: dict(creature="Slag Hound", guards="It sleeps. ")})
    assert words({}) == words({"B01": dict(creature="Slag Hound", guards="It sleeps.")}) == ""


@pytest.mark.parametrize("level, party, told", [(1, 1, "Ogre 1, Soot Rat 2"), (2, 2, "Ogre 1, Soot Rat 4"), (3, 3, "Ogre 1, Soot Rat 6"), (99, 1, "Ogre 2, Soot Rat 2")])
def test_the_rooms_are_told_the_numbers_that_the_game_keeps_to(level, party, told):
    from core.generators.story_first.stages.location_fill import RoomRules, _foe_words

    briefs = [dict(name=name, targetCR=rating) for name, rating in ((" Ogre", 2), ("Soot Rat", 0.125))]
    rules = RoomRules(dict(creatureBriefs=briefs), dict(campaignContext=dict(partyNames=["Hero %d" % n for n in range(party)])), level)
    area = dict(locations=[dict(locationId="A01")])
    words = _foe_words(dict(A01=dict(creature="Ogre", guards="It sleeps.")), area, None, rules.most, rules.crowd)
    assert words.endswith("locations of this area have monsters. Never more than %d creatures in one place, and of one kind never more than: %s.\n\n" % (2 * party, told))
    for name, most in rules.most.items():
        room = dict(locationId="A01", npcs=[], monsters=[dict(name=name, quantity=dict(min=1, max=999))])
        rules.settle([room], [{}])
        assert room["monsters"][0]["quantity"]["max"] == most


def test_the_story_the_map_and_the_plot_are_not_told_who_plays_and_the_rooms_are(tmp_path, monkeypatch):
    _, sent = _forge_pipeline(tmp_path, monkeypatch, _forge_advice(1, 2), answers=[None] * 3, party=["Mira Vale", "Orrin"])
    assert all('"partyNames": []' in text and "Mira" not in text and "Orrin" not in text for task in ("T098", "T099", "T100") for text in sent[task])
    assert all("existing party members: Mira Vale, Orrin\n" in text for text in sent["T026"])
    assert all("Never more than 4 creatures in one place, and of one kind never more than: Slag Hound 1." in text for text in sent["T026"])  # two of level 1, in both areas


def test_the_one_whom_the_story_is_against_does_not_bear_a_heros_name():
    taken = _forge_outline()
    taken["opposition"]["name"] = "mira vale "
    accepted, sent = _forge_story(taken, _forge_outline(), party=["Mira Vale"])
    assert len(sent) == 2 and '"invariant":"party_name"' in sent[1] and "this is a member of the party" in sent[1] and accepted.value["opposition"]["name"] != "mira vale "
    accepted, sent = _forge_story(taken, taken, party=["Mira Vale"])
    assert len(sent) == 2 and accepted.value["opposition"]["name"] == "mira vale "  # no adventure is lost by it
    assert len(_forge_story(taken)[1]) == 1


def test_the_foe_stands_at_its_beat_or_where_many_ways_meet_and_never_at_the_start():
    from core.generators.story_first.compilers import foe_places

    outline = dict(beats=[dict(id="B001"), dict(id="B002"), dict(id="B003")], areas=[dict(roleId="AR001", foe=dict(creature="Slag Hound", beatId="B002", guards="")), dict(roleId="AR002", foe=dict(creature="Soot Rat", beatId="", guards=""))])
    room = lambda ident, ways, *beats: dict(locationId=ident, connectivity=["x"] * ways, beatIds=list(beats))
    areas = [dict(areaId="AR001", locations=[room("A01", 4, "B001"), room("A02", 1, "B002"), room("A03", 2)]),
             dict(areaId="AR002", locations=[room("B01", 3, "B003"), room("B02", 1), room("B03", 2), room("B04", 2)])]
    placed = lambda **at: {place: foe["creature"] for place, foe in foe_places(outline, areas, dict(dict(B001="A01", B002="A02", B003="B01"), **at)).items()}
    assert placed() == {"A02": "Slag Hound", "B03": "Soot Rat"}
    assert placed(B002="A01") == {"A03": "Slag Hound", "B03": "Soot Rat"}  # that beat is played where the party begins
    areas[1]["locations"] = [room("B01", 3, "B003")]
    assert placed() == {"A02": "Slag Hound", "B01": "Soot Rat"}  # every place has a beat
    areas[0]["locations"] = [room("A01", 4, "B001")]
    assert placed() == {"B01": "Soot Rat"}  # an area that is only the start
    outline["areas"][1].pop("foe")  # an outline that was written before there were foes
    assert placed() == {}


@pytest.mark.parametrize("level, party, rows, kept", [
    (1, 1, [("Rat", 2, 9)], [(2, 2)]),  # two for each person, though the budget has room for four
    (1, 0, [("Rat", 1, 9)], [(1, 2)]),  # a party that is not known yet is one hero
    (1, 3, [("Rat", 1, 9)], [(1, 3)]), (1, 3, [("Rat", 1, 2)], [(1, 2)]), (1, 3, [("Ogre", 1, 1), ("Rat", 1, 9)], [(1, 1), (1, 1)]),
    (1, 3, [("Wolf", 5, 9)], [(2, 2)]), (1, 1, [("Ogre", 2, 3)], [(1, 1)]),  # one stays, though it is above the budget
    (4, 3, [("Ogre", 1, 9)], [(1, 1)]),  # 450 for one and 1800 for two, and 1500 for three of level 4
    (5, 3, [("Ogre", 1, 9)], [(1, 2)]), (4, 3, [("Rat", 1, 9)], [(1, 6)]),
    (4, 3, [("Ogre", 1, 2), ("Wolf", 1, 9), ("Rat", 1, 9)], [(1, 1), (1, 1), (1, 2)]),  # the dearer go first
    (4, 1, [("Ogre", 1, 1), ("Wolf", 1, 1), ("Rat", 1, 4)], [(1, 1), (1, 1), (1, 1)]),  # one of each kind stays
    (1, 1, [("Mouse", 3, 9)], [(2, 2)]), (1, 1, [("Mouse", 1, 9), ("Rat", 1, 1)], [(1, 1), (1, 1)]),  # it costs nothing, and it counts
    (1, 1, [("Rat", 0, 10 ** 9)], [(0, 2)]), (1, 1, [("Stranger", 5, 9)], [(5, 9)]), (None, 1, [("Rat", 5, 9)], [(2, 2)]), (99, 1, [("Rat", 5, 9)], [(2, 2)])])
def test_a_place_never_has_more_foes_than_the_party_can_meet(level, party, rows, kept, monkeypatch):
    from core.generators.story_first.stages import location_fill

    said = []
    monkeypatch.setattr(location_fill, "warning", lambda text, **_: said.append(text))
    briefs = [dict(name=name, targetCR=rating) for name, rating in (("Rat", 0.125), ("Wolf", 0.25), ("Ogre", 2))] + [dict(name="Mouse")]
    rules = location_fill.RoomRules(dict(creatureBriefs=briefs), dict(campaignContext=dict(partyNames=["Hero %d" % n for n in range(party)])), level)
    room = dict(locationId="A01", npcs=[], monsters=[dict(name=name, quantity=dict(min=low, max=high)) for name, low, high in rows])
    for _ in range(2):
        rules.settle([room], [{}])
        assert [(row["quantity"]["min"], row["quantity"]["max"]) for row in room["monsters"]] == kept
    assert len(said) == (kept != [(low, high) for _, low, high in rows])
    odd = dict(locationId="A01", npcs=[], monsters=[dict(name="Rat"), dict(name="Rat", quantity="many"), dict(name="Rat", quantity=dict(min="1", max=9)), "Rat"])
    rules.settle([odd], [{}])  # not in the form: that is for the form's own check
    assert odd["monsters"][2]["quantity"]["max"] == 9


def test_where_somebody_else_is_to_be_fought_no_foe_is_added():
    from core.generators.story_first.stages.location_fill import RoomRules

    rules = RoomRules(dict(creatureBriefs=[dict(name="Soot Rat"), dict(name="Slag Hound")]), {}, 1, dict(A01="Slag Hound"))
    rat = dict(name="Soot Rat", quantity=dict(min=1, max=1))
    person = lambda name, how: dict(name=name, disposition=how)
    for npcs, monsters, asked, added in (([], [rat], True, False), ([person("Vask", "hostile")], [], True, False), ([person("Vask", "friendly")], [], True, True),
                                         ([], [], True, True), ([person("slag hound", "indifferent")], [], False, False), ([], [dict(rat, name="Slag Hound")], False, False)):
        room = dict(locationId="A01", npcs=npcs, monsters=list(monsters))
        assert bool(rules.issues(room)) == asked and rules.drop([room]) == set()
        assert room["monsters"] == ([dict(name="Slag Hound", quantity=dict(min=1, max=1))] if added else monsters)
    assert rules.issues(dict(locationId="A02", npcs=[], monsters=[])) == []


def test_a_lost_line_at_the_second_request_for_a_good_room_stops_no_build(tmp_path, monkeypatch):
    """That request is free to fail, as the first one of each area is."""
    from contextlib import contextmanager

    from core.generators import location_generator

    free, seen = [], []

    @contextmanager
    def provisional():
        free.append(1)
        yield
        free.pop()

    monkeypatch.setattr(location_generator, "provisional_module_request", provisional)
    look = lambda change=lambda answer: None: lambda answer: seen.append(len(free)) or change(answer)
    _forge_pipeline(tmp_path, monkeypatch, _forge_advice(1, 2), answers=[look(_slips), look(), look()], party=["Mira Vale"])
    assert seen == [1, 1, 1]


def test_the_games_own_rule_stands_before_the_scene_that_is_told():
    from core.generators.story_first.stages.candidate_hardening import SCENE_MARKER, _without_advice

    scene = SCENE_MARKER + "\nThe hound may leap. " + SCENE_MARKER
    room = lambda text: [dict(locations=[dict(locationId="B01", dmInstructions=text)])]
    read = lambda text, names: _without_advice(room(text), dict(B01=names))[0]["locations"][0]["dmInstructions"]
    assert read("It is hot.\n\n" + scene, []) == "It is hot.\n\n" + scene
    said = read("It is hot.\n\n" + scene, ["Slag Hound", "Vask"])
    assert said.startswith("It is hot.\n\nSAME ENTITY: Slag Hound") and "both.\n\nSAME ENTITY: Vask" in said and said.endswith("instantiate both.\n\n" + scene)
    assert read("", ["Vask"]).startswith("SAME ENTITY: Vask")


@pytest.mark.parametrize("wrong, reason", [
    (ValueError("NPC identity set\n changed"), '[{"expectation":"mend this","invariant":"check by the game","offending":"NPC identity set changed"}]'),
    (ValueError("x" * 500), None), (ValueError(""), ""), (ValueError("key sk-abc"), ""), (ValueError("caf\u00e9"), ""), (KeyError("roleKey"), "")])
def test_a_refused_answer_is_told_why(wrong, reason):
    """In every stage of the creator; what is not in the game's own plain words is left out."""
    from core.generators.story_first.execution import CompletionPayload, StageExecutionError, execute_structured_stage

    sent = []

    def gate(value):
        raise wrong

    def gateway(request):
        sent.append(request.user_prompt)
        return CompletionPayload(raw="{}", finish_reason="stop")

    with pytest.raises(StageExecutionError) as caught:
        execute_structured_stage(stage="npc_repair", task_id="T101", schema_name="x", provider="openai", model="stub", model_options={}, temperature=0.3, schema=dict(type="object"),
                                 system_prompt="", user_prompt="ASK", max_attempts=2, semantic_gate=gate, gateway=gateway)
    told = sent[1].removeprefix("ASK\n\nFOCUSED CORRECTION: The previous response failed the semantic gate. Return the complete object again and preserve all trusted input IDs and facts.")
    assert sent[0] == "ASK" and not caught.value.semantic_issues
    if reason is None:
        assert "x" * 237 + "..." in told and "x" * 238 not in told
    else:
        assert told == (" Deterministic validator issues (fix every listed invariant): " + reason if reason else "")


def test_the_amounts_are_those_of_the_shipped_adventures():
    from core.generators.story_first.compilers import treasure_of

    assert [treasure_of(level) for level in (0, 1, 2, 3, 5, 20)] == [([10, 15], 2), ([10, 15], 2), ([10, 20], 2), ([15, 20], 1), ([20, 25], 1), ([50, 70], 1)]


def test_each_area_is_told_its_part_of_the_one_story():
    from core.generators.plot_generator import part_of_story

    names = ["Upper Town", "Low Road", "Deep Hearth"]
    assert part_of_story(["Upper Town"], 0, []) == ""
    first, last = part_of_story(names, 0, []), part_of_story(names, 2, [
        ("Upper Town", [dict(title="Cold", description="The flue is\nblocked", sideQuests=[dict(title="A Valve")])]), ("Low Road", [dict(title="Slag", description="A hound.")])])
    assert "This is written already" not in first and "It is reached only in Deep Hearth" in first and "go on to Low Road" in first
    assert "\n- Upper Town: Cold. The flue is blocked. Side quests there: A Valve.\n- Low Road: Slag. A hound.\n" in last
    assert "only your last plot point tells the end" in last and "It is reached only in" not in last


def test_t037_is_told_what_stands_in_the_places(monkeypatch):
    import json
    from types import SimpleNamespace as Box

    from core.generators import plot_generator
    from utils import build_inputs

    sent = []

    def send(task, _send, messages, **more):
        sent.append((task, messages[-1]["content"]))
        return Box(choices=[Box(message=Box(content="Cold" if task == "T036" else json.dumps(dict(plotPoints=[]))))])

    monkeypatch.setattr(plot_generator, "capture_and_fanout", send)
    monkeypatch.setattr(build_inputs, "build_provider", lambda: "openai")
    name, rooms = _FORGE_ROOMS["R001"]
    for part in ("", "\nONE STORY, TOLD ONCE\n"):
        plot_generator.PlotGenerator().generate_plot({}, dict(areaId="R001", areaName=name), dict(locations=rooms), valid_location_ids=["A01"], part=part)
        task, prompt = sent[-1]
        assert task == "T037" and prompt.endswith(plot_generator.PLACES + part)
        for told in ("The flue is blocked.", "a brass bellows valve", '"Notice the cold chimneys."', '"Clear the blocked flue."'):
            assert told in prompt
        assert not [line for room in rooms for line in room["dcChecks"] if line in prompt] and " DC 1" not in prompt  # the player reads what is written from it
        assert "says that all three smithies stand cold" not in prompt  # the hooks are written after the plot


def test_a_deed_in_a_place_without_a_way_and_a_missing_quest_are_named(tmp_path):
    from core.generators import quest_writer as w

    adv = _forge_adventure(tmp_path, rooms=lambda rooms: rooms.get("A03", {}).update(areaConnectivityId=[]))
    answer = _forge_answer()
    whole = w.joined(adv, [(["PP001", "SQ001"], list(answer.values())), (["PP002"], [])])  # nobody asked this call for PP002
    assert [quest["id"] for quest in whole["quests"]] == ["PP001", "SQ001"]
    assert w.faults(adv, whole) == [("PP002", "is missing"), ("PP001", 'deed "d3": no way leads from the start to B01')]
    assert w.faults(adv, whole, ["SQ001"]) == [("PP001", 'deed "d3": no way leads from the start to B01')]


@pytest.mark.parametrize("way", [True, False])
def test_a_thing_to_bring_lies_where_the_party_can_go(tmp_path, way):
    from core.generators import quest_writer as w

    def rooms(own):
        for row in own.values():
            row["connectivity"] = [to for to in row.get("connectivity") or [] if way or to != "A02"]

    adv, bring = _forge_adventure(tmp_path, rooms=rooms, ring=True), _forge_answer()["PP002"]
    bring["deeds"] = [_forge_deed("ring", "Give Bram Oke the ring", "A03", handedOver=["iron_ring"])]
    whole = w.joined(adv, [(["PP002"], [bring])])
    said = [text for ident, text in w.faults(adv, whole, ["PP002"]) if ident == "PP002" and "nobody can get" in text]
    assert said == ([] if way else ["deed \"d1\": nobody can get 'iron_ring': no way leads from the start to A02"])


@pytest.mark.parametrize("case", ["side", "nobody", "new", "same", "before", "later", "other way", "away"])
def test_a_thing_that_a_main_step_gives_away_is_found_by_the_main_story(tmp_path, case):
    """Three smithies: the last step gives a thing away. Only the main story has to be played to reach the end."""
    from core.generators import quest_writer as w

    adv, answer = _forge_adventure(tmp_path, ring=True), _forge_answer()
    take = _forge_deed("take", "Take the ring from Tolm's bench", "A02", found=["iron_ring"])
    give = _forge_deed("give", "Lay the ring on the old hearth", "B01", handedOver=["iron_ring"])
    if case == "side":
        answer["SQ001"]["deeds"].append(take)
    if case == "before":
        answer["PP001"]["deeds"].append(take)
    if case == "new":  # the side quest is over when the valve is found
        give["handedOver"] = ["brass_bellows_valve"]
        answer["SQ001"]["deeds"].pop()
    if case == "later":
        answer["PP001"]["deeds"].append(dict(give, label="Show the ring at the old smithy"))
        answer["PP002"]["deeds"].insert(0, take)
    elif case == "same":
        answer["PP001"]["deeds"] += [take, dict(give, label="Lay the ring in the oven", locationId="A03")]
    elif case == "other way":
        answer["PP001"]["deeds"].append(dict(give, label="Open the oven or pay the ring", locationId="A03", solved=["P1"]))
    else:
        answer["PP002"]["deeds"].insert(0, give)
    good = w.usable(adv, w.joined(adv, [(list(answer), list(answer.values()))]))
    if case == "away":
        adv.lies["iron_ring"] = ["Z09"]
    before, whole = str(good), w.with_needed_things(adv, good)
    assert str(good) == before
    if case in ("same", "before", "other way", "away"):
        assert whole == good
        return
    ident = "PP001" if case == "later" else "PP002"
    old, new = ({q["id"]: q for q in answer["quests"]} for answer in (good, whole))
    assert [key for key in new if new[key] != old[key]] == [ident]  # a side quest keeps its deed
    added = [deed for deed in new[ident]["deeds"] if deed["id"] not in [deed["id"] for deed in old[ident]["deeds"]]]
    key, name = ("brass_bellows_valve", "Brass bellows valve") if case == "new" else ("iron_ring", adv.items["iron_ring"])
    assert [(d["label"], d["locationId"], d["found"]) for d in added] == [("Find: " + name, "A02", [key])]
    order = [deed["label"] for deed in new[ident]["deeds"]]
    giver = next(deed for deed in new[ident]["deeds"] if deed.get("handedOver"))
    assert order.index(added[0]["label"]) + 1 == order.index(giver["label"]) and added[0]["id"] in giver["after"]
    assert w.with_needed_things(adv, whole) == whole


@pytest.mark.parametrize("hidden,added", [(None, True), ("door", False), ("way", False), ("other way", True), ("listed", True)])
def test_no_find_is_added_where_only_a_hidden_way_leads(tmp_path, hidden, added):
    """The ring lies in the north smithy, to which one way leads: behind a secret door, or on the author's list of hidden ways.
    An author's list has the last word, over a secret door too."""
    from core.generators import quest_writer as w

    def rooms(own):
        if hidden in ("door", "listed") and "A02" in own:
            own["A02"]["doors"] = [dict(name="Flue", type="secret")]

    adv, answer = _forge_adventure(tmp_path, ring=True, rooms=rooms), _forge_answer()
    ways = {"way": [dict([("from", "A01"), ("to", "A02")])], "other way": [dict([("from", "A02"), ("to", "A01")])], "listed": []}
    adv.declaration.update(dict(hiddenWays=ways[hidden]) if hidden in ways else {})
    answer["PP002"]["deeds"].insert(0, _forge_deed("give", "Lay the ring on the old hearth", "B01", handedOver=["iron_ring"]))
    good = w.usable(adv, w.joined(adv, [(list(answer), list(answer.values()))]))
    assert [quest["id"] for quest in good["quests"]] == ["PP001", "SQ001", "PP002"]  # the quests themselves stay as they are
    whole = w.with_needed_things(adv, good)
    assert ("Find: Iron ring" in str(whole)) == added and (whole == good) != added


@pytest.mark.parametrize("refused", [False, True])
def test_the_published_quests_find_what_the_main_story_needs(forge_writer, monkeypatch, refused):
    """As it is written: the last step wants the valve that only the side quest finds. Refused by the game, it is left out."""
    answer = _forge_answer()
    answer["PP002"]["deeds"].insert(0, _forge_deed("fit", "Fit the valve in the old smithy", "B01", handedOver=["brass_bellows_valve"]))
    answer["SQ001"]["deeds"].pop()
    forge_writer.plan(answer)
    refuse, asked = forge_writer.w._refused, []
    if refused:  # the game takes the quests, and not the added deed
        monkeypatch.setattr(forge_writer.w, "_refused", lambda folder, adv, module, whole, only: refuse(folder, adv, module, whole, only) or (
            ["no"] if asked.append(1) or "Find: " in str(whole) else []))
    folder, written = forge_writer.publish()
    first, last = _forge_read(folder, "module_plot.json")["plotPoints"]
    assert written == ["PP001", "SQ001", "PP002"]
    if refused:
        assert asked and [part["id"] for part in last["parts"]] == ["d1", "d2"]
        return
    assert last["parts"][:2] == [
        dict(id="d3", label="Find: Brass bellows valve", locationId="A02", done=dict(found=["brass_bellows_valve"])),
        dict(id="d1", label="Fit the valve in the old smithy", locationId="B01", after=["d3"],
             done=dict(handedOver=[dict(itemKey="brass_bellows_valve", locationId="B01")]))]
    assert first["sideQuests"][0]["parts"][0]["done"] == dict(found=["brass_bellows_valve"])  # taking it does both


def test_what_a_check_needs_can_be_had_by_then(tmp_path):
    """It lies where the party can go, it is not taken only later, and nobody has it given away before. Else, when no repair
    is left, the check needs nothing, and the quest stays."""
    from core.generators import quest_writer as w

    adv = _forge_adventure(tmp_path, ring=True)

    def judged(change):
        answer = _forge_answer()
        change({deed["id"]: deed for quest in answer.values() for deed in quest["deeds"]}, answer)
        whole = w.joined(adv, [(list(answer), list(answer.values()))])
        good = w.usable(adv, whole)["quests"]
        assert [quest["id"] for quest in good] == ["PP001", "SQ001", "PP002"]
        return w.faults(adv, whole), [deed["needs"] for quest in good for deed in quest["deeds"] if deed["needs"]]

    def fit(at, find=(), bring=("find",)):
        def change(deeds, answer):
            answer["SQ001"]["deeds"].insert(at, _forge_deed("fit", "Fit the valve in the bellows", "A03", needs=["Bellows Valve!"],
                                                            newCheck=dict(stat="skill:arcana", dc=10, does="Fit the valve.")))
            deeds["find"]["after"], deeds["bring"]["after"] = list(find), list(bring)
        return change

    def ring(giver, user):
        def change(deeds, answer):
            answer[giver]["deeds"].append(_forge_deed("ring", "Leave the iron ring here", "B01", handedOver=["iron_ring"]))
            answer[user]["deeds"].append(_forge_deed("work", "Turn the hearth's old lock", "B01", needs=["iron_ring"],
                                                     newCheck=dict(stat="skill:investigation", dc=10, does="Turn the lock.")))
        return change

    assert judged(lambda deeds, _: deeds["south"].update(needs=["iron_ring", "iron_ring"])) == ([], [["iron_ring"]])
    assert judged(lambda deeds, _: deeds["hound"].update(needs=["iron_ring"])) == ([], [])  # it has no check
    gone = "may have given it away by then; name another thing, or none"
    for change, said in (
            (lambda deeds, _: deeds["south"].update(needs=["moon"]),
             ("PP001", "deed \"d2\": nobody can get 'moon': it lies nowhere, and no deed adds it as newThing")),
            (lambda deeds, _: deeds["south"].update(needs=["brass_bellows_valve"]),
             ("PP001", "deed \"d2\": it needs 'brass_bellows_valve', and the deed \"Bring the valve to Bram Oke\" of SQ001 " + gone)),
            (fit(1), ("SQ001", "deed \"d2\": it needs 'brass_bellows_valve', and the deed \"Bring the valve to Bram Oke\" of SQ001 may "
                      "have given it away by then; let that deed stand behind this one and name this one in its after")),
            (fit(0, find=["fit"]),
             ("SQ001", "deed \"d1\": it needs 'brass_bellows_valve', and the deed that takes it comes after it")),
            (ring("PP001", "PP002"), ("PP002", "deed \"d2\": it needs 'iron_ring', and the deed \"Leave the iron ring here\" of PP001 " + gone))):
        assert judged(change) == ([said], [])
    assert judged(fit(1, bring=["find", "fit"])) == ([], [["brass_bellows_valve"]])
    assert judged(ring("PP002", "PP001")) == ([], [["iron_ring"]])  # the later step is not open yet


@pytest.mark.parametrize("gated", [False, True, "indirect"])
def test_a_possible_early_gift_only_warns_the_author(tmp_path, gated):
    from core.generators import quest_writer as w

    answer = _forge_answer()

    def gates(points):
        points[0]["nextPoints"] = []
        if gated:
            points[1]["prerequisites"] = ["PP001"]
        if gated == "indirect":
            points[1]["prerequisites"] = ["PP003"]
            points.insert(1, dict(points[0], id="PP003", sideQuests=[], prerequisites=["PP001"]))
            answer["PP003"] = _forge_quest("PP003", _forge_deed("door", "Open the oven door", "A03", solved=["P1"]))

    adv = _forge_adventure(tmp_path, ring=True, plot=gates)
    answer["PP001"]["deeds"][1]["needs"] = ["iron_ring"]
    answer["PP002"]["deeds"].append(_forge_deed("ring", "Leave the iron ring here", "B01", handedOver=["iron_ring"]))
    calls = []

    def ask(turn, jobs):
        calls.append(turn)
        return [[answer[key] for key in ids] for ids, _, _ in jobs]

    result = w.ask_for_deeds(adv, ask)
    assert calls == [0]  # as on the release, even for the risky parallel order
    assert [d["needs"] for q in result["quests"] for d in q["deeds"] if d["needs"]] == [["iron_ring"]]
    assert list(w._item_order(adv, "Three_Cold_Forges", result, [])) == ([] if gated else [
        dict(code="itemOrder", stage="published", itemKey="iron_ring", needsAt="PP001", givenAt="PP002")])


@pytest.mark.parametrize("error", [RuntimeError, RecursionError, MemoryError])
def test_a_failed_item_check_is_not_a_clean_report(forge_writer, monkeypatch, error):
    def fail(*args):
        yield {"code": "partial"}
        raise error("private detail")

    it = forge_writer
    assert it.plan(_forge_answer())
    monkeypatch.setattr(it.w, "_item_order", fail)
    folder, written = it.publish()
    assert written == ["PP001", "SQ001", "PP002"] and len(it.sent) == 1
    assert _forge_read(folder, "validation_report.json")["itemOrderAdvisories"] == [
        {"code": "detectorFailed", "detector": "_item_order"}]


def test_three_smithies_are_lit_with_the_coke_that_lies_in_one_of_them(forge_writer):
    from core.validation.validate_module_files import ModuleValidator
    from utils import quest_parts

    answer = _forge_answer()
    coke = dict(itemKey="coke", name="Pan of glowing coke", description="A pan of coke that never cools.", lies="It stands on the anvil.", loot=None)
    for deed in answer["PP001"]["deeds"]:
        deed.update(needs=["coke"], after=["coke"])
    answer["PP001"]["deeds"].insert(0, _forge_deed("coke", "Take the pan of glowing coke", "A02", newThing=coke))
    forge_writer.plan(answer)
    folder, written = forge_writer.publish()
    assert written == ["PP001", "SQ001", "PP002"]
    taking, *lighting = _forge_read(folder, "module_plot.json")["plotPoints"][0]["parts"]
    assert taking["done"] == dict(found=["coke"]) and len(lighting) == 3
    assert [quest_parts.things(row) for part in lighting for row in part["done"]["checks"]] == [["coke"]] * 3
    validator = ModuleValidator(folder, Path(__file__).resolve().parents[1] / "schemas")
    validator.validate_typed_facts()
    assert validator.results["typed_facts"]["errors"] == []


def test_one_thing_marks_one_deed_and_the_main_step_has_the_first_right(tmp_path):
    from core.generators import quest_writer as w

    adv, answer = _forge_adventure(tmp_path, ring=True), _forge_answer()
    ring = _forge_deed("ring", "Take the iron ring", "A02", found=["iron_ring"])
    answer["PP001"]["deeds"] += [dict(ring)]
    answer["SQ001"]["deeds"] += [dict(ring, id="mine", label="Pocket the iron ring")]
    answer["SQ001"]["deeds"] += [dict(ring, id="door", label="Open the oven door", locationId="A03", found=[], solved=["P1"])]
    whole = w.joined(adv, [(list(answer), list(answer.values()))])
    assert w.faults(adv, whole) == [("SQ001", 'deed "d3": the thing iron_ring marks already the deed "Take the iron ring" of PP001; give this deed a way of its own')]
    kept = {quest["id"]: [deed["label"] for deed in quest["deeds"]] for quest in w.usable(adv, whole)["quests"]}
    assert kept["SQ001"] == ["Find the brass valve", "Bring the valve to Bram Oke", "Open the oven door"]  # without the deed that is not its own


def test_one_loot_line_is_one_thing_whatever_two_quests_call_it(tmp_path):
    """The valve was found in the first step; the last one wants it found again under another name, and given away."""
    from core.generators import quest_writer as w

    adv, answer = _forge_adventure(tmp_path), _forge_answer()
    valve = dict(itemKey="valve", name="Valve", description="A valve.", lies="On the bench.", loot=1)
    answer["PP001"]["deeds"].append(_forge_deed("valve", "Find the lost valve", "A02", newThing=dict(valve)))
    answer["PP002"]["deeds"] = [
        _forge_deed("again", "Recover the valve intact", "A02", newThing=dict(valve, itemKey="old_valve")),
        _forge_deed("give", "Fit the valve in the old smithy", "B01", after=["again"], handedOver=["old_valve"]),
        *answer["PP002"]["deeds"]]
    answer.pop("SQ001")
    whole = w.joined(adv, [(list(answer), list(answer.values()))])
    again, give, _ = whole["quests"][1]["deeds"]
    assert again["newThing"]["itemKey"] == "valve" and give["handedOver"] == ["valve"]
    first, last = w.usable(adv, whole)["quests"]
    assert [deed["label"] for deed in last["deeds"]] == ["Fit the valve in the old smithy", "Get past the slag hound"]
    assert last["deeds"][0]["handedOver"] == ["valve"] and last["deeds"][0]["after"] == [] and first["deeds"][-1]["newThing"]["loot"] == 1
    assert w.without_end(adv, whole) is None  # no further call for the last step
    # Another line is another thing, and so is one that has no line at all.
    answer["PP002"]["deeds"][0]["newThing"]["loot"] = 0
    keys = lambda whole: [thing["itemKey"] for deed in w._deeds(whole) if (thing := deed.get("newThing"))]  # noqa: E731
    assert keys(w.joined(adv, [(list(answer), list(answer.values()))])) == ["valve", "old_valve"]
    for loot in (None, 7, -1):
        answer["PP001"]["deeds"][-1]["newThing"]["loot"] = answer["PP002"]["deeds"][0]["newThing"]["loot"] = loot
        assert keys(w.joined(adv, [(list(answer), list(answer.values()))])) == ["valve", "old_valve"]


def test_a_deed_whose_way_was_forgotten_is_done_by_a_search(forge_writer):
    """The repair is asked for it first. Then the game gives it a check, in the deed's own words, that no other deed has."""
    answer, w = _forge_answer(), forge_writer.w
    for deed in answer["PP001"]["deeds"]:
        deed.update(checks=[], newCheck=None)
    answer["PP001"]["deeds"][1]["locationId"] = "A02"  # two in one place
    plan = forge_writer.plan(answer, {})
    assert "has no way in which the game can see it done" in forge_writer.sent[1][0][1] and len(forge_writer.sent) == 2
    checks = {deed["label"]: deed["newCheck"] for quest in plan["quests"] if quest["id"] == "PP001" for deed in quest["deeds"]}
    assert checks == {
        "Clear the north smithy's flue": dict(stat="skill:investigation", dc=12, does="Clear the north smithy's flue."),
        "Sew up the south smithy's bellows": dict(stat="skill:investigation", dc=11, does="Sew up the south smithy's bellows."),
        "Free the old smithy's hearth": dict(stat="skill:investigation", dc=12, does="Free the old smithy's hearth.")}
    folder, written = forge_writer.publish()
    assert written == ["PP001", "SQ001", "PP002"]
    north = _forge_read(folder, "areas/R001.json")["locations"][1]
    assert north["dcChecks"][1:] == ["Intelligence (Investigation) DC 12: Clear the north smithy's flue.",
                                     "Intelligence (Investigation) DC 11: Sew up the south smithy's bellows."]
    assert w.usable(_forge_adventure(forge_writer.root), plan)["quests"] == plan["quests"]  # it is done once


def test_the_end_of_a_friend_is_no_way_beside_another(tmp_path):
    """A flue is not cleared because its smith is dead. Seeing a friend off stays a deed, alone or where T037 typed it."""
    from core.generators import quest_writer as w

    def left(number, typed=None, **deed):
        plot = lambda points: (points[0].update(completion=typed), points[1].pop("completion"))
        adv, answer = _forge_adventure(tmp_path / str(number), plot=plot), _forge_answer()
        answer["PP001"]["deeds"][0].update(deed)
        answer["PP002"]["deeds"][0]["newCheck"] = dict(stat="skill:stealth", dc=12, does="Slip past the hound.")
        good = w.usable(adv, w.joined(adv, [(list(answer), list(answer.values()))]))["quests"]
        assert [quest["id"] for quest in good] == ["PP001", "SQ001", "PP002"]
        assert good[2]["deeds"][0]["gone"] == ["B01/slag_hound"]  # a foe's end is one, beside a check too
        return good[0]["deeds"][0]["checks"], good[0]["deeds"][0]["gone"]

    check, smith = ["A02/skill:athletics/12"], ["A02/tolm_ash"]
    assert left(1, checks=check, gone=smith) == (check, [])
    assert left(2, checks=[], gone=smith) == ([], smith)
    typed = dict(version=1, impact="He is safe.", resolved=[dict(locationId="A02", occupant="tolm_ash")])
    assert left(3, typed, checks=check, gone=smith) == (check, smith)


def test_two_quests_end_with_the_same_one_only_when_the_story_says_so(tmp_path):
    from core.generators import quest_writer as w
    from utils import quest_parts

    hound = dict(version=1, impact="Gone.", resolved=[dict(locationId="B01", occupant="slag_hound")])

    def found(plot):
        adv, answer = _forge_adventure(tmp_path / str(len(list(tmp_path.iterdir()))), plot=plot), _forge_answer()
        answer["SQ001"] = _forge_quest("SQ001", _forge_deed("hound", "See the hound gone", "B01", gone=["B01/slag_hound"]))
        whole = w.joined(adv, [(list(answer), list(answer.values()))])
        written = w._write_plot(dict(adv.plot), whole)
        engine = [text for text in quest_parts.faults(written, adv.rooms, lambda room: {"slag_hound"}, set(), set()) if "only once" in text]
        return [ident for ident, text in w.faults(adv, whole) if "marks already" in text], len(engine)

    assert found(lambda points: None) == (["SQ001"], 1)
    assert found(lambda points: points[0]["sideQuests"][0].update(completion=hound)) == ([], 0)  # T037 typed it for both
    # Never two steps of the main story: the later one would be over before it has begun.
    adv = _forge_adventure(tmp_path / "steps", plot=lambda points: points[0].update(completion=hound))
    answer = _forge_answer()
    answer["PP001"] = _forge_quest("PP001", _forge_deed("hound", "See the hound gone", "B01", gone=["B01/slag_hound"]))
    whole = w.joined(adv, [(list(answer), list(answer.values()))])
    assert [ident for ident, text in w.faults(adv, whole) if "marks already" in text] == ["PP001"]
    assert any("only once" in text for text in quest_parts.faults(w._write_plot(adv.plot, whole), adv.rooms, lambda room: {"slag_hound"}, set(), set()))


def test_the_calls_keep_a_step_with_its_side_quests(tmp_path):
    from core.generators import quest_writer as w

    def many(points):
        side = points[0]["sideQuests"][0]
        points[0]["sideQuests"] = [dict(side, id="SQ00%d" % n) for n in range(1, 5)]
        points.insert(1, dict(points[1], id="PP009", sideQuests=[dict(side, id="SQ01%d" % n) for n in range(4)]))

    adv = _forge_adventure(tmp_path, plot=many)
    ids = [quest["id"] for quest, _ in adv.quests]
    assert w.portions(adv, ids) == [["PP001", "SQ001", "SQ002", "SQ003", "SQ004"], ["PP009", "SQ010", "SQ011", "SQ012", "SQ013", "PP002"]]
    assert w.portions(adv, {"SQ002", "PP002"}) == [["SQ002", "PP002"]] and w.portions(adv, set()) == []


def test_an_answer_of_another_form_is_no_answer(tmp_path):
    """A local model need not keep to the form that it is given."""
    from core.generators import quest_writer as w

    adv = _forge_adventure(tmp_path)
    form, good = w.answer_schema(adv, ["PP001", "SQ001"]), _forge_answer()
    assert w.read_answer(form, dict(quests=[good["PP001"]])) == [good["PP001"]]
    short = dict(id="PP001", mood="grim", doneWhen="Done when it burns.", deeds=[dict(id="a", label="Clear the flue", locationId="A02", checks=["A02/skill:athletics/12"], after=None)])
    assert w.read_answer(form, dict(quests=[short])) == [dict(_forge_quest("PP001", _forge_deed("a", "Clear the flue", "A02", checks=["A02/skill:athletics/12"])), doneWhen="Done when it burns.")]
    dcs = good["PP001"]["deeds"][1]["newCheck"]
    dcs["dc"] = 12.0
    dcs["does"] = "Sew up the bellows \u2014 they hold."
    wrong = dict(good["SQ001"], deeds="none")
    assert w.read_answer(form, dict(quests=[dict(short, deeds=[dict(id="a", label="No place")]), dict(short, id="PP002")])) == []
    read = w.read_answer(form, dict(quests=[good["PP001"], wrong, "x", good["PP002"]]))
    assert [quest["id"] for quest in read] == ["PP001"] and repr(read[0]["deeds"][1]["newCheck"]["dc"]) == "12"
    assert read[0]["deeds"][1]["newCheck"]["does"].isascii()
    assert all(w.read_answer(form, answer) == [] for answer in (None, [], "x", {}, dict(quests=None), dict(quests={})))


def test_whoever_ends_a_quest_is_not_marked_as_bound_to_their_post(forge_writer):
    """`gone` is also done when they join the party: a mark that forbids it would close that way."""
    from core.generators.module_generator import CreatorCasting

    answer = _forge_answer()
    answer["SQ001"] = _forge_quest("SQ001", _forge_deed("tolm", "Get Tolm Ash out of the way", "A02", gone=["A02/tolm_ash"]))
    assert forge_writer.plan(answer)

    def omitted():
        casting = CreatorCasting()
        casting.selected, rows = ["one"], _FORGE_ROOMS["R001"][1][1]["npcs"]
        casting.positions = dict(one=("R001", "A02", 1, 0, rows))
        casting._variant(forge_writer.folder, "Three_Cold_Forges", _forge_read(forge_writer.folder, "module_declaration.json"), [])
        return casting.omitted["quest_completion"]

    import json
    (forge_writer.folder / "module_declaration.json").write_text(json.dumps(forge_writer.builder.declared_facts(forge_writer.folder)))
    assert omitted() == 0
    assert forge_writer.publish()[1] == ["PP001", "SQ001", "PP002"] and omitted() == 1


@pytest.mark.parametrize("case", ["alias", "alias handover", "blank", "distinct"])
def test_maker_placement_keeps_the_writers_binding_before_a_repair(forge_writer, monkeypatch, case):
    from utils import build_inputs

    monkeypatch.setattr(build_inputs, "build_story_first", lambda: False)
    slot = dict(row=dict(locationId="A02", itemKey="bent_poker", quantity=1, lootTableIndex=0),
                locationIndex=1, fallback="a bent poker", discovery={"private": True},
                authoredText={k: _FORGE_ROOMS["R001"][1][1][k] for k in ("description", "dmInstructions")})
    item = dict(itemKey="bent_poker", name="Bent poker", description="A poker.", kind="miscellaneous",
                magical=False, consumable=False, equipment=None, heal=None)
    forge_writer.builder._location_declarations = {
        "R001": [dict(kind="typedLoot", definitions=[item], placements=[slot])]}
    first, second = _forge_answer(), _forge_answer()
    first["PP001"]["deeds"][0]["locationId"] = "A01"
    alias = "" if case == "blank" else "Bent Poker!"
    thing = dict(itemKey=alias, name="Other" if case == "distinct" else "Bent poker",
                 description="A poker.", lies="On the rack.", loot=None)
    first["PP001"]["deeds"][1] = _forge_deed("south", "Take the poker", "A02", newThing=thing)
    if case == "alias handover":
        first["PP001"]["deeds"][2]["handedOver"] = [alias]
    answer = forge_writer.plan(first, second)
    assert len(forge_writer.sent) == 2 and len(answer["quests"]) == 3
    assert ("discovery" in slot) == (case == "distinct")
    assert slot["row"]["itemKey"] == "bent_poker"


@pytest.mark.parametrize("story_first", [False, True])
@pytest.mark.parametrize("placement", ["old", "hidden", "door only", "check added"])
def test_the_creator_publishes_an_adventure_whose_quests_the_engine_can_end(tmp_path, monkeypatch, story_first, placement):
    """From the creator's own entry point to the published folder, both kinds of build. The second adventure finds its ids taken."""
    import json
    import shutil

    from core.generators import module_builder, module_declaration, module_stitcher
    from core.generators.module_generator import CreatorCasting
    from core.managers import search_here
    from utils import build_inputs, quest_parts

    monkeypatch.chdir(tmp_path)
    shutil.copytree(Path(__file__).resolve().parents[1] / "schemas", tmp_path / "schemas")
    (tmp_path / "modules").mkdir()
    (tmp_path / "modules/world_registry.json").write_text(json.dumps(dict(modules={}, areas={})))
    events, asked, held = [], [], []

    def build(self, *_):
        out = Path(self.config.output_directory)
        out.rmdir()
        _forge_files(out)
        room = _FORGE_ROOMS["R001"][1][1]
        text = dict(description=room["description"], dmInstructions=room["dmInstructions"])
        # The build holds this thing back until the adventure is published; the quests can name it all the same.
        poker = dict(itemKey="bent_poker", name="Bent poker", description="A poker.", kind="miscellaneous", magical=False, consumable=False, equipment=None, heal=None)
        self._location_declarations = dict(R001=[dict(kind="typedLoot", definitions=[poker], placements=[dict(
            row=dict(locationId="A02", itemKey="bent_poker", quantity=1, lootTableIndex=0), locationIndex=1, fallback="a bent poker", authoredText=text)])])
        if placement != "old":
            from core.generators.module_generator import capture_location_declarations

            for path in (out / "areas").glob("R001*.json"):
                area = json.loads(path.read_bytes())
                area["locations"][2].update(lootTable=["Iron shovel"], features=[
                    dict(name="Bench", description="A loose board conceals a shovel.")])
                area["locations"][0]["doors"] = [dict(locked=True, keyname="Iron shovel")]
                path.write_text(json.dumps(area))
            spare = dict(poker, itemKey="iron_shovel", name="Iron shovel", description="A shovel.")
            slot = dict(locationId="A03", itemKey="iron_shovel", quantity=1, lootTableIndex=0,
                        placement=dict(shown="hidden", holderRef=0, beforeRemoval="nothing"))
            batch = dict(itemDefinitions=[spare, poker], lootPlacements=[
                self._location_declarations["R001"][0]["placements"][0]["row"], slot])
            # Also pass an old opt-in packet to story-first, as if a checkpoint supplied it.
            self._location_declarations["R001"] = capture_location_declarations(
                "R001", area["locations"], batch, allow_placement=True,
            )
        self.party_start_source, self.module_data = "entry", dict(moduleName=self.config.module_name, mainPlot={})

    def side_by_side(task, name, jobs, parent=None, on_beat=None):
        from utils.module_refresh_lock import module_refresh_lock_owned

        held.append(module_refresh_lock_owned())
        asked.append(jobs[0])
        answer = _forge_answer()
        if placement == "door only":
            answer["PP001"]["deeds"][1] = _forge_deed("south", "Reach the south smithy", "A03", beingThere=True)
        if placement == "hidden":
            answer["PP001"]["deeds"][1] = _forge_deed("south", "Find the shovel", "A03", found=["iron_shovel"])
        answer["SQ001"]["deeds"].append(_forge_deed("poker", "Take the bent poker", "A02", found=["bent_poker"]))
        answer["SQ001"]["deeds"][0]["newThing"]["loot"] = 0  # the poker's line is gone by then
        on_beat(1, 1)
        return [dict(quests=list(answer.values()))]

    monkeypatch.setattr(module_builder.ModuleBuilder, "build_module", build)
    monkeypatch.setattr(module_builder.ModuleBuilder, "_build_story_first_module", build)
    monkeypatch.setattr(build_inputs, "build_story_first", lambda: story_first)
    monkeypatch.setattr(CreatorCasting, "choose", lambda self, *a, **k: None)
    monkeypatch.setattr(module_declaration, "type_routes", lambda *a, **k: None)
    monkeypatch.setattr(module_declaration, "side_by_side", side_by_side)
    monkeypatch.setattr(module_stitcher.ModuleStitcher, "_ai_validate_content_safety",
                        lambda self, data: module_stitcher.ModuleSafetyResult(module_stitcher.ModuleSafetyStatus.SAFE, "fine"))
    made = []
    for name in ("First Forges", "Second Forges"):
        done, final = module_builder.ai_driven_module_creation(
            dict(narrative="Cold smithies.", module_name=name, num_areas=2, locations_per_area=3, level_range=dict(min=1, max=2), adventure_type="mixed", plot_themes="fire"),
            policy="toolkit", prepare_candidate=module_stitcher.ModuleStitcher().build_publication_registry_bytes,
            progress_callback=lambda event: events.append((event["stage"], event["percentage"], event["stage_name"])))
        made.append(tmp_path / "modules" / final)
        assert done
    assert held == [False, False]  # one round each, and a Save or a departure need not wait for it
    assert '"things": [{"itemKey": "bent_poker", "name": "Bent poker"}]' in asked[0][1] and '"loot": ["0: a brass bellows valve", "1: 3 sp"]' in asked[0][1]
    steps = events[:len(events) // 2]
    assert [step for step in steps if step[0] == 7] == [(7, 77, "Finalizing"), (7, 78, "Writing what each quest asks for"), (7, 79, "Writing what each quest asks for")]
    places = []
    for folder in made:
        plot = _forge_read(folder, "module_plot.json")
        parts = quest_parts.declared(plot)
        assert {entry: len(own) for entry, own in parts.items()} == dict(PP001=3, SQ001=3, PP002=1)
        assert all(quest_parts.ways(part) for own in parts.values() for part in own.values())
        rooms = {room["locationId"]: room for path in sorted((folder / "areas").glob("*_BU.json")) for room in json.loads(path.read_text())["locations"]}
        named = [part["locationId"] for own in parts.values() for part in own.values()]
        assert set(named) <= set(rooms) and named[0] == named[3]
        side = plot["plotPoints"][0]["sideQuests"][0]
        assert side["involvedLocations"] == [named[0], named[1]] == list(dict.fromkeys(part["locationId"] for part in side["parts"]))
        room = rooms[named[0]]
        assert sorted(row["itemKey"] for row in room["lootItems"]) == ["bent_poker", "brass_bellows_valve"] and room["lootTable"] == ["3 sp"]
        assert len(_forge_read(folder, "module_items.json")["items"]) == (2 if placement == "old" else 3)
        assert all("beforeRemoval" not in job[1] and "holderRef" not in job[1] for job in asked)
        found = search_here.declared(folder.name)
        if placement in ("door only", "hidden") and not story_first:
            assert list(found) == [named[1]] and found[named[1]]["name"] == "Iron shovel"
        else:
            assert not found and "searchFinds" not in _forge_read(folder, "module_declaration.json")
        if placement == "hidden":
            assert any(quest_parts.ways(part).get("found") == ["iron_shovel"] for part in parts["PP001"].values())
        if placement == "check added":
            assert rooms[named[1]]["dcChecks"]
        places.append(set(rooms))
    assert places[0] == {"A01", "A02", "A03", "B01"} and not places[0] & places[1]
    assert sorted(path.name for path in (tmp_path / "modules").iterdir() if path.is_dir() and path.name != "logs") == ["First_Forges", "Second_Forges"]


@pytest.fixture
def forge_makers(tmp_path, monkeypatch):
    """A creator whose adventure is always the three smithies, with the real publication. ``.check``: what T033 brings,
    below the game's own tries ("gone", "cut" or its text); ``.asked``: how often it was sent; ``.make(name, checked)``."""
    import json
    import shutil
    from types import SimpleNamespace

    import httpx
    import openai

    from core.ai import api_client
    from core.generators import module_builder, module_declaration, module_stitcher
    from core.generators.module_generator import CreatorCasting
    from utils import build_inputs
    from utils.capture import multi_model_capture

    monkeypatch.setenv("NEQ_MULTI_MODEL_CAPTURE", "0")  # the real sender is used; what this stand-in answers is no record
    monkeypatch.chdir(tmp_path)
    shutil.copytree(Path(__file__).resolve().parents[1] / "schemas", tmp_path / "schemas")
    (tmp_path / "modules").mkdir()
    (tmp_path / "modules/world_registry.json").write_text(json.dumps(dict(modules={}, areas={})))
    makers = SimpleNamespace(check="gone", asked=0, folder=tmp_path / "modules")

    def build(self, *_):
        Path(self.config.output_directory).rmdir()
        _forge_files(Path(self.config.output_directory))
        self.party_start_source, self.module_data = "entry", dict(moduleName=self.config.module_name, mainPlot={})

    def line(messages, model, **_):
        assert "content safety reviewer" in messages[0]["content"]
        makers.asked += 1
        if makers.check in ("gone", "cut"):
            why = (openai.APIConnectionError(request=httpx.Request("POST", "http://nobody")) if makers.check == "gone"
                   else api_client.TryWallReached(180))
            raise api_client.ProviderCallError("openai", model, original_error=why)
        return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=makers.check))])

    def make(name="Three Forges", checked=True, **more):
        details = {}
        done, final = module_builder.ai_driven_module_creation(
            dict(narrative="Cold smithies.", module_name=name, num_areas=2, locations_per_area=3, level_range=dict(min=1, max=2), adventure_type="mixed", plot_themes="fire"),
            policy="toolkit", result_details=details, **more,
            **(dict(prepare_candidate=module_stitcher.ModuleStitcher().build_publication_registry_bytes) if checked else {}))
        assert done
        return final, details

    def start():
        """The start of the game looks for adventures that are not joined yet: (joined, {the others: why})."""
        stitcher = module_stitcher.ModuleStitcher()
        joined = stitcher.scan_and_integrate_new_modules()
        return joined, {row["module"]: row["cause"] for row in stitcher.not_joined}

    makers.make, makers.start = make, start
    monkeypatch.setattr(module_builder, "parse_narrative_to_module_params", lambda *a, **k: dict(
        module_name="Three_Forges", num_areas=2, locations_per_area=3, level_range=dict(min=1, max=2), adventure_type="mixed", plot_themes="fire"))
    makers.joined = lambda name: module_stitcher.ModuleStitcher.is_joined_registry_module(_forge_read(makers.folder, "world_registry.json"), name)
    monkeypatch.setattr(module_builder.ModuleBuilder, "build_module", build)
    monkeypatch.setattr(module_builder.ModuleBuilder, "_build_story_first_module", build)
    monkeypatch.setattr(build_inputs, "build_story_first", lambda: False)
    monkeypatch.setattr(build_inputs, "build_provider", lambda: "openai")
    monkeypatch.setattr(CreatorCasting, "choose", lambda self, *a, **k: None)
    monkeypatch.setattr(module_declaration, "type_routes", lambda *a, **k: None)
    monkeypatch.setattr(module_declaration, "type_joining_module", lambda *a, **k: None)
    monkeypatch.setattr(module_declaration, "side_by_side", lambda task, name, jobs, **_: [None for _ in jobs])
    monkeypatch.setattr(api_client, "create_completion", line)
    monkeypatch.setattr(multi_model_capture, "_route_p_wait", lambda *_: None)
    return makers


_NOT_YET = "The way to %s isn\u2019t open yet. We\u2019ll try again next time you start."


@pytest.mark.parametrize("story_first", [False, True])
@pytest.mark.parametrize("check, tries", [("gone", 3), ("cut", 1), ("I cannot say.", 1)])
def test_a_check_without_an_answer_keeps_the_adventure_and_its_way_shut(forge_makers, monkeypatch, check, tries, story_first):
    from core.ai.atlas_builder import format_installed_module_references
    from utils import build_inputs

    monkeypatch.setattr(build_inputs, "build_story_first", lambda: story_first)
    forge_makers.check = check
    name, details = forge_makers.make()
    assert forge_makers.asked == tries and details["notOpenYet"] == _NOT_YET % "Three Forges"
    assert _forge_read(forge_makers.folder / name, "module_declaration.json") and _forge_read(forge_makers.folder / name, "module_plot.json")["plotPoints"]
    # Nothing offers it before the next start has asked.
    assert not forge_makers.joined(name) and name not in format_installed_module_references("Elsewhere")
    assert forge_makers.start() == ([], {name: "check_unavailable"}) and not forge_makers.joined(name)
    forge_makers.check = '{"safe": false, "reason": "No."}'
    assert forge_makers.start() == ([], {name: "check_refused"}) and not forge_makers.joined(name)
    forge_makers.check = '{"safe": true, "reason": ""}'
    assert forge_makers.start() == ([name], {}) and forge_makers.joined(name) and name in format_installed_module_references("Elsewhere")


def test_an_answered_check_decides_as_before(forge_makers):
    from core.generators.module_builder import ModuleCreationFailedError

    forge_makers.check = '{"safe": true, "reason": ""}'
    name, details = forge_makers.make()
    assert forge_makers.joined(name) and "notOpenYet" not in details and forge_makers.asked == 1
    forge_makers.check = '{"safe": false, "reason": "No."}'
    with pytest.raises(ModuleCreationFailedError):
        forge_makers.make("Dark Forges")
    assert not (forge_makers.folder / "Dark_Forges").exists()


def test_the_same_wish_again_leaves_the_waiting_adventure_as_it_is(forge_makers):
    first, _ = forge_makers.make()
    before = {path: path.read_bytes() for path in (forge_makers.folder / first).rglob("*") if path.is_file()}
    second, _ = forge_makers.make()
    assert (first, second) == ("Three_Forges", "Three_Forges_v2") and len(before) > 5
    assert before == {path: path.read_bytes() for path in (forge_makers.folder / first).rglob("*") if path.is_file()}
    forge_makers.check = '{"safe": true, "reason": ""}'
    third, _ = forge_makers.make()
    assert third == "Three_Forges_v3" and forge_makers.joined(third) and not forge_makers.joined(first)
    assert forge_makers.start() == ([first, second], {})
    assert [path.name for path in before if not path.exists()] == [".check-pending"]
    assert all(path.read_bytes() == text for path, text in before.items() if path.exists())


@pytest.fixture
def forge_wish(forge_makers, monkeypatch):
    """wish(): a new adventure wished for in play; (its id, the history the storyteller reads, what the player was shown)."""
    import main
    from core.ai import action_handler, history_markers
    from utils import build_job
    from web import shared_state

    shown, history = [], [dict(role="user", content="We look for the smithies.")]
    monkeypatch.setattr(shared_state, "has_player_output_sink", lambda: True)
    monkeypatch.setattr(shared_state, "emit_player_output", lambda message: shown.append((message["type"], message["content"])) or True)
    monkeypatch.setattr(main, "_strictly_persist_conversation_history", lambda history: None)
    monkeypatch.setattr(main, "_welcome_lifecycle", None)
    monkeypatch.setattr(main, "_pending_library_notices", [])
    monkeypatch.setattr(main, "_refused_adventures", set())
    monkeypatch.setattr(main, "_start_announcement", lambda record, live: shown.append(("announced", record.module_name)))

    forge_makers.check = "cut"
    def wish():
        answer = action_handler.process_action(
            dict(action="createNewModule", parameters=dict(narrative="Three cold smithies wait for somebody who lights them again.")), {}, {}, history)
        assert answer["status"] == "build_started", answer
        history.append({"role": "user", "content": main.BUILD_PREPARING_NOTE, "message_id": "module-build-preparing-" + answer["build_id"],
                        history_markers.MARKER_FIELD: history_markers.MODULE_BUILD})
        assert build_job.wait_for_job(120)
        main.service_build_due(history)
        main.close_open_build_notes(history)
        return answer["build_id"], history, shown

    build_job.drop_due()
    yield wish
    build_job.drop_due()


def _build_notes(history, build):
    from core.ai import history_markers

    return [note[1] for note in map(history_markers.build_marker, history) if note and note[0] == build]


def test_an_adventure_wished_for_in_play_waits_for_its_check_and_is_told_open_later(forge_makers, forge_wish):
    import main
    from utils import build_record

    build, history, shown = forge_wish()
    # The player reads the one line; nobody is told that the place can be reached.
    assert shown == [("system", _NOT_YET % "Three Forges")] and history[-1]["content"] == _NOT_YET % "Three Forges"
    assert _build_notes(history, build) == ["started", "waiting"] and build_record.read_record() is None
    main.close_open_build_notes(history)
    assert forge_makers.start() == ([], {"Three_Forges": "check_unavailable"})
    main.close_open_build_notes(history)
    assert len(history) == 3 and len(shown) == 1
    forge_makers.check = '{"safe": true, "reason": ""}'
    forge_makers.start()
    main.close_open_build_notes(history)
    main.close_open_build_notes(history)
    assert history[-1]["content"] == main.BUILD_READY_NOTE % "Three_Forges" and _build_notes(history, build) == ["started", "waiting", "ready"]
    assert shown[1:] == [("system", main._module_joined_line(dict(module="Three_Forges")))]


def test_an_adventure_the_later_check_refuses_is_never_told_open(forge_makers, forge_wish):
    import main

    build, history, shown = forge_wish()
    forge_makers.check = '{"safe": false, "reason": "No."}'
    _, others = forge_makers.start()
    refusals = [dict(module=module, cause=cause) for module, cause in others.items()]
    main._note_refused_adventures(refusals)
    main._show_module_refusals(refusals)
    main.close_open_build_notes(history)
    assert history[-1]["content"] == main.BUILD_NOT_FINISHED_NOTE and _build_notes(history, build)[-1] == "not_finished"
    assert len(shown) == 2 and "did not pass the checks" in shown[1][1]


def test_a_checked_adventure_wished_for_in_play_is_announced_as_before(forge_makers, forge_wish):
    forge_makers.check = '{"safe": true, "reason": ""}'
    _, history, shown = forge_wish()
    assert ("announced", "Three_Forges") in shown and not [kind for kind, _ in shown if kind == "system"]


def test_an_older_game_loaded_while_the_adventure_waits_does_not_call_it_ready(forge_makers, forge_wish):
    import main

    build, history, shown = forge_wish()
    loaded = history[:2]  # saved while it was being made
    main.close_open_build_notes(loaded)
    main.close_open_build_notes(loaded)
    assert _build_notes(loaded, build) == ["started", "waiting"] and loaded[-1]["content"] == _NOT_YET % "Three Forges"


def _offered_to_a_new_hero():
    from utils import startup_wizard

    return sorted(row["name"] for row in startup_wizard.scan_available_modules())


@pytest.mark.parametrize("answer", ["cut", '{"safe": false, "reason": "No."}'])
def test_a_new_hero_is_offered_an_adventure_made_in_play_once_it_is_joined(forge_makers, forge_wish, monkeypatch, answer):
    from utils import reset_campaign

    monkeypatch.setattr(reset_campaign, "create_backup", lambda: "none")  # named by the second; two resets here take less
    forge_wish()
    by_toolkit, _ = forge_makers.make("Other Forges", checked=False)
    by_hand = forge_makers.folder / "Hand_Forges"
    own = dict(R001="H001", K001="J001", A01="C01", A02="C02", A03="C03", B01="D01")
    _forge_files(by_hand, own)
    for path in sorted((by_hand / "areas").iterdir()):
        path.rename(path.with_name(own[path.name[:4]] + path.name[4:]))
    others = [by_hand.name, by_toolkit]
    assert _offered_to_a_new_hero() == others
    forge_makers.check = answer
    forge_makers.start()
    assert not forge_makers.joined("Three_Forges") and _offered_to_a_new_hero() == others
    reset_campaign.perform_reset_logic()
    assert _offered_to_a_new_hero() == others  # a reset is no answer
    forge_makers.check = '{"safe": true, "reason": ""}'
    forge_makers.start()
    assert forge_makers.joined("Three_Forges") and _offered_to_a_new_hero() == others + ["Three_Forges"]
    reset_campaign.perform_reset_logic()
    assert not (forge_makers.folder / "world_registry.json").exists()  # what was joined is forgotten
    assert _offered_to_a_new_hero() == others + ["Three_Forges"]


def test_a_later_start_offers_an_adventure_whose_mark_could_not_be_taken(forge_makers, forge_wish, monkeypatch):
    forge_wish()
    forge_makers.check = '{"safe": true, "reason": ""}'
    unlink = Path.unlink

    def held(path, *args, **kwargs):
        if path.name == ".check-pending":
            raise PermissionError(13, "held open")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", held)
        assert forge_makers.start() == (["Three_Forges"], {})
    assert forge_makers.joined("Three_Forges") and _offered_to_a_new_hero() == []
    assert forge_makers.start() == ([], {})
    assert _offered_to_a_new_hero() == ["Three_Forges"]


def test_the_toolkit_and_the_headless_build_say_when_the_adventure_opens(forge_makers, monkeypatch, capsys):
    """Both make an adventure without the check; the start of the game asks for it."""
    import json
    import sys

    import run_headless
    from web import map_art, web_interface

    said, finished = [], "%s is finished. It opens the next time you start or load the game."
    monkeypatch.setattr(web_interface.socketio, "emit", lambda name, body, **_: said.append((name, body)))
    monkeypatch.setattr(map_art, "generate_module_art", lambda *a, **k: "")
    wish = dict(narrative="Cold smithies.", module_name="Three Forges", num_areas=2, locations_per_area=3)
    web_interface.simulate_build_process(wish)
    assert said[-1][0] == "module_complete" and said[-1][1]["notOpenYet"] == finished % "Three Forges"
    assert not [body for _, body in said if "published successfully" in str(body.get("message"))]
    monkeypatch.setattr("core.headless.bootstrap.ensure_config", lambda *_: None)
    monkeypatch.setattr(sys, "argv", ["run_headless.py", "build-module", "--name", "Other Forges", "--narrative", "Cold smithies.", "--areas", "2", "--locations-per-area", "3"])
    capsys.readouterr()
    assert run_headless.main() == 0
    last = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert (last["type"], last["notOpenYet"]) == ("build_complete", finished % "Other Forges") and forge_makers.asked == 0
    for page in ("module_toolkit.html", "module_builder.html"):
        text = (Path(__file__).parents[1] / "web/templates" / page).read_text(encoding="utf-8")
        assert "data.notOpenYet" in text and "ready to use!" not in text


@pytest.fixture
def salt_road(tmp_path, monkeypatch):
    """A made-up party; hand it the levels of its heroes, none for no game."""
    import json

    monkeypatch.chdir(tmp_path)
    (tmp_path / "characters").mkdir()

    def party(*levels):
        names = [f"walker_{number}" for number in range(len(levels))]
        for name, level in zip(names, levels):
            (tmp_path / "characters" / f"{name}.json").write_text(json.dumps(dict(name=name, level=level)))
        (tmp_path / "party_tracker.json").write_text(json.dumps(dict(module="Salt Road", partyMembers=names) if names else {}))
    return party


@pytest.mark.parametrize("levels,made_for", [((), (1, 3)), ((1,), (1, 3)), ((3, 3), (3, 5)), ((4, 5, 6), (5, 7)), ((19,), (19, 20)), ((20,), (20, 20))])
def test_an_adventure_without_a_named_level_starts_at_the_partys(salt_road, levels, made_for):
    from utils import build_inputs

    salt_road(*levels)
    assert build_inputs.build_levels() == made_for
    line = build_inputs.build_levels_line()
    assert ("level 20." if made_for == (20, 20) else "levels %d to %d." % made_for) in line


def test_no_game_at_all_makes_an_adventure_for_a_new_hero(tmp_path, monkeypatch):
    from utils import build_inputs

    monkeypatch.chdir(tmp_path)
    assert build_inputs.build_levels() == (1, 3) and build_inputs.build_party_names() == []
    (tmp_path / "party_tracker.json").write_text("{ broken")
    assert build_inputs.build_party_names() == []


def test_a_new_adventure_knows_who_is_in_the_party_when_it_begins(salt_road, tmp_path):
    import json

    from core.generators.module_builder import ModuleBuilder
    from utils import build_inputs

    salt_road(2)
    tracker = tmp_path / "party_tracker.json"
    sheet = lambda file, **own: (tmp_path / "characters" / (file + ".json")).write_text(json.dumps(own))
    sheet("mira_vale", name="Mira Vale", level=2)  # the tracker may name a member by the file
    sheet("stranger", name="Old Stranger", level=2)  # somebody of an earlier adventure
    write = lambda members, helpers: tracker.write_text(json.dumps(dict(module="Salt Road", partyMembers=members, partyNPCs=helpers)))
    write(["mira_vale"], [dict(name="Orrin"), dict(name="mira vale"), dict(role="none"), "Bram ", "bram", 7, None])
    (tmp_path / "characters" / "orrin.json").write_text("{ broken")
    made = tmp_path / "modules" / "Old_Road" / "characters"
    made.mkdir(parents=True)
    (made / "keeper.json").write_text(json.dumps(dict(name="The Keeper", character_role="npc")))
    names = ["Mira Vale", "Orrin", "Bram"]
    assert build_inputs.build_party_names() == names
    builder = ModuleBuilder.__new__(ModuleBuilder)
    builder.log = lambda *_: None
    with build_inputs.build_inputs():
        write(["mira_vale"], [])  # they part while it is being made
        assert builder.get_party_members() == names
    assert builder.get_party_members() == ["Mira Vale"]


@pytest.mark.parametrize("story_first", [False, True])
@pytest.mark.parametrize("policy", ["toolkit", "game"])
def test_the_creator_is_told_the_partys_level_and_a_named_level_stays(salt_road, monkeypatch, policy, story_first):
    # Both creators go on with what this one request answers; the level is taken once, when the making starts.
    import json
    from types import SimpleNamespace
    from core.generators import module_builder
    from utils import build_inputs

    asked, answers = [], []

    def send(task, *args, messages, **kwargs):
        assert task == "T030"
        asked.append(messages)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(answers.pop(0))))])

    def answer(low, high):
        return dict(module_name="Salt_Road", num_areas=2, locations_per_area=5, level_range=dict(min=low, max=high), adventure_type="wilderness", plot_themes="salt")

    monkeypatch.setattr(module_builder, "capture_and_fanout", send)
    monkeypatch.setattr(build_inputs, "build_provider", lambda: "lmstudio")
    monkeypatch.setattr("model_config.get_provider", lambda: "openai")
    monkeypatch.setattr(build_inputs, "_live_story_first", lambda: story_first)
    monkeypatch.setattr(build_inputs, "_live_party_names", lambda: [])
    wish = "The salt carriers of Dunmere no longer come home."
    salt_road(6)
    with build_inputs.build_inputs():
        salt_road(1)  # another game is loaded while the adventure is being made
        for named in ((6, 8), (11, 12)):
            answers.append(answer(*named))
            spec = module_builder._resolve_module_creation_spec(wish, dict(narrative=wish), policy)
            assert (spec.level_range["min"], spec.level_range["max"]) == named
    answers.append(answer(1, 3))
    module_builder._resolve_module_creation_spec(wish, dict(narrative=wish), policy)
    rules = [messages[0]["content"] for messages in asked]
    assert rules[0] == rules[1]
    for text, low, high in ((rules[0], 6, 8), (rules[2], 1, 3)):
        assert f"default to {low}-{high}\n" in text and '"level_range": {"min": %d, "max": %d},' % (low, high) in text
        assert "3-5" not in text and '{"min": 3' not in text
    assert all(messages[1]["content"].endswith(wish) for messages in asked)


def test_the_builder_page_says_for_which_level(salt_road):
    import module_builder_web

    salt_road(5)
    page = module_builder_web.app.test_client()
    assert page.get("/api/toolkit/build-level").get_json() == dict(
        text="This adventure will be made for levels 5 to 7. If you want another level, name it in the text above.")
    for name in ("module_builder.html", "module_toolkit.html"):
        html = (Path(__file__).parents[1] / "web/templates" / name).read_text(encoding="utf-8")
        assert html.count('id="build-level"') == 1 and "fetch('/api/toolkit/build-level')" in html
    source = (Path(__file__).parents[1] / "web/web_interface.py").read_text(encoding="utf-8")
    assert source.count("@app.route('/api/toolkit/build-level')") == 1


@pytest.mark.parametrize("case", ["direct", "loaded", "fresh", "toolbar", "old", "wrong", "broken", "failed",
                                  "hurt", "local", "intervening", "toolbar_after_chat", "abandoned"])
def test_reviewer_only_hears_about_previous_successful_save_action(won_world, monkeypatch, case):
    import json
    import main
    from core.ai import rolling_turn_ids as turns
    from core.ai.action_handler import process_action
    from updates.save_game_manager import SaveGameManager
    from utils.capture import live_provider_call as live
    from utils.encoding_utils import safe_json_load

    party = safe_json_load("party_tracker.json")
    party["module"] = "Violet_Kilns"
    Path("party_tracker.json").write_text(json.dumps(party))
    turns.HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    history = [dict(role="system", content="Rules")]

    def enter(line):
        scope = live.LiveTurnScope()
        monkeypatch.setattr(live, "_active_scope", scope)
        history.append(turns.accept_player_turn(line, line, scope))
        main.save_conversation_history(history, strict=True, allow_compression=False)

    enter("Remember the kiln.")
    manager = SaveGameManager()
    if case == "toolbar":
        assert manager.create_save_game()[0]
    else:
        if case == "failed":
            from updates import save_game_manager
            write = save_game_manager.safe_write_json

            def fail_final(path, data, **kwargs):
                if Path(path).name == "save_metadata.json" and "save_incomplete" not in data:
                    return False
                return write(path, data, **kwargs)

            monkeypatch.setattr(save_game_manager, "safe_write_json", fail_final)
        result = process_action(dict(action="saveGame", parameters={}), party, {}, history)
        assert result["response_data"]["save_notice"] == ("Failed to save game" if case == "failed" else "Game saved.")

    if case not in ("direct", "failed"):
        folder = manager.list_save_games()[0]["save_folder"]
        if case == "toolbar_after_chat":
            # Same turn, same included history, different source of the snapshot.
            folder = "save_20300512_100000"
            assert manager.create_save_game(save_folder=folder)[0]
        path = Path(manager.get_save_directory()) / folder / "save_metadata.json"
        metadata = json.loads(path.read_bytes())
        if case in ("old", "wrong"):
            binding = metadata[turns.SAVE_BINDING_KEY]
            if case == "old":
                del binding["savedTurn"]
            else:
                binding["savedTurn"] = binding["save"]
            path.write_text(json.dumps(metadata))
        monkeypatch.setattr(live, "_active_scope", None)
        ok, why = manager.restore_save_game(folder)
        assert ok, why
        history = safe_json_load(turns.HISTORY_PATH)
        history.append(dict(role="assistant", content="Welcome back."))
    line = "Save again before crossing." if case == "fresh" else "Cross the bridge."
    if case == "intervening":
        history.append(turns.hm.marker("user", "Dice.", turns.hm.CHECK_CONTINUATION))
    enter(line)
    if case == "local":
        import model_config
        monkeypatch.setattr(model_config, "MODEL_PROVIDER", "lmstudio")
    if case == "hurt":
        monkeypatch.setattr(checks_runtime, "LAST_NOTE", "\nScores\n")
        live.get_live_turn_scope().check_damage_packet = dict(
            checkNote="Scores\n", turnContent=line, rows=[dict(checkId="h", result=1, effect="hurt")])
    if case == "broken":
        turns.SIDECAR_PATH.write_bytes(b"{")
    monkeypatch.setattr(main, "_current_state_note", lambda: None)

    class Sent(BaseException):
        pass

    def capture(task, *args, **kwargs):
        raise Sent(task, kwargs["messages"])

    monkeypatch.setattr(main, "capture_and_fanout", capture)
    message = dict(role="system", content="Engine note: the game was saved after the player's previous line; that request is done.")
    draft = '{"narration":"A bridge.","actions":[]}'
    normal = dict(candidate=draft, original_response=draft, fixed_response=draft, structure_message="")
    for attempt in (0, 1, 2):
        if attempt == 2:
            if case == "abandoned":
                history.pop()  # The loop restores the pre-input history at handback.
                main.save_conversation_history(history, strict=True, allow_compression=False)
            enter(line)  # Identical words, independent new player turn.
        with pytest.raises(Sent) as story:
            main._get_live_ai_response(history)
        assert story.value.args[0] == "T067" and message not in story.value.args[1]
        with pytest.raises(Sent) as review:
            main.validate_ai_response(draft, line, "Validate", main._snapshot_review_history(history, None)["accepted_history"],
                                      party, normalization=normal, module_snapshot=dict(module_name=party["module"], nodes={}),
                                      campaign_end=False, lead_note="Lead", stop_note="Stop")
        task, messages = review.value.args
        expected = case in ("direct", "loaded", "fresh", "hurt", "local", "abandoned") and attempt != 2
        assert task == "T065" and messages.count(message) == int(expected)
        if expected:
            index = -4 if case in ("hurt", "local") else -3
            assert messages[index] == message and messages[index - 1]["content"] == "Stop"
            if case == "hurt":
                assert messages[-1] == dict(role="system", content="Engine note: the damage for check result 1 has "
                                           "already been taken from the sheet. Do not take it again.")
        assert message not in history

        if attempt == 1 and case in ("loaded", "hurt", "local"):
            # A travel refusal may ask for a second opinion. Its packet
            # contains all shared notes, never the T065-only reminder.
            from types import SimpleNamespace as Box
            from core.ai.api_client import normalize_local_template_messages

            def refuse(task, *args, **kwargs):
                if task == "T133":
                    raise Sent(task, kwargs["messages"])
                assert task == "T065" and kwargs["messages"] == messages
                sent = normalize_local_template_messages(messages) if case == "local" else None
                verdict = json.dumps(dict(valid=False, category="travel", reason="Check the road."))
                return Box(choices=[Box(message=Box(content=verdict))], sent_messages=sent)

            with monkeypatch.context() as changed, pytest.raises(Sent) as second:
                changed.setattr(main, "capture_and_fanout", refuse)
                main.validate_ai_response(
                    draft, line, "Validate", history, party, normalization=normal,
                    module_snapshot=dict(module_name=party["module"], nodes={}), campaign_end=False,
                    lead_note="Lead", stop_note="Stop", travel_second_opinion_scope=live.get_live_turn_scope())
            shared = messages[:index] + messages[index + 1:]
            if case == "local":
                shared = normalize_local_template_messages(shared)
            assert second.value.args == ("T133", shared)

    if case == "abandoned":
        # The handback retired only the live receipt. Loading the snapshot
        # starts from its own boundary again.
        monkeypatch.setattr(live, "_active_scope", None)
        assert manager.restore_save_game(folder)[0]
        history = safe_json_load(turns.HISTORY_PATH)
        enter(line)
        assert turns.previous_turn_saved(history)


@pytest.mark.parametrize("case", [
    "hero", "friend", "fleeting", "no score", "won", "no help", "spent", "paid", "ambiguous pool",
    "pending", "rest", "moved", "other module", "rolled", "missed again", "old save", "wrong actor",
    "missing ledger", "bad sheet", "unconscious", "bad die", "no die", "combat", "unreadable pool",
    "no slot", "slot", "other epoch", "no stat", "wrong place", "no pipeline", "broken ledger",
    "feature", "stunned", "ally stunned", "ally unconscious", "prone", "poisoned", "blocked plus friend",
    "other focus", "bad list", "unknown condition", "missing effects", "bad feature", "bad date",
    "missing day", "quiet", "day", "month", "year", "departed", "other roll", "fight over",
    "short", "long", "refused rest", "missing fight", "missing time", "stunned plus friend",
])
def test_helped_retry_only_after_a_verified_public_miss(check_world, tmp_path, monkeypatch, case):
    import json
    import main
    from copy import deepcopy
    from core.ai import helped_retry, srd_spell_effect_rules as rules
    from core.managers import effects_state
    from utils.capture.live_provider_call import LiveTurnScope

    monkeypatch.chdir(tmp_path)
    party = dict(module="Kiln_Coast", partyMembers=["Mira"], partyNPCs=[dict(name="Fenn")],
                 worldConditions=dict(currentLocationId="Kiln", currentAreaId="Cliffs", activeCombatEncounter="",
                                      day=1, month="Springmonth", year=1492, time="09:00:00"))
    Path("party_tracker.json").write_text(json.dumps(party))
    effects_state.write_effects_state(dict(schemaVersion=effects_state.EFFECTS_PIPELINE_VERSION,
                                          pipelineMode="declarative", migration=dict(status="complete")))
    data = deepcopy(rules.load_spell_effect_rules())
    key, rule = next((k, v) for k, v in data["rules"].items() if v.get("chosenSkillDie"))
    if case in ("slot", "no slot"):
        # Another reviewed skill-die spell on a different sheet, paid by a slot.
        index = deepcopy(helped_retry.srd_reference.load_srd_reference_index())
        index.entries[key]["level"] = 2
        monkeypatch.setattr(helped_retry.srd_reference, "load_srd_reference_index", lambda: index)
    if case == "bad die":
        rule["chosenSkillDie"] = "?"
    if case == "no die":
        del rule["chosenSkillDie"]
    monkeypatch.setattr(rules, "load_spell_effect_rules", lambda: data)
    Path("characters").mkdir()
    for name in ("Mira", "Fenn"):
        sheet = dict(name=name, hitPoints=8, maxHitPoints=8, status="alive", condition="none",
                     condition_affected=[], temporaryEffects=[], classFeatures=[], feats=[], level=1)
        friend_only = case in ("friend", "ally stunned", "ally unconscious", "prone", "poisoned")
        if case in ("blocked plus friend", "stunned plus friend") or (
                name == ("Fenn" if friend_only else "Mira") and case != "no help"):
            sheet["spellcasting"] = dict(spells=dict(cantrips=[rule["name"]]))
            if case in ("slot", "no slot"):
                sheet["spellcasting"] = dict(preparedSpells=[rule["name"]], spellSlots=dict(
                    level1=dict(current=2, max=2), level2=dict(current=int(case == "slot"), max=1)))
            if case in ("paid", "spent", "ambiguous pool", "unreadable pool"):
                count = "?" if case == "unreadable pool" else int(case != "spent")
                sheet["feats"] = [dict(name="Gift", usage=dict(current=count, max=1),
                                       grantedSpells=[dict(spell=key, resource="Gift")])]
                if case == "ambiguous pool":
                    sheet["classFeatures"] = [dict(name="Gift")]
            if case == "unconscious":
                sheet["hitPoints"] = 0
        Path("characters", name.lower() + ".json").write_text(json.dumps(sheet))

    stat = "skill:perception" if case == "fleeting" else "skill:religion"
    scope = LiveTurnScope()

    def turn(previous, turn_id, face=None):
        if face is not None:
            entry = _ask(stat=stat)
            if case == "wrong place":
                entry["askedFrom"] = dict(place=["Kiln_Coast", "Pier"])
            checks_state.add_pending(entry)
            monkeypatch.setattr(checks_runtime.checks, "resolve", lambda *a, **kw: checks_runtime.checks.CheckResult(
                True, stat, "Fenn" if case == "wrong actor" else "Mira", dc=13, faces=[face], kept=face,
                total=face, bonus=0, margin=face - 13, success=face >= 13))
        roll = checks_runtime.settle_pending_rolls(str(face), [])
        results = checks_runtime.check_results_note(turn_id, settlement=roll.get("settlement"))
        memory, scope.retry_miss = main._advance_retry(previous, party, roll, bool(results))
        if face is not None:
            assert roll["settled"] and scope.retry_miss is None
        return memory

    if case == "no stat":
        stat = "check:wisdom"
    memory = turn(None, 1, None if case == "no score" else 17 if case == "won" else 4)
    if case == "old save":
        # A 1.2.69 ledger has the old lines, but no live player settlement.
        assert checks_state.load_checks_state()["delivered"]["failed"]
        memory = None
    if case in ("rolled", "missed again"):
        memory = turn(memory, 2, 17 if case == "rolled" else 3)
    if case == "moved":
        party["worldConditions"]["currentLocationId"] = "Pier"
    if case == "other module":
        party["module"] = "Salt_Pier"
    if case == "combat":
        party["worldConditions"]["activeCombatEncounter"] = "F01"
    if case == "other epoch":
        monkeypatch.setattr(helped_retry, "game_epoch", lambda: -1)
    if case in ("missing fight", "missing time"):
        del party["worldConditions"]["activeCombatEncounter" if case == "missing fight" else "time"]
    if case in ("other roll", "departed"):
        if case == "other roll":
            stat = "skill:athletics"
            memory = turn(memory, 2, 18)
        else:
            party["worldConditions"]["currentLocationId"] = "Pier"
            memory = turn(memory, 2)
            party["worldConditions"]["currentLocationId"] = "Kiln"
        assert memory is None
    if case in ("day", "month", "year", "quiet", "bad date", "missing day"):
        for tick in range(30):
            memory = turn(memory, 2 + tick)
            assert memory is not None
        world = party["worldConditions"]
        world["time"] = "23:58:00"
        if case in ("day", "month", "year"):
            world[case] = {"day": 2, "month": "Bloommonth", "year": 1493}[case]
        elif case == "bad date":
            world["day"] = 40
        elif case == "missing day":
            del world["day"]
    if case in ("short", "long", "refused rest"):
        from core.managers import rest_manager
        result = rest_manager.execute_rest(case, party, [])
        assert result["success"] == (case != "refused rest"), result
    if case == "fight over":
        from core.managers.combat_state import activate_encounter
        path = Path("modules/encounters/encounter_F01.json")
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(dict(sceneFacts=dict(contractVersion="typed-agentic-v1"),
                                        combatState=dict(activation=dict(encounterId="F01")))))
        assert activate_encounter("", "F01", [dict(role="system", content="Current Combat Encounter: F01")])
        # By the next ordinary input there is no active fight on the tracker.
        Path("party_tracker.json").write_text(json.dumps(party))
    turn(memory, 33)
    if case in ("feature", "blocked plus friend", "stunned", "stunned plus friend", "ally stunned", "ally unconscious",
                "prone", "poisoned", "other focus", "bad list", "unknown condition", "missing effects", "bad feature"):
        from core.effects import features
        from core.effects.lifecycle import apply_effect_ops
        from core.nql import stats
        path = Path("characters/fenn.json" if case in ("ally stunned", "ally unconscious") else "characters/mira.json")
        sheet = json.loads(path.read_bytes())
        if case in ("feature", "blocked plus friend"):
            feature = next(r["feature"] for r in features._table().values() if r["endsConcentration"])
            sheet["classFeatures"] = [dict(name=feature, usage=dict(current=2, max=2))]
            _, ops, refusal = features.start(sheet, {"featureUseDelta": {feature: -1}}, [], lambda: 47000000000)
            assert not refusal and ops
            sheet = apply_effect_ops(sheet, ops)
            assert features.forbids_concentration(sheet)
        elif case in ("stunned", "stunned plus friend", "ally stunned", "ally unconscious"):
            sheet["condition_affected"] = ["unconscious" if case == "ally unconscious" else "stunned"]
            assert stats.concentration_blocked(sheet)
        elif case in ("prone", "poisoned"):
            sheet.update(condition=case, condition_affected=[case])
        elif case == "other focus":
            sheet[stats.CONCENTRATION_FIELD] = dict(group="old")
            assert stats.concentration_of(sheet)
        elif case == "bad list":
            sheet["condition_affected"] = "stunned"
        elif case == "unknown condition":
            sheet["condition_affected"] = ["?"]
        elif case == "missing effects":
            del sheet["temporaryEffects"]
        else:
            sheet["classFeatures"] = [{}]
        path.write_text(json.dumps(sheet))
    if case == "no pipeline":
        Path(effects_state.EFFECTS_STATE_PATH).unlink()
    if case == "broken ledger":
        Path(checks_state.CHECKS_STATE_PATH).write_bytes(b"{")
    if case == "pending":
        checks_state.add_pending(_ask())
    if case == "rest":
        checks_state.hold_rest({"die": 8})
    if case == "missing ledger":
        Path(checks_state.CHECKS_STATE_PATH).unlink()
    if case == "bad sheet":
        Path("characters/mira.json").write_bytes(b"{")
    note = main._turn_retry_note(scope, party)
    if case not in ("hero", "friend", "paid", "fleeting", "slot", "blocked plus friend",
                    "prone", "poisoned", "other focus", "quiet", "refused rest", "stunned plus friend"):
        assert note is None
        return
    skill = "Perception" if case == "fleeting" else "Religion"
    assert note == (
        f"Engine note: The player's earlier {skill} check here failed and is settled. "
        "A party member has help available for a chosen skill. "
        "If the player asks to retry now with this help, record the cast, chosen skill and die in one "
        "private updateCharacterInfo whose characterName is the character who will roll, naming the caster "
        "in the change (this is not a bonus on rollCheck), then issue the player's "
        "rollCheck in the same reply without roller, bonus or updateTime. "
        "Invite the roll and give no outcome. The engine adds the die itself."
    )
    assert note not in Path(checks_state.CHECKS_STATE_PATH).read_text()


def test_helped_retry_last_for_both_roles_only_on_player_drafts(won_world, monkeypatch):
    import json
    import main
    from types import SimpleNamespace as Box
    from core.ai import helped_retry
    from core.nql import event_xp
    from utils.capture.live_provider_call import LiveTurnScope

    history = [dict(role="user", content="I try again.")]
    party = dict(module="Kiln_Coast", partyMembers=["Pip"], partyNPCs=[dict(name="Scout Kira")],
                 worldConditions=dict(currentAreaId="Cliffs", currentLocationId="Kiln", activeCombatEncounter="",
                                      time="09:44:00", day=1, month="Springmonth", year=1492))
    miss = helped_retry.Miss(helped_retry._here(party), "skill:investigation")
    update = _row("updateCharacterInfo", characterName="Pip", changes="Help.")
    roll = _row("rollCheck", characterName="Pip", stat=miss.stat, dc=12, reason="Look again.")
    other = _row("updateCharacterInfo", characterName="Scout Kira", changes="Pay.", affects=["currency"])
    scope = LiveTurnScope()
    scope.lead_notes = ("Story", "Review")
    reminder = dict(role="system", content="Private retry fact.")
    sent = []

    def capture(task, *args, **kw):
        sent.append((task, kw["messages"]))
        if task == "T067":
            actions = [update, roll] if len(sent) == 1 else [other, update, roll]
            text = json.dumps(dict(narration="Here.", actions=actions))
        else:
            assert task == "T065"
            text = json.dumps(dict(valid=len(sent) == 4, category="other", reason="Try again."))
        return Box(choices=[Box(message=Box(content=text))], sent_messages=None)

    monkeypatch.setattr(main, "capture_and_fanout", capture)
    monkeypatch.setattr(event_xp, "freeze", lambda *a, **kw: None)
    monkeypatch.setattr(main, "_current_state_note", lambda: None)
    monkeypatch.setattr(main, "_build_dm_review_request", lambda history, *a, **kw: list(history))
    monkeypatch.setattr(main, "status_retrying", lambda *a: None)
    monkeypatch.setattr(main.status_manager, "update_status", lambda *a, **kw: None)
    monkeypatch.setattr(main, "_turn_retry_note", lambda s, p: reminder["content"] if s.retry_miss else None)
    for player, due in ((True, False), (True, True), (False, True)):
        scope.retry_miss = miss if due else None
        sent.clear()
        result = main._review_dm_candidate(
            None, accepted_history=history, player_input=history[0]["content"], party=party, validation_prompt="V",
            npc_voice_batch=None, invocation_claim=None, live_turn_scope=scope, path_manager=None, location_graph=None,
            module_snapshot=dict(module_name=party["module"], nodes={}, edges={}, read_errors=[]),
            campaign_end=False, turn_roster={}, player_turn=player)
        assert result["status"] == "accepted"
        assert [task for task, _ in sent] == ["T067", "T065"] * 2
        if not due:
            ordinary = list(sent)
        elif player:
            assert sent == [(task, [*messages, reminder]) for task, messages in ordinary]
        else:
            assert all(reminder not in messages for _, messages in sent)
        assert history == [dict(role="user", content="I try again.")]
        context = main._dm_review_context(result, history, "I try again.", party_snapshot=party, campaign_end=False)
        assert context.get("helped_retry", False) is (player and due)
        approved = json.loads(result["candidate"])["actions"]
        selected = helped_retry.matching_update(context.get("retry_miss"), party, approved)
        assert selected is (approved[1] if player and due else None)


@pytest.mark.parametrize("mark", [True, None, "true", 1, False])
def test_helped_retry_updater_only_for_the_approved_draft(won_world, monkeypatch, mark):
    """Use the same action and history both ways. The private receipt alone selects the last message."""
    from copy import deepcopy
    import json
    import main
    from core.managers import effects_state
    from updates import update_character_info as updater
    from core.ai import helped_retry

    Path("schemas").mkdir()
    schema = Path(__file__).resolve().parents[1] / "schemas" / "char_schema.json"
    Path("schemas/char_schema.json").write_bytes(schema.read_bytes())
    party = json.loads(Path("party_tracker.json").read_text())
    party["worldConditions"].update(time="09:44:00", day=1, month="Springmonth", year=1492)
    Path("party_tracker.json").write_text(json.dumps(party))
    effects_state.write_effects_state(dict(schemaVersion=effects_state.EFFECTS_PIPELINE_VERSION,
                                          pipelineMode="declarative", migration=dict(status="complete")))
    action = _row("updateCharacterInfo", characterName="Pip", changes="Scout Kira helps Pip.")
    miss = helped_retry.Miss(helped_retry._here(party), "skill:investigation")
    roll = _row("rollCheck", characterName="Pip", stat=miss.stat, dc=12)
    draft = json.dumps(dict(narration="Your roll.", actions=[action, roll]))
    history = [dict(role="user", content="I try again.")]
    reminder = dict(role="system", content=(
        "For a cast that adds a die to a chosen skill, use operation=add with that skill's die and, "
        "for a concentration spell, set effect.concentration=true and effect.caster to the caster's "
        "full name even though the engine writes the concentration record."))
    calls = []

    class Captured(BaseException):
        pass

    def capture(task, *args, **kwargs):
        calls.append((task, deepcopy(kwargs["messages"])))
        if mark is True and len(calls) == 2:
            from types import SimpleNamespace as Box
            return Box(choices=[Box(message=Box(content='{"effectChange":{"operation":"invalid"}}'))])
        raise Captured()

    monkeypatch.setattr(updater, "capture_and_fanout", capture)
    for value in (None, mark, None):
        review = dict(candidate=draft, review_feedback=[], player_turn=True)
        if value is not None:
            review["helped_retry"] = value
            review["retry_miss"] = miss
        context = main._dm_review_context(review, history, "I try again.", party_snapshot=party, campaign_end=False)
        with pytest.raises(Captured):
            main.process_ai_response(draft, deepcopy(party), {}, deepcopy(history),
                                     review_context=context, turn_roster={})
    if mark is True:
        task, repair = calls.pop(2)
        assert task == "T079" and repair[-1] == reminder and repair.count(reminder) == 1
        assert repair[-2]["role"] == "user"
        assert repair[-2]["content"].startswith(calls[1][1][-2]["content"] + "\n")
    assert [task for task, _ in calls] == ["T079"] * 3
    before, sent, after = [messages for _, messages in calls]
    assert before == after and reminder not in before
    assert before[-1]["content"] == "Changes to make: Scout Kira helps Pip."
    assert sent == (before + [reminder] if mark is True else before)


@pytest.mark.parametrize("sent", [False, True])
def test_helped_retry_deferred_sheet_steps(won_world, monkeypatch, sent):
    import json
    from core.ai import action_handler
    from core.managers import effects_runtime

    party = json.loads(Path("party_tracker.json").read_text())
    change = _row("updateCharacterInfo", characterName="Pip", changes="Help.", castingResource={})
    other = _row("updateCharacterInfo", characterName="Scout Kira", changes="Pay.", castingResource={})
    actions = [other, change, _row("createEncounter")]
    payments = action_handler.stage_encounter_payments(actions)
    if sent:
        payments["retry_index"] = 1
    capture = Mock(return_value={"status": "continue"})
    monkeypatch.setattr(action_handler, "process_action", capture)
    assert action_handler._pay_encounter(payments, party, {}, [], None, {}) is None
    assert [c.kwargs.get("helped_retry", False) for c in capture.call_args_list] == [False, sent]
    assert capture.call_args.kwargs["action_context"] == dict(actions=actions, current_index=1)

    capture = Mock(side_effect=RuntimeError("captured"))
    monkeypatch.setattr(effects_runtime, "_update_character_info_unlocked", capture)
    with pytest.raises(RuntimeError, match="captured"):
        action_handler.prepare_carried_changes([change], party, actions=actions,
                                              retry_change=change if sent else other)
    assert capture.call_args.kwargs.get("helped_retry", False) is sent
    assert capture.call_args.kwargs["action_context"] == dict(actions=actions, current_index=1)


@pytest.mark.parametrize("case,expected", [
    ("mixed", [True, False]), ("payment first", [False, True]), ("payment alone", [False]),
    ("no roll", [False]), ("two updates", [False, False]), ("alias", [False, False]),
    ("different skill", [False]), ("wrong roller", [False]), ("engine", [False]),
    ("two rolls", [False]), ("no match", [False]), ("missing evidence", [False]),
    ("load", [False]), ("missing update", []), ("late update", []), ("hazard", []), ("bad dc", []),
])
def test_helped_retry_only_the_reissued_checks_update(won_world, monkeypatch, case, expected):
    import json
    import main
    from core.ai import helped_retry
    from core.managers import effects_runtime
    from updates.save_game_manager import SaveGameManager

    party = json.loads(Path("party_tracker.json").read_text())
    party["worldConditions"].update(time="09:44:00", day=1, month="Springmonth", year=1492)
    Path("party_tracker.json").write_text(json.dumps(party))
    miss = helped_retry.Miss(helped_retry._here(party), "skill:investigation")
    assert miss.here
    payment = _row("updateCharacterInfo", characterName="Scout Kira", changes="Pay.", affects=["currency"])
    change = _row("updateCharacterInfo", characterName="Pip", changes="Help.")
    roll = _row("rollCheck", characterName="Pip", stat=miss.stat, dc=12)
    actions = [change, roll]
    if case == "mixed":
        actions.insert(1, payment)
    elif case == "payment first":
        actions.insert(0, payment)
    elif case == "payment alone":
        actions = [payment]
    elif case == "no roll":
        actions = [change]
    elif case in ("two updates", "alias"):
        payment["parameters"]["characterName"] = "PIP" if case == "alias" else "Pip"
        actions.insert(1, payment)
    elif case == "different skill":
        roll["parameters"]["stat"] = "skill:arcana"
    elif case == "wrong roller":
        roll["parameters"]["characterName"] = "Scout Kira"
    elif case == "engine":
        roll["parameters"]["roller"] = "engine"
    elif case == "two rolls":
        actions.append(roll)
    elif case == "no match":
        actions = [payment, roll]
    elif case == "missing update":
        actions = [roll]
    elif case == "late update":
        actions.reverse()
    elif case == "hazard":
        roll["parameters"]["hazardId"] = "F01"
    elif case == "bad dc":
        roll["parameters"]["dc"] = 0
    elif case == "missing evidence":
        miss = None
    elif case == "load":
        folder = Path("modules/conversation_history")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "conversation_history.json").write_text("[]")
        manager = SaveGameManager()
        assert manager.create_save_game()[0]
        assert manager.restore_save_game(manager.list_save_games()[0]["save_folder"])[0]
        assert miss.here != helped_retry._here(party)

    class Captured(BaseException):
        pass

    if not expected:
        assert helped_retry.matching_update(miss, party, actions) is None
        return
    seen = []

    def update(*args, **kwargs):
        seen.append(kwargs.get("helped_retry", False))
        if len(seen) == len(expected):
            raise Captured()
        return True

    monkeypatch.setattr(effects_runtime, "update_character_with_effects", update)
    draft = json.dumps(dict(narration="Here.", actions=actions))
    reviewed = dict(candidate=draft, review_feedback=[], player_turn=True, helped_retry=True, retry_miss=miss)
    context = main._dm_review_context(reviewed, [], "Again.", party_snapshot=party, campaign_end=False)
    with pytest.raises(Captured):
        main.process_ai_response(draft, party, {}, [], review_context=context, turn_roster={})
    assert seen == expected


@pytest.fixture
def quay(tmp_path, monkeypatch):
    """An old-style party, module stock and two places. No creator or provider."""
    import json
    from types import SimpleNamespace
    from core.managers import search_here as search
    from core.nql import item_catalog

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(checks_state, "CHECKS_STATE_PATH", "modules/checks_state.json")
    folder = Path("modules/North_Quay")
    (folder / "areas").mkdir(parents=True)
    Path("characters").mkdir()
    write = lambda p, d: p.write_text(json.dumps(d))  # noqa: E731
    read = lambda p: json.loads(p.read_text())  # noqa: E731
    sheet = Path("characters/alix.json")
    write(sheet, dict(name="Alix", role="player", level=1, abilities=dict(intelligence=16), hitPoints=9,
                      maxHitPoints=9, equipment=[], currency={}, experience_points=0))
    party = dict(module=folder.name, partyMembers=["Alix"], partyNPCs=[],
                 worldConditions=dict(currentLocationId="Q1", currentAreaId="Q", activeCombatEncounter=""))
    write(Path("party_tracker.json"), party)
    item = dict(itemKey="tide_log", name="Tide log", kind="miscellaneous", description="Private sailing orders.",
                magical=False, consumable=False, equipment=None)
    write(folder / "module_items.json", dict(format="neq-module-items", version=1, namespace="north_quay",
                                            items=[item, dict(item, itemKey="rope_end", name="Rope end")]))
    room = dict(locationId="Q1", name="Counting house", description="A quay.", lootItems=[dict(itemKey="tide_log", quantity=1)],
                doors=[dict(keyname="Tide log")], typedFacts=dict(readables=[dict(name="Tide log", summary="Tides.")]))
    for suffix in ("", "_BU"):
        write(folder / "areas" / ("Q" + suffix + ".json"),
              dict(areaId="Q", locations=[room, dict(locationId="Q2", name="Slipway",
                                                            lootItems=[dict(itemKey="rope_end", quantity=1)])]))
    cid = item_catalog.module_catalog_id(folder.name, "tide_log")
    assert cid
    row = dict(locationId="Q1", catalogId=cid, concealment={}, taken=False)
    declaration = folder / "module_declaration.json"

    def publish(*rows):
        write(declaration, dict(format="neq-module-declaration", version=1, module=folder.name, searchFinds=rows))

    publish(row)
    draft = json.dumps(dict(narration="You go through the drawers.", actions=[search.ACTION]))
    return SimpleNamespace(s=search, party=party, publish=publish, sheet=sheet, declaration=declaration, row=row,
                           cid=cid, read=read, write=write, room=room, draft=draft,
                           start=lambda: search.begin(party, search.turn(party), draft, "I search."))


@pytest.mark.parametrize("case", ["no list", "old save", "malformed", "ambiguous", "unknown", "bad check", "fight"])
def test_search_here_requires_the_whole_declaration_and_exploration(quay, case):
    q = quay
    if case == "no list":
        q.declaration.unlink()
    elif case == "old save":
        q.write(q.declaration, dict(format="neq-module-declaration", version=1))
    elif case == "malformed":
        q.declaration.write_text("{")
    elif case == "ambiguous":
        q.publish(q.row, q.row)
    elif case == "unknown":
        q.publish(q.row, dict(q.row, locationId="Q2", catalogId="itemdef:module/north_quay/other"))
    elif case == "bad check":
        q.publish(dict(q.row, concealment=dict(stat="skill:investigation", dc=True)))
    else:
        q.party["worldConditions"]["activeCombatEncounter"] = "occupied"
    packet = [dict(role="user", content="I look.")]
    assert q.s.turn(q.party) is None
    assert q.s.packet(packet, q.s.turn(q.party)) is packet
    assert q.start() is False and not q.read(q.sheet)["equipment"]


def test_search_here_only_listed_place(quay):
    q = quay
    packet = [dict(role="user", content="I search."), dict(role="assistant", content=q.draft)]
    before = q.s.packet(packet, q.s.turn(q.party))
    assert q.s.INSTRUCTION == (
        "Only when the player's own words say they search this place this turn, "
        'emit {"action":"searchHere","parameters":{}} alone, with no ID, roll or time. '
        "Tell that search as a scene; companions may help or keep watch. Do not say what the search finds. "
        "The engine reports what turns up. If the player reads, studies or examines a thing the party already sees, "
        "do not emit searchHere: tell what it says or shows in full, as on any other turn.")
    assert q.s.REVIEW_INSTRUCTION == (
        q.s.INSTRUCTION + " Never ask for searchHere; it is the storyteller's answer to the player's own search only. "
        "What a thing the party already sees says or shows is not a find and is never withheld.")
    assert before[-1] == dict(role="system", content=q.s.INSTRUCTION)
    review = q.s.packet(packet, q.s.turn(q.party), pair=0)
    assert review == [*packet, dict(role="system", content=q.s.REVIEW_INSTRUCTION)]
    q.party["worldConditions"]["currentLocationId"] = "Q2"
    q.write(Path("party_tracker.json"), q.party)
    from core.managers.item_acquisition import loot_view
    room = q.read(Path("modules/North_Quay/areas/Q.json"))["locations"][1]
    listing = loot_view(room, q.party["module"], q.party)
    assert len(listing) == 1 and listing[0]["remaining"] == 1
    assert q.s.turn(q.party) is None
    for pair in (None, 0):
        assert q.s.packet(packet, q.s.turn(q.party), pair=pair) is packet
    assert q.start() is False and "searchDelivery" not in checks_state.load_checks_state() and not q.read(q.sheet)["equipment"]


@pytest.mark.parametrize("fault", ["once", "always", "raises", "cancel"])
def test_search_here_failed_publication_write_is_never_a_retelling(quay, monkeypatch, fault):
    from utils.capture.live_provider_call import bump_game_epoch

    q = quay
    monkeypatch.setattr(q.s, "_unwritten", {})
    result = q.start()
    write = checks_state.safe_write_json
    calls = []

    def lose(path, data, *args, **kwargs):
        calls.append(data["searchReveals"])
        if fault == "raises":
            raise OSError("read only")
        if len(calls) == 1 or fault == "always":
            return False
        return write(path, data, *args, **kwargs)

    monkeypatch.setattr(checks_state, "safe_write_json", lose)
    q.s.acknowledge(result)
    assert q.s.acknowledgments_due() and q.s.turn(q.party) == q.s.Taking(result.name)
    assert q.start() is False
    if fault == "cancel":
        bump_game_epoch("restore")
    q.s.retry_acknowledgments()
    state = checks_state.load_checks_state()
    assert not {"searchDelivery", "searchRetells"}.intersection(state)
    assert len(calls) == 2
    assert state.get("searchReveals", []) == ([result.offer.identity] if fault in ("once", "cancel") else [])
    assert q.s.acknowledgments_due() == (fault in ("always", "raises"))
    assert q.s.turn(q.party) == q.s.Taking(result.name) and q.start() is False


def test_search_here_cancellation_between_display_and_acknowledgment(quay, monkeypatch):
    from utils.capture.live_provider_call import bump_game_epoch

    q = quay
    monkeypatch.setattr(q.s, "_unwritten", {})
    result = q.start()
    bump_game_epoch("restore")
    assert not q.s.current(result, q.party)
    q.s.acknowledge(result, shown=True)
    assert checks_state.load_checks_state()["searchReveals"] == [result.offer.identity]
    assert q.start() is False


@pytest.mark.parametrize("case", ["retry", "still fails", "raises", "refused", "rollback", "older save", "reset"])
def test_search_here_shown_fact_across_snapshot_boundaries(quay, monkeypatch, case):
    from updates.save_game_manager import SaveGameManager

    q = quay
    monkeypatch.setattr(q.s, "_unwritten", {})
    manager = SaveGameManager()

    def save():
        ok, why = manager.create_save_game()
        assert ok, why
        return manager.list_save_games()[0]["save_folder"]

    if case in ("rollback", "older save"):
        folder = save()
    write = checks_state.safe_write_json
    attempts = []

    def fault(path, state, *args, **kwargs):
        if state.get("searchReveals"):
            attempts.append(state["searchReveals"])
            if case == "raises":
                raise OSError("read only")
            if len(attempts) == 1 or case == "still fails":
                return False
        return write(path, state, *args, **kwargs)

    monkeypatch.setattr(checks_state, "safe_write_json", fault)
    result = q.start()
    q.s.acknowledge(result)
    identity = result.offer.identity
    assert attempts == [[identity]] and q.s.acknowledgments_due()
    assert q.s.turn(q.party) == q.s.Taking(result.name) and q.start() is False

    if case == "reset":
        from utils.reset_campaign import _reset_global_state_locked
        _reset_global_state_locked(reset_prepared=True)
        assert not q.s.acknowledgments_due()
        q.s.retry_acknowledgments()
        assert not checks_state.load_checks_state().get("searchReveals")
        return
    if case in ("refused", "rollback"):
        if case == "refused":
            folder = "save_20991231_235959"
        else:
            def reject(*args):
                raise ValueError("selected snapshot failed verification")
            monkeypatch.setattr(manager, "_verify_selected_restore", reject)
        outcome = manager.restore_save_game_outcome(folder)
        assert outcome.disposition == ("unchanged" if case == "refused" else "previous_restored")
        assert q.s.acknowledgments_due() and q.s.turn(q.party) == q.s.Taking(result.name)
        assert q.start() is False
        q.s.retry_acknowledgments()
        assert checks_state.load_checks_state()["searchReveals"] == [identity]
        assert not q.s.acknowledgments_due() and q.start() is False
        return

    if case != "older save":
        folder = save()
        assert attempts == [[identity], [identity]]
        saved = Path(manager.get_save_directory()) / folder / checks_state.CHECKS_STATE_PATH
        archived = q.read(saved) if saved.exists() else {}
        assert archived.get("searchReveals", []) == ([identity] if case == "retry" else [])
        assert q.s.acknowledgments_due() == (case != "retry")
        assert q.s.turn(q.party) == q.s.Taking(result.name) and q.start() is False

    monkeypatch.setattr(checks_state, "safe_write_json", write)
    assert manager.restore_save_game_outcome(folder).disposition == "selected_applied"
    assert not q.s.acknowledgments_due()
    q.s.retry_acknowledgments()
    if case != "retry":
        q.s.acknowledge(result)  # Even a delayed callback from the old world is stale.
        assert not checks_state.load_checks_state().get("searchReveals")
        # Only a successful Load of a snapshot without the reveal permits a new telling.
        again = q.start()
        assert isinstance(again, q.s.Result)
        q.s.acknowledge(again)
    assert q.s.turn(q.party) == q.s.Taking(result.name) and q.start() is False
    assert checks_state.load_checks_state()["searchReveals"] == [identity]
    assert not q.read(q.sheet)["equipment"]


@pytest.mark.parametrize("bad", [
    "{", "[]", "null", "{}", {"pending": "damaged"}, {"pending": [None]}, {"results": {}},
    {"delivered": 0}, {"schemaVersion": True}, {"searchDelivery": {}}, {"searchRetells": []},
    {"searchReveals": [None]}, {"searchReveals": {}}, {"searchReveals": [{"locationId": "Q1"}]},
    {"searchReveals": [{"locationId": "Q1", "module": "A", "catalogId": 1}]},
])
def test_search_here_bad_evidence_is_not_an_empty_ledger(quay, bad):
    import json

    q = quay
    path = Path(checks_state.CHECKS_STATE_PATH)
    path.write_text(bad if isinstance(bad, str) else json.dumps(dict(checks_state._empty(), **bad)))
    before = path.read_bytes()
    packet = [dict(role="user", content="I look.")]
    assert q.s.turn(q.party) is None and q.start() is False
    for pair in (None, 0):
        assert q.s.packet(packet, q.s.turn(q.party), pair=pair) is packet
    assert path.read_bytes() == before


@pytest.mark.parametrize("change", ["move", "module", "combat"])
def test_search_here_interruption_leaves_no_work_for_a_later_place(quay, change):
    from copy import deepcopy
    from core.nql import item_catalog

    q = quay
    q.publish(q.row, dict(q.row, locationId="Q2",
                          catalogId=item_catalog.module_catalog_id("North_Quay", "rope_end")))
    result = q.start()
    other = deepcopy(q.party)
    if change == "move":
        other["worldConditions"]["currentLocationId"] = "Q2"
    elif change == "module":
        other["module"] = "Another"
    else:
        other["worldConditions"]["activeCombatEncounter"] = "combat"
    q.write(Path("party_tracker.json"), other)
    assert not q.s.current(result, other) and not q.s.current(result, q.party)
    assert q.start() is False
    assert isinstance(q.s.turn(other), q.s.Search) == (change == "move")
    assert not q.read(q.sheet)["equipment"] and not q.s.acknowledgments_due()
    assert not {"searchDelivery", "searchRetells", "searchReveals"}.intersection(checks_state.load_checks_state())


@pytest.mark.parametrize("stage", ["unreadable", "eligible", "telling", "revealed", "taken"])
def test_search_here_save_does_not_require_a_find(quay, monkeypatch, stage):
    from core.managers import check_doors
    from updates.save_game_manager import SaveGameManager

    q = quay
    if stage == "unreadable":
        read = check_doors._read

        def unavailable(path):
            if path.name == "module_declaration.json":
                raise OSError("unreadable declaration")
            return read(path)

        monkeypatch.setattr(check_doors, "_read", unavailable)
        assert q.s.turn(q.party) is None
    elif stage != "eligible":
        found = q.start()
        if stage != "telling":
            q.s.acknowledge(found)
        if stage == "taken":
            from core.managers.item_acquisition import execute_acquisition
            assert execute_acquisition("Alix", None, 1, catalog_id=q.cid, party_tracker=q.party)["success"]
    state = checks_state.load_checks_state()
    before = q.sheet.read_bytes()
    manager = SaveGameManager()
    ok, why = manager.create_save_game()
    assert ok, why
    assert checks_state.load_checks_state() == state and q.sheet.read_bytes() == before


@pytest.mark.parametrize("held", [True, False])
def test_search_here_already_obtained_or_given_away(quay, held):
    from core.managers.item_acquisition import execute_acquisition
    q = quay
    assert execute_acquisition("Alix", None, 1, catalog_id=q.cid, party_tracker=q.party)["success"]
    sheet = q.read(q.sheet)
    if held:
        sheet.pop("acquisitions")
    else:
        sheet["equipment"].clear()
    q.write(q.sheet, sheet)
    assert q.s.turn(q.party) is None and q.read(q.sheet) == sheet


@pytest.mark.parametrize("explicit", [True, False])
def test_search_here_reveal_only_then_player_take(quay, explicit):
    from core.ai.action_handler import process_action
    q = quay
    row = dict(q.row, taken=False, beforeDiscovery=dict(dmInstructions="The desk stands open."))
    if not explicit:
        del row["taken"]
    q.publish(row)
    take = dict(action="acquireItem", parameters=dict(characterName="Alix", catalogId=q.cid, quantity=1))
    before = q.sheet.read_bytes()
    result = q.start()
    assert result.name == "Tide log" and q.sheet.read_bytes() == before
    for review, role, prefix in (
        (False, "user", "Dungeon Master Note: "),
        (True, "system", "The Dungeon Master Note for this follow-up carried the settled search result below. "
                         "The search has already been made. "),
    ):
        assert result.messages(review) == [
            dict(role="assistant", content=q.draft),
            dict(role=role, content=prefix + "SEARCH RESULTS: the party finds Tide log. "
                 "It lies where it was found until someone takes it.\nTell this find as a scene: where it lies. "
                 "Do not give what is written in it. Nobody picks it up in this reply. Return no actions.")]
    assert "searchDelivery" not in checks_state.load_checks_state()
    q.s.acknowledge(result)
    assert q.s.turn(q.party) == q.s.Taking(result.name) and q.sheet.read_bytes() == before
    assert q.start() is False and q.sheet.read_bytes() == before
    q.s.acknowledge(result)
    assert "searchDelivery" not in checks_state.load_checks_state()
    assert len(checks_state.load_checks_state()["searchReveals"]) == 1
    process_action(take, q.party, {}, [])
    pack = q.read(q.sheet)
    assert len(pack["acquisitions"]) == len(pack["equipment"]) == 1
    assert pack["equipment"][0]["catalog_id"] == q.cid and q.s.turn(q.party) is None
    assert q.read(q.sheet) == pack


@pytest.mark.parametrize("stage", ["before telling", "after telling"])
def test_search_here_reveal_survives_save_load_before_pickup(quay, stage):
    from core.ai.action_handler import process_action
    from updates.save_game_manager import SaveGameManager
    q = quay
    q.publish(dict(q.row, taken=False))
    history = Path("modules/conversation_history/conversation_history.json")
    history.parent.mkdir(exist_ok=True)
    q.write(history, [dict(role="system", content="Rules")])
    result = q.start()
    if stage == "after telling":
        q.s.acknowledge(result)
    manager = SaveGameManager()
    ok, why = manager.create_save_game()
    assert ok, why
    folder = manager.list_save_games()[0]["save_folder"]
    if stage == "before telling":
        q.s.acknowledge(result)
    take = dict(action="acquireItem", parameters=dict(characterName="Alix", catalogId=q.cid, quantity=1))
    process_action(take, q.party, {}, [])
    assert q.read(q.sheet)["equipment"]
    ok, why = manager.restore_save_game(folder)
    assert ok, why
    assert q.read(q.sheet)["equipment"] == []
    assert not q.s.current(result, q.party)
    if stage == "before telling":
        assert isinstance(q.s.turn(q.party), q.s.Search)
        q.s.acknowledge(q.start())
    assert "searchDelivery" not in checks_state.load_checks_state()
    assert q.s.turn(q.party) == q.s.Taking(result.name) and not q.read(q.sheet)["equipment"]
    process_action(take, q.party, {}, [])
    assert len(q.read(q.sheet)["acquisitions"]) == 1
    assert q.s.turn(q.party) is None


@pytest.mark.parametrize("field", ["searchDelivery", "searchRetells"])
def test_search_here_load_discards_trial_work_only_in_live_copy(quay, field):
    from updates.save_game_manager import SaveGameManager

    q = quay
    entry = q.s.turn(q.party).identity
    state = dict(checks_state._empty(), searchReveals=[entry])
    checks_state.write_checks_state(dict(state, **{field: {"old": entry}}))
    manager = SaveGameManager()
    ok, why = manager.create_save_game()
    assert ok, why
    folder = manager.list_save_games()[0]["save_folder"]
    saved = Path(manager.get_save_directory()) / folder / checks_state.CHECKS_STATE_PATH
    before = saved.read_bytes()
    ok, why = manager.restore_save_game(folder)
    assert ok, why
    assert checks_state.load_checks_state() == state
    assert saved.read_bytes() == before and q.s.turn(q.party) == q.s.Taking("Tide log")


@pytest.mark.parametrize("bad", [True, 0, 1, "false", "true", None])
def test_search_here_invalid_custody_is_not_a_grant(quay, bad):
    q = quay
    q.publish(dict(q.row, taken=bad))
    assert q.s.turn(q.party) is None and q.start() is False
    assert q.read(q.sheet)["equipment"] == []


@pytest.mark.parametrize("cause", ["no list", "revealed", "other place"])
def test_search_here_without_a_search_offer_is_inert(quay, cause):
    import json
    import main
    q = quay
    if cause == "no list":
        q.declaration.unlink()
    elif cause == "revealed":
        q.publish(dict(q.row, taken=False))
        q.s.acknowledge(q.start())
    else:
        q.party["worldConditions"]["currentLocationId"] = "Q2"
        q.write(Path("party_tracker.json"), q.party)
    assert q.s.turn(q.party) == (q.s.Taking("Tide log") if cause == "revealed" else None)
    for rest in ([], [dict(action="updateTime", parameters=dict(timeEstimate=5))]):
        raw = dict(narration="You inspect the desks.", actions=[q.s.ACTION] + rest)
        context = q.s.turn(q.party)
        ok, normalized = main._normalize_dm_candidate(json.dumps(raw), q.party, search=context)
        # Without context even an unsolicited action reaches review as on release.
        assert ok and json.loads(normalized["candidate"]) == (raw if context is None else dict(raw, actions=rest))
        assert q.s.begin(q.party, context, q.draft, "I search.") is False
    assert "searchDelivery" not in checks_state.load_checks_state() and not checks_state.pending_checks()


@pytest.mark.parametrize("action", ["gift", "grab", "mixed"])
def test_search_here_does_not_intercept_acquire_item(quay, action):
    import json
    import main
    from core.ai.action_handler import process_action

    q = quay
    take = dict(action="acquireItem", parameters=dict(characterName="Alix", catalogId=q.cid, quantity=1))
    actions = [q.s.ACTION, take] if action == "mixed" else [take]
    text = "The keeper gives you the log." if action == "gift" else "You pick up the log."
    assert q.s.turn(q.party)
    ok, out = main._normalize_dm_candidate(json.dumps(dict(narration=text, actions=actions)),
                                            q.party, search=q.s.turn(q.party))
    assert ok and json.loads(out["candidate"]) == dict(narration=text, actions=[take])
    process_action(take, q.party, {}, [])
    assert len(q.read(q.sheet)["acquisitions"]) == 1
    assert q.s.turn(q.party) is None and "searchDelivery" not in checks_state.load_checks_state()


@pytest.mark.parametrize("case", ["pend2", "miss", "duplicate"])
def test_search_here_leaves_checked_stock_to_the_adventure(quay, case):
    import json
    import main

    q = quay
    guard = dict(stat="skill:investigation", dc=15)
    q.publish(dict(q.row, concealment=guard),
              dict(q.row, locationId="Q2", catalogId="itemdef:module/north_quay/rope_end"))
    assert list(q.s.declared(q.party["module"])) == ["Q2"]
    assert q.s.turn(q.party) is None and q.start() is False
    assert not checks_state.pending_checks()
    params = dict(guard, characterName="Alix", reason="Inspect the clock.")
    assert "pending" in checks_runtime.stage_roll_check(params)
    if case != "pend2":
        outcome = checks_runtime.settle_pending_rolls("20" if case == "duplicate" else "1", [])["settlement"]
        assert outcome.score.success == (case == "duplicate")
    ok, out = main._normalize_dm_candidate(q.draft, q.party, search=q.s.turn(q.party))
    assert ok and json.loads(out["candidate"])["actions"] == [q.s.ACTION]
    assert q.start() is False and "searchDelivery" not in checks_state.load_checks_state() and not q.read(q.sheet)["equipment"]
    assert len(checks_state.pending_checks()) == int(case == "pend2")
    assert "searchScores" not in checks_state.load_checks_state()


def test_search_here_stock_evidence_same_on_repair(quay):
    import json
    import main
    from core.ai.conversation_utils import _location_context_message
    from core.managers.item_acquisition import loot_view, precheck_refusal

    q = quay
    def evidence():
        location = _location_context_message(q.party, "Q", "Q1")
        listing = loot_view(q.room, q.party["module"], q.party)
        return (json.loads(location["content"].split("\n", 1)[1]),
                main._validation_location_view(q.room, listing),
                precheck_refusal("Invalid catalog ID.", listing))

    q.declaration.unlink()
    ordinary = evidence()
    assert all(view["lootItems"][0]["catalogId"] == q.cid and
               view["doors"][0]["keyname"] == "Tide log" for view in ordinary[:2])
    assert q.cid in ordinary[2]
    for guard in ({}, dict(stat="skill:investigation", dc=15)):
        q.publish(dict(q.row, concealment=guard, beforeDiscovery=dict(dmInstructions="A lamp.")))
        assert evidence() == ordinary


def test_search_here_failed_telling_can_be_searched_again(quay):
    q = quay
    saved = q.sheet.read_bytes()
    first = q.start()
    q.s.acknowledge(first, shown=False)
    assert not checks_state.load_checks_state().get("searchReveals")
    again = q.start()
    assert again.name == first.name
    q.s.acknowledge(again)
    assert q.sheet.read_bytes() == saved and q.s.turn(q.party) == q.s.Taking(first.name)


@pytest.mark.parametrize("builds", [True, False])
@pytest.mark.parametrize("stage,expected", [
    ("absent", None), ("elsewhere", None), ("unreadable", None), ("checked", None),
    ("eligible", "Search"), ("telling", "Result"), ("revealed", "Taking"),
    ("picked up", None), ("unsupported auto", None),
])
def test_search_here_signatures_follow_the_request_context(quay, monkeypatch, stage, expected, builds):
    from core.managers.item_acquisition import execute_acquisition
    from utils import prompt_blocks, provider_gateway

    q = quay
    if stage == "absent":
        q.declaration.unlink()
    elif stage == "elsewhere":
        q.party["worldConditions"]["currentLocationId"] = "Q2"
    elif stage == "unreadable":
        q.declaration.write_text("{")
    elif stage == "checked":
        q.publish(dict(q.row, concealment=dict(stat="skill:investigation", dc=15)))
    elif stage == "unsupported auto":
        q.publish(dict(q.row, taken=True))
    elif stage in ("telling", "revealed", "picked up"):
        result = q.start()
        if stage != "telling":
            q.s.acknowledge(result)
        if stage == "picked up":
            assert execute_acquisition("Alix", None, 1, catalog_id=q.cid, party_tracker=q.party)["success"]
    context = result if stage == "telling" else q.s.turn(q.party)
    assert type(context) is (getattr(q.s, expected) if expected else type(None))

    monkeypatch.chdir(Path(__file__).resolve().parents[1])
    monkeypatch.setattr(provider_gateway, "in_play_builds_allowed", lambda: builds)
    signature = "  searchHere: {}\n"
    for role, pair in (("system_prompt", None), ("validation/validation_prompt", 1)):
        for suffix in (".txt", "_compressed.txt"):
            path = Path("prompts") / (role + suffix)
            lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
            assert lines.count(signature) == 2
            offered = prompt_blocks.apply_blocks(
                "".join(line for line in lines if not prompt_blocks._puzzle_line(line)), builds)
            baseline = offered.replace(signature, "")
            messages = [dict(role="system", content=prompt_blocks.load_prompt(path))]
            packet = q.s.packet(messages, context, pair=pair)
            assert packet[0]["content"] == (offered if expected else baseline)
            assert messages == [dict(role="system", content=baseline)]
            if not expected:
                assert packet is messages


@pytest.mark.parametrize("stage", ["none", "ask", "left", "pickup"])
@pytest.mark.parametrize("saved", [False, True])
@pytest.mark.parametrize("locked", [False, True])
@pytest.mark.parametrize("helped", [False, True])
@pytest.mark.parametrize("provider", ["openai", "lmstudio"])
def test_search_save_door_retry_order(quay, monkeypatch, stage, saved, locked, helped, provider):
    """Compare both actual dispatch packets with the same input without end notes."""
    import main
    import model_config
    from core.ai import rolling_turn_ids
    from core.managers import check_damage, check_doors

    class Sent(BaseException):
        pass

    def capture(task, *args, **kwargs):
        raise Sent(task, kwargs["messages"])

    monkeypatch.setattr(main, "capture_and_fanout", capture)
    monkeypatch.setattr(main, "_current_state_note", lambda: None)
    monkeypatch.setattr(main, "current_location_data", lambda *a, **kw: dict(quay.room, description="A quay."))
    monkeypatch.setattr(model_config, "MODEL_PROVIDER", provider)
    # Exercise the longer local pair with a trailing damage reminder too.
    hurt = "Hurt." if provider == "lmstudio" else None
    monkeypatch.setattr(check_damage, "live_receipt_and_reminder", lambda messages, *a, **kw: (messages, hurt))
    line = "I look around."
    history = [dict(role="system", content="Rules"), dict(role="user", content=line)]
    draft = '{"narration":"Here.","actions":[]}'
    norm = dict(candidate=draft, original_response=draft, fixed_response=draft, structure_message="")
    door = dict(role="system", content="Door methods.")
    retry = dict(role="system", content="Helped retry.")
    save = dict(role="system", content="Engine note: the game was saved after the player's previous line; that request is done.")
    search = None
    if stage == "ask":
        search = quay.s.turn(quay.party)
        assert search
    elif stage == "pickup":
        quay.publish(dict(quay.row, taken=False))
        found = quay.start()
        quay.s.acknowledge(found)
        search = quay.s.turn(quay.party)
        assert search == quay.s.Taking(found.name)
    elif stage != "none":
        search = quay.start()

    def send(active):
        monkeypatch.setattr(rolling_turn_ids, "previous_turn_saved", lambda history: active and saved)
        kw = dict(search=search if active else None,
                  door_turn=check_doors.TurnDoors((), ({}, {}), (door,) if active and locked else ()),
                  retry_note=retry["content"] if active and helped else None)
        with pytest.raises(Sent) as story:
            main._get_live_ai_response(history, **kw)
        with pytest.raises(Sent) as review:
            main.validate_ai_response(draft, line, "Validate", [], quay.party, normalization=norm,
                                      module_snapshot=dict(module_name=quay.party["module"], nodes={}),
                                      campaign_end=False, **kw)
        assert (story.value.args[0], review.value.args[0]) == ("T067", "T065")
        return story.value.args[1], review.value.args[1]

    story, review = send(False)
    actual_story, actual_review = send(True)
    tail = (3 if provider == "lmstudio" else 2) + int(bool(hurt))
    assert [m["content"] for m in review[-tail:][:2]] == [line, draft]
    end = ([door] if locked else []) + ([retry] if helped else [])
    ask = judge = []
    if stage == "ask":
        ask = [dict(role="system", content=quay.s.INSTRUCTION)]
        judge = [dict(role="system", content=quay.s.REVIEW_INSTRUCTION)]
    elif stage == "pickup":
        ask = judge = [dict(role="system", content=(
            "Engine note: The party has already found Tide log here and it lies within reach. "
            "That discovery is settled. If the player takes it now, record the pickup in the ordinary way "
            "with no search and no check. Anything this place says happens when it is taken still happens."))]
    result = stage == "left"
    assert actual_story == story + (search.messages(False) if result else ask) + end
    before = search.messages(True) if result else []
    if saved:
        before += judge + [save]
    assert actual_review == review[:-tail] + before + review[-tail:] + ([] if saved else judge) + end


@pytest.mark.parametrize("case", ["here", "away", "return", "fight", "check", "rest", "delivery",
                                  "held", "given away", "changed stock", "missing sheet", "checked"])
def test_search_here_pickup_requires_the_same_outstanding_find(quay, case):
    from core.managers import item_acquisition

    q = quay
    row = dict(q.row, taken=False)
    q.publish(row)
    result = q.start()
    assert result and isinstance(q.s.turn(q.party), q.s.Search)
    if case == "delivery":
        assert "searchDelivery" not in checks_state.load_checks_state()
        return
    q.s.acknowledge(result)
    if case in ("away", "return"):
        q.party["worldConditions"]["currentLocationId"] = "Q2"
        q.write(Path("party_tracker.json"), q.party)
        assert q.s.turn(q.party) is None
        if case == "return":
            q.party["worldConditions"]["currentLocationId"] = "Q1"
            q.write(Path("party_tracker.json"), q.party)
    elif case == "fight":
        q.party["worldConditions"]["activeCombatEncounter"] = "fight"
    elif case == "check":
        checks_state.add_pending(dict(characterName="Alix", stat="skill:investigation", dc=12))
    elif case == "rest":
        checks_state.hold_rest(dict(kind="short"))
    elif case in ("held", "given away"):
        assert item_acquisition.execute_acquisition("Alix", None, 1, catalog_id=q.cid,
                                                    party_tracker=q.party)["success"]
        sheet = q.read(q.sheet)
        if case == "held":
            del sheet["acquisitions"]
        else:
            sheet["equipment"].clear()
        q.write(q.sheet, sheet)
    elif case == "changed stock":
        path = Path("modules/North_Quay/areas/Q.json")
        area = q.read(path)
        area["locations"][0]["lootItems"] = []
        q.write(path, area)
    elif case == "missing sheet":
        q.sheet.unlink()
    elif case == "checked":
        q.publish(dict(row, concealment=dict(stat="skill:investigation", dc=12)))
    before = checks_state.load_checks_state()
    notice = q.s.turn(q.party)
    assert notice == (q.s.Taking("Tide log") if case in ("here", "return") else None)
    assert q.start() is False and checks_state.load_checks_state() == before


def test_search_here_pickup_note_cannot_reopen_search(quay, monkeypatch):
    import json
    import main
    from types import SimpleNamespace
    from core.nql import event_xp
    from utils.capture.live_provider_call import LiveTurnScope

    q = quay
    q.publish(dict(q.row, taken=False))
    q.s.acknowledge(q.start())
    line = "I take the log."
    draft = dict(narration="You collect the log.", actions=[dict(
        action="acquireItem", parameters=dict(characterName="Alix", catalogId=q.cid, quantity=1))])
    sent = []

    def capture(task, *args, **kw):
        messages = kw["messages"]
        sent.append(task)
        assert messages[-1] == q.s.packet([], q.s.Taking("Tide log"))[0]
        if task == "T067":
            text = q.draft if len(sent) == 1 else json.dumps(draft)
        else:
            assert task == "T065"
            assert json.loads(messages[-2]["content"])["actions"] == ([] if len(sent) == 2 else draft["actions"])
            text = json.dumps(dict(valid=len(sent) == 4, category="other", reason="Try again."))
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))], sent_messages=None)

    monkeypatch.setattr(main, "capture_and_fanout", capture)
    monkeypatch.setattr(event_xp, "freeze", lambda *a, **kw: None)
    monkeypatch.setattr(main, "_current_state_note", lambda: None)
    monkeypatch.setattr(main, "_build_dm_review_request", lambda history, *a, **kw: list(history))
    monkeypatch.setattr(main, "status_retrying", lambda *a: None)
    monkeypatch.setattr(main.status_manager, "update_status", lambda *a, **kw: None)
    result = main._review_dm_candidate(
        None, accepted_history=[dict(role="user", content=line)], player_input=line, party=q.party,
        validation_prompt="V", npc_voice_batch=None, invocation_claim=None, live_turn_scope=LiveTurnScope(),
        path_manager=None, location_graph=None, search=q.s.turn(q.party), campaign_end=False, player_turn=True,
        turn_roster={}, module_snapshot=dict(module_name=q.party["module"], nodes={}, edges={}, read_errors=[]))
    assert result["status"] == "accepted" and json.loads(result["candidate"]) == draft
    assert sent == ["T067", "T065"] * 2 and "searchDelivery" not in checks_state.load_checks_state()


@pytest.mark.parametrize("step", ["search", "result", "pickup"])
@pytest.mark.parametrize("interrupted", [False, True])
def test_search_here_late_correction_keeps_only_current_context(quay, monkeypatch, step, interrupted):
    import main

    q = quay
    line = "I search."
    history = [dict(role="user", content=line)]
    if step == "pickup":
        q.s.acknowledge(q.start())
    context = q.s.turn(q.party)
    if step == "result":
        context = q.start()
        history.append(dict(role="assistant", content=q.draft))
    monkeypatch.setattr(main, "validate_json_structure", lambda *a, **kw: (False, None, "shape"))
    rejected = main.process_ai_response(
        q.draft, q.party, q.room, history, player_input=line, turn_roster={},
        review_context=dict(search=context, player_turn=True, player_line=line))
    assert rejected["status"] == "invalid_transition_actions" and rejected["search"] is context
    if interrupted:
        q.party["worldConditions"]["activeCombatEncounter"] = "fight"
        q.write(Path("party_tracker.json"), q.party)

    def correct(candidate, **kw):
        assert kw["search"] is context and kw["accepted_history"] == history[:1]
        return dict(status="accepted", candidate=candidate, search=kw["search"],
                    review_feedback=[], approved_transition_plan=None)

    review = Mock(side_effect=correct)
    apply = Mock(return_value=dict(status="continue"))
    monkeypatch.setattr(main, "_review_dm_candidate", review)
    monkeypatch.setattr(main, "process_ai_response", apply)
    monkeypatch.setattr(main, "load_validation_prompt", lambda: "V")
    monkeypatch.setattr(main, "location_graph", None, raising=False)
    result, *_ = main.resolve_retryable_ai_result(rejected, q.party, q.room, history, player_input=line)
    if interrupted:
        assert result["status"] == "stale_discarded"
        review.assert_not_called()
        apply.assert_not_called()
    else:
        assert result["status"] == "continue"
        assert review.call_count == apply.call_count == 1
        assert apply.call_args.kwargs["review_context"]["search"] is context


def test_search_here_discard_failure_does_not_refuse_load(quay, monkeypatch):
    from updates.save_game_manager import SaveGameManager

    q = quay
    manager = SaveGameManager()
    checks_state.write_checks_state(dict(checks_state._empty(), searchDelivery={"old": True}))
    assert manager.create_save_game()[0]
    folder = manager.list_save_games()[0]["save_folder"]
    monkeypatch.setattr(checks_state, "discard_search_work", Mock(side_effect=OSError("unavailable")))
    ok, why = manager.restore_save_game(folder)
    assert ok, why
    checks_state.discard_search_work.assert_called_once()
    assert q.s.turn(q.party) is None and not q.s.acknowledgments_due()
    assert q.start() is False and not q.read(q.sheet)["equipment"]


@pytest.mark.parametrize("case", ["ordinary", "named", "zero", "pair", "badIndex", "hidden", "key", "badSecond", "exception"])
def test_uncovered_door_report_only(tmp_path, monkeypatch, case):
    import json
    from core.generators import module_generator as maker
    from core.generators.area_levels import write_area_levels

    monkeypatch.chdir(tmp_path)
    folder, name = _levelled_forges(tmp_path, levels=(1, 1))
    master = folder / "areas/R001_BU.json"
    doc = json.loads(master.read_bytes())
    faces = []
    for room, other in zip(doc["locations"], ["A02", "A01"]):
        d = dict(name="Grate", type="regular", trapped=False, locked=True, lockDC=0 if case == "zero" else 13,
                 breakDC=0, keyname="Latch" if case == "named" else "")
        room.update(doors=[dict(d, locked=False), dict(d, type="secret"), dict(d, trapped=True), d],
                    connectivity=[other])
        faces.append(dict(locationId=room["locationId"], to=other, doorIndex=3,
                          methods=[dict(id="pick", stat="check:dexterity")]))
    master.write_text(json.dumps(doc))
    path = folder / "module_declaration.json"
    decl = json.loads(path.read_bytes())
    pair = dict(id="gate", faces=faces)
    if case in ("pair", "badIndex", "hidden", "key", "badSecond"):
        decl["doorPairs"] = [pair]
    if case == "badIndex":
        faces[1]["doorIndex"] = 99
    if case == "hidden":
        decl["hiddenWays"] = [{"from": "A02", "to": "A01"}]
    if case == "badSecond":
        decl["doorPairs"].append(pair)
    if case == "key":
        pair["keyCatalogIds"] = ["itemdef:module/fake/latch"]
    if case == "exception":
        monkeypatch.setattr(maker, "uncovered_doors", lambda *_: 1/0)
    path.write_text(json.dumps(decl))
    before = master.read_bytes(), path.read_bytes()
    write_area_levels(folder, name)
    assert before == (master.read_bytes(), path.read_bytes())
    report = folder / "validation_report.json"
    rows = json.loads(report.read_bytes()).get("doorAdvisories", []) if report.exists() else []
    if case == "pair":
        assert rows == []
    elif case == "exception":
        assert rows == [dict(code="detectorFailed", detector="uncovered_doors")]
    else:
        reason = dict(named="namedAlternative", zero="noPositiveDC", ordinary="noUsablePair", key="unknownKey",
                      hidden="hiddenOrRepeatedFace", badSecond="invalidPair", badIndex="invalidFace")[case]
        assert rows == [dict(code="uncoveredDoor", areaId="R001", locationId=x, doorIndex=3, reasons=[reason])
                        for x in ("A01", "A02")]


@pytest.mark.parametrize("case", [
    "both", "single", "key", "unknownKey", "ambiguousKey", "unequalKeys", "oneWay", "repeatRoad",
    "hidden", "secret", "trapped", "trapRecord", "unlocked", "missingDC", "nameless", "stale",
    "skill", "conditional", "unclear", "badStat", "badRef", "notReciprocal", "missing", "malformed",
    "partial", "providerFailure", "ceiling", "otherProvider", "duplicateEdge", "preexisting",
    "citedSkill", "filteredSecond", "conflictingVotes", "unassigned", "unoffered", "duplicateJson",
    "nestedDuplicate", "mixedRefusal", "incomplete", "complete", "unknownLock",
    "omittedSkill", "farCheck", "missingChecks", "nullChecks", "malformedChecks",
    "masterCheck", "playCheck", "playNull", "playMissing", "differentChecks", "playLock", "playBit",
    "playType", "missingRoom", "duringCall",
])
def test_generated_door_binding(tmp_path, monkeypatch, case):
    import json
    from types import SimpleNamespace
    from core.generators import module_generator as maker
    from core.generators.area_levels import write_area_levels
    from core.managers import check_doors
    from utils import build_inputs
    from utils.capture import live_provider_call as live
    from utils.openai_usage_tracker import module_build_usage_scope

    monkeypatch.chdir(tmp_path)
    folder, name = _levelled_forges(tmp_path, levels=(1, 1))
    (tmp_path / "party_tracker.json").write_text(json.dumps(dict(module=name, partyMembers=["Alix"], partyNPCs=[])))
    (tmp_path / "characters").mkdir(exist_ok=True)
    (tmp_path / "characters/alix.json").write_text('{"name":"Alix","equipment":[]}')
    path = folder / "module_declaration.json"
    decl = json.loads(path.read_bytes())
    if case == "hidden":
        decl["hiddenWays"] = [{"from": "A02", "to": "A01"}]
    if case == "preexisting":
        decl["doorPairs"] = []
    path.write_text(json.dumps(decl))
    pack = maker.item_pack(name)
    pack["items"] = [dict(itemKey="iron_ring", name="Iron Ring", description="A flat iron ring.",
                          kind="miscellaneous", magical=False, consumable=False, equipment=None, heal=None)]
    if case == "ambiguousKey":
        pack["items"].append(dict(pack["items"][0], itemKey="other_ring"))
    (folder / "module_items.json").write_text(json.dumps(pack))
    area = json.loads((folder / "areas/R001_BU.json").read_bytes())
    for place in area["locations"]:
        place.setdefault("connectivity", [])
    a, b = area["locations"][:2]
    for i, (room, dest) in enumerate(((a, "A02"), (b, "A01"))):
        door = dict(name=("Copper Grate", "Bolted Screen")[i], type="regular", locked=True,
                    trapped=False, trap="", keyname="", lockDC=12+i, breakDC=16+i)
        if case in ("key", "ambiguousKey", "unequalKeys"):
            door["keyname"] = ("Iron Ring", "Key: Iron Ring")[i]
        if case == "unknownKey":
            door["keyname"] = "iron ring"
        if case == "single" and i == 0:
            door["lockDC"] = 0
        room.update(doors=[dict(door, locked=False), door], connectivity=[dest], dcChecks=[])
        if case in ("duplicateEdge", "filteredSecond", "conflictingVotes", "unassigned"):
            room["doors"].append(dict(door))
    if case == "farCheck":
        b["dcChecks"] = ["An unrelated check."]
    if case == "missingChecks":
        del a["dcChecks"]
    if case == "nullChecks":
        b["dcChecks"] = None
    if case == "malformedChecks":
        a["dcChecks"] = {}
    if case in ("citedSkill", "omittedSkill"):
        a["dcChecks"] = ["Dexterity (Sleight of Hand) DC 12 to pick the grate."]
    if case == "unknownLock":
        a["doors"][0].update(locked=True, type="barred")
    if case == "unoffered":
        a["doors"][0].update(locked=True, keyname="Unlisted")
    if case == "oneWay":
        b["connectivity"] = []
    if case == "repeatRoad":
        b["connectivity"] *= 2
    if case == "secret":
        b["doors"][0]["type"] = "hidden"
    b["doors"][1].update({
        "trapped": dict(trapped=True), "trapRecord": dict(trap="Wire"), "unlocked": dict(locked=False),
        "missingDC": dict(lockDC=0, breakDC=0), "nameless": dict(name=""), "unequalKeys": dict(keyname=""),
    }.get(case, {}))
    skill = "Dexterity (Sleight of Hand) DC 13 to pick the screen."
    if case in ("masterCheck", "differentChecks"):
        b["dcChecks"] = [skill]
    (folder / "areas/R001_BU.json").write_text(json.dumps(area))
    if case == "playCheck":
        b["dcChecks"] = [skill]
    if case == "playNull":
        b["dcChecks"] = None
    if case == "playMissing":
        del b["dcChecks"]
    if case == "masterCheck":
        b["dcChecks"] = []
    if case == "differentChecks":
        b["dcChecks"] = ["A different check."]
    if case == "playLock":
        b["typedFacts"] = dict(version=1, locks=[dict(name="Screen", lockDC=13)])
    if case == "playBit":
        b["doors"][1]["locked"] = False
    if case == "playType":
        b["doors"][1]["locked"] = 1
    if case == "missingRoom":
        area["locations"].remove(b)
    if case == "stale":
        b["doors"][1]["lockDC"] += 1
    (folder / "areas/R001.json").write_text(json.dumps(area))
    before = {f: f.read_bytes() for f in folder.rglob("*.json")}
    calls = []
    monkeypatch.setattr(build_inputs, "build_provider", lambda: "gemini" if case == "otherProvider" else "openai")
    if case == "ceiling":
        scope = live.BuildProviderScope(ceiling=0)
        monkeypatch.setattr(live, "get_live_provider_scope", lambda: scope)

    def answer(task, client, **kw):
        calls.append((task, kw))
        if case == "duringCall":
            b["dcChecks"] = [skill]
            played = folder / "areas/R001.json"
            played.write_text(json.dumps(area))
            before[played] = played.read_bytes()
        if case == "providerFailure":
            usage.connection.record_failure("no_answer", "openai", reissued=True)
            raise TimeoutError
        if case == "missing":
            return None
        options = json.loads(kw["messages"][1]["content"])["options"]
        votes = {}
        for ref, offer in options.items():
            votes[ref] = dict(opposite=offer["opposites"][int(ref[1:]) % 2] if case == "duplicateEdge"
                              else offer["opposites"][0])
            for method in offer["methods"]:
                votes[ref][method] = dict(checkRef="none", choice=maker._DOOR_STATS[method])
        if case == "citedSkill":
            votes["F1"]["pick"]["checkRef"] = "R0_0"
        if case in ("filteredSecond", "conflictingVotes", "unassigned"):
            for vote, other in zip(votes.values(), ("F3", "F4", "F1", "F2")):
                vote["opposite"] = other
            if case == "filteredSecond":
                votes["F1"]["pick"]["choice"] = "skill"
            if case == "conflictingVotes":
                votes["F1"]["opposite"] = "F4"
            if case == "unassigned":
                votes["F1"]["opposite"] = votes["F3"]["opposite"] = "none"
        if case in ("skill", "conditional", "unclear", "badStat"):
            votes["F2"]["pick"]["choice"] = case
        if case == "badRef":
            votes["F2"]["force"]["checkRef"] = "R7_0"
        if case == "notReciprocal":
            votes["F2"]["opposite"] = "none"
        if case == "partial":
            del votes["F1"]["force"]
        text = "{" if case == "malformed" else json.dumps(votes)
        if case == "duplicateJson":
            text = '{"F1":null,' + text[1:]
        if case == "nestedDuplicate":
            text = text.replace('"opposite":', '"opposite":"none","opposite":', 1)
        if case in ("mixedRefusal", "incomplete", "complete"):
            events = [SimpleNamespace(type="response.output_text.delta", delta=text, output_index=0)]
            if case == "mixedRefusal":
                events.append(SimpleNamespace(type="response.refusal.delta", delta="refused", output_index=1))
            status = "incomplete" if case == "incomplete" else "completed"
            terminal = SimpleNamespace(status=status, incomplete_details=SimpleNamespace(reason="content_filter")
                                       if status == "incomplete" else None)
            events.append(SimpleNamespace(type="response." + status, response=terminal))
            responses = SimpleNamespace(create=lambda **kwargs: events)
            return maker.api_client._responses_stream_completion(
                SimpleNamespace(responses=responses), kw["messages"], kw["model"], None, True,
                kw["response_format"], None, require_terminal=kw.get("require_terminal", False))
        return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=text))])

    monkeypatch.setattr(maker, "capture_and_fanout", answer)
    with module_build_usage_scope() as usage:
        usage.connection.armed = True
        write_area_levels(folder, name, location_declarations={})
        assert usage.connection.stopped_class is None
    if case == "ceiling":
        assert scope.end_reason is None
    expected_call = case in {"both", "single", "key", "secret", "duringCall", "skill", "conditional", "unclear",
                             "badStat", "badRef", "notReciprocal", "missing", "malformed", "partial",
                             "providerFailure", "duplicateEdge", "filteredSecond", "conflictingVotes",
                             "unassigned", "unoffered", "duplicateJson", "nestedDuplicate", "mixedRefusal",
                             "incomplete", "complete", "unknownLock"}
    assert len(calls) == int(expected_call)
    if calls:
        assert calls[0][0] == "T026" and calls[0][1]["_single_attempt"] is True
    assert all(p.read_bytes() == raw for p, raw in before.items() if p != path)
    if case not in ("both", "single", "key", "complete"):
        assert path.read_bytes() == before[path]
        assert not check_doors.pairs(name)
        issues = json.loads((folder / "validation_report.json").read_bytes())["doorAdvisories"]
        assert any(r.get("locationId") == "A01" and r["doorIndex"] == 1 for r in issues)
        differing_checks = {"masterCheck", "playCheck", "playNull", "playMissing", "differentChecks", "duringCall"}
        if case in differing_checks or case in ("stale", "playLock", "playBit", "playType", "missingRoom"):
            assert {r["locationId"] for r in issues if "roomCopyMismatch" in r["reasons"]} == {"A01", "A02"}
        if case in differing_checks or case in ("omittedSkill", "citedSkill", "farCheck", "missingChecks",
                                               "nullChecks", "malformedChecks"):
            assert {r["locationId"] for r in issues if "endpointDcChecks" in r["reasons"]} == {"A01", "A02"}
            assert not check_doors.for_turn(dict(module=name, worldConditions=dict(currentLocationId="A01"))).notes
        return
    result = json.loads(path.read_bytes())
    pair, = result.pop("doorPairs")
    assert result == decl
    assert pair.get("keyCatalogIds", []) == (["itemdef:module/" + pack["namespace"] + "/iron_ring"] if case == "key" else [])
    assert not list(maker.uncovered_doors(folder))
    faces = check_doors.pairs(name)[pair["id"]]["faces"]
    for i, here in enumerate(("A01", "A02")):
        face = faces[here]
        assert face["doorIndex"] == 1 and face["methods"]["force"] == dict(stat="check:strength", dc=16+i)
        both = i == 1 or case != "single"
        if both:
            assert face["methods"]["pick"] == dict(stat="check:dexterity", dc=12+i)
        turn = check_doors.for_turn(dict(module=name, worldConditions=dict(currentLocationId=here)))
        assert len(turn.notes) == 1 + int(both)
        if both:
            assert turn.notes[1]["content"] == check_doors._ways(face["methods"], case == "key")


def test_generated_door_binding_keeps_independent_pair():
    from core.generators import module_generator as maker

    rooms = []
    door = dict(type="heavy", name="Gate", locked=True, trapped=False, trap="", keyname="", breakDC=12, lockDC=14)
    for loc, roads in (("A", ["B"]), ("B", ["A", "C"]), ("C", ["B"])):
        rooms.append(dict(locationId=loc, connectivity=roads, dcChecks=[], doors=[door] * len(roads)))
    packet = maker._door_packet(rooms, [], [])
    votes = {ref: dict(opposite=opposite, force=dict(choice="check:strength", checkRef="none"),
                       pick=dict(choice="check:dexterity", checkRef="none"))
             for ref, opposite in zip(packet["options"], ["F2", "F1", "F4", "F3"])}
    schema = maker._door_schema(packet)
    assert not maker._door_candidates(packet, schema, dict(list(votes.items())[:2]), 1, {}, {})
    for fault in ("skill", "conditional", "malformed", "checkedEndpoint", "wrongSite"):
        votes["F3"]["pick"] = dict(choice=fault, checkRef="none")
        if fault == "checkedEndpoint":
            rooms[2]["dcChecks"] = ["Dexterity (Sleight of Hand) DC 14 to pick the gate."]
            packet = maker._door_packet(rooms, [], [])
            schema = maker._door_schema(packet)
            votes["F3"]["pick"] = dict(choice="check:dexterity", checkRef="none")
        if fault == "wrongSite":
            # A check on another possible opposite cannot govern the B-C lock.
            rooms[2]["dcChecks"] = []
            rooms[1]["connectivity"].append("D")
            rooms.append(dict(locationId="D", connectivity=["B"], dcChecks=["A check"], doors=[door]))
            packet = maker._door_packet(rooms, [], [])
            schema = maker._door_schema(packet)
            votes["F5"] = dict(votes["F1"], opposite="none")
            votes["F3"]["pick"] = dict(choice="check:dexterity", checkRef="R3_0")
        if fault == "malformed":
            assert not maker._door_candidates(packet, schema, votes, 1, {}, {})
            continue
        pair, = maker._door_candidates(packet, schema, votes, 1, {}, {})
        assert [f["locationId"] for f in pair["faces"]] == ["A", "B"]


@pytest.mark.parametrize("checked", ["middle", "end", "mixedCopies"])
def test_door_call_keeps_whole_mixed_area_or_skips_all(tmp_path, monkeypatch, checked):
    import hashlib
    import json
    from types import SimpleNamespace
    from core.generators import module_generator as maker
    from utils import build_inputs

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(build_inputs, "build_provider", lambda: "openai")
    name = "River_Orchard"
    folder = tmp_path / "modules" / name
    (folder / "areas").mkdir(parents=True)
    rooms = []
    door = dict(type="heavy", name="Gate", locked=True, trapped=False, trap="", keyname="", breakDC=12, lockDC=14)
    for loc, roads in (("A01", ["A02"]), ("A02", ["A01", "A03"]), ("A03", ["A02"])):
        rooms.append(dict(locationId=loc, connectivity=roads, dcChecks=[], doors=[door] * len(roads)))
    rooms[1 if checked == "middle" else 2]["dcChecks"] = ["Dexterity (Sleight of Hand) DC 14 to pick the gate."]
    (folder / "areas/R001_BU.json").write_text(json.dumps(dict(areaId="R001", locations=rooms)))
    if checked == "mixedCopies":
        rooms[2]["dcChecks"] = []
    (folder / "areas/R001.json").write_text(json.dumps(dict(areaId="R001", locations=rooms)))
    path = folder / "module_declaration.json"
    path.write_text(json.dumps(dict(format="neq-module-declaration", version=1, module=name)))
    before = path.read_bytes()
    requests = []

    def reply(task, client, **kw):
        requests.append([kw["messages"], kw["response_format"]])
        votes = {ref: dict(opposite=other, force=dict(choice="check:strength", checkRef="none"),
                           pick=dict(choice="check:dexterity", checkRef="none"))
                 for ref, other in zip(["F1", "F2", "F3", "F4"], ["F2", "F1", "F4", "F3"])}
        return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=json.dumps(votes)))])

    monkeypatch.setattr(maker, "capture_and_fanout", reply)
    issues = {}
    maker.publish_door_pairs(folder, name, issues)
    if checked == "middle":
        assert not requests and path.read_bytes() == before
        assert issues == {slot: "endpointDcChecks" for slot in [("A01", 0), ("A02", 0), ("A02", 1), ("A03", 0)]}
        return
    request, = requests
    # Frozen messages and strict schema for this mixed area on bb2c92c1.
    raw = json.dumps(request, ensure_ascii=True, separators=(",", ":")).encode()
    assert hashlib.sha256(raw).hexdigest() == "413a129ade7594f92f0a93115cb0591527b26ba74bbb97256b1ed9aa9d62630a"
    pair, = json.loads(path.read_bytes())["doorPairs"]
    assert [f["locationId"] for f in pair["faces"]] == ["A01", "A02"]
    reason = ("endpointDcChecks", "roomCopyMismatch") if checked == "mixedCopies" else "endpointDcChecks"
    assert issues == {("A02", 1): reason, ("A03", 0): reason}


@pytest.mark.parametrize("case", [
    "renameMaster", "renamePlayable", "wrongMasterId", "wrongPlayableId", "noMaster", "noPlayable",
    "duplicateMaster", "duplicatePlayable", "extraMasterRoom", "extraPlayableRoom", "crossArea",
    "badMaster", "badPlayable", "legacyPlayable", "renameAfterSend", "duplicateAfterSend",
])
def test_generated_door_resolves_exact_room_copies(tmp_path, monkeypatch, case):
    import json
    from types import SimpleNamespace
    from core.generators import module_generator as maker
    from core.generators.area_levels import write_area_levels
    from core.managers import check_doors, current_location
    from utils import build_inputs

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(build_inputs, "build_provider", lambda: "openai")
    folder, name = _levelled_forges(tmp_path, levels=(1, 1))
    master = folder / "areas/R001_BU.json"
    playable = folder / "areas/R001.json"
    for meta in ("module_context.json", "module_context_BU.json"):
        (folder / meta).write_text(json.dumps(dict(locations={"A01": {}, "A02": {}})))
    declaration = folder / "module_declaration.json"
    before = declaration.read_bytes()
    area = json.loads(master.read_bytes())
    door = dict(name="Screen", type="regular", trapped=False, trap="", locked=True,
                keyname="", lockDC=13, breakDC=17)
    for room in area["locations"]:
        room.setdefault("connectivity", [])
    for room, dest in zip(area["locations"], ["A02", "A01"]):
        room.update(doors=[door], connectivity=[dest], dcChecks=[])
    skill = "Dexterity (Sleight of Hand) DC 13 to pick the screen."
    for path, side in ((master, "Master"), (playable, "Playable")):
        doc = dict(area, areaId="R002" if case == "wrong" + side + "Id" else "R001")
        doc = json.loads(json.dumps(doc))
        if (case, side) in (("renameMaster", "Playable"), ("renamePlayable", "Master")):
            doc["locations"][1]["dcChecks"] = [skill]
        if case == "extra" + side + "Room":
            doc["locations"].append(doc["locations"][1])
        path.write_text("{" if case == "bad" + side else json.dumps(doc))
        if case == "rename" + side:
            path.rename(path.with_name(path.name.replace("R001", "R002")))
        elif case == "no" + side:
            path.unlink()
        elif case == "duplicate" + side:
            (folder / path.name).write_bytes(path.read_bytes())
    if case == "crossArea":
        playable.rename(folder / "areas/R002.json")
        (folder / "areas/R002.json").write_text(json.dumps(dict(area, areaId="R002")))
    if case == "legacyPlayable":
        playable.rename(folder / playable.name)

    calls = []

    def answer(task, client, **kw):
        calls.append(task)
        if case == "renameAfterSend":
            master.rename(master.with_name("R002_BU.json"))
        if case == "duplicateAfterSend":
            (folder / playable.name).write_bytes(playable.read_bytes())
        votes = {ref: dict(opposite=other, force=dict(choice="check:strength", checkRef="none"),
                           pick=dict(choice="check:dexterity", checkRef="none"))
                 for ref, other in (("F1", "F2"), ("F2", "F1"))}
        return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=json.dumps(votes)))])

    monkeypatch.setattr(maker, "capture_and_fanout", answer)
    write_area_levels(folder, name, location_declarations={})
    assert calls == (["T026"] if case in ("legacyPlayable", "renameAfterSend", "duplicateAfterSend") else [])
    party = dict(module=name, worldConditions=dict(currentAreaId="R001", currentLocationId="A02"))
    if case == "legacyPlayable":
        assert current_location.read_current_location(party).status == "ok"
        assert len(check_doors.for_turn(party).notes) == 2
        return
    if case == "renameMaster":
        assert current_location.read_current_location(party).location["dcChecks"] == [skill]
    assert declaration.read_bytes() == before
    assert not check_doors.for_turn(party).notes
    rows = json.loads((folder / "validation_report.json").read_bytes())["doorAdvisories"]
    assert any(r["code"] == "roomCopyMismatch" or "roomCopyMismatch" in r.get("reasons", []) for r in rows)


@pytest.mark.parametrize("reason", [
    "kept", "continuation", "check_note", "failed", "campaign", "quest_note", "combat",
    "pending", "settled", "settlement", "readerUnavailable", "providerError", "unknown",
])
def test_restart_once_input_gate(reason):
    from utils.capture.review_restart import eligible

    roll = dict(pending=False, settled=False)
    facts = dict(kept=False, continuation=False, check_note="", failed=False, campaign=False,
                 quest_note="", combat="")
    assert eligible(roll, **facts)
    if reason == "unknown":
        roll.clear()
    else:
        (facts if reason in facts else roll)[reason] = True
    assert not eligible(roll, **facts)


@pytest.mark.parametrize("case,expected", [
    ("first", 6), ("second", 7), ("stock", 7), ("accepted", 1), ("budget", 5),
    ("one_pair", 6), ("before", 5), ("during", 6), ("late_review", 6), ("changed", 5),
    ("load", 6), ("reset", 6), ("quit", 6), ("save", 6), ("guardian", 1),
    ("provider", 5), ("transport", 5), ("transaction", 5), ("campaign_end", 5),
    ("followup", 5), ("resume_request", 5), ("answered_check", 5), ("repeat", 5),
    ("reward", 5), ("uncertain", 5), ("read_error", 5), ("helper", 5),
    ("damaged", 5), ("pending_check", 5), ("pending_rest", 5), ("pending_delivery", 5),
    ("item_score", 5), ("live_damage", 5), ("retry_note", 5), ("early_commit", 5),
    ("departures", 5), ("unknown_wire", 5), ("restart_provider_error", 6), ("restart_helper", 6), ("epoch", 6),
])
def test_restart_once_review(monkeypatch, tmp_path, case, expected):
    """Five real semantic rejections. The seam substitutes only the transport and world."""
    import json
    from types import SimpleNamespace
    import main
    from core.combat import invocation
    from core.npc import party_guardian
    from core.nql import event_xp, puzzle_rewards
    from utils.capture import live_provider_call as live, review_restart as rr

    monkeypatch.setenv("NEQ_MULTI_MODEL_CAPTURE", "0")
    monkeypatch.chdir(tmp_path)
    saved = []
    scope = live.LiveTurnScope()
    scope.ceiling = {"budget": 11, "one_pair": 12}.get(case, 24)
    monkeypatch.setattr(live, "get_live_provider_scope", lambda: scope)
    monkeypatch.setattr(invocation, "require_current_invocation", lambda _: None)
    monkeypatch.setattr(main, "_dm_fail_forward_line", lambda *a: "stock")
    monkeypatch.setattr(main, "_review_check_receipt", lambda *a, **kw: None)
    monkeypatch.setattr(main, "_build_dm_review_request", lambda h, draft, feedback, *a, **kw:
                        h + [dict(draft=draft, feedback=list(feedback))])
    monkeypatch.setattr(main, "status_retrying", lambda *a: None)
    monkeypatch.setattr(main.status_manager, "update_progress", lambda *a: None)
    if case == "damaged":
        monkeypatch.setattr(checks_state, "search_state", Mock(side_effect=OSError))
    if case in ("pending_rest", "pending_check"):
        data = {"pending": [1], "results": []} if case == "pending_check" else {
            "pending": [], "results": [], "pendingRest": {}}
        monkeypatch.setattr(checks_state, "search_state", lambda: data)
    if case == "pending_delivery":
        from core.managers import search_here
        monkeypatch.setattr(search_here, "acknowledgments_due", lambda: True)
    if case == "retry_note":
        monkeypatch.setattr(main, "_turn_retry_note", lambda *a: "already helped")
    if case == "departures":
        monkeypatch.setattr(main.party_helpers, "has_departure_notes", lambda: True)
    if case == "early_commit":
        scope.reply_shown = True
    if case == "live_damage":
        monkeypatch.setattr(live, "get_live_turn_scope", lambda: scope)
        scope.check_damage_packet = {"told": True}
    if case == "item_score":
        def score(actions, scores, last):
            scores["x"] = 1
            return None, False
        monkeypatch.setattr(main, "_item_use_check", score)
    if case == "transaction":
        monkeypatch.setattr(main, "_refusal_line", lambda *a: "specific")
    if case == "guardian":
        monkeypatch.setattr(party_guardian, "review_party_membership", Mock(return_value=None))
    event = None
    if case in ("reward", "uncertain", "read_error"):
        from dataclasses import make_dataclass
        event = make_dataclass("Event", [("reward_note", str)], namespace={"puzzles": True, "eligible": ()})("")
        monkeypatch.setattr(puzzle_rewards, "turn_note", Mock(
            return_value=("reward", ["id"]), side_effect=OSError if case == "read_error" else None))
        ack = Mock(return_value=case == "reward")
        monkeypatch.setattr(puzzle_rewards, "acknowledge_delivery", ack)
        monkeypatch.setattr(event_xp, "settled_before_travel", lambda *a: 0)
        monkeypatch.setattr(main, "_foes_still_here", lambda *a: None)
    monkeypatch.setattr(event_xp, "freeze", lambda *a, **kw: event)
    line = "I look around."
    wires = []
    calls = []

    def dispatch(task, messages):
        gate = rr.current.get()
        if gate and case != "unknown_wire":
            if task == "T067" and gate.stock and case == "before":
                gate.deadline = 0
            messages, _ = gate.packet(task, scope, messages, dict(_usage_invocation_id=str(len(calls))))
        assert scope.claim_provider_generation()
        calls.append(task)
        return json.dumps(messages)

    def tell(history, **kw):
        if case == "changed" and len(wires) == 5:
            history = history + [dict(changed=True)]
        wires.append(dispatch("T067", history))
        if len(wires) == 6:
            if case in ("load", "reset", "quit"):
                scope.request_supersession("restore" if case == "load" else case)
            if case == "epoch":
                monkeypatch.setattr(live, "game_epoch", lambda: -1)
            if case == "restart_provider_error":
                raise OSError()
            if case == "restart_helper":
                dispatch("T114", [])
            if case == "during":
                rr.current.get().deadline = 0
            if case == "save":
                live.queue_live_save(lambda: "saved", saved.append, scope=scope)
        return json.dumps(dict(narration="Draft %d" % len(wires), actions=[]))

    def review(text, *args, **kw):
        dispatch("T065", [text])
        if case == "provider":
            scope.shared_quiet_retry_used = True
        if case == "transport":
            scope.turn_resends = 1
        if case == "helper" and rr.current.get():
            rr.current.get().packet("T114", scope, [], {})
        if case == "late_review" and len(wires) == 6:
            rr.current.get().deadline = 0
        if len(wires) == {"accepted": 1, "second": 7, "stock": 8, "one_pair": 7}.get(case, 6):
            return True, text
        return False, "Correction %d" % len(wires), "other"

    monkeypatch.setattr(main, "_get_live_ai_response", tell)
    monkeypatch.setattr(main, "validate_ai_response", review)
    party = dict(module="Old_World", partyMembers=[], partyNPCs=[],
                 worldConditions=dict(currentAreaId="R", currentLocationId="R01"))
    args = dict(accepted_history=[dict(role="user", content=line)], player_input=line, party=party,
                validation_prompt="V", npc_voice_batch=None, invocation_claim=SimpleNamespace(logical_invocation_id="a"),
                live_turn_scope=scope, path_manager=None, location_graph=None,
                module_snapshot=dict(module_name="Old_World", nodes={}, edges={}, read_errors=[]),
                campaign_end=case == "campaign_end", turn_roster={}, player_turn=case != "followup",
                resume_request=case == "resume_request", answered_check=case == "answered_check",
                restart_allowed=main._lost_words_offer_due("review_exhausted", line, line if case == "repeat" else None))
    if case in ("load", "reset", "quit"):
        with pytest.raises(live.LiveProviderSuperseded):
            main._review_dm_candidate(None, **args)
    else:
        result = main._review_dm_candidate(None, **args)
        if case in ("accepted", "first", "second", "save"):
            assert result["status"] == "accepted"
            assert json.loads(result["candidate"])["narration"] == "Draft %d" % expected
            assert len(result["review_feedback"]) == int(case == "second")
        elif case == "transaction":
            assert result["player_message"] == "specific"
        else:
            assert result == dict(status="review_exhausted", generic_rejection=True, player_message="stock")
            assert main._lost_words_offer_due(result["status"], line, None)
            assert not main._lost_words_offer_due(result["status"], line, line)
    if event:
        assert ack.call_count == int(case != "read_error")
    if case == "save":
        assert not saved and live.drain_live_saves(scope)
        assert saved == ["saved"]
    assert rr.current.get() is None
    assert len(wires) == expected
    assert len(calls) <= 14 and scope.provider_generations == len(calls)
    if expected >= 6:
        assert wires[0] == wires[5]
    if expected == 7:
        assert "Correction 6" in wires[6] and "Correction 5" not in wires[6]

    if expected <= 5:
        # Same dispatch sequence, review result and acknowledgment count with
        # the restart disabled. No clock, state, journal or history application.
        original = (wires[:], calls[:], result, args["accepted_history"][:])
        wires.clear()
        calls.clear()
        scope = args["live_turn_scope"] = live.LiveTurnScope()
        if event:
            ack.reset_mock()
        args["restart_allowed"] = False
        plain = main._review_dm_candidate(None, **args)
        assert (wires, calls, plain, args["accepted_history"]) == original
        if event:
            assert ack.call_count == int(case != "read_error")


@pytest.mark.parametrize("category", ["travel", "action_order"])
def test_restart_once_travel_exit(reviewed, monkeypatch, category):
    from utils.capture import live_provider_call as live, review_restart as rr
    from core.combat import invocation

    game = reviewed
    original = game.main._review_dm_candidate
    drafts = [_saying("Try %d." % i, game.move("TW01"), game.clock) for i in range(5)]
    reference = game.run(live.LiveTurnScope(), drafts, [False] * 5, category=category)
    monkeypatch.setattr(invocation, "require_current_invocation", lambda claim: None)
    begin = Mock(side_effect=AssertionError("a specific exit never starts another chain"))
    monkeypatch.setattr(rr.ReviewRestart, "begin", begin)

    def enabled(*args, **kw):
        kw.update(invocation_claim=object(), restart_allowed=True)
        return original(*args, **kw)

    monkeypatch.setattr(game.main, "_review_dm_candidate", enabled)
    assert game.run(live.LiveTurnScope(), drafts, [False] * 5, category=category) == reference
    begin.assert_not_called()


def test_restart_once_transport_deadline_and_send_limit(tmp_path, monkeypatch):
    from utils.capture import live_provider_call as live, review_restart as rr
    from types import SimpleNamespace

    monkeypatch.setenv("NEQ_MULTI_MODEL_CAPTURE", "0")
    monkeypatch.chdir(tmp_path)
    scope = live.LiveTurnScope()
    monkeypatch.setattr(live, "get_live_provider_scope", lambda: scope)
    now = [2]
    monkeypatch.setattr(rr, "time", SimpleNamespace(monotonic=lambda: now[0]))
    gate = rr.ReviewRestart(scope, live.game_epoch())
    original = [{"role": "user", "content": "Go."}]
    gate.packet("T067", scope, original, {})
    assert gate.begin({"status": "review_exhausted"})
    assert not gate.begin({"status": "review_exhausted"})
    assert gate.packet("T067", scope, original, {})[0] is not original
    now[0] = 31
    for task in ("T065", "T067", "T065"):
        gate.packet(task, scope, [], {})
    with pytest.raises(rr.StopRestart):
        gate.packet("T065", scope, [], {})
    assert gate.deadline == 32 and gate.sends == 4
    now[0] = 32
    with pytest.raises(rr.StopRestart):
        gate.check()


def test_restart_once_worker_without_context_and_late_writer(monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from utils.capture import live_provider_call as live, review_restart as rr

    scope = live.LiveTurnScope()
    monkeypatch.setattr(live, "get_live_provider_scope", lambda: scope)
    monkeypatch.setattr(live, "_start_child", Mock(side_effect=AssertionError))
    scope.restart_owner = threading.get_ident()
    with ThreadPoolExecutor(max_workers=1) as pool:
        for task in ("T084", "T085", "T067", "T065"):
            future = pool.submit(live.call_live_provider, task, [], {}, policy=live.live_provider_policy(task))
            with pytest.raises(live.LiveProviderSuperseded):
                future.result()
        # A writer started in budget but scheduled after expiry must send no payload.
        writer = Mock()
        gate = rr.ReviewRestart(scope, live.game_epoch())
        gate.deadline = 0
        pool.submit(live._feed_request, writer, b"late", gate).result()
        writer.write.assert_not_called()
        writer.close.assert_called_once()
    live._start_child.assert_not_called()
    assert scope.provider_generations == 0


@pytest.mark.parametrize("task", ["T084", "T085", "T105", "T112", "T114", "T132", "T133", "T135"])
def test_restart_once_no_helper_or_shadow_send(monkeypatch, task, tmp_path):
    monkeypatch.setenv("NEQ_MULTI_MODEL_CAPTURE", "0")
    monkeypatch.chdir(tmp_path)
    from utils.capture import live_provider_call as live, multi_model_capture as capture, review_restart as rr

    scope = live.LiveTurnScope()
    monkeypatch.setattr(live, "get_live_provider_scope", lambda: scope)
    review = rr.ReviewRestart(scope, live.game_epoch())
    review.packet("T067", scope, [], {})
    monkeypatch.setenv("NEQ_MODEL_CAPTURE_DIR", str(tmp_path / "capture"))
    monkeypatch.setenv("NEQ_MODEL_CAPTURE_CONFIG", str(tmp_path / "capture.json"))
    monkeypatch.setenv("NEQ_MULTI_MODEL_CAPTURE", "1")
    assert not review.begin({"status": "review_exhausted"})
    monkeypatch.setenv("NEQ_MULTI_MODEL_CAPTURE", "0")
    token = rr.current.set(review)
    try:
        assert review.begin({"status": "review_exhausted"})
        primary = Mock()
        with pytest.raises(rr.StopRestart):
            capture.capture_and_fanout(task, primary, [], _live_selected=True)
        primary.assert_not_called()
        assert not review.sends
    finally:
        rr.current.reset(token)


@pytest.mark.parametrize("task", ["T105", "T112", "T135"])
@pytest.mark.parametrize("error", [400, 503, "timeout"])
def test_restart_once_advisory_failure_follows_dispatch_owner(task, error, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from utils.capture import live_provider_call as live, review_restart as rr

    owner, other = live.LiveTurnScope(), live.LiveTurnScope()
    child = live.AdvisoryProviderScope(owner, task)
    monkeypatch.setattr(live, "get_live_provider_scope", lambda: other)

    def fail(t, messages, kwargs, *, scope, **options):
        assert rr.current.get() is None and scope is child and t == task
        if error == "timeout":
            raise TimeoutError()
        raise live.LiveProviderUnavailable(t, {"http_status": error})

    monkeypatch.setattr(live, "_call_live_provider", fail)
    with ThreadPoolExecutor(max_workers=1) as pool:
        attempt = pool.submit(live.call_live_provider, task, [], {}, scope=child, policy="advisory")
        with pytest.raises(TimeoutError if error == "timeout" else live.LiveProviderUnavailable):
            attempt.result()
    assert owner.provider_failed.is_set() and not other.provider_failed.is_set()
    monkeypatch.setattr(live, "get_live_provider_scope", lambda: owner)
    review = rr.ReviewRestart(owner, live.game_epoch())
    assert not review.owned()


@pytest.mark.parametrize("broken", ["missing", "unreadable", "uncertain"])
def test_restart_once_requires_failure_record(monkeypatch, broken):
    from utils.capture import live_provider_call as live, review_restart as rr

    scope = live.LiveTurnScope()
    monkeypatch.setattr(live, "get_live_provider_scope", lambda: scope)
    review = rr.ReviewRestart(scope, live.game_epoch())
    assert review.owned()
    if broken == "missing":
        del scope.provider_failed
    elif broken == "unreadable":
        scope.provider_failed.is_set = Mock(side_effect=ValueError)
    else:
        scope.provider_failed.is_set = Mock(return_value=None)
    assert not review.owned()


def _mirror_forge_opening(*labels):
    creatures = [dict(combatantId="actor-%d" % i, name=name, initiative=6 + i * 5, status="alive")
                 for i, name in enumerate(labels)]
    scene = [dict(combatantId=c["combatantId"], displayName="Glass Gull",
                  participation="active", initiativeEligible=True) for c in creatures]
    return dict(creatures=creatures, sceneFacts=dict(contractVersion="typed-agentic-v1", participants=scene),
                combatState=dict(initiativeOrder=[c["combatantId"] for c in reversed(creatures)]))


@pytest.mark.parametrize("labels", [
    ("Glass Gull", "Glass Gull_2"),
    ("Glass Gull", "Glass Gull_2", "Glass Gull_3"),
    ("Glass Gull_8", "Glass Gull_8_2"),
])
def test_opening_order_uses_existing_names_in_committed_order(labels):
    import json
    from core.managers import combat_manager as combat
    encounter = _mirror_forge_opening(*labels)
    if labels[0].endswith("_8"):
        for p in encounter["sceneFacts"]["participants"]:
            p["displayName"] = labels[0]
    saved = json.dumps(encounter)
    expected = " -> ".join("%s (%d, alive)" % (labels[i], 6 + i * 5)
                           for i in reversed(range(len(labels))))
    assert combat.get_initiative_order(encounter) == expected
    assert json.dumps(encounter) == saved
    assert combat.get_initiative_order(json.loads(saved)) == expected
    assert combat.combatant_by_id(encounter, "actor-0")["name"] == labels[0]


@pytest.mark.parametrize("case", ["dead", "observer", "unique", "legacy"])
def test_opening_order_keeps_release_membership_and_unique_labels(case):
    from core.managers import combat_manager as combat
    e = _mirror_forge_opening("Glass Gull", "Glass Gull_2")
    if case == "dead":
        e["creatures"][0]["status"] = "dead"
    elif case == "observer":
        e["combatState"]["initiativeOrder"].remove("actor-0")
        e["sceneFacts"]["participants"][0].update(participation="observer", initiativeEligible=False)
    elif case == "unique":
        e["sceneFacts"]["participants"][0]["displayName"] = "Finch"
        assert combat.get_initiative_order(e) == "Glass Gull (11, alive) -> Finch (6, alive)"
        return
    else:
        del e["sceneFacts"]
        assert combat.get_initiative_order(e) == "Glass Gull_2 (11, alive) -> Glass Gull (6, alive)"
        return
    assert combat.get_initiative_order(e) == "Glass Gull (11, alive)"


@pytest.mark.parametrize("case", ["collision", "duplicate-name", "missing-name", "duplicate-scene",
                                  "duplicate-roster", "missing-id", "stale-id", "duplicate-order"])
def test_opening_order_uncertain_group_keeps_display_names(case):
    from core.managers import combat_manager as combat
    e = _mirror_forge_opening("Glass Gull", "Glass Gull_2", "Glass Gull_3")
    scene = e["sceneFacts"]["participants"]
    roster = e["creatures"]
    expected = "Glass Gull (16, alive) -> Glass Gull (11, alive) -> Glass Gull (6, alive)"
    if case == "collision":
        scene[0]["displayName"] = "Glass Gull_2"
        expected = expected.replace("Glass Gull (6,", "Glass Gull_2 (6,")
    elif case == "duplicate-name":
        roster[1]["name"] = roster[0]["name"]
    elif case == "missing-name":
        del roster[1]["name"]
    elif case == "duplicate-scene":
        scene.append(dict(scene[1]))
    elif case == "duplicate-roster":
        roster.append(dict(roster[1]))
    elif case == "missing-id":
        del roster[0]["combatantId"]
        expected = expected.rsplit(" -> ", 1)[0]
    elif case == "stale-id":
        e["combatState"]["initiativeOrder"][-1] = "gone"
        expected = expected.rsplit(" -> ", 1)[0]
    else:
        e["combatState"]["initiativeOrder"][-1] = "actor-1"
        expected = expected.replace("(6,", "(11,")
    assert combat.get_initiative_order(e) == expected


_STOP_TEXT = (
    "If the player wants to do something at a stop before going farther, "
    "that stop is this trip's destination even when they name a later place, "
    "so accept newLocation at that stop without toward and reject toward to the later place "
    "because it can carry them past the stop."
)


@pytest.mark.parametrize("change,expected", [
    ({}, True), ({"goal_location_id": "forge"}, True),
    ({"trip_stop": {"stop_reason": "hostile_presence"}}, False),
    ({"authority": "other"}, False), ({"narrationStage": "arrival"}, False),
    ({"provisional_until_semantic_validation": False}, False),
    ({"provisional_until_semantic_validation": 1}, False),
])
def test_first_stop_packet(change, expected):
    import main

    messages = [dict(role="user", content="We go on.")]
    facts = dict(provisional_until_semantic_validation=True, authority="engine", narrationStage="after_commit")
    facts.update(change)
    got = main._with_first_stop(messages, facts)
    if expected:
        assert got == messages + [dict(role="system", content=_STOP_TEXT)]
    else:
        assert got is messages
    for absent in (None, {}, []):
        assert main._with_first_stop(messages, absent) is messages


@pytest.mark.parametrize("travel,timed,forced,add_stop", [
    (True, True, False, True),
    (True, False, False, True),
    (True, True, True, False),
    (False, False, False, False),
])
def test_first_stop_after_release_clock(travel, timed, forced, add_stop):
    import main

    messages = [dict(role="user", content="We go on.")]
    facts = dict(provisional_until_semantic_validation=True, authority="engine",
                 narrationStage="after_commit") if travel else None
    if timed:
        facts["travel_time"] = dict(owner="engine", minutes_applied=5)
    if forced:
        facts["trip_stop"] = dict(stop_reason="hostile_presence")
    release = main._with_projected_time(messages, facts)
    assert len(release) == len(messages) + int(timed)
    expected = list(release)
    if add_stop:
        expected.append(dict(role="system", content=_STOP_TEXT))
    sent = main._with_first_stop(release, facts)
    assert sent == expected
    if not add_stop:
        assert sent is release


def test_first_stop_only_on_move_reviews_and_appeal(reviewed, monkeypatch):
    import json
    from dataclasses import replace
    from types import SimpleNamespace
    from core.combat import invocation
    from utils.capture import live_provider_call as live

    game, main = reviewed, reviewed.main
    note = dict(role="system", content=_STOP_TEXT)
    clock = dict(role="system", content=(
        "Engine note: The travel time shown here is a projection. "
        "The engine has not charged it yet. Keep one updateTime for the journey."
    ))
    check = game.handler.pre_validate_transition

    def plan(*args, **kwargs):
        return replace(check(*args, **kwargs), facts=dict(
            provisional_until_semantic_validation=True, authority="engine"))

    packets = []
    move = game.move("TW05")
    drafts = iter([game.draft(move), game.draft(move), game.draft()])

    def send(task, *args, **kwargs):
        packets.append((task, kwargs["messages"]))
        text = next(drafts) if task == "T067" else json.dumps(
            dict(valid=task == "T133" or len(packets) > 5, reason="Check the stop.", category="travel"))
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))], sent_messages=None)

    monkeypatch.setattr(game.handler, "pre_validate_transition", plan)
    monkeypatch.setattr(main, "_ask_who_comes_along", lambda *a: None)
    monkeypatch.setattr(main, "capture_and_fanout", send)
    monkeypatch.setattr(main, "_current_state_note", lambda: None)
    history = [dict(role="user", content="We go on.")]
    claim = invocation.begin_invocation("turn")
    scope = live.open_live_turn_scope()
    try:
        for _ in range(2):
            result = main._review_dm_candidate(
                None, accepted_history=history, player_input="We go on.", party=game.party, validation_prompt="V",
                npc_voice_batch=None, invocation_claim=claim, live_turn_scope=scope, path_manager=None,
                location_graph=None, module_snapshot=game.snapshot, campaign_end=False, turn_roster={}, player_turn=True)
            assert result["status"] == "accepted"
    finally:
        live.close_live_turn_scope(scope)
        invocation.complete_invocation(claim)
    assert [task for task, _ in packets] == ["T067", "T065", "T067", "T065", "T133", "T067", "T065"]
    for i, (_, messages) in enumerate(packets):
        assert messages.count(note) == int(i in (1, 3, 4))
        if i in (1, 3, 4):
            assert messages[-1] == note
            assert messages[-2] == clock and messages.count(clock) == 1
    assert history == [dict(role="user", content="We go on.")]


def test_opening_order_is_only_built_in_the_fresh_branch():
    from core.managers import combat_manager as combat
    tree = ast.parse(Path(combat.__file__).read_text(encoding="utf-8"))
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Name) and node.func.id == "get_initiative_order"]
    assert len(calls) == 1
    assert any(isinstance(node, ast.If) and ast.unparse(node.test) == "not is_resuming"
               and any(calls[0] in ast.walk(stmt) for stmt in node.body)
               for node in ast.walk(tree))


@pytest.mark.parametrize("provisional,clock", [
    (None, {"owner": "engine"}), (False, {"owner": "engine"}), (1, {"owner": "engine"}),
    (True, None), (True, []), (True, {"owner": "other"}), (True, {"minutes_applied": 27}),
])
def test_no_projection_note_without_a_provisional_engine_clock(provisional, clock):
    import main

    messages = [dict(role="user", content="Go on.")]
    facts = dict(provisional_until_semantic_validation=provisional, travel_time=clock)
    for value in (facts, None, {}):
        assert main._with_projected_time(messages, value) is messages


def test_clock_preview_is_last_on_review_correction_and_appeal_only(reviewed, monkeypatch):
    import json
    from dataclasses import replace
    from types import SimpleNamespace
    from core.combat import invocation
    from utils.capture import live_provider_call as live

    game, main = reviewed, reviewed.main
    note = dict(role="system", content=(
        "Engine note: The travel time shown here is a projection. "
        "The engine has not charged it yet. Keep one updateTime for the journey."
    ))
    check = game.handler.pre_validate_transition

    def plan(*args, **kwargs):
        return replace(check(*args, **kwargs), facts=dict(provisional_until_semantic_validation=True))

    packets = []
    move = game.move("TW05")
    drafts = iter([game.draft(move), game.draft(move), game.draft()])

    def send(task, *args, **kwargs):
        packets.append((task, kwargs["messages"]))
        text = next(drafts) if task == "T067" else json.dumps(
            dict(valid=task == "T133" or len(packets) > 5, reason="Check the time.", category="travel"))
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))], sent_messages=None)

    monkeypatch.setattr(game.handler, "pre_validate_transition", plan)
    monkeypatch.setattr(main, "_ask_who_comes_along", lambda *a: None)
    monkeypatch.setattr(main, "capture_and_fanout", send)
    monkeypatch.setattr(main, "_current_state_note", lambda: None)
    history = [dict(role="user", content="We go on.")]
    claim = invocation.begin_invocation("turn")
    scope = live.open_live_turn_scope()
    try:
        for _ in range(2):
            result = main._review_dm_candidate(
                None, accepted_history=history, player_input="We go on.", party=game.party, validation_prompt="V",
                npc_voice_batch=None, invocation_claim=claim, live_turn_scope=scope, path_manager=None,
                location_graph=None, module_snapshot=game.snapshot, campaign_end=False, turn_roster={}, player_turn=True)
            assert result["status"] == "accepted"
    finally:
        live.close_live_turn_scope(scope)
        invocation.complete_invocation(claim)
    assert [task for task, _ in packets] == ["T067", "T065", "T067", "T065", "T133", "T067", "T065"]
    for i, (_, messages) in enumerate(packets):
        assert messages.count(note) == int(1 <= i <= 4)
        if 1 <= i <= 4:
            assert messages[-1] == note
    assert history == [dict(role="user", content="We go on.")]
