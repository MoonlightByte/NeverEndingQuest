"""Real Socket.IO check submission without a provider or player world."""
from queue import Queue
from unittest.mock import Mock

import pytest

from core.managers import roll_prompt


@pytest.fixture
def game(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    import utils.version_checker as vc
    monkeypatch.setattr(vc, "check_for_updates", lambda **kw: ("up_to_date", "0", "0", ""))
    from web import shared_state, web_interface as web
    monkeypatch.setattr(shared_state, "_player_output_sink", None)  # a browser that connects claims it for good
    monkeypatch.setattr(web, "game_thread", Mock(is_alive=lambda: True))
    monkeypatch.setattr(web, "_web_gameplay_paused", lambda: False)
    queue = Queue()
    monkeypatch.setattr(web, "user_input_queue", queue)
    yield web, queue
    roll_prompt.publish(None)


def received(client, event):
    return next(m["args"][0] for m in client.get_received() if m["name"] == event)


def test_reconnect_typed_roll_and_duplicate_submission(game):
    web, queue = game
    roll_prompt.publish({"characterName": "Hero", "faces": 2, "label": "Strength check",
                         "netMode": "advantage", "reason": "Lift the gate"})
    token = roll_prompt.current()["id"]
    client = web.socketio.test_client(web.app)
    client.emit("request_ui_snapshot", {})
    assert received(client, "ui_state_snapshot")["roll_prompt"]["id"] == token
    client.disconnect()
    client = web.socketio.test_client(web.app)
    try:
        client.emit("user_input", {"input": "I rolled 20"})
        # #1118 item 4: words during a check are the player's own line, queued for the game, with no error.
        assert queue.get_nowait() == "I rolled 20"
        assert not [m for m in client.get_received() if m["name"] == "error"]
        client.emit("submit_check_roll", {"id": token, "faces": [2, 18]})
        assert queue.get_nowait() == "2 18"
        client.emit("submit_check_roll", {"id": token, "faces": None})
        assert queue.empty()
    finally:
        client.disconnect()


def test_auto_roll_stale_invalid_and_paused(game, monkeypatch):
    web, queue = game
    roll_prompt.publish({"faces": 1})
    token = roll_prompt.current()["id"]
    client = web.socketio.test_client(web.app)
    try:
        for payload in [None, {}, {"id": "old", "faces": None},
                        {"id": token, "faces": [21]}, {"id": token, "faces": [True]},
                        {"id": token, "faces": [1, 2]}]:
            client.emit("submit_check_roll", payload)
            assert queue.empty()
        monkeypatch.setattr(web, "_web_gameplay_paused", lambda: True)
        client.emit("submit_check_roll", {"id": token, "faces": None})
        assert queue.empty()
        monkeypatch.setattr(web, "_web_gameplay_paused", lambda: False)
        client.emit("submit_check_roll", {"id": token, "faces": None})
        assert queue.get_nowait() == ""
    finally:
        client.disconnect()


def test_failed_enqueue_can_retry_and_old_token_cannot_answer_next_check():
    try:
        roll_prompt.publish({"faces": 1})
        token = roll_prompt.current()["id"]
        with pytest.raises(RuntimeError):
            roll_prompt.submit(token, [12], Mock(side_effect=RuntimeError("closed")))
        assert roll_prompt.current()["submitted"] is False
        roll_prompt.publish({"faces": 1})
        queue = Queue()
        with pytest.raises(ValueError):
            roll_prompt.submit(token, [12], queue.put)
        assert queue.empty()
    finally:
        roll_prompt.publish(None)


def test_legacy_numeric_composer_still_resolves_once(game):
    web, queue = game
    roll_prompt.publish({"faces": 2})
    client = web.socketio.test_client(web.app)
    try:
        client.emit("user_input", {"input": "4 17"})
        assert queue.get_nowait() == "4 17"
        client.emit("user_input", {"input": "4 17"})
        assert queue.empty()
    finally:
        client.disconnect()


@pytest.mark.parametrize("dice", [
    [{"count": 2, "sides": 6}],
    [{"count": 1, "sides": 6}, {"count": 1, "sides": 6, "name": "Sneak Attack"}],
])
def test_combat_roll_button_and_typed_action_share_one_read(game, dice):
    web, queue = game
    client = web.socketio.test_client(web.app)
    roll = {"kind": "phase", "phase": "damage", "label": "Sword",
            "dice": dice}
    try:
        with roll_prompt.reading_line(roll), roll_prompt.web_combat_card():
            client.emit("request_ui_snapshot", {})
            state = received(client, "ui_state_snapshot")
            assert state["roll_prompt"] is None
            card = state["combat_roll"]
            assert card["dice"] == roll["dice"]
            assert roll_prompt.line_roll() == roll
            button = {"id": card["id"], "faces": None}
            client.emit("submit_check_roll", button)
            client.emit("submit_check_roll", button)
            assert queue.get_nowait() == "roll"
            assert queue.empty()
        assert roll_prompt.current() is None
        with roll_prompt.reading_line(roll), roll_prompt.web_combat_card():
            client.emit("submit_check_roll", button)
            token = roll_prompt.current()["id"]
            client.emit("user_input", {"input": "I retreat."})
            client.emit("submit_check_roll", {"id": token, "faces": None})
            assert queue.get_nowait() == "I retreat."
            assert queue.empty()
    finally:
        client.disconnect()


def test_saved_contract_phases_use_only_unambiguous_attack_or_damage(monkeypatch):
    from core.ai import srd_roll_contracts
    from core.managers.combat_orchestrator import open_roll_request

    def card(phase, die):
        ask = {"dmRequest": "Roll damage", "requestedPhase": phase, "requestedRoll": die}
        roll = open_roll_request({"playerExchanges": [ask]})
        with roll_prompt.reading_line(roll), roll_prompt.web_combat_card():
            assert roll_prompt.line_roll() == roll
            return roll_prompt.current()

    for phase, die, purpose in (("spell_attack", "1d20", "attack"),
                                ("initial_damage", "4d4", "damage"),
                                ("later_damage", "2d4", "damage")):
        shown = card(phase, die)
        assert shown["phase"] == purpose and "label" not in shown
        count, sides = map(int, die.split("d"))
        assert shown["dice"] == [{"count": count, "sides": sides}]
    for phase in ("save", "healing", "unknown_damage", None):
        assert card(phase, "1d20") is None
    for invalid in (None, "", "0d20", "1d20+0d4", "invalid"):
        assert card("check", invalid) is None
    conflict = {p: {"classification": "verified", "phases": [{"id": "spell_attack", "purpose": p}]}
                for p in ("attack", "healing")}
    monkeypatch.setattr(srd_roll_contracts, "load_spell_roll_contracts", lambda: {"contracts": conflict})
    assert card("spell_attack", "1d20") is None
    monkeypatch.setattr(srd_roll_contracts, "load_spell_roll_contracts", lambda: {
        "contracts": {"spell": {"phases": [{"id": "spell_check", "purpose": "check"}]}}})
    assert card("spell_check", "1d20") is None


def test_combat_enqueue_warning_never_logs_line_or_exception_text(game, monkeypatch, tmp_path, capsys):
    import errno
    import logging
    from utils.enhanced_logger import _GameLogFileHandler, game_logger

    web, queue = game
    client = web.socketio.test_client(web.app)
    path = tmp_path / "submission.log"
    sink = _GameLogFileHandler(path)
    sink.setFormatter(logging.Formatter("%(levelname)s %(category)s %(message)s", defaults={"category": ""}))
    monkeypatch.setattr(game_logger.logger, "handlers", [sink])
    monkeypatch.setattr(logging, "raiseExceptions", True)
    monkeypatch.setattr(web, "_queue_player_line", Mock(side_effect=OSError("private detail: private line")))
    roll = {"kind": "phase", "phase": "attack", "label": "Sword", "dice": [{"count": 1, "sides": 20}]}
    try:
        with roll_prompt.reading_line(roll), roll_prompt.web_combat_card():
            def submit():
                assert client.emit("user_input", {"input": "private line"}, callback=True) == "return_draft"
                assert not roll_prompt.current()["submitted"] and queue.empty()

            submit()
            healthy = path.read_text()
            failed_write = Mock(side_effect=OSError(errno.ENOSPC, "disk full"))
            monkeypatch.setattr(sink.stream, "write", failed_write)
            capsys.readouterr()
            submit()
            failed_write.assert_called_once()
            assert capsys.readouterr().err == ""
            assert path.read_text() == healthy
            assert healthy.startswith("WARNING web_interface ")
            assert healthy.strip().endswith("Combat roll submission failed: OSError")
            assert "private" not in healthy
    finally:
        sink.close()
        client.disconnect()


@pytest.mark.parametrize("answer", ["I charge.", "I wait."])
def test_opening_offer_expires_when_read_answered(game, monkeypatch, answer):
    from core.managers.combat_manager import _offer_opening_action
    from web import shared_state

    web, queue = game
    monkeypatch.setattr(shared_state, "_player_output_sink", web._queue_safe_player_output)
    monkeypatch.setattr(web, "_opening_action_notice", None)
    _offer_opening_action("I charge.")
    client = web.socketio.test_client(web.app)
    try:
        history = received(client, "cached_messages")
        offer = history[-1]
        assert offer["type"] == "system" and offer["opening_action"] is True
        assert offer not in web.message_cache
        queue.put(answer)
        assert web.WebInput(queue).readline().strip() == answer
        assert received(client, "opening_action_closed") == {"message_id": offer["message_id"]}
    finally:
        client.disconnect()
    again = web.socketio.test_client(web.app)
    try:
        assert offer not in received(again, "cached_messages")
    finally:
        again.disconnect()


@pytest.mark.parametrize("replacement", [False, True])
def test_yield_question_visible_on_reconnect_only_until_answer(game, monkeypatch, replacement):
    import sys
    from core.managers import combat_manager as combat

    web, queue = game
    monkeypatch.setattr(web, "_opening_action_notice", None)
    monkeypatch.setattr(web, "game_output_queue", Queue())
    reader = web.WebInput(queue)
    monkeypatch.setattr(sys, "stdin", reader)
    page = web.socketio.test_client(web.app)
    page.get_received()
    get = queue.get
    buttons = []

    def both_tabs(**kwargs):
        web._emit_pending_game_output(web.socketio.emit)
        offer = received(page, "game_output")
        other = web.socketio.test_client(web.app)
        try:
            assert received(other, "cached_messages")[-1] == offer
            assert offer["type"] == "system" and offer not in web.message_cache
            assert offer["content"] == "Surrender and leave this fight?"
            assert offer["yield_button"] == "Surrender"
            button = {"id": offer["message_id"]}
            for old in buttons:
                page.emit("confirm_hero_yield", old)
            page.emit("user_input", {"input": "YIELD-123ABC"})
            assert queue.empty()
            if replacement:
                page.emit("user_input", {"input": "Defend"})
            buttons.append(button)
            page.emit("confirm_hero_yield", button)
            other.emit("confirm_hero_yield", button)
            assert web._opening_action_notice is None
            assert received(other, "opening_action_closed") == {"message_id": button["id"]}
            assert queue.qsize() == 1
            return get(**kwargs)
        finally:
            other.disconnect()

    try:
        for _ in range(2):
            with monkeypatch.context() as patch:
                patch.setattr(queue, "get", both_tabs)
                answer = combat._read_yield_choice({"id": 1})
            assert answer == (("Defend" if replacement else None), ({"id": 1}, not replacement))
            page.emit("confirm_hero_yield", buttons[-1])
            # A click queued just before an interrupted read is inert later.
            queue.put(web._HeroYieldClick(buttons[-1]))
            queue.put("Look around.")
            assert reader.readline() == "Look around.\n"
            assert queue.empty()
            page.get_received()
        assert buttons[0] != buttons[1]
    finally:
        page.disconnect()


def test_early_answer_does_not_leave_an_offer_in_the_output_queue(game, monkeypatch):
    from core.managers.combat_manager import _offer_opening_action
    from web import shared_state

    web, queue = game
    monkeypatch.setattr(shared_state, "_player_output_sink", web._queue_safe_player_output)
    monkeypatch.setattr(web, "_opening_action_notice", None)
    monkeypatch.setattr(web, "game_output_queue", Queue())
    _offer_opening_action("I charge.")
    queue.put("I wait.")
    assert web.WebInput(queue).readline() == "I wait.\n"
    sent = []
    web._emit_pending_game_output(lambda name, payload: sent.append(payload))
    assert sent == []


def test_pause_and_button_share_the_edition_label(game, monkeypatch):
    from utils import player_labels

    web, _ = game
    assert player_labels.web_pause_notice() == "Gameplay is paused. Choose Load, Reset, or Exit."
    monkeypatch.setattr(player_labels, "restart_button_label", lambda local_suffix="": "Restart this adventure")
    client = web.socketio.test_client(web.app)
    try:
        assert received(client, "connected")["restart_button_label"] == "Restart this adventure"
        monkeypatch.setattr(web, "_web_gameplay_paused", lambda: True)
        client.emit("user_input", {"input": "wait"})
        assert received(client, "error")["message"] == "Gameplay is paused. Choose Load, Restart this adventure, or Exit."
    finally:
        client.disconnect()


def test_late_restart_label_reaches_defeat_and_lifecycle_text(monkeypatch):
    from core.combat import down_scene
    from utils import player_labels
    from utils.capture import live_provider_call

    label = "Restart this adventure"
    monkeypatch.setattr(player_labels, "restart_button_label", lambda local_suffix="": label)
    assert label in down_scene.tpk_banner_controls()
    assert label in down_scene.tpk_banner_terminal()
    assert label in down_scene.tpk_pause_text()
    assert live_provider_call.lifecycle_follower_text("reset", "quit").startswith(label)
    assert label in live_provider_call.lifecycle_follower_text("restore", "restart", "reset")


@pytest.mark.parametrize("context", ["action", "settled_roll", "post_combat"])
def test_missing_verdict_is_one_notice_and_only_replayable_input_gets_retry(game, monkeypatch, context):
    from web import shared_state

    web, _ = game
    dm = web.dm_main
    monkeypatch.setattr(shared_state, "_player_output_sink", web._queue_safe_player_output)
    monkeypatch.setattr(web, "game_output_queue", Queue())
    monkeypatch.setattr(dm, "_dm_fail_forward_line", Mock(side_effect=AssertionError("No narration")))
    monkeypatch.setattr(dm, "validate_ai_response", Mock(return_value=dm._T065_EXHAUSTED))
    monkeypatch.setattr(dm, "load_validation_prompt", lambda: "unused")
    result = dm._review_fresh_membership_candidate(
        '{"narration": "Draft", "actions": []}', {"module": "Test"}, [],
        player_input="I wait.", require_full_review=True,
    )
    assert result["status"] == "review_exhausted"
    assert result["reason"] == "no_usable_verdict"
    if context == "post_combat":
        dm._show_followup_failure(dm._followup_failure_message(result), result)
    else:
        dm._show_turn_review_failure(result["status"], result["player_message"],
                                     no_verdict=True, replayable=context == "action")
    sent = []
    web._emit_pending_game_output(lambda name, payload: sent.append(payload))
    expected = "That last response could not be completed, so it was not applied. "
    expected += ("You can try that action again." if context == "action" else
                 "What already happened in your game is kept. Just continue when you're ready.")
    assert [(m["type"], m["content"]) for m in sent] == [("system", expected)]


def test_historical_settlement_repair_and_committed_notice(game, monkeypatch):
    import json
    from core.nql import event_xp as xp
    from web import shared_state

    web, _ = game
    dm = web.dm_main
    party = {"module": "Test", "worldConditions": {"currentLocationId": "RO06"}}
    row = {"location": "loc:Test/RO06", "id": "bandits", "kind": "creatures", "count": 0,
           "tally": [{"outcome": "defeated", "count": 1}, {"outcome": "fled", "count": 1}]}
    live = {"format": "nql-live-state", "occupants": [row]}
    monkeypatch.setattr(xp, "_puzzles", lambda *a: ())
    origin = xp._origin(".", party, live, {})
    assert origin.context() is None
    settle = {"action": "resolveOccupant", "parameters": {
        "occupantId": "bandits", "outcome": "defeated", "resolutionMethod": "takedown"}}
    take = {"action": "acquireItem", "parameters": {"itemName": "Clapper"}}
    assert xp.targets_history([settle], origin)
    assert not xp.targets_history([take], origin)
    for snapshot in (None, {}, {"format": "nql-live-state"}, dict(live, occupants=[row, row]),
                     dict(live, occupants=[dict(row, tally=[])]), dict(live, occupants=[dict(row, count=None)])):
        assert not xp.targets_history([settle], xp._origin(".", party, snapshot, {}))
    active = xp.Origin("Test", row["location"], ("Hero",), (("bandits", 10),))
    assert not xp.targets_history([settle], active)
    assert active.context() == 'EVENT XP\n{"eligibleOccupantIds":["bandits"]}'
    monkeypatch.setattr(xp, "freeze", lambda *a, **kw: origin)
    monkeypatch.setattr(dm, "load_validation_prompt", lambda: "unused")
    monkeypatch.setattr(dm, "validate_ai_response", Mock(side_effect=AssertionError("not eligible")))
    requests = []

    def draft(*actions):
        return json.dumps({"narration": "Draft", "actions": actions})

    def send(history, event_origin=None, **kwargs):
        requests.append(event_origin.context() if event_origin else None)
        if len(requests) == 4:
            return draft(dict(settle, parameters=dict(settle["parameters"], outcome="died")), settle)
        return draft(settle, take)

    monkeypatch.setattr(dm, "_get_live_ai_response", send)
    result = dm._review_fresh_membership_candidate(draft(settle, take), party, [])
    assert requests == ['EVENT XP\n{"eligibleOccupantIds":[]}', None, None, None]
    assert result["status"] == "review_exhausted" and result["generic_rejection"]
    assert "candidate" not in result and "event_xp_approval" not in result
    monkeypatch.setattr(shared_state, "_player_output_sink", web._queue_safe_player_output)
    monkeypatch.setattr(web, "game_output_queue", Queue())
    narration = Mock()
    monkeypatch.setattr(dm, "display_dm_narration", narration)
    roll_prompt.publish({"characterName": "Hero", "faces": 1, "label": "Investigation check"})
    token = roll_prompt.current()["id"]
    dm._show_committed_followup_failure(result)
    dm._show_turn_review_failure(result["status"], result["player_message"],
                                 no_verdict=False, replayable=False, generic_rejection=True)
    sent = []
    web._emit_pending_game_output(lambda name, payload: sent.append(payload))
    assert [(m["type"], m["content"]) for m in sent] == [("system", dm._KEEP_PLAYING)] * 2
    narration.assert_not_called()
    dm._show_turn_review_failure(result["status"], "Retry", no_verdict=False,
                                 replayable=True, generic_rejection=True)
    dm._show_committed_followup_failure({"status": "review_exhausted", "refusal_line": "Specific"})
    assert [call.args[0] for call in narration.call_args_list] == ["Retry", "Specific"]
    assert dm._lost_words_offer_due(result["status"], "Retry", None)
    assert not dm._lost_words_offer_due(result["status"], "Retry", "Retry")
    assert roll_prompt.current()["id"] == token
    client = web.socketio.test_client(web.app)
    try:
        client.emit("submit_check_roll", {"id": token, "faces": [15]})
        assert web.user_input_queue.get_nowait() == "15"
        assert web.user_input_queue.empty()
    finally:
        client.disconnect()


def test_negative_verdict_still_uses_narration(game, monkeypatch):
    web, _ = game
    dm = web.dm_main
    narration = Mock()
    monkeypatch.setattr(dm, "display_dm_narration", narration)
    monkeypatch.setattr(dm, "show_player_notice", Mock(side_effect=AssertionError("Not a missing verdict")))
    monkeypatch.setattr(dm, "_dm_fail_forward_line", lambda: "Existing narration")
    result = {"status": "review_exhausted"}
    dm._show_turn_review_failure(result["status"], "Existing narration", no_verdict=False, replayable=True)
    dm._show_followup_failure(dm._followup_failure_message(result), result)
    assert [call.args[0] for call in narration.call_args_list] == ["Existing narration"] * 2


@pytest.mark.parametrize("companions, nearby", [
    ([], ["Scout Kira"]),
    ([], []),
    (["Mira"], ["Scout Kira"]),
])
def test_welcome_note_distinguishes_travellers_and_bystanders(game, monkeypatch, companions, nearby):
    from core.nql import occupants

    web, _ = game
    dm = web.dm_main
    party = {"module": "The Watch", "partyMembers": ["Rowan"], "partyNPCs": [{"name": n} for n in companions],
             "worldConditions": {"currentLocationId": "B04"}}
    asked = []

    def roster(module, location_id):
        asked.append((module, location_id))
        present = [dict(id="occ:" + n, kind="person", name=n, attitude="friendly")
                   for n in nearby + companions + ["rowan"]]
        return occupants.place_summary({"present": present}, module, location_id)

    monkeypatch.setattr(occupants, "place_roster", roster)
    monkeypatch.setattr(occupants, "party_world", lambda *a, **kw: None)
    monkeypatch.setattr(dm, "_party_members_stats", lambda *a: ([{"name": "Rowan"}], False))
    monkeypatch.setattr(dm, "_party_stats_text", lambda *a: "Rowan")
    note = dm._resume_party_note(party)
    assert asked == [("The_Watch", "B04")]
    closing = ("At this return, only the people named in this note travel with the player; anyone else named in "
               if companions else "At this return, no one travels with the player; anyone named in ")
    closing += "the history is not with them unless the Current Location's occupants list them here. "
    line = "People here who do not travel with the player: "
    assert note.endswith(closing + (line + "Scout Kira. " if nearby else ""))
    assert note.count(line) == len(nearby)
    history, injected = dm.check_and_inject_return_message([{"role": "user", "content": "Look."}], party_note=note)
    assert injected and note in history[-1]["content"]
    assert ("Give a brief present-tense reminder of where they are, who travels with them (exactly the people "
            "this note names as travelling with the player, or no one), who else is present here (exactly the "
            "people this note names as present, or no one) and what was just happening, without retelling the "
            "whole adventure.") in history[-1]["content"]
    assert "where they are, who is with them and what was just happening" in dm._resume_guidance()
    # The engine's view unavailable: no line, the note stays as it was.
    monkeypatch.setattr(occupants, "place_roster", lambda module, location_id: None)
    assert dm._resume_people_here(party) == []


def test_welcome_uses_current_escort_and_party_ids_before_names(game, monkeypatch):
    from core.nql import occupants

    web, _ = game
    dm = web.dm_main
    party = {"module": "Watch", "partyMembers": ["Rowan"], "worldConditions": {"currentLocationId": "B04"},
             "partyNPCs": [{"name": "Scout Mira", "occupantId": "occ:mira"}],
             "lastMoveEscorts": {"module": "Watch", "locationId": "B04", "occupantIds": ["occ:rian"]}}
    rows = [dict(id="occ:rian", name="Rian", attitude="friendly"),
            dict(id="occ:mira", name="Mira", attitude="friendly"),
            dict(id="occ:other", name="Scout Mira", attitude="indifferent"),
            dict(name="Scout Mira", attitude="friendly"),
            dict(id="occ:foe", name="Foe", attitude="hostile"),
            dict(id="occ:unknown", name="Unknown", attitude="unknown"),
            dict(id="occ:missing", name="Missing")]
    present = [dict(row, kind="person", location="loc:Watch/B04", count=1) for row in rows]
    present.append(dict(kind="creatures", name="Pack", attitude="friendly"))
    monkeypatch.setattr(occupants, "party_world", lambda *a, **kw: {"occupants": present})
    monkeypatch.setattr(occupants, "place_roster",
                        lambda m, loc: occupants.place_summary({"present": present}, m, loc))
    monkeypatch.setattr(dm, "_party_members_stats", lambda *a: ([{"name": "Rowan"}], False))
    monkeypatch.setattr(dm, "_party_stats_text", lambda *a: "Rowan")
    note = dm._resume_party_note(party)
    assert "With you since your last move, not party members: occ:rian (Rian)." in note
    assert note.count("Rian") == 1
    assert note.endswith("People here who do not travel with the player: Scout Mira, Unknown, Missing. ")
    for key in ("locationId", "module"):
        stale = dict(party["lastMoveEscorts"], **{key: "elsewhere"})
        assert dm._resume_people_here(dict(party, lastMoveEscorts=stale)) == [
            "Rian", "Scout Mira", "Unknown", "Missing"]


def test_arrival_excludes_travellers_and_only_explicit_hostiles(game, monkeypatch):
    import json
    from core.nql import occupants

    web, _ = game
    dm = web.dm_main
    party = {"module": "Watch", "partyMembers": ["Rowan"], "worldConditions": {"currentLocationId": "B04"},
             "partyNPCs": [{"name": "Scout Mira", "occupantId": "occ:mira"}]}
    receipt = dict(escort=True, status="committed", occupant_id="occ:rian")
    checkpoint = {"deferred_actions": {"actions": [{"family": "moveOccupant", "receipt": receipt}]}}
    present = [dict(kind="person", id="occ:mira", name="Mira"),
               dict(kind="person", id="occ:rian", name="Rian"),
               dict(kind="person", name="rowan"),
               dict(kind="person", name="Foe", attitude="hostile"),
               dict(kind="person", name="Unknown", attitude="unknown"),
               dict(kind="person", name="Missing", count=2)]
    monkeypatch.setattr(occupants, "view", lambda places: [{"present": present}])
    monkeypatch.setattr(dm, "get_location_data_from_party_tracker", lambda p: {"locationId": "B04"})
    monkeypatch.setattr(dm.location_manager, "get_storage_at_location", lambda loc: [])
    facts = dm._transition_arrival_facts(party, checkpoint)
    assert json.loads(facts.splitlines()[-1]) == [{"name": "Unknown"}, {"name": "Missing", "count": 2}]


def test_panel_nearby_uses_welcome_membership_and_keeps_hostiles(game, monkeypatch, tmp_path):
    import json
    from core.managers import current_location
    from core.nql import occupants

    web, _ = game
    party = {"module": "The Watch", "partyMembers": ["Rowan"],
             "worldConditions": {"currentAreaId": "B", "currentLocationId": "B04"},
             "partyNPCs": [{"name": "Scout Mira", "occupantId": "occ:mira"}, {"name": "Lee"}],
             "lastMoveEscorts": {"module": "The_Watch", "locationId": "B04", "occupantIds": ["occ:rian"]}}
    (tmp_path / "party_tracker.json").write_text(json.dumps(party))
    rows = [("mira", "Mira", "friendly"), ("rian", "Rian", "friendly"), ("lee", "LEE", "friendly"),
            ("kira", "Scout Kira", "friendly"), ("other", "Scout Mira", "indifferent"),
            ("foe", "Foe", "hostile"), ("unknown", "Unknown", "unknown")]
    present = [dict(id="occ:" + oid, name=name, kind="person", attitude=attitude)
               for oid, name, attitude in rows]
    present.append(dict(id="occ:missing", name="Missing", kind="person"))
    present.append(dict(id="occ:pack", name="Pack", kind="creatures", attitude="hostile"))
    roster = occupants.place_summary({"present": present}, "The_Watch", "B04")
    monkeypatch.setattr(occupants, "place_roster", lambda module, location: roster)
    authored = Mock(return_value={"npcs": [{"name": "Scout Mira"}, "rowan", {"name": "Post"}]})
    monkeypatch.setattr(current_location, "current_location_data", authored)
    client = web.socketio.test_client(web.app)

    def panel():
        client.emit("request_party_data", {})
        response = received(client, "party_data_response")
        assert not response.get("error")
        return [row["name"] for row in response["location_npcs"]]

    try:
        assert web.dm_main._resume_people_here(party) == ["Scout Kira", "Scout Mira", "Unknown", "Missing"]
        assert panel() == ["Scout Kira", "Scout Mira", "Foe", "Unknown", "Missing"]
        party["lastMoveEscorts"]["locationId"] = "B03"
        (tmp_path / "party_tracker.json").write_text(json.dumps(party))
        assert panel() == ["Rian", "Scout Kira", "Scout Mira", "Foe", "Unknown", "Missing"]
        roster = {"present": [], "people": []}
        assert panel() == []
        authored.assert_not_called()
        roster = None
        assert panel() == ["Post"]
        authored.assert_called_once()
    finally:
        client.disconnect()


def test_a_game_without_a_hero_sends_no_invented_place(game, tmp_path):
    import json

    # #2577: after a Reset the tracker is empty; the page showed "UNKNOWN / Unknown" as its title.
    web, _ = game
    client = web.socketio.test_client(web.app)

    def place(tracker):
        (tmp_path / "party_tracker.json").write_text(json.dumps(tracker))
        client.emit("request_location_data", {})
        data = received(client, "location_data_response")["data"]
        return data["currentLocation"], data["currentArea"]

    try:
        assert place({}) == ("", "")
        assert place({"worldConditions": {"currentLocation": "Cold Forge", "currentArea": "Three Forges"}}) == ("Cold Forge", "Three Forges")
    finally:
        client.disconnect()


def test_nearby_namesakes_never_inherit_sheet_stats(game, monkeypatch, tmp_path):
    import json
    from core.nql import occupants

    web, _ = game
    party = {"module": "Watch", "partyMembers": ["Rowan"],
             "worldConditions": {"currentAreaId": "B", "currentLocationId": "B04"},
             "partyNPCs": [{"name": "Scout Mira", "occupantId": "occ:Watch/A01/mira"}]}
    (tmp_path / "party_tracker.json").write_text(json.dumps(party))
    sheets = tmp_path / "characters"
    sheets.mkdir(exist_ok=True)

    def sheet(stem, name, hp):
        (sheets / (stem + ".json")).write_text(json.dumps(dict(name=name, hitPoints=hp, maxHitPoints=31)))

    rows = [("other", "Scout Mira"), ("lee", "Lee"), ("second", "Lee"),
            (None, "Kim"), ("guide", "Rian"), ("scout_mira", "Alias")]
    present = [dict(kind="person", name=name, id="occ:Watch/B04/" + key if key else None)
               for key, name in rows]
    monkeypatch.setattr(occupants, "place_roster", lambda *a: {"present": present})
    for stem, name in [("other", "Scout Mira"), ("lee", "Lee"), ("kim", "Kim"), ("guide", "Rian")]:
        sheet(stem, name, 4)
    client = web.socketio.test_client(web.app)
    try:
        for hp in (7, 11):
            sheet("scout_mira", "Scout Mira", hp)
            client.emit("request_party_data", {})
            data = received(client, "party_data_response")
            assert not data.get("error")
            assert next(m for m in data["members"] if m["name"] == "Scout Mira")["currentHp"] == hp
            nearby = data["location_npcs"]
            assert [m["name"] for m in nearby] == [name for _, name in rows]
            assert [m.get("currentHp") for m in nearby] == [None, None, None, None, 4, None]
            assert [m.get("maxHp") for m in nearby] == [None, None, None, None, 31, None]
            assert [m.get("occupantId") for m in nearby] == [r["id"] for r in present]
    finally:
        client.disconnect()


def test_turn_narration_marks_the_turn_reply_shown(game, monkeypatch):
    from utils.capture import live_provider_call as lpc

    web, _ = game
    scope = lpc.LiveTurnScope()
    monkeypatch.setattr(lpc, "_active_scope", scope)
    web.dm_main.display_dm_narration("   ")
    assert scope.reply_shown is False  # no text, nothing shown
    web.dm_main.display_dm_narration("The road bends north.")
    assert scope.reply_shown is True


def test_idle_snapshot_offers_continue_for_saved_creation(game, tmp_path, monkeypatch):
    import json
    web, _ = game
    monkeypatch.setattr(web, "game_thread", None)
    monkeypatch.setattr(web, "message_cache", [])
    monkeypatch.setenv("VITE_EDITION", "local")
    path = tmp_path / "modules/conversation_history/startup_conversation.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    client = web.socketio.test_client(web.app)

    def snapshot(expected):
        client.emit("request_ui_snapshot", {})
        state = received(client, "ui_state_snapshot")
        assert state["resume_game"] is expected
        assert not state["missing_transcript"]

    try:
        snapshot(False)
        path.write_text("{")
        snapshot(False)
        for phase in ("module_selection", "interview", "approved", "character_saved", "ready"):
            record = dict(startup_checkpoint_version=1, startup_id="test", phase=phase,
                          module="Demo", latest_user_index=None, candidate=None,
                          location=None, character_path=None)
            row = dict(role="system", content=json.dumps(record))
            path.write_text(json.dumps([row]))
            snapshot(phase in ("interview", "approved", "character_saved"))
            if phase == "interview":
                with monkeypatch.context() as m:
                    m.setenv("VITE_EDITION", "hosted")
                    snapshot(False)
                with monkeypatch.context() as m:
                    m.setattr(web, "game_thread", Mock(is_alive=lambda: True))
                    snapshot(False)
            path.write_text(json.dumps([dict(row, role="assistant")]))
            snapshot(False)
    finally:
        client.disconnect()


@pytest.mark.parametrize("die,phase,line,copied,good,asked", [
    ("2d8", "healing", "4", None, "5 2", "One number for each die, please: two d8s for healing, or I can roll them."),
    ("2d8", "healing", "9", None, "5, 2", "One number for each die, please: two d8s for healing, or I can roll them."),
    ("2d8", "healing", "4 3 2", None, "5 2", "One number for each die, please: two d8s for healing, or I can roll them."),
    ("2d20", "attack", "17", None, "17 4", "One number for each die, please: two d20s to hit, or I can roll them."),
    ("1d8+2d6", "damage", "12", None, "5 2 6",
     "One number for each die, please: d8 and two d6s for damage, or I can roll them."),
    ("1d20", "check", "14 3", None, "14", "One number, please: d20 for your check, or I can roll it."),
    ("2d8", "healing", "That makes nine!", [[9]], "5 2",
     "One number for each die, please: two d8s for healing, or I can roll them."),
    ("1d8+2d6", "damage", "Five and six.", [[5], [6]], "5 2 6",
     "One number for each die, please: d8 and two d6s for damage, or I can roll them."),
    # The player's numbers are right and the planner copies them wrongly once: it is corrected, the player is not asked.
    ("2d8", "healing", "5 2", [[7]], "5 2", None),
    ("2d8", "healing", "5 and 2", [[17]], "5 2", None),
    ("2d8", "healing", "A 5 and a 3, adding up to 8", [[5], [3], [8]], "5 3", None),
])
def test_a_roll_with_a_number_too_few_or_too_many_is_asked_again(tmp_path, die, phase, line, copied, good, asked):
    """A wrong count of bare numbers is asked again by code at once; one in the planner's copy after one correction."""
    import json
    from core.managers import combat_orchestrator as co

    actor = {"name": "Ren", "type": "player", "combatantId": "a", "currentHitPoints": 8, "maxHitPoints": 20,
             "status": "alive", "initiative": 15, "faction": "party"}
    enemy = dict(actor, name="Bandit", type="enemy", combatantId="b", initiative=8, faction="hostile")
    path = tmp_path / "fight.json"
    path.write_text(json.dumps({"encounterId": "e", "round": 1, "creatures": [actor, enemy],
                                "combatState": {"pipelineMode": "agentic"}}))
    calls = []

    def scripted(encounter, characters, pending, player_input, **kwargs):
        calls.append(player_input)
        told = (kwargs.get("correction") or {}).get("details", {}).get("playerRoll")
        assert bool(kwargs.get("correction")) == bool(told) == bool(copied and len(calls) == 3), kwargs["correction"]
        mine = {"actorId": "a", "mode": "adjudicated", "action": "improvise", "targets": [], "resources": [], "effects": []}
        if len(calls) == 1:
            mine["requiresPlayerInput"] = {"kind": "roll", "phase": phase, "die": die, "prompt": "Roll."}
        elif copied and len(calls) <= (3 if asked else 2):
            mine["playerRoll"] = {"phase": phase, "faces": copied}
            if phase == "damage":
                mine["targets"] = [{"combatantId": "b", "hpDelta": -11}]
        else:
            numbers = [int(x) for x in good.replace(",", " ").split()]
            groups = [[numbers.pop(0) for _ in range(count)] for count, _sides in co._roll_die_terms(die)]
            mine["playerRoll"] = {"phase": phase, "faces": groups}
            mine["requiresPlayerInput"] = {"kind": "choice", "prompt": "The dice stand. What next?"}
        return {"stateVersion": encounter["combatState"]["revision"], "intents": [
            mine, {"actorId": "b", "mode": "known", "action": "defend"}]}

    def submit(text):
        with pytest.raises(co.CombatTurnPaused) as pause:
            co.execute_agentic_turn(str(path), ["a", "b"], {}, {}, text, intent_provider=scripted,
                                    narrator=lambda *args: pytest.fail("Unexpected narration"))
        pending = json.loads(path.read_text())["combatState"]["pendingTurn"]
        return pause.value.player_message, co.open_roll_request(pending), pending["playerExchanges"]

    message, card, before = submit("I steady myself.")
    assert message == "Roll." and card
    if asked is None:
        message, again, _exchanges = submit(line)
        assert (message, again, len(calls)) == ("The dice stand. What next?", None, 3)
        return
    for _ in range(2 if copied is None else 1):
        message, again, exchanges = submit(line)
        assert message == asked and again == card
    # Bare numbers cost no call and leave the ask as it was; other words are read once and kept.
    assert len(calls) == (3 if copied else 1)
    if copied:
        assert [x["playerInput"] for x in exchanges] == ["I steady myself.", line]
        assert {k: v for k, v in exchanges[-1].items() if k.startswith("requested")} == {
            k: v for k, v in before[-1].items() if k.startswith("requested")}
    else:
        assert exchanges == before
    message, card, _exchanges = submit(good)
    assert message == "The dice stand. What next?" and card is None and len(calls) == (4 if copied else 2)


@pytest.mark.parametrize("line,replies,shown,calls_made,ruled", [
    # A question: the planner answers it and asks for the same dice again. That goes to the player, with the card.
    ("What does that song do again?", [("ask", None)], "It mends the anvil's keeper. Roll 2d8.", 1, None),
    ("What does that song do again?", [("ask", [])], "It mends the anvil's keeper. Roll 2d8.", 1, None),
    # The planner overlooks dice that were given in words: they are asked for once more, and the turn is kept.
    ("I rolled a 5 and a 4", [("ask", None)], "It mends the anvil's keeper. Roll 2d8.", 1, None),
    ("I rolled a 5 and a 4", [("rule", [[5, 4]])], "The dice stand. What next?", 1, [[5, 4]]),
    # Dice came in: asked for again, the planner is told to rule from them, as before.
    ("5 4", [("ask", None), ("rule", [[5, 4]])], "The dice stand. What next?", 2, [[5, 4]]),
    ("I rolled a 5 on a d8 and a 4 on a d8.", [("ask", None), ("rule", [[5, 4]])], "The dice stand. What next?", 2, [[5, 4]]),
    ("roll", [("ask", None), ("rule", None)], "The dice stand. What next?", 2, "game"),
    # The planner read the dice and forgot the inner brackets: it is told so, and the dice are kept.
    ("I rolled a 5 and a 4", [("next", [5, 4]), ("rule", [[5, 4]])], "The dice stand. What next?", 2, [[5, 4]]),
    # Dice that did not fit, then a question: the request is still open.
    (("9 9", "What does that song do again?"), [("rule", [[9, 9]]), ("ask", None), ("ask", None)],
     "It mends the anvil's keeper. Roll 2d8.", 3, None),
])
def test_an_asked_roll_is_answered_only_when_dice_came_in(tmp_path, line, replies, shown, calls_made, ruled):
    """Three smithies, and a keeper hurt at the second: a line without dice leaves the request for them open."""
    import json
    from core.managers import combat_orchestrator as co

    keeper = {"name": "Oda Ironhand", "type": "player", "combatantId": "a", "currentHitPoints": 3, "maxHitPoints": 20,
              "status": "alive", "initiative": 15, "faction": "party"}
    foe = dict(keeper, name="Slag Hound", type="enemy", combatantId="b", initiative=8, faction="hostile")
    path = tmp_path / "fight.json"
    path.write_text(json.dumps({"encounterId": "e", "round": 1, "creatures": [keeper, foe],
                                "combatState": {"pipelineMode": "agentic"}}))
    calls, told, script = [], [], [("ask", None)]

    def scripted(encounter, characters, pending, player_input, **kwargs):
        what, faces = script.pop(0)
        calls.append(player_input)
        told.append(kwargs.get("correction"))
        mine = {"actorId": "a", "mode": "adjudicated", "action": "improvise", "targets": [], "resources": [], "effects": []}
        if faces is not None:
            mine["playerRoll"] = {"phase": "healing", "faces": faces}
        mine["requiresPlayerInput"] = (
            {"kind": "roll", "phase": "healing", "die": "2d8", "prompt": "It mends the anvil's keeper. Roll 2d8."}
            if what == "ask" else {"kind": "roll", "phase": "check", "die": "1d20", "prompt": "Now a check."}
            if what == "next" else {"kind": "choice", "prompt": "The dice stand. What next?"})
        return {"stateVersion": encounter["combatState"]["revision"], "intents": [
            mine, {"actorId": "b", "mode": "known", "action": "defend"}]}

    def submit(text):
        with pytest.raises(co.CombatTurnPaused) as pause:
            co.execute_agentic_turn(str(path), ["a", "b"], {}, {}, text, intent_provider=scripted,
                                    narrator=lambda *args: pytest.fail("Unexpected narration"))
        pending = json.loads(path.read_text())["combatState"]["pendingTurn"]
        return pause.value.player_message, co.open_roll_request(pending), pending

    _message, card, _pending = submit("I sing the mending song.")
    calls.clear(), told.clear()
    script[:] = list(replies)
    lines = [line] if isinstance(line, str) else list(line)
    for line in lines:
        message, again, pending = submit(line)
    assert (message, len(calls)) == (shown, calls_made)
    assert again == (card if ruled is None else None)
    if len(lines) == 1:
        assert [x is not None for x in told] == [False, True][:calls_made]
    else:
        # One call words the re-ask of the dice that did not fit; the question itself is never sent back.
        assert [list(x or ()) for x in told] == [[], ["openRollReply"], []]
    answered = co._answered_rolls(pending)
    if ruled is None:
        assert answered == []
        # The dice go on from there, and nothing of the turn was lost.
        script[:] = [("rule", [[5, 4]])]
        message, again, pending = submit("5 4")
        assert (message, again, len(calls)) == ("The dice stand. What next?", None, calls_made + 1)
        assert [x["playerInput"] for x in pending["playerExchanges"]] == ["I sing the mending song.", *lines, "5 4"]
        answered = co._answered_rolls(pending)
    assert [(x["requestedRoll"], x["source"]) for x in answered] == [("2d8", "game" if ruled == "game" else "player")]
    # The answer still counts when the turn goes on to its next request.
    script[:] = [("next", None)]
    message, _card, pending = submit("I sing on.")
    assert message == "Now a check." and [x["requestedRoll"] for x in co._answered_rolls(pending)] == ["2d8"]


@pytest.mark.parametrize("choice_kind", ["choice", "check"])
@pytest.mark.parametrize("ability,skill,label", [
    ("strength", "athletics", "Strength (Athletics)"),
    ("dexterity", "acrobatics", "Dexterity (Acrobatics)"),
    (None, "athletics", "check"),
])
def test_combat_choice_then_named_check_on_reconnect(game, tmp_path, ability, skill, label, choice_kind):
    import json
    from core.managers import combat_orchestrator as co

    actor = {"name": "Ren", "type": "player", "combatantId": "a", "currentHitPoints": 8,
             "status": "alive", "initiative": 15, "faction": "party"}
    enemy = dict(actor, name="Bandit", type="enemy", combatantId="b", initiative=8, faction="hostile")
    path = tmp_path / "fight.json"
    path.write_text(json.dumps({"encounterId": "e", "round": 1, "creatures": [actor, enemy],
                                "combatState": {"pipelineMode": "agentic"}}))
    question = "Athletics or Acrobatics?"
    calls = []

    def scripted(encounter, characters, pending, player_input, **kwargs):
        calls.append(player_input)
        if len(calls) == 1:
            ask = {"kind": choice_kind, "prompt": question}
            if choice_kind == "check":
                # Ticket 005 named only one alternative, without a die or phase.
                ask.update(checkAbility="strength", skill="athletics")
        elif len(calls) == 3:
            return {"stateVersion": encounter["combatState"]["revision"], "intents": [
                {"actorId": "a", "mode": "adjudicated", "action": "check",
                 "playerRoll": {"phase": "check", "faces": [[21]]}},
                {"actorId": "b", "mode": "known", "action": "defend"}]}
        elif len(calls) == 4:
            assert kwargs["correction"]["openRollReply"]["unfitting"]
            # The answer beside dice that did not fit is shown whatever its kind.
            ask = {"kind": "roll" if skill == "acrobatics" else "choice", "prompt": "Roll again."}
        else:
            ask = {"kind": "roll", "phase": "check", "die": "1d20", "prompt": "Roll."}
            if ability:
                ask.update(checkAbility=ability, skill=skill)
        return {"stateVersion": encounter["combatState"]["revision"], "intents": [
            {"actorId": "a", "mode": "adjudicated", "action": "defend" if len(calls) == 1 else "check",
             "requiresPlayerInput": ask, "targets": [], "resources": [], "effects": []},
            {"actorId": "b", "mode": "known", "action": "defend"}]}

    def submit(line):
        with pytest.raises(co.CombatTurnPaused) as pause:
            co.execute_agentic_turn(str(path), ["a", "b"], {}, {}, line, intent_provider=scripted,
                                    narrator=lambda *args: pytest.fail("Unexpected narration"))
        pending = json.loads(path.read_text())["combatState"]["pendingTurn"]
        return pause.value.player_message, co.open_roll_request(pending)

    assert submit("I twist free.") == (question, None)
    web, queue = game
    client = web.socketio.test_client(web.app)
    try:
        client.emit("user_input", {"input": skill.title()})
        message, roll = submit(queue.get_nowait())
        assert len(calls) == 2 and question in calls[1] and skill.title() in calls[1]
        assert message == "Roll." and roll["label"] == label
        if choice_kind == "check":
            message, retried = submit("21")
            assert len(calls) == 4 and message == "Roll again."
            assert retried == roll
            roll = retried
        with roll_prompt.reading_line(roll), roll_prompt.web_combat_card():
            client.disconnect()
            client = web.socketio.test_client(web.app)
            client.emit("request_ui_snapshot", {})
            state = received(client, "ui_state_snapshot")
            card = state["combat_roll"]
            assert state["roll_prompt"] is None and card["phase"] == "check"
            assert card["purposeLabel"] == "for your check" and "namedCheck" not in card
            if ability:
                assert card["label"] == label
            else:
                assert "label" not in card
            assert card["dice"] == [{"count": 1, "sides": 20}] and "dc" not in card
            for _ in range(2):
                client.emit("submit_check_roll", {"id": card["id"], "faces": None})
            assert queue.get_nowait() == "roll" and queue.empty()
    finally:
        client.disconnect()


def test_legacy_and_malformed_combat_checks_keep_the_original_ask():
    from core.managers.combat_orchestrator import open_roll_request

    for identity in (None, {}, {"skill": "athletics"}, {"skill": [], "checkAbility": "strength"},
                     {"skill": "acrobatics", "checkAbility": "unknown"}):
        ask = {"dmRequest": "Roll.", "requestedPhase": "check", "requestedRoll": "1d20"}
        if identity is not None:
            ask["requestedCheck"] = identity
        roll = open_roll_request({"playerExchanges": [ask]})
        assert roll == {"kind": "ask", "phase": "check", "label": "check",
                        "dice": [{"count": 1, "sides": 20}], "eachDie": False}
        with roll_prompt.reading_line(roll), roll_prompt.web_combat_card():
            assert roll_prompt.line_roll() == roll
            card = roll_prompt.current()
            assert card["phase"] == "check" and card["purposeLabel"] == "for your check"
            assert "label" not in card and "namedCheck" not in card and "dc" not in card


@pytest.mark.parametrize("die,count", [("1d20", 1), ("2d20", 2)])
def test_unnamed_combat_check_reconnect_and_manual_answer(game, die, count):
    from core.managers.combat_orchestrator import open_roll_request

    web, queue = game
    ask = {"dmRequest": "Roll.", "requestedPhase": "check", "requestedRoll": die}
    roll = open_roll_request({"playerExchanges": [ask]})
    client = web.socketio.test_client(web.app)
    try:
        with roll_prompt.reading_line(roll), roll_prompt.web_combat_card():
            client.disconnect()
            client = web.socketio.test_client(web.app)
            client.emit("request_ui_snapshot", {})
            state = received(client, "ui_state_snapshot")
            card = state["combat_roll"]
            assert state["roll_prompt"] is None and card["kind"] == "combat"
            assert card["phase"] == "check" and card["purposeLabel"] == "for your check"
            assert card["dice"] == [{"count": count, "sides": 20}] and "label" not in card
            button = {"id": card["id"], "faces": None}
            for _ in range(2):
                client.emit("submit_check_roll", button)
            assert queue.get_nowait() == "roll" and queue.empty()
        assert roll_prompt.current() is None
        with roll_prompt.reading_line(roll), roll_prompt.web_combat_card():
            client.emit("submit_check_roll", button)
            token = roll_prompt.current()["id"]
            line = "17" if count == 1 else "8 17"
            client.emit("user_input", {"input": line})
            client.emit("submit_check_roll", {"id": token, "faces": None})
            assert queue.get_nowait() == line and queue.empty()
    finally:
        client.disconnect()


@pytest.mark.parametrize("player_max", [12, 40])
def test_held_rest_only_asks_player_then_shows_companion_roll_once(game, tmp_path, monkeypatch, player_max):
    import json
    from core.managers import checks_runtime, checks_state, effects_runtime, rest_manager
    from core.nql import checks, resources
    from web import shared_state

    web, _ = game
    party = {"partyMembers": ["Mira"], "partyNPCs": [{"name": "Ranger Gareth"}]}
    (tmp_path / "party_tracker.json").write_text(json.dumps(party))
    paths = {}
    for name in ("Mira", "Ranger Gareth"):
        sheet = {"name": name, "class": "Ranger", "level": 1, "hitPoints": 6, "maxHitPoints": 12,
                 "abilities": {"constitution": 14}, "hitDice": {"d10": 1},
                 "spellcasting": {"spellSlots": {"level1": {"current": 2, "max": 2}}}}
        if name == "Mira":
            sheet["maxHitPoints"] = player_max
        if name == "Ranger Gareth":
            cast = {"kind": "slot", "level": 1, "spell": "goodberry"}
            result = resources.apply_deltas(sheet, resources.casting_resource_delta(cast, sheet))
            assert result.ok and result.sheet["hitPoints"] == 6
            sheet = result.sheet
        path = tmp_path / (name + ".json")
        path.write_text(json.dumps(sheet))
        paths[name] = str(path)

    monkeypatch.setattr(effects_runtime, "_party_sheets", lambda party: ({}, paths))
    monkeypatch.setattr(effects_runtime, "process_effect_lifecycle", lambda *a, **kw: None)
    monkeypatch.setattr(rest_manager.game_clock, "declared_tick", lambda party: 100)
    monkeypatch.setattr(checks_state, "CHECKS_STATE_PATH", str(tmp_path / "checks_state.json"))
    monkeypatch.setattr(checks, "fresh_seed", lambda: (1, 2))
    monkeypatch.setattr(shared_state, "_player_output_sink", web._queue_safe_player_output)
    monkeypatch.setattr(web, "game_output_queue", Queue())
    checks_state.hold_rest({"characterName": "Mira", "die": 10, "count": 1, "restType": "short",
                            "hitDice": {"char:mira": 1}})

    def answer(prompt):
        assert roll_prompt.line_roll()["label"] == "Hit die for Mira"
        assert roll_prompt.line_roll()["dice"] == [{"count": 1, "sides": 10}]
        return "7"

    line = checks_runtime.read_player_line(answer, "")
    assert checks_runtime.settle_pending_rest(line, [])["settled"]
    assert roll_prompt.line_roll() is None
    sent = []
    web._emit_pending_game_output(lambda name, payload: sent.append(payload))
    lines = [m["content"] for m in sent if m["type"] == "system"]
    assert len(lines) == 2 and lines[0].count("Ranger Gareth: hit points (hit dice)") == 1
    hint = "Mira has no Hit Dice left. A long rest restores HP and Hit Dice."
    assert lines[0].count(hint) == int(player_max == 40)
    assert hint not in lines[1]
    assert all(hint not in line for line in checks_state.consume_results(1))
    assert lines[1].count("Mira spends 1 hit die") == 1
    assert lines[1].count("Ranger Gareth spends 1 hit die (d10 +2 Constitution each, at least 1): "
                          "rolled 8 (the game rolled), regains 6 hit points (12/12); d10 hit dice left: 0.") == 1
    saved = json.loads((tmp_path / "Ranger Gareth.json").read_text())
    assert saved["hitDice"]["d10"] == 0 and saved["hitPoints"] == 12
    assert saved["spellcasting"]["spellSlots"]["level1"]["current"] == 1


@pytest.mark.parametrize("compression", [False, True])
def test_seat15_welcome_clarifies_only_the_current_return_request(game, monkeypatch, tmp_path, compression):
    import copy
    import json
    import model_config
    from core.ai import history_markers as hm

    web, _ = game
    dm = web.dm_main
    # Seat15 screen 097, request 290. The pre-E4 save restored the wounds
    # after E3 and a typed return note after two contradictory story rows.
    tracker = tmp_path / "party_tracker.json"
    world = dict(currentLocationId="TW05", activeCombatEncounter="")
    tracker.write_text(json.dumps(dict(worldConditions=world)))
    suffix = " No fight is in progress. Describe the danger without continuing an earlier fight."
    old = hm.marker("user", "Earlier return.", hm.RETURN_NOTE)
    current = hm.marker("user", "Bandit Stronghold. Borin 3/13. Mila 0/9.", hm.RETURN_NOTE)
    history = [old, dict(role="assistant", content="An earlier welcome."),
               dict(role="user", content="Combat concluded."),
               dict(role="assistant", content="The attack continues."),
               dict(role="user", content="Reach Mila.", nql_player_input="Reach Mila."),
               dict(role="assistant", content="The battle continues."), current]
    before = copy.deepcopy(history)
    monkeypatch.setattr(model_config, "COMPRESSION_ENABLED", compression)
    sent = []

    class Captured(Exception):
        pass

    def capture(task, *args, **kwargs):
        assert task == "T067"
        sent.append(kwargs["messages"])
        raise Captured()

    monkeypatch.setattr(dm, "capture_and_fanout", capture)
    for resume in (True, True, False):
        with pytest.raises(Captured):
            dm._get_ai_response_impl(history, prepare_history=False, detached_context={"status": Mock()},
                                     resume_request=resume)
    for messages in sent[:2]:
        notes = [m for m in messages if m.get(hm.MARKER_FIELD) == hm.RETURN_NOTE]
        assert notes == [old, dict(current, content=current["content"] + suffix)]
    assert not any(m.get(hm.MARKER_FIELD) == hm.RETURN_NOTE for m in sent[2])
    assert history == before
    repair = history + [dict(role="assistant", content="draft"), dict(role="user", content="feedback")]
    assert dm._with_return_combat_state(repair, repair=True)[-3]["content"] == current["content"] + suffix
    assert dm._with_return_combat_state(repair) is repair


def test_welcome_no_fight_needs_explicit_empty_and_no_roll(game, tmp_path):
    import json
    from core.ai import history_markers as hm

    web, _ = game
    apply = web.dm_main._with_return_combat_state
    tracker = tmp_path / "party_tracker.json"
    history = [hm.marker("user", "Welcome.", hm.RETURN_NOTE)]
    assert apply(history) is history
    tracker.write_text("{")
    assert apply(history) is history
    for world in ({}, {"activeCombatEncounter": "TW05-E4"}, {"activeCombatEncounter": None},
                  {"activeCombatEncounter": False}, {"activeCombatEncounter": " "}):
        tracker.write_text(json.dumps({"worldConditions": world}))
        assert apply(history) is history
    tracker.write_text(json.dumps({"worldConditions": {"activeCombatEncounter": ""}}))
    for other in ([], [dict(role="system", content="Opening.")],
                  [hm.marker("user", "Arrival.", hm.LOCATION_TRANSITION)],
                  [dict(role="user", content="Dungeon Master Note: Resume the game, the player has returned.")]):
        assert apply(other) is other
    checks = tmp_path / "modules" / "checks_state.json"
    checks.parent.mkdir(exist_ok=True)
    for state in ({"pending": [{"stat": "perception"}]}, {"pending": [], "pendingRest": {"count": 1}}, {}):
        checks.write_text(json.dumps(state))
        assert apply(history) is history


@pytest.mark.parametrize("case", ["completed", "started", "dismissed", "unpublished"])
def test_task_helper_leaving_at_cave(game, monkeypatch, case):
    """Seat 21: PP002 ends on arrival, before the next departure or Load."""
    import json
    from pathlib import Path
    from core.nql import party_helpers as helpers
    from updates import update_character_info
    from web import shared_state

    module = "The_Thornwood_Watch"
    name, oid = "Ranger Marcus", "occ:The_Thornwood_Watch/RO01/ranger_marcus"
    task = "quest:The_Thornwood_Watch/PP002"
    cave, post = "loc:The_Thornwood_Watch/NC01", "loc:The_Thornwood_Watch/RO01"
    party = dict(module=module, partyMembers=["Sylwen"],
                 partyNPCs=[dict(name=name, occupantId=oid, helperTaskId=task)],
                 worldConditions=dict(currentLocationId="NC01", currentLocation="Corrupted Entry Cave"),
                 lastMoveEscorts=dict(module=module, locationId="NC01", occupantIds=[oid, "occ:kael"]))
    helpers.TRACKER.write_text(json.dumps(party))
    status = "started" if case in ("started", "dismissed") else "completed"
    live = dict(format="nql-live-state", checksum="stub", places=[post, cave], requests=[],
                map=dict(party=["char:sylwen"]), characters=[dict(id="char:sylwen", location=cave)],
                quests=[dict(id=task, status=status)],
                occupants=[dict(id=oid, name=name, location=post, kind="person", count=0,
                                attitude="indifferent", tally=[dict(outcome="joined", count=1)])])
    path = Path(helpers.occupants.document_path())
    path.write_text(json.dumps(live))
    monkeypatch.setattr(helpers, "_checked_source", lambda state: "stub")
    monkeypatch.setattr(helpers, "_named_travel_sheet", lambda person: ("marcus.json", True))
    monkeypatch.setattr(update_character_info, "find_character_file_fuzzy", lambda *a, **kw: "marcus.json")
    monkeypatch.setattr(helpers, "service_people", lambda *args: ({}, {}))
    monkeypatch.setattr(helpers, "_notes", helpers.ContextVar("test_departures", default=()))

    def apply(payload, **kwargs):
        after = payload["live_state"]
        after["occupants"][0].update(count=1, tally=[], location=cave)
        after["requests"].append(dict(id=payload["request"]))
        return dict(ok=True, live_state=after)

    monkeypatch.setattr(helpers.apply, "call", apply)
    if case == "unpublished":
        monkeypatch.setattr(helpers.posted_return, "_publish_checked", lambda *args: False)
    events = []
    monkeypatch.setattr(shared_state, "_player_output_sink", events.append)
    rule = ("Current party and local occupant records override earlier narration about who is present "
            "or travelling with the player.")
    history = [dict(role="user", content="Where is Marcus?")]
    assert rule not in str(helpers.model_context(history))
    release = helpers.release(party, ident=oid if case == "dismissed" else None)
    assert bool(release.departed) == (case in ("completed", "dismissed"))
    assert bool(party["partyNPCs"]) == (case == "started")
    came = [oid, "occ:kael"] if case == "started" else ["occ:kael"]
    assert party["lastMoveEscorts"]["occupantIds"] == came
    assert json.loads(helpers.TRACKER.read_text())["lastMoveEscorts"]["occupantIds"] == came
    assert not helpers.release(party).departed
    if case != "completed":
        assert not events
        return
    assert [e["content"] for e in events] == [
        "Ranger Marcus's task has ended. They leave the party to return to their post."]
    assert events[0]["session_only"] and events[0]["type"] == "system"
    helpers.forget_notes()  # Load has no prior invocation's in-memory notes.
    for storyteller in (True, False, True, False):
        messages = helpers.model_context(history, tell_departures=storyteller)
        assert messages[-2]["content"] == rule
        assert messages[-1] == history[0] and len(history) == 1
    path.write_text(json.dumps(live))  # Restore a world without this release.
    assert rule not in str(helpers.model_context(history))


@pytest.fixture(params=["The_Thornwood_Watch", "My_Own_Module"])
def group_game(tmp_path, monkeypatch, request):
    """The real rules engine on a shipped module, and on the same files as a creator's module. A third
    value puts a group of one's own there: its name, and the least and most of them that are written."""
    import json
    import pathlib
    import shutil
    from types import SimpleNamespace
    from core.nql import event_xp as xp, occupants

    module, spot, *own = request.param if isinstance(request.param, tuple) else (request.param, "RO06")
    source = pathlib.Path(__file__).resolve().parents[1] / "modules" / "The_Thornwood_Watch"
    folder = tmp_path / "modules" / module
    shutil.copytree(source, folder, ignore=shutil.ignore_patterns("media", "saved_games", "*.png", "*.jpg"))
    for name in ("module_context.json", "module_context_BU.json", "module_plot_BU.json", "module_declaration.json"):
        path = folder / name
        if path.exists():
            path.write_text(path.read_text(encoding="utf-8").replace("The_Thornwood_Watch", module), encoding="utf-8")
    kind = "bandit" if spot == "RO06" else "bandit_warrior"
    for name, low, high in own:
        path = folder / "areas" / "RO001_BU.json"
        area = json.loads(path.read_text(encoding="utf-8"))
        group, = [room["monsters"][0] for room in area["locations"] if room["locationId"] == spot]
        group.update(name=name, quantity={"min": low, "max": high})
        path.write_text(json.dumps(area), encoding="utf-8")
        block = json.loads((folder / "monsters" / "bandit.json").read_text(encoding="utf-8"))
        kind = name.lower()
        (folder / "monsters" / (kind + ".json")).write_text(json.dumps(dict(block, name=name)), encoding="utf-8")
    (tmp_path / "characters").mkdir()
    for name in ("Mara", "Hilda"):
        (tmp_path / "characters" / (name.lower() + ".json")).write_text(json.dumps(
            {"name": name, "level": 1, "experience_points": 0, "hitPoints": 10, "maxHitPoints": 10}))
    party = {"module": module, "partyMembers": ["Mara", "Hilda"], "partyNPCs": [], "worldConditions": {
        "year": 1492, "month": "Springmonth", "day": 1, "time": "09:44:00",
        "currentLocationId": spot, "currentLocation": "North Tower Overlook", "currentAreaId": spot[:2] + "001"}}
    (tmp_path / "party_tracker.json").write_text(json.dumps(party))
    (tmp_path / "modules" / "world_registry.json").write_text(json.dumps({"modules": {module: {}}}))
    monkeypatch.chdir(tmp_path)
    place = "loc:%s/%s" % (module, spot)
    oid = "occ:%s/%s/%s" % (module, spot, kind)
    assert occupants.request(view=(place,))["ok"]
    requests = iter(range(100))

    def engine(line):
        reply = occupants.request(line % oid, "test:%d" % next(requests), view=(place,))
        assert reply["ok"], reply

    def action(count=None, outcome="departed", method="parley"):
        params = {"occupantId": oid, "outcome": outcome, "reason": "agreed to go"}
        if count is not None:
            params["count"] = count
        if method:
            params["resolutionMethod"] = method
        return {"action": "resolveOccupant", "parameters": params}

    def settle(*args, **kwargs):
        origin, act = xp.freeze(party), action(*args, **kwargs)
        refusal = xp.problem([act], origin)
        if not refusal:
            candidate = json.dumps({"narration": "They go.", "actions": [act]})
            xp.commit(candidate, act, xp.Approval(candidate, origin), current=lambda: None)
        return refusal

    def each():
        return [json.loads((tmp_path / "characters" / (n + ".json")).read_text())["experience_points"]
                for n in ("mara", "hilda")]

    def fight(number, beaten, *, bind=True):
        """What the finished fight pays each member, and its record on the roster."""
        encounter = {"encounterId": "RO06-E%d" % number, "encounterSummary": "", "creatures": [
            {"type": "player", "name": "Mara", "status": "alive"}] + [
            {"type": "enemy", "name": "Bandit_%d" % i, "monsterType": kind if own else "bandit", "status": "dead",
             "currentHitPoints": 0, **({"occupantId": oid} if bind else {})} for i in range(beaten)]}
        (tmp_path / "modules" / "encounters").mkdir(exist_ok=True)
        path = tmp_path / "modules" / "encounters" / ("encounter_RO06-E%d.json" % number)
        path.write_text(json.dumps(encounter))
        paid = []

        def rewards(encounter_path, character_paths, amount, **kwargs):
            paid.append(amount)
            return dict(encounter, combatState={"completion": {}})

        monkeypatch.setattr("core.managers.combat_transaction.apply_combat_rewards", rewards)
        xp.settle_combat(str(path), [], fence=0)
        occupants.resolve_combat("RO06-E%d" % number)
        return paid[0]

    def row():
        live = json.loads((tmp_path / "live_state.json").read_text())
        return next(o for o in live["occupants"] if o["id"] == oid)

    return SimpleNamespace(place=place, xp=xp, occupants=occupants, party=party, module=module, oid=oid, engine=engine,
                           action=action, settle=settle, each=each, fight=fight, row=row)


# #2577: the line sent in replay21, byte for byte.
_IN_SIGHT = (
    "\n\n    IN PLAIN SIGHT (already here and not yet aware of the player; show them once, as the player first sees them on "
    "arriving, with no dialogue and no new action; start no encounter):\n    ")


@pytest.mark.parametrize("module, fit, total, other, half", [
    ("The_Thornwood_Watch", 5, 7, [], ["void-energy-discharge", "concealed-pit-trap"]),
    ("Keep_of_Doom", 6, 22, ["unstable-stair-climb"], [])])
def test_a_declared_trap_has_the_words_and_numbers_of_its_author(module, fit, total, other, half):
    """#2577: one trap at the row's place says the same save, the same DC and the same dice. A row cannot say "half on
    a success": the two that need it are named here, and a success costs nothing there."""
    import json
    import pathlib
    from core.validation.module_hazards import read_hazards

    traps = [(location["locationId"], "%(description)s %(damage)s" % trap)
             for path in sorted(pathlib.Path("modules", module, "areas").glob("*_BU.json"))
             for location in json.loads(path.read_text(encoding="utf-8"))["locations"]
             for trap in location.get("traps") or []]
    rows, faults = read_hazards("modules/" + module)
    assert (len(traps), len(rows), faults) == (total, fit + len(other), ())

    def written(row):
        (stat, *more), harm = row["check"]["stats"], row["failureDamage"]
        said = ("DC %d %s sav" % (row["check"]["dc"], stat.split(":")[1].title()),
                "%dd%d %s" % (harm["count"], harm["sides"], harm.get("damageType")))
        return [trap for trap in traps if trap[0] == row["locationId"] and not more and all(part in trap[1] for part in said)]

    found = {row["id"]: written(row) for row in rows}
    assert [oid for oid, matches in found.items() if not matches] == other
    assert all(len(matches) == 1 for matches in found.values() if matches)
    assert [oid for oid, matches in found.items() if matches and " for half" in matches[0][1]] == half


@pytest.mark.parametrize("group_game", [("The_Thornwood_Watch", "NC02"), ("My_Own_Module", "NC02")], indirect=True)
def test_a_declared_thornwood_trap_deals_the_damage_its_author_wrote(group_game):
    """Grukk cut the briars and no draft could say what they cost: the trap was not declared, and the turn was lost (#2577)."""
    import json
    from core.managers import check_damage, check_hazards, checks_state

    game = group_game
    with open("characters/mara.json", "w") as stream:
        json.dump({"name": "Mara", "level": 1, "experience_points": 0, "hitPoints": 20, "maxHitPoints": 20, "status": "alive",
                   "abilities": dict.fromkeys(("strength", "dexterity", "constitution", "intelligence", "wisdom", "charisma"), 10)}, stream)
    ask = {"characterName": "Mara", "stat": "save:constitution", "dc": 13, "reason": "resisting the animated thorn barrier"}
    reply = lambda oid: {"actions": [{"action": "rollCheck", "parameters": dict(ask, hazardId=oid)}]}
    assert not check_damage.admitted(reply("NC02_animated_thorn_barriers"), game.party)
    assert check_damage.admitted(reply("animated-thorn-barriers"), game.party)
    block = check_hazards.projection((game.module, "NC02"))["content"]
    assert json.loads(block.split("\n")[-1]) == [{
        "hazardId": "animated-thorn-barriers", "label": "Save against the animated thorn barriers",
        "stats": ["save:constitution"], "dc": 13}]

    def hurt(face, check_id, stat="save:constitution"):
        before = json.load(open("characters/mara.json"))["hitPoints"]
        named = dict(reply("animated-thorn-barriers")["actions"][0]["parameters"], stat=stat)
        assert check_damage.stage(named, check_id, None)["pending"]["stat"] == "save:constitution"
        assert check_damage.settle(checks_state.load_checks_state()["pending"][0], faces=[face])
        return before - json.load(open("characters/mara.json"))["hitPoints"]

    assert hurt(20, "c1") == 0 and 2 <= hurt(1, "c2") <= 12
    assert hurt(20, "c3", "Save:Constitution") == 0 and hurt(20, "c4", "save: constitution") == 0


@pytest.mark.parametrize("group_game", [("The_Thornwood_Watch", "NC05"), ("My_Own_Module", "NC05")], indirect=True)
def test_the_arrival_shows_the_enemies_the_author_puts_in_plain_sight(group_game, monkeypatch, tmp_path):
    """Only those marked, only while they are here and hostile. Without a mark the request is what it always was."""
    import json
    from web import web_interface as web

    game, dm = group_game, web.dm_main
    folder = tmp_path / "modules" / game.module
    path = folder / "module_declaration.json"
    declared = json.loads(path.read_text(encoding="utf-8"))
    marked = declared["plainSight"]
    rooms = {room["locationId"]: room for area in (folder / "areas").glob("*_BU.json")
             for room in json.loads(area.read_text(encoding="utf-8"))["locations"]}
    monkeypatch.setattr(dm.location_manager, "get_storage_at_location", lambda place: [])
    monkeypatch.setattr(dm, "get_location_data_from_party_tracker",
                        lambda party: rooms[party["worldConditions"]["currentLocationId"]])

    def arrive(place="NC05"):
        world = dict(game.party["worldConditions"], currentLocationId=place, currentAreaId=None)
        return dm._transition_arrival_facts(dict(game.party, worldConditions=world))

    def declare(**changes):
        path.write_text(json.dumps(dict(declared, **changes)), encoding="utf-8")

    def line(*names):
        return _IN_SIGHT + json.dumps([{"name": name} for name in names])

    malarok, guard, wolf = "Malarok the Corruptor", "Elite Bandit Bodyguard", "Corrupted Wolf"
    keys = dict(zip((malarok, guard, wolf), marked[0]["occupants"]))

    def engine(verb, name, rest):
        reply = game.occupants.request('%s occupant "occ:%s/NC05/%s" %s;' % (verb, game.module, keys[name], rest),
                                       "sight:%s:%s" % (name, rest), view=("loc:%s/NC05" % game.module,))
        assert reply["ok"], reply

    full = arrive()
    assert full.count(line(malarok, guard, wolf)) == 1 and full.endswith(line(malarok, guard, wolf) + "\n")
    today = full.replace(line(malarok, guard, wolf), "")
    # The foes of every other place stay unsaid, those who lie in wait in the North Tower among them.
    assert [place for place in rooms if "IN PLAIN SIGHT" in arrive(place)] == ["NC05"]
    assert game.occupants.view(["loc:%s/RO06" % game.module])[0]["present"][0]["attitude"] == "hostile"
    # No mark, another place's, or one that cannot be read. The list of bosses, which the game writes itself, is no mark.
    assert declared["bossEncounters"]
    for wrong in ([], None, {}, "NC05", [{}], [dict(marked[0], locationId="RO06")], [dict(marked[0], occupants=[])],
                  [dict(marked[0], occupants=[["malarok_the_corruptor"], "nobody"])], [marked[0], "NC05"], [["NC05"]]):
        declare(plainSight=wrong)
        assert arrive() == today, wrong
    declare(plainSight=[dict(marked[0], occupants=marked[0]["occupants"][::-1])])
    assert line(wolf, guard, malarok) in arrive()  # the author's order
    # A game begun before the mark: the installed copy of the same adventure has it. A creator's own module has none.
    old = {key: value for key, value in declared.items() if key != "plainSight"}
    path.write_text(json.dumps(old), encoding="utf-8")
    assert arrive() == (full if game.module == "The_Thornwood_Watch" else today)
    declare()
    # Somebody else at the place is told of after them, as ever.
    reply = game.occupants.request('move occupant "occ:%s/NC03/the_withered_hart" to "loc:%s/NC05";' % (
        game.module, game.module), "hart")
    assert reply["ok"], reply
    text = arrive()
    assert text.index("PRESENT HERE") > text.index(line(malarok, guard, wolf))
    assert text.replace(line(malarok, guard, wolf), "").startswith(today.rstrip("\n"))
    # At peace, beaten or gone: no longer shown so.
    engine("set", malarok, "attitude indifferent")
    assert line(guard, wolf) in arrive()
    engine("set", malarok, "attitude hostile")
    engine("resolve", malarok, "as defeated")
    assert line(guard, wolf) in arrive()
    engine("count", guard, "as 1"), engine("resolve", guard, "as fled")
    assert line(wolf) in arrive()
    engine("count", wolf, "as 2"), engine("resolve", wolf, "as died by 1")
    assert line(wolf) in arrive()
    engine("resolve", wolf, "as died")
    assert "IN PLAIN SIGHT" not in arrive()


@pytest.mark.parametrize("built", [True, False])
def test_a_fight_that_opens_ends_the_checks_won_before_it(group_game, monkeypatch, tmp_path, built):
    """#2577: through the game's own fight step; only the builder's child process is stood in for."""
    import json
    from core.ai import action_handler
    from core.managers import checks_state
    from utils import child_process

    won = dict(stat="skill:investigation", total=14, dc=11, reason="searching the heap", place=[group_game.module, "RO06"])
    checks_state.add_result("won", won=won)
    checks_state.consume_results(3)
    assert checks_state.load_checks_state()["delivered"]["won"] == [won]
    (tmp_path / "modules" / "encounters").mkdir()
    (tmp_path / "modules" / "encounters" / "encounter_RO06-E1.json").write_text(json.dumps({"encounterId": "RO06-E1"}))

    def child(argv, **kwargs):
        with open(argv[argv.index("--result-file") + 1], "w") as result:
            json.dump(dict(version=1, status="saved" if built else "failed", encounterId="RO06-E1"), result)
        return 0, "", ""

    monkeypatch.setattr(child_process, "run_fenced", child)
    action_handler.process_action({"action": "createEncounter", "parameters": {
        "encounterSummary": "They strike.", "player": "Mara", "npcs": [], "monsters": ["Bandit"]}}, group_game.party, {}, [])
    assert checks_state.load_checks_state()["delivered"] == dict(turn=3, lines=["won"], **({} if built else dict(won=[won])))
    checks_state.consume_results(4)
    assert checks_state.won_before_turn(4) == ([] if built else [won])


@pytest.mark.parametrize("turn", ["ordinary", "travel", "fight", "no fight", "player's dice", "companion's dice"])
def test_an_offer_to_advance_counts_only_where_the_player_could_see_it(group_game, monkeypatch, tmp_path, turn):
    """#2577: each through the game's own step; only the screen and the builder's child process are stood in for."""
    import json
    import main
    from core.ai import action_handler
    from core.managers import checks_runtime, checks_state
    from utils import child_process
    from utils.capture import live_provider_call

    hero = dict(name="Mara", level=1, levelUpsPending=1, hitPoints=9)
    monkeypatch.setattr(checks_runtime, "_levelup_player", lambda party: hero)
    monkeypatch.setattr(checks_runtime, "LAST_LEVELUP_OFFER", None)

    def offered(marker, quiet=True):
        return "ADVANCEMENT" in checks_runtime.levelup_offer_note(group_game.party, marker, quiet=quiet)

    def play():
        if turn == "travel":
            monkeypatch.setattr(live_provider_call, "_check_live_authority", lambda scope: None)
            monkeypatch.setattr(main, "display_dm_narration", lambda text, message_id=None: None)
            monkeypatch.setattr(action_handler, "_write_location_transition_checkpoint", lambda checkpoint: None)
            trip = dict(operation_id="t1", narration=dict(status="retained", text="You arrive.", message_id="m1"))
            assert main._publish_transition_narration(trip, None, True, None)
        elif "fight" in turn:
            folder = tmp_path / "modules" / "encounters"
            folder.mkdir(exist_ok=True)
            (folder / "encounter_RO06-E1.json").write_text(json.dumps({"encounterId": "RO06-E1"}))

            def child(argv, **kwargs):
                with open(argv[argv.index("--result-file") + 1], "w") as result:
                    json.dump(dict(version=1, status="saved" if turn == "fight" else "failed", encounterId="RO06-E1"), result)
                return 0, "", ""

            monkeypatch.setattr(child_process, "run_fenced", child)
            action_handler.process_action({"action": "createEncounter", "parameters": {
                "encounterSummary": "They strike.", "player": "Mara", "npcs": [], "monsters": ["Bandit"]}},
                group_game.party, {}, [])
        elif "dice" in turn:
            told = dict(resolved="Kira: succeeds") if "companion" in turn else dict(pending=dict(characterName="Mara"))
            monkeypatch.setattr(checks_runtime, "stage_roll_check", lambda parameters: told)
            action_handler.process_action({"action": "rollCheck", "parameters": {
                "characterName": "Mara", "stat": "skill:perception", "dc": 12}}, group_game.party, {}, [])

    unseen = turn in ("travel", "fight", "player's dice")
    assert offered(5) and offered(5)  # a turn built again has the same offer, counted once
    assert checks_state.levelup_offer()["issues"] == 1
    checks_state.set_levelup_offer(dict(checks_state.levelup_offer(), issues=2))  # one was seen before
    for _ in range(2):  # never taken back twice
        play()
        assert checks_state.levelup_offer()["issues"] == (1 if unseen else 2)
    assert not offered(6, quiet=False)
    assert offered(7) is unseen
    assert checks_state.levelup_offer()["issues"] == 2
    # A turn without an offer takes none back, and neither does a game loaded since.
    assert not offered(8)
    play()
    assert checks_state.levelup_offer()["issues"] == 2
    checks_state.set_levelup_offer(dict(checks_state.levelup_offer(), lastTurn=3, seen=0))
    monkeypatch.setattr(checks_runtime, "LAST_LEVELUP_OFFER", dict(
        name="Mara", characterId=checks_state.levelup_offer()["characterId"], targetLevel=2, turn=7))
    play()
    assert checks_state.levelup_offer()["issues"] == 2
    # An old save with its three spent keeps them: nothing says whether they were seen, and nobody is pressed.
    checks_state.set_levelup_offer(dict(checks_state.levelup_offer(), issues=3, seen=0, lastTurn=8))
    assert not any(offered(marker) for marker in range(9, 30))
    play()
    assert checks_state.levelup_offer()["issues"] == 3
    hero.update(level=2)
    assert offered(30)  # the next level starts anew


def stand_down(oid, attitude="indifferent", method="standDown", **more):
    return {"action": "setOccupantAttitude", "parameters": {
        "occupantId": oid, "attitude": attitude, **({"resolutionMethod": method} if method else {}), **more}}


def commit_all(game, actions, origin=None):
    """Every settlement of a reviewed reply, in its order. Returns the refusal."""
    import json

    origin = origin or game.xp.freeze(game.party)
    refusal = game.xp.problem(actions, origin)
    candidate = json.dumps({"narration": "Peace.", "actions": actions})
    for act in [] if refusal else actions:
        if game.xp.is_settlement(act, origin):
            game.xp.commit(candidate, act, game.xp.Approval(candidate, origin), current=lambda: None)
    return refusal


@pytest.mark.parametrize("count, members", [(None, 2), (3, 3), (9, 2), ("3", 2)])
@pytest.mark.parametrize("attitude", ["friendly", "indifferent"])
def test_group_that_stands_down_is_paid_once_and_stays(group_game, count, members, attitude):
    import json
    from core.nql import travel

    game = group_game
    assert travel._hostiles(game.place, ".") == ["Bandit"]
    act = stand_down(game.oid, attitude, **({} if count is None else {"count": count}))
    assert commit_all(game, [act]) is None
    row, pay = game.row(), [members * 25 // 2] * 2
    assert (row["count"], row["attitude"], row.get("tally")) == (members, attitude, None) and game.each() == pay
    assert travel._hostiles(game.place, ".") == []
    with open("modules/event_xp.json", encoding="utf-8") as stream:
        assert "owed" not in json.load(stream)
    # Said again, or after a betrayal, it is an attitude change and no more.
    for turn in range(2):
        assert not game.xp.is_settlement(act, game.xp.freeze(game.party))
        assert game.occupants.apply_dm_action(
            "setOccupantAttitude", act["parameters"], "dm:%d" % turn, game.module, "RO06")["ok"]
        assert game.row()["attitude"] == attitude and game.each() == pay
        game.engine('set occupant "%s" attitude hostile;')
    assert game.fight(1, 1) == 0 and game.fight(2, members - 1) == 0 and game.row()["count"] == 0


def test_a_group_that_stood_down_may_leave_later_for_nothing(group_game):
    game = group_game
    assert commit_all(game, [stand_down(game.oid, count=4)]) is None and game.each() == [50, 50]
    assert game.settle(1) is None and game.settle() is None
    assert game.row()["count"] == 0 and game.each() == [50, 50]
    assert game.settle() == game.xp.INVALID


def test_only_those_still_here_and_unpaid_earn_a_stand_down(group_game):
    game = group_game
    game.engine('count occupant "%s" as 4;')
    assert game.fight(1, 1) == 25 // 2
    assert game.settle(1) is None and game.each() == [12, 12]
    assert commit_all(game, [stand_down(game.oid, count=1)]) is None
    assert game.row()["count"] == 2 and game.each() == [37, 37]


@pytest.mark.parametrize("method", [None, "parley", "standdown", ["standDown"]])
def test_an_attitude_without_the_method_pays_nothing(group_game, method):
    game = group_game
    act = stand_down(game.oid, "friendly", method)
    assert not game.xp.is_settlement(act, game.xp.freeze(game.party)) and game.xp.problem([act], None) is None
    assert not game.xp.is_settlement(stand_down(game.oid, "hostile"), None)
    assert game.occupants.apply_dm_action("setOccupantAttitude", act["parameters"], "dm:1", game.module, "RO06")["ok"]
    assert game.row()["attitude"] == "friendly" and "count" not in game.row() and game.each() == [0, 0]
    # Friendly already: nothing is left to pay for.
    assert not game.xp.is_settlement(stand_down(game.oid), game.xp.freeze(game.party))


CAMP = pytest.mark.parametrize("group_game", [("The_Thornwood_Watch", "TW05"), ("My_Own_Module", "TW05")], indirect=True)


@pytest.fixture
def salt_cellar(group_game, tmp_path):
    """A second invented adventure has joined the game: two rooms, two rats, one of them beaten. `rooms` writes its
    folder, under other letters if asked; `rats` is what the record holds of them."""
    import json
    import shutil
    from types import SimpleNamespace

    game, folder, rat = group_game, tmp_path / "modules" / "Salt_Cellar", "occ:Salt_Cellar/A02/salt_rat"

    def rooms(letters="A"):
        (folder / "areas").mkdir(parents=True, exist_ok=True)
        text = json.dumps({"areaId": "SC001", "areaName": "Salt Cellar", "locations": [
            {"locationId": letters + "01", "name": "Salt Stair", "monsters": []},
            {"locationId": letters + "02", "name": "Salt Vault", "monsters": [
                {"name": "Salt Rat", "quantity": {"min": 2, "max": 2}}]}]})
        for name in ("SC001.json", "SC001_BU.json"):
            (folder / "areas" / name).write_text(text)

    def join():
        (tmp_path / "modules" / "world_registry.json").write_text(json.dumps(
            {"modules": {game.module: {}, "Salt_Cellar": {"plotObjective": "Clear the cellar."}}}))

    def record():
        return json.loads((tmp_path / "live_state.json").read_text())

    rooms()
    join()
    assert game.occupants.request(
        'resolve occupant "%s" as defeated by 1 because "beaten";' % rat, "cellar:1", view=(game.place,))["ok"]
    return SimpleNamespace(
        folder=folder, rooms=rooms, join=join, record=record, delete=lambda: shutil.rmtree(folder),
        held=lambda: sorted(p for p in record()["places"] if "Salt_Cellar" in p),
        rats=lambda: next(o for o in record()["occupants"] if o["id"] == rat))


@pytest.mark.parametrize("group_game", ["My_Own_Module"], indirect=True)
@pytest.mark.parametrize("how", ["folder deleted", "other letters", "other letters, played on"])
def test_rooms_that_are_gone_never_stop_a_settlement(group_game, salt_cellar, how):
    """The player deleted the folder of another adventure, or loaded a save from before its rooms got other letters: the
    engine then refused every settlement, everywhere, and nothing ever repaired it."""
    from utils import quest_record

    game, cellar = group_game, salt_cellar
    old, rats = ["loc:Salt_Cellar/A01", "loc:Salt_Cellar/A02"], cellar.rats()
    assert cellar.held() == old and (rats["count"], [row["outcome"] for row in rats["tally"]]) == (1, ["defeated"])
    cellar.delete()
    if how != "folder deleted":
        cellar.rooms("TX")
    if how.endswith("played on"):
        assert game.occupants.request(view=(game.place,))["ok"]
        assert cellar.held() == old + ["loc:Salt_Cellar/TX01", "loc:Salt_Cellar/TX02"]
    assert not quest_record.refused({"plotPointId": "PP002", "newStatus": "in progress"}, game.module)
    assert quest_record.refused({"plotPointId": "PP003", "newStatus": "completed"}, game.module)
    assert game.settle(1) is None and game.row()["count"] == 1 and game.each() == [12, 12]
    assert commit_all(game, [stand_down(game.oid)]) is None
    assert game.row()["attitude"] == "indifferent" and game.each() == [24, 24]
    # The record of those rooms is kept, and it counts again when the adventure comes back.
    assert set(old) <= set(cellar.held()) and cellar.rats() == rats
    if how != "folder deleted":
        cellar.delete()
    cellar.rooms()
    view = game.occupants.request(view=("loc:Salt_Cellar/A02",))
    assert view["ok"] and view["locations"][0]["location"]["name"] == "Salt Vault" and cellar.rats() == rats


@pytest.mark.parametrize("group_game", ["My_Own_Module"], indirect=True)
def test_a_settlement_refused_for_its_own_reason_stays_refused_beside_rooms_that_are_gone(group_game, salt_cellar, tmp_path):
    import json

    game, act = group_game, group_game.action(2)
    salt_cellar.delete()
    origin = game.xp.freeze(game.party)
    candidate = json.dumps({"narration": "They go.", "actions": [act]})
    game.engine('count occupant "%s" as 2;')
    game.engine('resolve occupant "%s" as departed by 2 because "they left before";')
    before = (tmp_path / "live_state.json").read_bytes()
    for _ in range(2):
        with pytest.raises(game.xp.SettlementChanged):
            game.xp.commit(candidate, act, game.xp.Approval(candidate, origin), current=lambda: None)
        # The engine itself, asked past every check before it: nobody is left to go.
        with pytest.raises(game.xp.SettlementChanged, match="fresh settlement"):
            game.xp._stage_terminal(".", salt_cellar.record(), origin, act["parameters"], "settlement-xp:late")
    assert (tmp_path / "live_state.json").read_bytes() == before and game.each() == [0, 0]
    assert not (tmp_path / "modules" / "event_xp.json").exists()


@pytest.mark.parametrize("group_game", ["My_Own_Module"], indirect=True)
@pytest.mark.parametrize("broken", ["area", "registry"])
def test_a_file_that_cannot_be_read_is_no_room_that_is_gone(group_game, salt_cellar, tmp_path, broken):
    """Half-written while an adventure is built, or a bad disk: nothing is settled on such a reading, nothing is
    written, and the settlement goes through once the file is whole again."""
    game, cellar = group_game, salt_cellar
    path = cellar.folder / "areas" / "SC001_BU.json" if broken == "area" else tmp_path / "modules" / "world_registry.json"
    before, whole = (tmp_path / "live_state.json").read_bytes(), path.read_bytes()
    path.write_bytes(whole[:len(whole) // 2])
    with pytest.raises(ValueError):
        game.settle(1)
    if broken == "area":  # as every call does
        with pytest.raises(ValueError):
            game.occupants.request(view=(game.place,))
    assert (tmp_path / "live_state.json").read_bytes() == before and game.each() == [0, 0]
    assert not (tmp_path / "modules" / "event_xp.json").exists()
    path.write_bytes(whole)
    assert game.settle(1) is None and game.each() == [12, 12]
    assert cellar.held() == ["loc:Salt_Cellar/A01", "loc:Salt_Cellar/A02"]


@pytest.mark.parametrize("group_game", ["My_Own_Module"], indirect=True)
@pytest.mark.parametrize("attitude", ["friendly", "indifferent"])
@pytest.mark.parametrize("missing", ["folder", "area file", "authored copies"])
def test_a_price_lost_between_review_and_commit_is_never_booked_for_nothing(
        group_game, salt_cellar, tmp_path, missing, attitude):
    """The review found a price for them; at the commit the files of their room are gone for a moment. Recorded for
    nothing then, a friend could never be paid again: it is refused, and paid once when the files are back."""
    import json
    import shutil

    game, folder, away = group_game, tmp_path / "modules" / group_game.module, tmp_path / "away"
    act = stand_down(game.oid, attitude)
    origin = game.xp.freeze(game.party)
    candidate = json.dumps({"narration": "Peace.", "actions": [act]})
    gone = [folder] if missing == "folder" else sorted(
        (folder / "areas").glob("RO001*.json" if missing == "area file" else "*_BU.json"))
    before = (tmp_path / "live_state.json").read_bytes()
    away.mkdir()
    for path in gone:
        shutil.move(str(path), str(away / path.name))
    with pytest.raises(game.xp.SettlementChanged):
        game.xp.commit(candidate, act, game.xp.Approval(candidate, origin), current=lambda: None)
    assert gone and (tmp_path / "live_state.json").read_bytes() == before and game.each() == [0, 0]
    assert not (tmp_path / "modules" / "event_xp.json").exists()
    for path in gone:
        shutil.move(str(away / path.name), str(path))
    assert commit_all(game, [act]) is None
    assert game.row()["attitude"] == attitude and game.each() == [25, 25]
    assert not game.xp.is_settlement(act, game.xp.freeze(game.party))


def camp(game):
    import json

    ids = [game.oid.rsplit("/", 1)[0] + "/" + name for name in ("bandit_captain_gorvek", "bandit_sentry", "bandit_warrior")]
    with open("live_state.json") as stream:
        rows = {o["id"]: o for o in json.load(stream)["occupants"]}
    return ids, [(rows[oid]["attitude"], rows[oid].get("count")) for oid in ids]


@pytest.fixture
def player_lines(monkeypatch):
    from web import shared_state

    lines = []
    monkeypatch.setattr(shared_state, "_player_output_sink", lambda row: lines.append((row["type"], row["content"])))
    return lines


@CAMP
def test_three_rounded_shares_make_one_notice_after_the_story(quest_game, player_lines, monkeypatch):
    import json
    import main

    game = quest_game
    game.sheet("Tam")
    game.tracker(partyNPCs=[{"name": "Tam"}])
    reply = json.dumps({"narration": "Peace.", "actions": [stand_down(oid) for oid in camp(game)[0]]})
    history = [{"role": "user", "content": "Player: Parley."}]
    monkeypatch.setattr(main, "display_dm_narration", lambda text: player_lines.append(("story", text)))
    main.process_ai_response(reply, game.party, {}, history, player_input="Parley.", review_context={
        "candidate": reply, "event_xp_approval": game.xp.Approval(reply, game.xp.freeze(game.party))})
    assert game.xp_of("Mara", "Hilda", "Tam") == [66 + 16 + 66] * 3
    assert player_lines == [("story", "Peace."), ("system", "Each of you gains 148 experience: trouble settled without a fight.")]
    assert player_lines[-1][1] not in json.dumps(history)


@CAMP
@pytest.mark.parametrize("order", [(0, 1, 2), (2, 0, 1), (1, 2, 0)])
def test_a_camp_stands_down_together(group_game, order):
    game = group_game
    ids, before = camp(game)
    assert before == [("hostile", 1), ("hostile", None), ("hostile", None)]
    acts = [stand_down(ids[i]) for i in order]
    for bad in (acts + [acts[0]], acts + [stand_down("occ:nobody")], acts + [stand_down(ids[0], method=None)],
                acts + [{"action": "rest", "parameters": {}}]):
        assert commit_all(game, bad) == game.xp.INVALID
    assert commit_all(game, acts + [{"action": "rollCheck", "parameters": {}}]).startswith(
        "setOccupantAttitude cannot share a reply with: rollCheck. Ask for the check, ")
    assert game.each() == [0, 0] and camp(game)[1] == before
    assert commit_all(game, acts) is None
    assert camp(game)[1] == [("indifferent", 1), ("indifferent", 2), ("indifferent", 2)]
    assert game.each() == [225, 225]  # (200 + 2 x 25 + 2 x 100), shared by two
    # No one is left to pay, so the storyteller is told of no one.
    assert game.xp.freeze(game.party).context() is None


@CAMP
def test_a_camp_stands_down_together_or_not_at_all(group_game, monkeypatch):
    game = group_game
    ids, before = camp(game)
    stage = game.xp._stage_stand_down

    def refuse(root, live, origin, params, *rest):
        if params["occupantId"] == ids[2]:
            raise game.xp.SettlementChanged("The engine refused the last one")
        return stage(root, live, origin, params, *rest)

    monkeypatch.setattr(game.xp, "_stage_stand_down", refuse)
    with pytest.raises(game.xp.SettlementChanged):
        commit_all(game, [stand_down(oid) for oid in ids])
    assert camp(game)[1] == before and game.each() == [0, 0]


@CAMP
@pytest.mark.parametrize("first", [0, 2])
def test_a_camp_with_one_already_paid_still_stands_down(group_game, first):
    game = group_game
    ids, _ = camp(game)
    assert commit_all(game, [stand_down(ids[first])]) is None
    assert game.each() == [100, 100]
    game.occupants.request('set occupant "%s" attitude hostile;' % ids[first], "again", view=(game.place,))
    assert commit_all(game, [stand_down(oid, "friendly") for oid in ids]) is None
    assert [attitude for attitude, _ in camp(game)[1]] == ["friendly"] * 3
    assert game.each() == [225, 225]


@CAMP
def test_one_group_stands_down_while_another_changes_heart_for_no_pay(group_game):
    import json
    import main

    game = group_game
    ids, before = camp(game)
    origin = game.xp.freeze(game.party)

    def heart(oid, attitude):
        return {"action": "setOccupantAttitude", "parameters": {"occupantId": oid, "attitude": attitude}}

    # Someone settled in the same reply, someone who is not here and an attitude that is none are refused as before.
    for bad in (heart(ids[0], "hostile"), heart("occ:nobody", "friendly"), heart(ids[1], "calm"),
                heart("occ:%s/TW06/bandit" % game.module, "friendly")):
        assert commit_all(game, [stand_down(ids[0]), bad]) == game.xp.INVALID
    assert commit_all(game, [stand_down(ids[0]), heart(ids[1], "friendly"), heart(ids[1], "hostile")]) == game.xp.INVALID
    assert camp(game)[1] == before and game.each() == [0, 0]
    # The order of the reply is no matter, and a group that stays hostile may say so.
    clock = {"action": "updateTime", "parameters": {"timeEstimate": 5}}
    reply = [heart(ids[2], "hostile"), clock, heart(ids[1], "indifferent"), stand_down(ids[0])]
    ok, normal = main._normalize_dm_candidate(
        json.dumps({"narration": "Peace.", "actions": reply}), game.party, event_origin=origin)
    acts = json.loads(normal["candidate"])["actions"]
    assert ok and acts == [reply[3], reply[0], reply[2], clock]
    assert commit_all(game, acts) is None
    assert camp(game)[1] == [("indifferent", 1), ("indifferent", None), ("hostile", None)]
    assert game.each() == [100, 100]  # the captain alone; the others can still be won


@CAMP
def test_a_change_of_heart_is_made_with_the_stand_down_or_not_at_all(group_game, monkeypatch):
    game = group_game
    ids, before = camp(game)
    stage = game.xp._stage_stand_down
    other = {"action": "setOccupantAttitude", "parameters": {"occupantId": ids[1], "attitude": "friendly"}}

    def refuse(root, live, origin, params, *rest):
        if params["occupantId"] == ids[1]:
            raise game.xp.SettlementChanged("The engine refused the other one")
        return stage(root, live, origin, params, *rest)

    with monkeypatch.context() as patch:
        patch.setattr(game.xp, "_stage_stand_down", refuse)
        with pytest.raises(game.xp.SettlementChanged):
            commit_all(game, [stand_down(ids[0]), other])
    assert camp(game)[1] == before and game.each() == [0, 0]


@pytest.mark.parametrize("group_game", [("My_Own_Module", "TW05")], indirect=True)
def test_a_reply_with_a_stand_down_a_change_of_heart_and_coins_runs_once(bargain, monkeypatch):
    from core.nql import occupants

    game, sent = bargain, []
    ids, _ = camp(game)
    apply = occupants.apply_dm_action
    monkeypatch.setattr(occupants, "apply_dm_action", lambda *a, **k: (sent.append(a[0]), apply(*a, **k))[1])
    other = {"action": "setOccupantAttitude", "parameters": {"occupantId": ids[1], "attitude": "friendly"}}
    game.play(stand_down(ids[0]), other, game.give("Mara", 5))
    assert [attitude for attitude, _ in camp(game)[1]] == ["indifferent", "friendly", "hostile"]
    assert game.purses() == [(125, 5), (125, 0)] and game.shown == ["They go."] and sent == []


@CAMP
def test_a_stand_down_comes_first_wherever_the_reply_lists_it(group_game):
    import json
    import main

    game = group_game
    acts = [stand_down(oid) for oid in camp(game)[0]]
    heal = {"action": "updateCharacterInfo", "parameters": {"characterName": "Mara", "changes": "Expended 1 slot."}}
    clock = {"action": "updateTime", "parameters": {"timeEstimate": 5}}
    move = {"action": "transitionLocation", "parameters": {"newLocation": "TW02"}}
    origin = game.xp.freeze(game.party)

    def review(actions, event_origin=origin):
        ok, normal = main._normalize_dm_candidate(
            json.dumps({"narration": "Peace.", "actions": actions}), game.party, event_origin=event_origin)
        assert ok
        return json.loads(normal["candidate"])["actions"]

    assert review([heal, acts[0], clock, *acts[1:]]) == [*acts, heal, clock]
    assert review([heal, *acts], None) == [*acts, heal]
    # A reply that is no use in that order either stays as it was written.
    roll = {"action": "rollCheck", "parameters": {}}
    assert review([roll, *acts]) == [roll, *acts]
    quest = {"action": "updatePlot", "parameters": {"plotPointId": "PP002", "newStatus": "in progress", "plotImpact": "Peace."}}
    assert review([quest, *acts]) == [*acts, quest]
    early = {"action": "updatePlot", "parameters": dict(quest["parameters"], newStatus="completed")}
    assert review([early, *acts]) == [early, *acts]
    assert review([move, *acts, clock]) == [*acts, move, clock]
    assert review([*acts, heal]) == [*acts, heal] and game.xp.problem([*acts, heal], origin) is None
    assert game.xp.problem([heal, *acts], origin) == game.xp.INVALID
    # Someone who is not here changes heart as before, for nothing.
    away = stand_down("occ:%s/TW06/bandit" % game.module)
    assert not game.xp.is_settlement(away, origin) and game.xp.problem([away], origin) is None
    left = {"action": "resolveOccupant", "parameters": {
        "occupantId": game.oid, "outcome": "departed", "reason": "gone", "resolutionMethod": "parley"}}
    assert game.xp.problem([acts[0], left], origin) is None
    assert game.xp.problem([acts[0], left, heal], origin) is None


@CAMP
def test_a_stand_down_never_costs_the_turn(group_game, monkeypatch, tmp_path):
    import json
    import main

    game, drafts, told = group_game, [], []
    acts = [stand_down(oid) for oid in camp(game)[0]]
    roll = {"action": "rollCheck", "parameters": {"characterName": "Mara", "stat": "skill:persuasion", "dc": 12}}

    def write(*args, **kwargs):
        drafts.append(1)
        return json.dumps({"narration": "Peace.", "actions": [*acts, roll]})

    def judge(*args, **kwargs):
        told.append(kwargs.get("event_origin"))
        return True, args[0]

    monkeypatch.setattr(main, "_get_live_ai_response", write)
    monkeypatch.setattr(main, "load_validation_prompt", lambda: "unused")
    monkeypatch.setattr(main, "validate_ai_response", judge)

    def review(actions):
        drafts.clear(), told.clear()
        return main._review_fresh_membership_candidate(
            json.dumps({"narration": "Peace.", "actions": actions}), game.party, [], player_input="Peace.",
            require_full_review=True)

    # Beside a roll that may decide it, it is asked again; the last draft keeps the peace, unpaid.
    kept = review([*acts, roll])
    assert kept["status"] == "accepted" and len(drafts) == main._DM_REVIEW_REJECTION_LIMIT - 1
    assert json.loads(kept["candidate"])["actions"] == [
        *(stand_down(act["parameters"]["occupantId"], method=None) for act in acts), roll]
    assert "event_xp_approval" not in kept
    # A search beside it decides nothing: the first draft stands, and it is paid.
    look = {"action": "rollCheck", "parameters": dict(roll["parameters"], stat="skill:perception")}
    for actions in ([*acts, look], [look, *acts]):
        both = review(actions)
        assert both["status"] == "accepted" and not drafts and json.loads(both["candidate"])["actions"] == [*acts, look]
        assert both["event_xp_approval"].origin.eligible
    paid = review(acts)
    assert paid["status"] == "accepted" and not drafts and paid["event_xp_approval"].origin.eligible
    # Nobody here has a price: an attitude like any other, and the reviewer's check knows the place.
    for sheet in (tmp_path / "modules" / game.module / "monsters").glob("bandit_*.json"):
        sheet.write_text("{}")
    plain = review(acts)
    assert plain["status"] == "accepted" and not drafts and "event_xp_approval" not in plain
    assert told[0].place == game.place and told[0].eligible == () and told[0].context() is None


@pytest.mark.parametrize("group_game, names", [
    (("The_Thornwood_Watch", "RO06"), ("bandit",)), (("My_Own_Module", "TW05"), ("bandit_sentry", "bandit_warrior"))],
    indirect=["group_game"])
@pytest.mark.parametrize("built", [True, False])
@pytest.mark.parametrize("leave", [True, False])
def test_peace_with_a_creature_without_a_stat_block_pays_what_its_fight_would(
        group_game, monkeypatch, tmp_path, names, built, leave):
    """The block is made as the fight makes it, before anything applies, and the fight then finds it."""
    import json
    import main
    from core.generators import combat_builder, monster_builder

    game, asked, fought = group_game, [], []
    folder = tmp_path / "modules" / game.module / "monsters"
    blocks = {name: json.loads((folder / (name + ".json")).read_text(encoding="utf-8")) for name in names}
    for name in names:
        (folder / (name + ".json")).unlink()
    ids = [game.oid.rsplit("/", 1)[0] + "/" + name for name in names]
    schemas = tmp_path / "schemas"
    if not schemas.exists():
        schemas.symlink_to(main.os.path.join(main.os.path.dirname(main.__file__), "schemas"))

    def make(name, schema, party_level=1):
        assert game.each() == [0, 0] and not (tmp_path / "modules" / "event_xp.json").exists()
        asked.append((name, party_level))
        key = name.lower().replace(" ", "_")
        return dict(blocks[key], challengeRating=2) if built else None

    monkeypatch.setattr(monster_builder, "generate_monster", make)
    monkeypatch.setattr(main, "display_dm_narration", lambda *a, **k: None)
    origin = game.xp.freeze(game.party)
    assert set(ids) <= {oid for oid, _ in origin.eligible}
    acts = [{"action": "resolveOccupant", "parameters": {
        "occupantId": oid, "outcome": "departed", "reason": "agreed to go", "resolutionMethod": "parley"}}
        if leave else stand_down(oid) for oid in ids]
    reply = json.dumps({"narration": "Peace.", "actions": acts})
    main.process_ai_response(reply, game.party, {}, [{"role": "user", "content": "Player: Peace."}], player_input="Peace.",
                             review_context={"candidate": reply, "event_xp_approval": game.xp.Approval(reply, origin)})
    with open("live_state.json") as stream:
        rows = {row["id"]: row for row in json.load(stream)["occupants"]}
    assert all(rows[oid]["count"] == 0 if leave else rows[oid]["attitude"] == "indifferent" for oid in ids)
    assert sorted(asked) == [(blocks[name]["name"], 1) for name in names]
    assert game.each() == [450 * 2 * len(names) // 2 if built else 0] * 2
    assert [(folder / (name + ".json")).exists() for name in names] == [built] * len(names)

    # The fight asks for the same block in the same words, or finds this one.
    def child(argv, **kwargs):
        fought.append((argv[-5], int(argv[-3]), argv[-1]))
        return 1, "", "stop here"

    monkeypatch.setattr(combat_builder, "_STOP_FILE", None)  # an earlier test may leave one set
    monkeypatch.setattr(combat_builder, "run_fenced", child)
    for name in names:
        if built:
            assert combat_builder.load_or_create_monster(name, blocks[name]["name"])["challengeRating"] == 2
        else:
            with pytest.raises(RuntimeError):
                combat_builder.load_or_create_monster(name, blocks[name]["name"])
    assert fought == ([] if built else [(*call, name) for call, name in zip(sorted(asked), names)])


def test_no_block_is_made_unless_a_reviewed_reply_settles(group_game, monkeypatch, tmp_path):
    from core.generators import monster_builder

    game = group_game
    monkeypatch.setattr(monster_builder, "generate_monster", lambda *a, **k: pytest.fail("no block is needed"))
    settle = game.action()
    game.xp.rate([settle, stand_down(game.oid)], game.xp.freeze(game.party))  # it has one
    (tmp_path / "modules" / game.module / "monsters" / "bandit.json").unlink()
    origin = game.xp.freeze(game.party)
    game.xp.rate([stand_down(game.oid, method=None), {"action": "updateTime", "parameters": {}}], origin)
    game.xp.rate([settle], None)
    # A block that says no rating is no reason to make another.
    (tmp_path / "modules" / game.module / "monsters" / "bandit.json").write_text("{}")
    assert game.xp.freeze(game.party).eligible == ()


@pytest.fixture
def stat_block_route(group_game, monkeypatch, tmp_path):
    """Two groups without stat blocks, and who was asked for one: the guarded route or the plain one."""
    import json
    import main
    from types import SimpleNamespace
    from core.ai import api_client
    from utils.capture import live_provider_call as live

    folder = tmp_path / "modules" / group_game.module / "monsters"
    block = dict(json.loads((folder / "bandit_warrior.json").read_text(encoding="utf-8")), challengeRating=2)
    for name in ("bandit_sentry", "bandit_warrior"):
        (folder / (name + ".json")).unlink()
    schemas = tmp_path / "schemas"
    if not schemas.exists():
        schemas.symlink_to(main.os.path.join(main.os.path.dirname(main.__file__), "schemas"))
    route = SimpleNamespace(guarded=[], plain=[], silent=False, live=live)

    def answer():
        message = SimpleNamespace(content=json.dumps(block), refusal=None, tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")], usage=None, model="stub")

    def guarded(task_id, messages, kwargs, *, policy, **more):
        route.guarded.append((task_id, policy))
        if route.silent:
            raise live.LiveProviderUnavailable(task_id)
        return answer()

    def plain(**kwargs):
        route.plain.append(kwargs["task_id"])
        return answer()

    monkeypatch.setattr(live, "call_live_provider", guarded)
    monkeypatch.setattr(api_client, "create_completion", plain)
    monkeypatch.setattr(live, "_active_scope", None)
    monkeypatch.setenv("NEQ_MULTI_MODEL_CAPTURE", "0")  # the real wrapper picks the route; a stand-in's answer is no record
    return route


@pytest.mark.parametrize("group_game", [("My_Own_Module", "TW05")], indirect=True)
@pytest.mark.parametrize("attitude", ["friendly", "indifferent"])
def test_a_silent_model_is_asked_once_a_turn_and_the_pay_stays_open(group_game, stat_block_route, monkeypatch, attitude):
    import json

    game, route = group_game, stat_block_route
    monkeypatch.setattr(route.live, "_active_scope", route.live.LiveTurnScope())
    ids = [game.oid.rsplit("/", 1)[0] + "/" + name for name in ("bandit_sentry", "bandit_warrior")]
    peace = [stand_down(oid, attitude) for oid in ids]

    def turn():
        """Who could be paid before this peace, and what each member has after it."""
        route.guarded.clear()
        origin = game.xp.freeze(game.party)
        game.xp.rate(peace, origin)
        assert commit_all(game, peace, origin) is None
        assert game.row()["attitude"] == attitude and route.plain == []
        return [oid for oid in ids if oid in dict(origin.eligible)], game.each()

    route.silent = True
    for _ in range(2):  # a second failure keeps it open too
        assert turn() == (ids, [0, 0])
        assert route.guarded == [("T034", "advisory")]
        with open("modules/event_xp.json", encoding="utf-8") as stream:
            assert json.load(stream) == {"version": 1, "subjects": {}, "owed": ids}
    route.silent = False
    assert turn() == (ids, [900, 900])
    assert route.guarded == [("T034", "advisory")] * 2
    assert turn() == ([], [900, 900]) and route.guarded == []


@pytest.mark.parametrize("group_game", [("My_Own_Module", "TW05")], indirect=True)
def test_a_fights_own_stat_block_keeps_the_plain_route(group_game, stat_block_route, monkeypatch):
    """The fight asks in a child process, which has no player's turn."""
    import sys
    from core.generators import combat_builder, monster_builder

    def child(argv, **kwargs):
        monkeypatch.setattr(sys, "argv", ["monster_builder.py", *argv[-5:]])
        monster_builder.main()
        return 0, "", ""

    monkeypatch.setattr(combat_builder, "run_fenced", child)
    assert combat_builder.load_or_create_monster("bandit_warrior", "Bandit Warrior")["challengeRating"] == 2
    assert (stat_block_route.plain, stat_block_route.guarded) == (["T034"], [])


@pytest.mark.parametrize("group_game", [("The_Thornwood_Watch", "NC02"), ("My_Own_Module", "NC02")], indirect=True)
@pytest.mark.parametrize("rated, own, total", [
    ("row", None, 200), ("row", 2, 450), ("boss", None, 700), ("nobody", None, 0), ("wrong", None, 0)])
@pytest.mark.parametrize("feels", ["hostile", "indifferent"])
def test_a_rated_person_pays_the_same_in_peace_and_in_defeat(group_game, monkeypatch, tmp_path, rated, own, total, feels):
    """An enemy whom nobody rated is worth what a foe of the grove is worth to two: its area is made for level 2."""
    import json

    total = total or (200 if feels == "hostile" else 0)
    game = group_game
    oid = "occ:%s/NC02/thorn_touched_dryad_sylara" % game.module
    path = tmp_path / "modules" / game.module / "module_declaration.json"
    declared = json.loads(path.read_text(encoding="utf-8"))
    row = declared["dispositions"][0]
    assert (row["name"], row["challengeRating"]) == ("Thorn-Touched Dryad Sylara", 1)
    row["disposition"] = feels
    if rated != "row":
        del row["challengeRating"]
    if rated == "wrong":
        row["challengeRating"] = "1"
    if rated == "boss":
        boss = {"locationId": "NC02", "occupant": "thorn_touched_dryad_sylara"}
        declared.update(bossEncounters=[boss], bossPersonCR=dict(boss, challengeRating=3))
    path.write_text(json.dumps(declared), encoding="utf-8")
    if feels == "hostile":
        assert game.occupants.request('set occupant "%s" attitude hostile;' % oid, "feels", view=(game.place,))["ok"]
    if not own:  # before any fight there is no sheet
        assert dict(game.xp.freeze(game.party).eligible).get(oid, 0) == total
    sheet = {"name": "Thorn-Touched Dryad Sylara", "hitPoints": 0, "maxHitPoints": 20}
    (tmp_path / "characters" / "thorn_touched_dryad_sylara.json").write_text(
        json.dumps(dict(sheet, **({"challengeRating": own} if own else {}))))
    assert dict(game.xp.freeze(game.party).eligible).get(oid, 0) == total

    encounter = {"encounterId": "NC02-E1", "encounterSummary": "", "creatures": [
        {"type": "player", "name": "Mara", "status": "alive"},
        {"type": "npc", "faction": "hostile", "name": sheet["name"], "occupantId": oid, "status": "unconscious"}]}
    fight = tmp_path / "encounter.json"
    fight.write_text(json.dumps(encounter))
    paid = []
    monkeypatch.setattr("core.managers.combat_transaction.apply_combat_rewards", lambda e, c, amount, **k: (
        paid.append(amount), dict(encounter, combatState={"completion": {}}))[1])
    game.xp.settle_combat(str(fight), [], fence=0)
    assert paid == [total // 2]
    if total:
        assert commit_all(game, [stand_down(oid)]) is None and game.each() == [total // 2] * 2


@pytest.fixture
def barred_smithy(group_game, monkeypatch):
    """Three smithies in a village, with people in the third who bar its door. Nobody wrote what they are worth."""
    import json
    from pathlib import Path

    game = group_game
    path = Path("modules") / game.module / "areas" / "RO001_BU.json"

    def people(*names, feels="hostile", level=1, party=("Mara", "Hilda"), rated=None, friends=(), next_door=()):
        area = json.loads(path.read_text(encoding="utf-8"))
        area["recommendedLevel"] = level
        room = next(room for room in area["locations"] if room["locationId"] == "RO06")
        room.update(name="The Third Smithy", monsters=[], npcs=[
            dict(name=name, description="A smith with soot on both hands.", attitude="Bars the door.", disposition=feels) for name in names])
        next(room for room in area["locations"] if room["locationId"] == "RO05")["npcs"] = [
            dict(name=name, description="A smith.", attitude="Bars the door.", disposition="hostile") for name in next_door]
        path.write_text(json.dumps(area), encoding="utf-8")
        declaration = path.parents[1] / "module_declaration.json"
        declared = json.loads(declaration.read_text(encoding="utf-8"))
        if rated is not None:
            declared["dispositions"] = [dict(location="RO06", name=names[0], disposition=feels, challengeRating=rated)]
        declaration.write_text(json.dumps(declared), encoding="utf-8")
        for name in (*party, *friends):
            Path("characters", name.lower() + ".json").write_text(json.dumps(
                dict(name=name, level=1, experience_points=0, hitPoints=10, maxHitPoints=10)))
        game.party.update(partyMembers=list(party), partyNPCs=[dict(name=name) for name in friends])
        Path("party_tracker.json").write_text(json.dumps(game.party))
        Path("live_state.json").unlink()
        assert game.occupants.request(view=(game.place,))["ok"]
        return [game.oid.rsplit("/", 1)[0] + "/" + name.lower() for name in names]

    def beat(oid, number=1, status="unconscious", sheet=None, **way):
        name = oid.rsplit("/", 1)[1].title()
        Path("characters", name.lower() + ".json").write_text(json.dumps(dict(dict(name=name, hitPoints=0, maxHitPoints=9), **sheet or {})))
        fight = dict(encounterId="RO06-E%d" % number, encounterSummary="", creatures=[
            dict(type="player", name="Mara", status="alive"),
            dict(type="npc", faction="hostile", name=name, occupantId=oid, status=status, **way)])
        Path("fight.json").write_text(json.dumps(fight))
        paid = []
        monkeypatch.setattr("core.managers.combat_transaction.apply_combat_rewards", lambda e, c, amount, **k: (
            paid.append(amount), dict(fight, combatState=dict(completion=dict(appliedRewards=dict(Mara=amount)))))[1])
        game.xp.settle_combat("fight.json", [], fence=0)
        return paid[0]

    game.people, game.beat = people, beat
    game.earned = lambda name="mara": json.loads(Path("characters", name + ".json").read_text())["experience_points"]
    game.worth = lambda: dict(game.xp.freeze(game.party).eligible)
    return game


THIRD_SMITHY = pytest.mark.parametrize("group_game", [("The_Three_Smithies", "RO06")], indirect=True)
GOES = lambda oid, how, method=None: dict(action="resolveOccupant", parameters=dict(  # noqa: E731
    occupantId=oid, outcome=how, reason="it was over", **(dict(resolutionMethod=method) if method else {})))


@THIRD_SMITHY
@pytest.mark.parametrize("level, party, total", [
    (1, ("Mara",), 50), (1, ("Mara", "Hilda"), 100), (3, ("Mara", "Hilda", "Osk"), 450)])
@pytest.mark.parametrize("way", ["friendly", "indifferent", "parley", "departed", "surrendered", "fled", "fight", "fight and flight"])
def test_an_enemy_nobody_rated_is_worth_a_foe_of_their_place_by_every_way(barred_smithy, level, party, total, way):
    """Talk, flight and defeat pay the same, once, and a smith who changes his mind pays no second time."""
    game = barred_smithy
    oid, = game.people("Brannoc", level=level, party=party)
    each = total // len(party)
    if way.startswith("fight"):
        assert game.beat(oid, **dict(status="alive", resolution="fled") if "flight" in way else {}) == each and oid not in game.worth()
    else:
        act = stand_down(oid, way) if way in ("friendly", "indifferent") else GOES(oid, "departed" if way == "parley" else way, "parley" if way == "parley" else None)
        assert game.worth() == {oid: total}
        assert commit_all(game, [act]) is None and [game.earned(name.lower()) for name in party] == [each] * len(party)
    if way in ("friendly", "indifferent"):
        assert game.occupants.request('set occupant "%s" attitude hostile;' % oid, "again", view=(game.place,))["ok"]
        assert game.worth() == {} and commit_all(game, [act]) is None
    assert game.beat(oid, number=2) == 0 and game.earned() == (0 if way.startswith("fight") else each)


@THIRD_SMITHY
@pytest.mark.parametrize("rated, sheet, total", [(2, None, 450), (0, None, 10), (None, 3, 700), (2, 3, 700)])
def test_what_somebody_wrote_goes_before_the_worth_of_the_place(barred_smithy, rated, sheet, total):
    import json
    from pathlib import Path

    game = barred_smithy
    oid, = game.people("Brannoc", rated=rated)
    if sheet:
        Path("characters/brannoc.json").write_text(json.dumps(dict(name="Brannoc", challengeRating=sheet)))
    assert game.worth() == {oid: total} and game.beat(oid, sheet=dict(challengeRating=sheet) if sheet else None) == total // 2


@THIRD_SMITHY
@pytest.mark.parametrize("feels", ["friendly", "indifferent"])
def test_whom_the_adventure_calls_no_enemy_is_worth_nothing_even_when_provoked(barred_smithy, feels):
    """Twenty villagers whom the party angers are no harvest: not by peace, not by a fight."""
    game = barred_smithy
    ids = game.people(*("Villager%s" % letter for letter in "abcdefghijklmnopqrst"), feels=feels)
    for number, oid in enumerate(ids[:3]):
        assert game.occupants.request('set occupant "%s" attitude hostile;' % oid, "angry:%d" % number, view=(game.place,))["ok"]
    assert game.worth() == {} and commit_all(game, [stand_down(ids[0])]) is None and game.earned() == 0
    assert [game.beat(oid, number=number) for number, oid in enumerate(ids[:3], 1)] == [0] * 3


@THIRD_SMITHY
@pytest.mark.parametrize("level, party, count, one", [
    (3, ("Mara", "Hilda", "Osk"), 2, 200), (3, ("Mara", "Hilda", "Osk"), 20, 25), (1, ("Mara",), 5, 10), (1, ("Mara",), 6, 0), (1, ("Mara",), 20, 0)])
def test_a_crowd_of_enemies_shares_the_worth_of_one_fight(barred_smithy, level, party, count, one):
    """However many stand there, together they pay no more than a fight at that place, and each of them the same to the last."""
    from core.combat.boss_budget import LOW_XP, MODERATE_XP

    game = barred_smithy
    ids = game.people(*("Smith%s" % letter for letter in "abcdefghijklmnopqrst"[:count]), level=level, party=party)
    assert game.worth() == ({oid: one for oid in ids} if one else {})
    assert one * count <= (LOW_XP if len(party) == 1 else MODERATE_XP)[level] * len(party)
    assert commit_all(game, [stand_down(ids[0])]) is None
    assert game.worth() == ({oid: one for oid in ids[1:]} if one else {})
    assert game.beat(ids[-1]) == one // len(party)


@pytest.mark.parametrize("group_game", [("The_Three_Smithies", "TW05")], indirect=True)
def test_a_creature_whose_sheet_says_no_rating_stays_at_nothing(group_game):
    """Its sheet is the place for its rating, and it is there: only a person has the worth of their place."""
    import json
    from pathlib import Path

    captain = "occ:The_Three_Smithies/TW05/bandit_captain_gorvek"
    assert dict(group_game.xp.freeze(group_game.party).eligible)[captain] == 200
    Path("modules/The_Three_Smithies/monsters/bandit_captain_gorvek.json").write_text(json.dumps(dict(name="Bandit Captain Gorvek")))
    assert captain not in dict(group_game.xp.freeze(group_game.party).eligible)


@THIRD_SMITHY
def test_a_crowd_too_large_for_any_pay_costs_the_others_none(barred_smithy):
    game = barred_smithy
    ids = game.people(*("Smith%s" % letter for letter in "abcdefgh"), party=("Mara",), rated=1)
    assert game.worth() == {ids[0]: 200}


@THIRD_SMITHY
def test_companions_count_as_heads_and_the_neighbours_do_not_share(barred_smithy):
    """One hero with a friend meets what two heroes would, by talk and by a fight; the enemies next door are their own fight."""
    game = barred_smithy
    ids = game.people("Brannoc", party=("Mara",), friends=("Osk",), next_door=("Vexa", "Tolm", "Runa"))
    assert game.worth() == {ids[0]: 100} and game.beat(ids[0]) == 50


@THIRD_SMITHY
@pytest.mark.parametrize("later", ["indifferent", "friendly", "parley", "departed", "surrendered", "fled"])
def test_an_enemy_calmed_first_and_settled_a_turn_later_pays_once(barred_smithy, later):
    """The storyteller calms him in one reply without calling it a truce, and says in the next how it ended."""
    game = barred_smithy
    oid, = game.people("Brannoc")
    assert commit_all(game, [stand_down(oid, method=None)]) is None and game.earned() == 0
    assert game.occupants.request('set occupant "%s" attitude indifferent;' % oid, "calmed", view=(game.place,))["ok"]
    act = stand_down(oid, later) if later in ("indifferent", "friendly") else GOES(
        oid, "departed" if later == "parley" else later, "parley" if later == "parley" else None)
    assert game.worth() == {oid: 100}
    assert commit_all(game, [act]) is None and game.earned() == 50
    commit_all(game, [act])  # said again, taken or refused
    assert game.worth() == {} and game.earned() == 50 and game.beat(oid) == 0


@THIRD_SMITHY
@pytest.mark.parametrize("ended", ["friendly", "departed", "beaten"])
def test_a_peace_from_an_old_save_is_paid_no_more(barred_smithy, ended):
    """It was made when such a person was worth nothing, so there is no receipt: the record alone says that it is over."""
    import json
    from pathlib import Path

    game = barred_smithy
    oid, = game.people("Brannoc")
    if ended == "beaten":
        Path("modules/encounters").mkdir(exist_ok=True)
        Path("modules/encounters/encounter_RO06-E1.json").write_text(json.dumps(dict(encounterId="RO06-E1", creatures=[
            dict(type="npc", faction="hostile", name="Brannoc", occupantId=oid, status="unconscious")])))
    else:
        line = 'resolve occupant "%s" as departed because "gone";' if ended == "departed" else 'set occupant "%%s" attitude %s;' % ended
        assert game.occupants.request(line % oid, "old", view=(game.place,))["ok"]
    assert game.worth() == {}
    if ended == "friendly":
        assert commit_all(game, [stand_down(oid)]) is None
    assert game.earned() == 0


@THIRD_SMITHY
def test_an_area_that_cannot_be_read_costs_a_fight_none_of_its_other_pay(barred_smithy, monkeypatch):
    game = barred_smithy
    ids = game.people("Brannoc", "Odo", rated=2)

    def broken(*args):
        raise ValueError("no area")

    monkeypatch.setattr(game.xp, "_area_level", broken)
    assert game.worth() == {ids[0]: 450} and game.beat(ids[1]) == 0 and game.beat(ids[0], number=2) == 225


def befriend(oid, attitude="friendly"):
    return {"action": "setOccupantAttitude", "parameters": {"occupantId": oid, "attitude": attitude}}


def welcome(oid, name):
    return {"action": "updatePartyNPCs", "parameters": {
        "operation": "add", "occupantId": oid, "npc": {"name": name, "class": "Fighter", "level": 1}}}


@THIRD_SMITHY
@pytest.mark.parametrize("feels, won, each", [
    ("hostile", ["friend"], 50), ("hostile", ["join"], 50), ("hostile", ["friend join"], 50), ("hostile", ["join friend"], 50),
    ("hostile", ["friend", "join"], 50), ("hostile", ["calm"], 0), ("hostile", ["calm", "friend"], 50),
    ("indifferent", ["friend"], 0), ("indifferent", ["join"], 0), ("friendly", ["join"], 0)])
def test_a_foe_who_becomes_a_friend_or_joins_has_stood_down(barred_smithy, bargain, feels, won, each):
    """The owner, 2026-12-22: a camp that is befriended pays as one that is beaten. The reply need not name a stand-down.
    Whoever was no foe pays nothing, nor does a second change of heart, nor a fight after a betrayal. One who joins had no
    part in it."""
    import json
    from pathlib import Path

    game = barred_smithy
    oid, = game.people("Brannoc", feels=feels)
    Path("characters/brannoc.json").write_text(json.dumps(dict(name="Brannoc", level=1, experience_points=0, hitPoints=9, maxHitPoints=9)))
    acts = {"friend": befriend(oid), "join": welcome(oid, "Brannoc"), "calm": befriend(oid, "indifferent")}
    for said in won:
        game.play(*(acts[word] for word in said.split()))
    joined = "join" in " ".join(won)
    party = [row["name"] for row in json.loads(Path("party_tracker.json").read_text())["partyNPCs"]]
    assert party == (["Brannoc"] if joined else [])
    assert [game.earned(name) for name in ("mara", "hilda", "brannoc")] == [each, each, 0]
    if joined or won == ["calm"]:
        return
    assert game.occupants.request('set occupant "%s" attitude hostile;' % oid, "betrayal", view=(game.place,))["ok"]
    game.play(befriend(oid))
    # The module never called one of them a foe, nor said what they are worth.
    assert game.earned() == each and game.beat(oid) == 0


@THIRD_SMITHY
@pytest.mark.parametrize("plan_ok", [True, False])
@pytest.mark.parametrize("way", ["friend", "join"])
def test_who_is_won_over_as_the_party_leaves_is_paid_before_it_goes(barred_smithy, bargain, monkeypatch, way, plan_ok):
    """Behind the move they would not be here any more. A move that is stale settles nobody."""
    import json
    from types import SimpleNamespace
    import main

    game, seen, plans = barred_smithy, [], []
    oid, = game.people("Brannoc")
    act = befriend(oid) if way == "friend" else welcome(oid, "Brannoc")
    acts = [{"action": "transitionLocation", "parameters": {"newLocation": "RO03"}}, act]

    def travel(action, *args, approved_transition_plan=None, transition_deferred_actions=None, **kwargs):
        seen.append((action["action"], game.earned(), approved_transition_plan, transition_deferred_actions))
        return {"status": "error", "success": False, "response_data": {
            "retryable": True, "error_code": "transition_plan_stale", "error_message": "changed"}}

    monkeypatch.setattr(main.action_handler, "verify_approved_transition_plan", lambda *a, **k: (plan_ok, None if plan_ok else "changed"))
    monkeypatch.setattr(main.action_handler, "plan_after_settlement", lambda plan: plans.append(plan) or renewed)
    monkeypatch.setattr(main.action_handler, "carry_on_past_known_stop", lambda plan, actions, party: (plan, actions))
    monkeypatch.setattr(main.action_handler, "process_action", travel)
    first, renewed = SimpleNamespace(travel_minutes=8), SimpleNamespace(travel_minutes=8)
    reply = json.dumps({"narration": "On we go.", "actions": acts})
    for turn in range(2):  # sent back and written again: once
        main.process_ai_response(
            reply, game.party, {}, [{"role": "user", "content": "Player: Come."}], player_input="Come.",
            approved_transition_plan=first, review_context={"candidate": reply, "player_line": "Come."})
        assert seen[turn][:2] == ("transitionLocation", 50 if plan_ok else 0) and act in seen[turn][3]
    # The plan is renewed only when somebody was settled where it starts.
    assert plans == ([first] if plan_ok else []) and seen[0][2] is (renewed if plan_ok else first) and seen[1][2] is first
    assert game.shown == []


@CAMP
def test_a_foe_without_a_stat_block_who_is_won_over_gets_one_first(group_game, stat_block_route):
    """As before a stand-down that a reply names."""
    game, route = group_game, stat_block_route
    ids, _ = camp(game)
    assert game.xp.win_over(ids[1]) and len(route.plain) == 1 and min(game.each()) > 0
    paid, route.plain[:] = game.each(), []
    assert not game.xp.win_over(ids[1]) and route.plain == [] and game.each() == paid


@CAMP
def test_a_puzzle_beside_a_new_friend_leaves_the_reply_as_it_is(group_game, tmp_path):
    game = group_game
    origin, solve, _, gorvek = _with_puzzles(game, tmp_path)
    for puzzle in solve.values():
        for friend in (gorvek, camp(game)[0][1]):
            for reply in ([puzzle, befriend(friend)], [befriend(friend), puzzle]):
                assert game.xp.with_friends_made(reply, origin) is reply


@THIRD_SMITHY
@pytest.mark.parametrize("full", [True, False])
@pytest.mark.parametrize("beside", ["the player's die", "the game's die", "a fight"])
@pytest.mark.parametrize("friend_first", [True, False])
def test_a_friend_beside_an_open_question_is_not_paid_yet(barred_smithy, bargain, monkeypatch, friend_first, beside, full):
    """The talk may still fail. The reply goes back with the words that a named stand-down gets there, also a follow-up
    that would have had no review; the last draft keeps the peace, unpaid, and never costs the turn."""
    import json
    import main

    game, drafts = barred_smithy, []
    oid, = game.people("Brannoc")
    other = {"action": "createEncounter", "parameters": {}} if beside == "a fight" else _check(
        "skill:persuasion", dc=30, **({"roller": "engine"} if "game" in beside else {}))
    order = lambda friend: [friend, other] if friend_first else [other, friend]  # noqa: E731
    said = game.xp.before_the_die(order(befriend(oid)), game.party)
    assert said and said == game.xp.problem(order(stand_down(oid, "friendly")), game.xp.freeze(game.party))
    for free in ([befriend(oid)], order(befriend("occ:nobody")), order(befriend(oid, "indifferent")), [befriend(oid), _check("skill:perception")]):
        assert game.xp.before_the_die(free, game.party) is None

    def write(history, **kwargs):
        drafts.append(json.dumps([history, kwargs], default=str))
        return json.dumps({"narration": "Peace.", "actions": order(befriend(oid))})

    monkeypatch.setattr(main, "_get_live_ai_response", write)
    monkeypatch.setattr(main, "load_validation_prompt", lambda: "unused")
    monkeypatch.setattr(main, "validate_ai_response", lambda *a, **k: (True, a[0]))
    kept = main._review_fresh_membership_candidate(
        json.dumps({"narration": "Peace.", "actions": order(befriend(oid))}), game.party, [], player_input="Peace?",
        require_full_review=full)
    if beside != "a fight":  # such a fight has other checks to pass
        assert kept["status"] == "accepted" and len(drafts) == main._DM_REVIEW_REJECTION_LIMIT - 1
        assert json.dumps(said)[1:-1] in json.dumps(json.loads(drafts[0]))
        assert json.loads(kept["candidate"])["actions"] == order(befriend(oid))


@THIRD_SMITHY
@pytest.mark.parametrize("roller", ["engine", "player"])
def test_a_friend_of_a_last_draft_is_a_friend_before_the_die_and_unpaid(barred_smithy, bargain, monkeypatch, roller):
    from core.ai import action_handler

    game = barred_smithy
    oid, = game.people("Brannoc")
    move = {"action": "transitionLocation", "parameters": {"newLocation": "RO03"}}
    monkeypatch.setattr(action_handler, "verify_approved_transition_plan", lambda *a, **k: (True, None))
    assert action_handler.won_over_before_leaving("plan", [move, befriend(oid), _check("skill:persuasion")], game.party) == "plan"
    assert game.earned() == 0
    game.play(befriend(oid), _check("skill:persuasion", dc=30, roller=roller))
    live = game.occupants.request(view=(game.place,))["live_state"]["occupants"]
    assert next(row for row in live if row["id"] == oid)["attitude"] == "friendly" and game.earned() == 0


@THIRD_SMITHY
def test_a_search_beside_a_friend_decides_nothing_on_the_way_out_either(barred_smithy, monkeypatch):
    from core.ai import action_handler

    game = barred_smithy
    oid, = game.people("Brannoc")
    move = {"action": "transitionLocation", "parameters": {"newLocation": "RO03"}}
    monkeypatch.setattr(action_handler, "verify_approved_transition_plan", lambda *a, **k: (True, None))
    monkeypatch.setattr(action_handler, "plan_after_settlement", lambda plan: "renewed")
    look = _check("skill:perception")
    assert action_handler.won_over_before_leaving("plan", [move, befriend(oid), look], game.party) == "renewed"
    assert game.earned() == 50


@THIRD_SMITHY
def test_a_friend_whom_nothing_could_be_paid_for_is_a_friend_all_the_same(barred_smithy, bargain, monkeypatch):
    game = barred_smithy
    oid, = game.people("Brannoc")

    def broken(*args, **kwargs):
        raise OSError("no disk")

    monkeypatch.setattr(game.xp, "commit", broken)
    assert game.xp.win_over(oid) is False and game.earned() == 0
    assert game.xp.win_over("occ:nobody") is False


@CAMP
def test_who_is_befriended_stands_down_first(group_game):
    """As every settlement does. Beside a check that decides, or a trip that nothing opens, the reply stays as it is."""
    game = group_game
    ids, _ = camp(game)
    origin = game.xp.freeze(game.party)
    friends, down = [befriend(oid) for oid in ids], [stand_down(oid, "friendly") for oid in ids]
    move = {"action": "transitionLocation", "parameters": {"newLocation": "TW02"}}
    clock = {"action": "updateTime", "parameters": {"timeEstimate": 5}}
    opened = [stand_down(ids[0]), *friends[1:], move]
    assert game.xp.settled_before_travel(opened, origin) == 3
    assert game.xp.with_friends_made(opened, origin) == [opened[0], *down[1:], move]
    assert game.xp.with_friends_made([clock, *friends], origin) == [*down, clock]
    for reply in ([move, clock], [move, *friends], [*friends, _check("skill:persuasion")], [befriend("occ:nobody"), clock], down):
        assert game.xp.with_friends_made(reply, origin) is reply
    assert commit_all(game, down) is None and min(game.each()) > 0
    paid = game.each()
    assert game.xp.with_friends_made(friends, game.xp.freeze(game.party)) is friends and game.each() == paid


SYLARA = "Thorn-Touched Dryad Sylara"


def sylara_fight(game, monkeypatch, tmp_path, number, side="hostile", status="unconscious"):
    """What each member gets when a fight with Sylara ends."""
    import json

    encounter = {"encounterId": "NC02-E%d" % number, "encounterSummary": "", "creatures": [
        {"type": "player", "name": "Mara", "status": "alive"},
        {"type": "npc", "faction": side, "name": SYLARA, "status": status,
         "occupantId": "occ:%s/NC02/thorn_touched_dryad_sylara" % game.module}]}
    path, paid = tmp_path / "encounter.json", []
    path.write_text(json.dumps(encounter))
    monkeypatch.setattr("core.managers.combat_transaction.apply_combat_rewards", lambda e, c, amount, **k: (
        paid.append(amount), dict(encounter, combatState={"completion": {"appliedRewards": {"Mara": amount}}}))[1])
    game.xp.settle_combat(str(path), [], fence=0)
    return paid[0]


@pytest.mark.parametrize("group_game", [("The_Thornwood_Watch", "NC02"), ("My_Own_Module", "NC02")], indirect=True)
@pytest.mark.parametrize("rated, own, side, status, total", [
    (True, None, "hostile", "unconscious", 200), (True, 2, "hostile", "dead", 450), (True, None, "hostile", "alive", 0),
    (True, None, "party", "unconscious", 0), (False, None, "hostile", "unconscious", 0), (False, 2, "hostile", "dead", 450)])
def test_a_rated_person_who_is_no_enemy_at_first_pays_when_beaten(
        group_game, monkeypatch, tmp_path, rated, own, side, status, total):
    """Sylara stands in her grove for all to see. A fight with her pays what it paid when she was marked hostile."""
    import json
    from web import web_interface as web

    game, dm, name = group_game, web.dm_main, SYLARA
    oid = "occ:%s/NC02/thorn_touched_dryad_sylara" % game.module
    folder = tmp_path / "modules" / game.module
    declared = json.loads((folder / "module_declaration.json").read_text(encoding="utf-8"))
    row = declared["dispositions"][0]
    assert (row["name"], row["disposition"], row["challengeRating"]) == (name, "indifferent", 1)
    # The arrival and the welcome name her, in the game's own words.
    (grove,) = [room for room in json.loads((folder / "areas" / "NCW001_BU.json").read_text(encoding="utf-8"))["locations"]
                if room["locationId"] == "NC02"]
    monkeypatch.setattr(dm.location_manager, "get_storage_at_location", lambda place: [])
    monkeypatch.setattr(dm, "get_location_data_from_party_tracker", lambda party: grove)
    assert dm._transition_arrival_facts(game.party).endswith(
        '\n\n    PRESENT HERE (people at this place, not travelers; show them only as present, with no dialogue or new actions):'
        '\n    [{"name": "%s"}]\n' % name)
    assert dm._resume_people_here(game.party) == [name]
    if not rated:
        del row["challengeRating"]
        (folder / "module_declaration.json").write_text(json.dumps(declared), encoding="utf-8")
    (tmp_path / "characters" / "thorn_touched_dryad_sylara.json").write_text(json.dumps(
        dict({"name": name, "hitPoints": 0, "maxHitPoints": 20}, **({"challengeRating": own} if own else {}))))
    # The storyteller may settle with her only when the module rates her.
    assert (oid in dict(game.xp.freeze(game.party).eligible)) is rated
    fights = [sylara_fight(game, monkeypatch, tmp_path, number, side, status) for number in (1, 2)]
    # Once only. Without a rating of the module's own nothing changes for anybody.
    assert fights == [total // 2, 0 if rated else total // 2]


@pytest.mark.parametrize("group_game", [("The_Thornwood_Watch", "NC02"), ("My_Own_Module", "NC02")], indirect=True)
@pytest.mark.parametrize("how, total", [
    (["standDown", "indifferent"], 200), (["standDown", "friendly"], 200), (["parley", "departed"], 200), ([None, "departed"], 0),
    ([None, "friendly"], 0)])
def test_a_peace_with_sylara_pays_once(group_game, monkeypatch, tmp_path, how, total):
    import json

    game, (method, result) = group_game, how
    oid = "occ:%s/NC02/thorn_touched_dryad_sylara" % game.module
    (tmp_path / "characters" / "thorn_touched_dryad_sylara.json").write_text(
        json.dumps({"name": SYLARA, "hitPoints": 20, "maxHitPoints": 20}))
    act = (dict(action="resolveOccupant", parameters=dict(occupantId=oid, outcome=result, reason="agreed to go"))
           if result == "departed" else dict(action="setOccupantAttitude", parameters=dict(occupantId=oid, attitude=result)))
    if method:
        act["parameters"]["resolutionMethod"] = method
    assert commit_all(game, [act]) is None and game.each() == [total // 2] * 2
    if method == "standDown":
        assert commit_all(game, [act]) is None and game.each() == [total // 2] * 2  # said again
    if total:
        assert sylara_fight(game, monkeypatch, tmp_path, 1) == 0


@pytest.mark.parametrize("group_game", [("My_Own_Module", "NC02")], indirect=True)
def test_who_became_a_foe_in_play_may_be_won_over_too(bargain, monkeypatch, tmp_path):
    """The module rates her and calls her indifferent: a friend for nothing, until she is a foe. Then once."""
    game = bargain
    oid = "occ:%s/NC02/thorn_touched_dryad_sylara" % game.module
    angry = lambda name: game.occupants.request('set occupant "%s" attitude hostile;' % oid, name, view=(game.place,))["ok"]  # noqa: E731
    game.play(befriend(oid))
    assert game.each() == [0, 0] and angry("crossed")
    for turn in ("again", "once more"):
        game.play(befriend(oid))
        assert game.each() == [100, 100] and angry(turn)
    assert sylara_fight(game, monkeypatch, tmp_path, 1) == 0


@pytest.mark.parametrize("group_game", [("The_Thornwood_Watch", "NC02"), ("My_Own_Module", "NC02")], indirect=True)
@pytest.mark.parametrize("hostile, outcome, each", [
    (False, "departed", 0), (True, "departed", 100), (False, "fled", 0), (True, "fled", 100)])
def test_sylara_may_just_go_until_she_is_a_foe(group_game, tmp_path, hostile, outcome, each):
    """The module rates her and calls her indifferent. Only a foe that goes is taken for one who was talked away or driven off."""
    import json

    game, oid = group_game, "occ:%s/NC02/thorn_touched_dryad_sylara" % group_game.module
    (tmp_path / "characters" / "thorn_touched_dryad_sylara.json").write_text(
        json.dumps({"name": SYLARA, "hitPoints": 20, "maxHitPoints": 20}))
    if hostile:
        assert game.occupants.apply_dm_action(
            "setOccupantAttitude", {"occupantId": oid, "attitude": "hostile"}, "dm:1", game.module, "NC02")["ok"]
    act = {"action": "resolveOccupant", "parameters": {"occupantId": oid, "outcome": outcome, "reason": "she turns away"}}
    assert commit_all(game, [act]) is None and game.each() == [each] * 2


@CAMP
@pytest.mark.parametrize("puzzle_first", [True, False])
def test_a_solved_puzzle_and_its_guardian_standing_down_pay_once(group_game, monkeypatch, tmp_path, puzzle_first, player_lines):
    import json
    import main

    game = group_game
    path = tmp_path / "modules" / game.module / "module_declaration.json"
    declared = json.loads(path.read_text(encoding="utf-8"))
    declared["puzzles"] = [{"id": "password", "locationId": "TW05", "label": "The password",
                            "rewardOccupant": {"id": "bandit_captain_gorvek", "resolution": "standDown"}}]
    path.write_text(json.dumps(declared), encoding="utf-8")
    acts = [{"action": "resolvePuzzle", "parameters": {"puzzleId": "password"}}, stand_down(camp(game)[0][0])]
    origin = game.xp.freeze(game.party)
    reply = json.dumps({"narration": "Well said.", "actions": acts if puzzle_first else acts[::-1]})
    assert game.xp.problem(json.loads(reply)["actions"], origin) is None
    monkeypatch.setattr(main, "display_dm_narration", lambda *a, **k: None)
    main.process_ai_response(reply, game.party, {}, [{"role": "user", "content": "Player: Moonrise."}], player_input="Moonrise.",
                             review_context={"candidate": reply, "event_xp_approval": game.xp.Approval(reply, origin)})
    assert camp(game)[1][0] == ("indifferent", 1) and game.each() == [100, 100]
    # The first deed pays. The second is booked for zero.
    reason = "a puzzle solved" if puzzle_first else "trouble settled without a fight"
    assert player_lines == [("system", f"Each of you gains 100 experience: {reason}.")]


@pytest.mark.parametrize("count, outcome, method, members", [
    (2, "departed", "parley", 2), (4, "surrendered", "submission", 4), (3, "defeated", "takedown", 3),
    (None, "departed", "parley", 2)])
def test_uncounted_group_is_counted_settled_and_paid_once(group_game, count, outcome, method, members):
    game = group_game
    assert "count" not in game.row() and game.row()["range"] == {"min": 2, "max": 4}
    for outside in (0, -1, 5, True, "2", 2.0):
        assert game.settle(outside, outcome, method) == game.xp.INVALID
    assert game.settle(count, "died" if method == "parley" else "fled", method) == game.xp.INVALID
    assert game.settle(count, outcome, method) is None
    assert game.row()["count"] == 0
    assert [(t["outcome"], t["count"]) for t in game.row()["tally"]] == [(outcome, members)]
    assert game.each() == [members * 25 // 2] * 2
    assert game.settle(count, outcome, method) == game.xp.INVALID
    assert game.each() == [members * 25 // 2] * 2


SMITHS = pytest.mark.parametrize("group_game", [("The_Three_Smithies", "RO06", ("Smith", 3, 5))], indirect=True)


@SMITHS
def test_one_of_a_group_that_nobody_counted_may_go(bargain, tmp_path):
    """Seat 38, calls 316 to 331: eight right drafts let one bandit of "2 to 4" go, and three turns were lost (#2577).
    In an adventure nobody ships: one smith goes, then one more, then the rest, with a save and a load between."""
    import json
    from updates.save_game_manager import SaveGameManager

    game = bargain
    seen = lambda: game.occupants.present_roster(game.occupants.request(view=(game.place,))["locations"][0])[0]
    assert (seen()["count"], seen()["attitude"]) == ("3 to 5", "hostile")
    game.play(game.action(1))
    assert (seen()["count"], seen()["attitude"], game.each()) == (2, "hostile", [12, 12])
    assert game.shown and [(t["outcome"], t["count"]) for t in game.row()["tally"]] == [("departed", 1)]
    saves = SaveGameManager()
    made, said = saves.create_save_game("One smith gone.")
    assert made, said
    for turn in range(2):  # played on, then loaded and played on again
        game.play(game.action(1, "surrendered", "submission"))
        assert seen()["count"] == 1 and game.each() == [24, 24]
        game.play(game.action())
        assert game.row()["count"] == 0 and game.each() == [36, 36]  # three smiths, each paid once
        assert game.settle() == game.settle(1) == game.xp.INVALID and game.each() == [36, 36]
        loaded, said = saves.restore_save_game(saves.list_save_games()[0]["save_folder"])
        assert loaded, said
        assert (seen()["count"], seen()["attitude"], game.each()) == (2, "hostile", [12, 12])
    paid = json.loads((tmp_path / "modules" / "event_xp.json").read_text())["subjects"]
    assert paid.keys() == {game.oid + "#1-1"}
    # A fight with the rest has the right number in it, and pays for those two alone.
    assert game.settle(3) == game.xp.INVALID
    assert game.fight(1, 2) == 50 // 2 and game.row()["count"] == 0


# #2577: the words of kits 231 and 233, byte for byte.
_STILL = (
    "Engine note for this review. The game's record still has these foes standing here: %s. An order or an agreement to leave "
    "in an earlier reply recorded nothing. If this draft tells that any of them have left this place, its actions need "
    "resolveOccupant for them: reject it when that is missing. If they are still here in this draft, even getting ready to go, "
    "it needs none: do not reject it for that.")


@pytest.fixture
def told_turn(bargain, monkeypatch):
    """Whole reviews of a player's turn: the drafts come from the test, and so does the reviewer's verdict on each.
    `reads` keeps the reviewer's requests, `asks` what the storyteller was sent."""
    import json
    from types import SimpleNamespace
    import main
    from utils.capture.live_provider_call import LiveTurnScope
    from utils.path_encounter_analyzer import build_active_module_snapshot

    game = bargain
    game.reads, game.asks = [], []
    monkeypatch.setattr(main, "status_retrying", lambda *a: None)
    monkeypatch.setattr(main.status_manager, "update_status", lambda *a, **k: None)

    def turn(*drafts, verdicts=(True,), leads=("S", "R"), player_turn=True, scope=None):
        left, answers = [json.dumps({"narration": "They go.", "actions": d}) for d in drafts], list(verdicts)
        scope = scope or LiveTurnScope()
        scope.lead_notes = leads

        def write(history, **told):
            game.asks.append(json.dumps([history, told.get("lead_note")], default=str))
            return left.pop(0)

        def judge(task, *args, **told):
            assert task == "T065"
            game.reads.append(told["messages"])
            verdict = dict(valid=True, reason="Good.", category="none") if answers.pop(0) else dict(
                valid=False, reason="They leave, and no resolveOccupant records it.", category="missing_action")
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(verdict)))])

        monkeypatch.setattr(main, "_get_live_ai_response", write)
        monkeypatch.setattr(main, "capture_and_fanout", judge)
        result = main._review_dm_candidate(
            None, accepted_history=[], player_input="Then go.", party=game.party, validation_prompt="Validate",
            npc_voice_batch=None, invocation_claim=None, live_turn_scope=scope, path_manager=None, location_graph=None,
            campaign_end=False, player_turn=player_turn, module_snapshot=build_active_module_snapshot(game.module, roster=False))
        assert result["status"] == "accepted" and not left and not answers
        return result

    game.turn = turn
    return game


@SMITHS
def test_foes_told_gone_go_back_once_are_recorded_and_paid_once(told_turn):
    """In one of four such turns the foes were gone in the story, stood here for the game, and paid nothing. The whole way,
    in an adventure nobody ships: a draft that only tells it, the refusal, the draft that records it, the pay."""
    import json
    import main

    game = told_turn
    result = game.turn([], [game.action(3)], verdicts=(False, True))
    first, second = game.reads
    # The words end the engine's last note, right before the player's line and the draft.
    assert first[-3] == {"role": "system", "content": "R " + _STILL % ("Smiths [%s]" % game.oid)}
    assert first[-2]["content"] == "Then go." and json.loads(first[-1]["content"])["actions"] == []
    # The draft that records them gets no such words.
    assert second[-3] == {"role": "system", "content": "R"} and json.loads(second[-1]["content"])["actions"] == [game.action(3)]
    # The storyteller hears the reviewer's reason and never this note.
    assert "no resolveOccupant records it" in game.asks[1] and not any("still has these foes" in ask for ask in game.asks)
    main.process_ai_response(result["candidate"], game.party, {}, [{"role": "user", "content": "Player: Then go."}],
                             player_input="Then go.", review_context={
                                 "candidate": result["candidate"], "event_xp_approval": result["event_xp_approval"]})
    assert game.each() == [3 * 25 // 2] * 2 and game.row()["count"] == 0
    # Told again the next turn: nobody is on record here, so there is nothing to say and nothing to pay.
    game.turn([])
    assert game.reads[2][-3] == {"role": "system", "content": "R"} and game.each() == [3 * 25 // 2] * 2


@SMITHS
def test_a_rest_until_morning_is_written_and_judged_by_the_engine_s_clock(told_turn):
    """Seat 48: at 9:23 AM the right 1240 minutes were refused, and "until morning" ended at 6:00 PM. A running game in an
    adventure nobody ships: the reviewer hears the hour for a draft that rests or waits, and for no other."""
    import json
    from pathlib import Path
    import main
    from core.nql import game_clock
    from utils.capture.live_provider_call import LiveTurnScope

    game = told_turn
    game.settle()  # no foe is left to speak of
    path = Path("party_tracker.json")

    def notes():
        party = json.loads(path.read_text())
        return main._turn_morning_notes(party, settles_roll=False, campaign_end=False)

    told = notes()
    left = int(told[0].split(" minutes from now")[0].split()[-1])
    pass_time = lambda minutes: {"action": "updateTime", "parameters": {"timeEstimate": minutes}}
    long_rest = {"action": "rest", "parameters": {"restType": "long"}}
    scope = LiveTurnScope()
    scope.morning_notes = told
    result = game.turn([pass_time(left - 720), long_rest], [], [long_rest], [pass_time(left), long_rest],
                       verdicts=(False, False, False, True), scope=scope)
    line = {"role": "system", "content": "R " + told[1]}
    assert [read[-3] for read in game.reads] == [line, {"role": "system", "content": "R"}, line, line]
    assert [json.loads(ask)[1] for ask in game.asks] == ["S " + told[0]] * 4  # a redraft hears it again
    assert "is right, however long it is" not in str(game.asks) + result["candidate"]
    move = {"action": "transitionLocation", "parameters": {"newLocation": "RO03"}}
    away = {"action": "updatePartyTracker", "parameters": {"module": "Keep_of_Doom"}}  # to another adventure
    for actions, needs in (([pass_time(20), move], False), ([pass_time(20), move, long_rest], True), ([move], False),
                           ([away, pass_time(20)], False), ([away, pass_time(20), long_rest], True)):
        assert main._rests_or_waits(json.dumps({"narration": "On.", "actions": actions})) == needs
    assert not main._rests_or_waits("no draft")
    # With no other note it stands alone; a review that is no turn of the player's has none.
    game.turn([pass_time(left)], leads=None, scope=scope)
    assert game.reads[-1][-3] == {"role": "system", "content": told[1]} and json.loads(game.asks[-1])[1] == told[0]
    game.turn([pass_time(left)], scope=scope, player_turn=False)
    assert told[1] not in str(game.reads[-1]) and json.loads(game.asks[-1])[1] is None
    # The minutes that were told are taken: the clock stands at six, and the next morning is a day away.
    assert game_clock.advance_minutes(left, "until-morning:1")
    assert json.loads(path.read_text())["worldConditions"]["time"][:5] == "06:00" and "1440 minutes" in notes()[0]


@SMITHS
@pytest.mark.parametrize("number", [1, 2, 3, 4, 5, None])
def test_the_reviewer_reads_the_number_that_the_draft_wrote(told_turn, number):
    """Seat 38: one of "2 to 4" left in the story and the draft recorded two. Only the number let the reviewer see it, also
    where it settles the same members as none would."""
    import json

    game = told_turn
    result = game.turn([game.action(number)])
    for draft in (game.reads[0][-1]["content"], result["candidate"]):
        assert json.loads(draft)["actions"] == [game.action(number)]


@SMITHS
def test_the_note_stands_alone_where_the_turn_has_no_other(told_turn):
    game = told_turn
    game.turn([], leads=None)
    assert game.reads[0][-3] == {"role": "system", "content": _STILL % ("Smiths [%s]" % game.oid)}
    # A review that is no turn of the player's has none.
    game.turn([], player_turn=False)
    assert "still has these foes" not in str(game.reads[1])


@pytest.mark.parametrize("group_game", [("The_Three_Smithies", "RO06", ("Boar", 1, 1))], indirect=True)
def test_a_beast_is_named_like_any_other_foe(told_turn):
    game = told_turn
    game.turn([])
    assert game.reads[0][-3]["content"] == "R " + _STILL % ("Boar [%s]" % game.oid)


@SMITHS
@pytest.mark.parametrize("case", ["recorded", "moved", "at peace", "joins", "a fight opens", "a fight is on", "all gone",
                                  "no foe", "unread", "unusable"])
def test_without_a_foe_left_to_name_the_request_is_what_it_was(told_turn, monkeypatch, tmp_path, case):
    """Byte for byte. A record that cannot be read costs the note and never the turn."""
    import json
    import main
    from utils import quest_leads

    game, acts = told_turn, []
    if case == "recorded":
        acts = [game.action()]
    elif case == "moved":
        acts = [{"action": "moveOccupant", "parameters": {"occupantId": game.oid, "locationId": "RO03"}}]
    elif case == "at peace":
        acts = [stand_down(game.oid)]
    elif case == "a fight is on":
        game.party["worldConditions"]["activeCombatEncounter"] = "RO06-E1"
    elif case == "all gone":
        game.settle()
    elif case == "no foe":
        assert game.occupants.apply_dm_action(
            "setOccupantAttitude", {"occupantId": game.oid, "attitude": "indifferent"}, "dm:1", game.module, "RO06")["ok"]
    elif case == "unread":
        (tmp_path / "live_state.json").write_text("{")
    elif case == "unusable":
        monkeypatch.setattr(quest_leads, "_crowd", lambda row: 1 / 0)
    if case in ("joins", "a fight opens"):  # what such a draft needs beside it is another check's business
        draft = {"joins": {"action": "updatePartyNPCs", "parameters": {"operation": "add", "npc": {"occupantId": game.oid}}},
                 "a fight opens": {"action": "createEncounter", "parameters": {"occupantIds": {"monster:0": "occ:x"}}}}[case]
        origin, text = game.xp.freeze(game.party), json.dumps({"narration": "So be it.", "actions": [draft]})
        assert origin.hostile and main._foes_still_here(text, origin) is None
        return
    game.turn(acts)
    monkeypatch.setattr(main, "_foes_still_here", lambda *a: None)
    game.turn(acts)
    assert game.reads[0] == game.reads[1] and game.reads[0][-3] == {"role": "system", "content": "R"}


@CAMP
def test_only_those_whom_the_draft_leaves_out_are_named(group_game):
    """The camp of kits 231 and 233: the men go and are recorded, their captain stays."""
    import json
    import main

    game = group_game
    origin = game.xp.freeze(game.party)
    where = "occ:%s/TW05/" % game.module
    told = {name: "%s [%s]" % (name, where + key) for name, key in (
        ("Bandit Captain Gorvek", "bandit_captain_gorvek"), ("Bandit Sentries", "bandit_sentry"), ("Bandit Warriors", "bandit_warrior"))}

    def note(*gone):
        return main._foes_still_here(json.dumps({"narration": "They go.", "actions": [
            {"action": "resolveOccupant", "parameters": {"occupantId": where + key, "outcome": "departed", "reason": "left"}}
            for key in gone]}), origin)

    captain, sentries, warriors = told.values()
    assert note() == _STILL % ("%s, %s and %s" % (captain, sentries, warriors))
    assert note("bandit_sentry", "bandit_warrior") == _STILL % captain
    assert note("bandit_captain_gorvek", "bandit_sentry") == _STILL % warriors
    assert note("bandit_captain_gorvek") == _STILL % ("%s and %s" % (sentries, warriors))
    assert note("bandit_captain_gorvek", "bandit_sentry", "bandit_warrior") is None


@SMITHS
@pytest.mark.parametrize("gone, left", [(1, 2), (2, 1), (3, 0), (4, 0), (5, 0), (None, 0)])
@pytest.mark.parametrize("paid", [True, False])
def test_a_group_is_counted_as_the_least_written_or_as_many_as_go(group_game, gone, left, paid):
    game = group_game
    if paid:
        assert game.settle(gone, "defeated", "takedown") is None
        assert game.each() == [(gone or 3) * 25 // 2] * 2
    else:  # without a method nobody is paid, and they are counted by the same rule
        assert game.occupants.apply_dm_action(
            "resolveOccupant", game.action(gone, method=None)["parameters"], "dm:1", game.module, "RO06")["ok"]
        assert game.each() == [0, 0]
    assert game.row()["count"] == left and sum(t["count"] for t in game.row()["tally"]) == (gone or 3)


def test_group_settled_in_part_pays_each_member_once_even_after_a_return(group_game):
    game = group_game
    game.engine('count occupant "%s" as 4;')
    assert game.settle(5) == game.xp.INVALID
    assert game.settle(1) is None and game.row()["count"] == 3 and game.each() == [12, 12]
    assert game.settle(1, "surrendered", "submission") is None and game.row()["count"] == 2 and game.each() == [24, 24]
    game.engine('return occupant "%s" from departed "agreed to go" by 1;')
    # Three stand here and two of them were never paid for.
    assert game.settle() is None and game.row()["count"] == 0 and game.each() == [49, 49]
    game.engine('return occupant "%s" from departed "agreed to go" by 2;')
    assert game.settle(2) == game.xp.INVALID and game.each() == [49, 49]


def test_fight_after_a_settlement_pays_only_members_not_yet_paid(group_game):
    game = group_game
    game.engine('count occupant "%s" as 4;')
    assert game.settle(3) is None and game.each() == [37, 37]
    game.engine('return occupant "%s" from departed "agreed to go" by 3;')
    # All four fight: one was never paid for. The pay is shared by two.
    assert game.fight(1, 2) == 25 // 2
    assert game.fight(2, 2) == 0
    assert game.row()["count"] == 0


def test_group_beaten_in_part_still_pays_for_those_who_then_leave(group_game):
    game = group_game
    game.engine('count occupant "%s" as 4;')
    # No settlement yet: the fight pays for each one beaten, as before.
    assert game.fight(1, 3, bind=False) == 75 // 2
    assert game.row()["count"] == 1
    beaten = game.row()["tally"][0]
    # Two of the beaten come back: the fight has paid for them already.
    game.engine('return occupant "%%s" from %s by 2;' % beaten["outcome"])
    assert game.settle(3) is None and game.row()["count"] == 0 and game.each() == [12, 12]


@pytest.mark.parametrize("move_first", [True, False])
@pytest.mark.parametrize("outcome, method, each", [
    ("departed", None, 0), ("departed", "parley", 25), ("fled", None, 25), ("surrendered", None, 25)])
def test_who_goes_while_the_party_goes_is_recorded_and_pays_only_by_a_method(bargain, monkeypatch, move_first, outcome, method, each):
    """The party walks on and the reply says that the bandits left: perhaps they were only passed by. They are off the
    record all the same. Whoever runs or gives up did so because of the party."""
    import json
    from types import SimpleNamespace
    import main

    game, seen = bargain, []
    act, move = game.action(2, outcome, method), {"action": "transitionLocation", "parameters": {"newLocation": "RO03"}}
    acts = _tidied(game, *([move, act] if move_first else [act, move]))
    assert acts == [act, move] and game.xp.problem(acts, game.xp.freeze(game.party)) is None

    def travel(action, *args, **kwargs):
        seen.append((action["action"], game.each(), game.row()["count"]))
        return {"status": "error", "success": False, "response_data": {
            "retryable": True, "error_code": "transition_plan_stale", "error_message": "changed"}}

    monkeypatch.setattr(main.action_handler, "verify_approved_transition_plan", lambda *a, **k: (True, None))
    monkeypatch.setattr(main.action_handler, "plan_after_settlement", lambda plan: plan)
    monkeypatch.setattr(main.action_handler, "process_action", travel)
    reply = json.dumps({"narration": "They go, and so do you.", "actions": acts})
    main.process_ai_response(
        reply, game.party, {}, [{"role": "user", "content": "Player: On we go."}], player_input="On we go.",
        approved_transition_plan=SimpleNamespace(travel_minutes=8),
        review_context={"candidate": reply, "player_line": "On we go.",
                        "event_xp_approval": game.xp.Approval(reply, game.xp.freeze(game.party))})
    assert seen == [("transitionLocation", [each, each], 0)]
    assert [(e["outcome"], e["count"]) for e in game.row()["tally"]] == [(outcome, 2)]


@SMITHS
def test_a_departure_without_a_reason_is_told_so_by_the_engine(group_game):
    game = group_game
    act = game.action(3, method=None)
    del act["parameters"]["reason"]
    origin = game.xp.freeze(game.party)
    assert not game.xp.is_settlement(act, origin) and game.xp.problem([act], origin) is None
    told = game.occupants.apply_dm_action("resolveOccupant", act["parameters"], "dm:1", game.module, "RO06")
    assert not told["ok"] and "a departed outcome needs a reason" in told["correction"]


def test_no_stat_block_is_asked_for_somebody_the_party_leaves_behind(group_game, monkeypatch):
    from dataclasses import replace
    from core.generators import monster_builder

    game, asked = group_game, []
    monkeypatch.setattr(monster_builder, "build_monster_file", lambda name, *a, **k: asked.append(name) or True)
    origin = replace(game.xp.freeze(game.party), eligible=((game.oid, game.xp.UNRATED),))
    move = {"action": "transitionLocation", "parameters": {"newLocation": "RO03"}}
    for acts, made in (([game.action(2, method=None), move], 0), ([game.action(2, method=None)], 1),
                       ([game.action(2), move], 1), ([game.action(2, "fled", None), move], 1)):
        asked.clear()
        game.xp.rate(acts, origin)
        assert len(asked) == made


POST = pytest.mark.parametrize("group_game", [("The_Thornwood_Watch", "RO01"), ("My_Own_Module", "RO01")], indirect=True)


def _parley(oid, outcome="departed", method="parley"):
    return {"action": "resolveOccupant", "parameters": {
        "occupantId": oid, "outcome": outcome, "reason": "goes home", "resolutionMethod": method}}


def _tidied(game, *actions, origin=None):
    import json
    import main

    ok, record = main._normalize_dm_candidate(
        json.dumps({"narration": "They go.", "actions": actions}), game.party, event_origin=origin)
    assert ok, record
    assert record["original_response"] == record["fixed_response"]  # nothing the reviewer is told of
    return json.loads(record["candidate"])["actions"]


@POST
def test_someone_who_is_no_threat_leaves_in_peace_whatever_method_is_named(group_game):
    game = group_game
    elen, tom = ("occ:%s/RO01/%s" % (game.module, name) for name in ("ranger_elen", "messenger_tom"))
    origin, clock = game.xp.freeze(game.party), {"action": "updateTime", "parameters": {"timeEstimate": 5}}
    assert {elen, tom} <= set(origin.bystanders) and origin.context() is None
    for oid in (elen, tom):
        assert game.xp.problem([_parley(oid)], origin) == game.xp.INVALID
        for given in (origin, None):
            acts = _tidied(game, clock, _parley(oid), origin=given)
            assert acts[0] == clock and "resolutionMethod" not in acts[1]["parameters"]
            assert acts[1]["parameters"] == {"occupantId": oid, "outcome": "departed", "reason": "goes home"}
            assert game.xp.problem(acts, origin) is None and not game.xp.is_settlement(acts[1], origin)
    assert game.occupants.apply_dm_action("resolveOccupant", acts[1]["parameters"], "dm:1", game.module, "RO01")["ok"]
    assert tom not in game.xp.freeze(game.party).bystanders and game.each() == [0, 0]
    # Every other claim about them goes back, and so does one about somebody who is not here.
    for claim in (_parley(elen, "surrendered"), _parley(elen, "surrendered", "submission"),
                  _parley(elen, "defeated", "takedown"), _parley(elen, "died", "takedown"), _parley(elen, "departed", "takedown"),
                  _parley(elen, "departed", ["parley"]), _parley([elen]), _parley(tom, "died", "takedown"),
                  _parley("occ:nobody"), _parley("occ:%s/RO06/bandit" % game.module)):
        assert _tidied(game, claim) == [claim] and game.xp.problem([claim], game.xp.freeze(game.party)) == game.xp.INVALID
    # Tom's leaving is on the record: entered again, it simply passes.
    assert _tidied(game, clock, _parley(tom)) == [clock]
    # Whoever turns hostile is no bystander, and in a fight nobody is.
    game.occupants.apply_dm_action("setOccupantAttitude", {"occupantId": elen, "attitude": "hostile"}, "dm:2", game.module, "RO01")
    assert elen not in game.xp.freeze(game.party).bystanders and _tidied(game, _parley(elen)) == [_parley(elen)]
    game.party["worldConditions"]["activeCombatEncounter"] = "RO01-E1"
    assert game.xp.freeze(game.party).bystanders == ()


@CAMP
def test_a_settlement_of_someone_whose_fate_stands_is_told_so(group_game):
    """Sir Garran's surrender entered again was answered "Use an eligible occupant ID", and a turn was lost (#2577);
    with these words 7 of 7 next drafts left it out (replay76)."""
    game, gorvek = group_game, "occ:%s/TW05/bandit_captain_gorvek" % group_game.module
    ask = lambda *claim: game.xp.problem([_parley(gorvek, *claim)], game.xp.freeze(game.party))
    assert ask("surrendered", "submission") is None and game.xp.freeze(game.party).settled == ()
    told = ("Bandit Captain Gorvek is already settled in the game's records: %s. Nothing is left to record. Leave "
            "resolveOccupant out and tell the scene.")
    before = None
    for outcome in ("surrendered", "departed", "defeated"):
        if before:
            assert game.occupants.request('return occupant "%s" from %s "x";' % (gorvek, before), "back:" + outcome,
                                          view=(game.place,))["ok"]
            assert ask("surrendered", "submission") is None  # he is here again
        assert game.occupants.apply_dm_action("resolveOccupant", {
            "occupantId": gorvek, "outcome": outcome, "reason": "x"}, "dm:" + outcome, game.module, "TW05")["ok"]
        before = outcome
        for claim in (("surrendered", "submission"), ("surrendered", "parley"), ("defeated", "takedown"), ("departed", "parley")):
            same, row = claim[0] == outcome, _parley(gorvek, *claim)
            assert ask(*claim) == (told % outcome if same else game.xp.INVALID) and game.xp.is_correction(ask(*claim))
            # The very same outcome passes as done before anything is asked of the storyteller. Whoever surrendered may
            # still leave, and whoever lies beaten may be set free: that pays nothing, so it needs no method. A beaten
            # man who is tied up "surrenders": that passes too.
            plain = {"action": row["action"], "parameters": {k: v for k, v in row["parameters"].items() if k != "resolutionMethod"}}
            later = outcome == "surrendered" or (outcome, claim[0]) == ("defeated", "departed")
            tied = (outcome, claim[0]) == ("defeated", "surrendered")
            assert _tidied(game, row) == ([] if same or tied else [plain if later else row])
    # A group is not one person: its count is asked for as before.
    game.occupants.request('resolve occupant "%s" as fled;' % game.oid, "gone", view=(game.place,))
    assert game.xp.problem([_parley(game.oid, "fled")], game.xp.freeze(game.party)) == game.xp.INVALID


@pytest.mark.parametrize("group_game", ["The_Thornwood_Watch", ("My_Own_Module", "RO06", ("Smith", 3, 5))], indirect=True)
def test_a_group_that_is_gone_is_not_reported_gone_again(group_game):
    """The reply after the die tells once more who left: that is on the record, pays nothing and costs no draft."""
    game, clock = group_game, {"action": "updateTime", "parameters": {"timeEstimate": 5}}
    game.engine('count occupant "%s" as 4;')
    two, rest = game.action(2), game.action()
    cleared = lambda: game.xp.freeze(game.party).cleared
    game.settle(2)
    # While some of them are still here, every row is judged as before.
    assert game.row()["count"] == 2 and cleared() == ()
    assert _tidied(game, two) == [two] and _tidied(game, rest) == [rest]
    game.settle()
    paid = game.each()
    assert game.row()["count"] == 0 and paid == [50, 50] and cleared() == ((game.oid, "departed"),)
    for again in (two, rest, game.action(4), game.action(9), _parley(game.oid)):
        assert _tidied(game, clock, again) == [clock]
    # Another fate, a count that is none, or a second row about them goes back as before.
    for odd in (game.action(1, "surrendered", "submission"), game.action(0), game.action(True), game.action("2")):
        assert _tidied(game, odd) == [odd] and game.xp.problem([odd], game.xp.freeze(game.party)) == game.xp.INVALID
    back = {"action": "returnOccupant", "parameters": {"occupantId": game.oid, "outcome": "departed", "reason": "goes home"}}
    assert _tidied(game, rest, back) == [rest, back] and game.each() == paid


@SMITHS
@pytest.mark.parametrize("method", [None, "submission", "parley"])
def test_beaten_foes_that_are_tied_up_are_no_news(group_game, method):
    """Seat 41 and kit 130: "I tie them up for the reeve" came as a surrender of foes who already lay beaten. Two turns
    were lost on it, five drafts each. What the same reply says becomes of them is still taken."""
    game, clock = group_game, {"action": "updateTime", "parameters": {"timeEstimate": 5}}
    game.engine('count occupant "%s" as 4;')
    tie = lambda count=None: game.action(count, "surrendered", method)
    # While one of them stands, it is that one who gives up.
    game.engine('resolve occupant "%s" as defeated by 3;')
    assert _tidied(game, tie(1)) == [tie(1)] and game.xp.is_settlement(tie(1), game.xp.freeze(game.party))
    game.engine('resolve occupant "%s" as defeated by 1;')
    before = game.row()
    for count in (None, 1, 2, 4, 9):
        assert _tidied(game, tie(count), clock) == [clock]
    for odd in (0, True, "2"):
        assert _tidied(game, tie(odd)) == [tie(odd)]
    # Two are tied up, one is handed over and one set free, in whatever order and by whatever method.
    gone, plain = game.action(2, "departed", "parley"), game.action(2, "departed", None)
    for acts in ([tie(2), gone], [gone, tie(2)], [tie(), clock, gone]):
        assert [act for act in _tidied(game, *acts) if act != clock] == [plain]
    assert game.row() == before
    assert game.occupants.apply_dm_action("resolveOccupant", plain["parameters"], "dm:1", game.module, "RO06")["ok"]
    assert [(e["outcome"], e["count"]) for e in game.row()["tally"]] == [("defeated", 2), ("departed", 2)]
    # The two who are left lie there as before, and nothing was paid for any of this.
    assert _tidied(game, tie(2), clock) == [clock] and game.each() == [0, 0]
    # Somebody whom the reply brings back stands here again, so the row about them stays.
    back = {"action": "returnOccupant", "parameters": {"occupantId": game.oid, "outcome": "departed", "reason": "agreed to go"}}
    assert _tidied(game, back, tie(2)) == [back, tie(2)]


@pytest.mark.parametrize("group_game", [("The_Thornwood_Watch", "NC02"), ("My_Own_Module", "NC02")], indirect=True)
@pytest.mark.parametrize("stands", ["defeated", "surrendered"])
def test_what_becomes_of_a_prisoner_needs_no_method(group_game, tmp_path, stands):
    """The same for a person: tied up is no news, and set free, handed over or killed is recorded, for nothing."""
    import json

    game, oid = group_game, "occ:%s/NC02/thorn_touched_dryad_sylara" % group_game.module
    (tmp_path / "characters" / "thorn_touched_dryad_sylara.json").write_text(
        json.dumps({"name": SYLARA, "hitPoints": 0, "maxHitPoints": 20}))
    apply = lambda n, params: game.occupants.apply_dm_action("resolveOccupant", params, "dm:%d" % n, game.module, "NC02")["ok"]
    find = lambda: next(r for r in game.occupants.request(view=(game.place,))["live_state"]["occupants"] if r["id"] == oid)
    assert apply(1, {"occupantId": oid, "outcome": stands, "reason": "x"})
    tie, free = _parley(oid, "surrendered", "submission"), _parley(oid)
    assert _tidied(game, tie) == [] and find()["tally"] == [{"outcome": stands, "count": 1, "reason": "x"}]
    assert _tidied(game, _parley(oid, stands, "takedown")) == []  # said once more
    # Without a method the record takes a person's row, with its new reason, as before.
    bare = {"action": "resolveOccupant", "parameters": {"occupantId": oid, "outcome": "surrendered", "reason": "bound"}}
    assert _tidied(game, bare) == [bare]
    for claim in (free, _parley(oid, "died", "takedown"), _parley(oid, "fled", "parley")):
        plain = dict(claim, parameters={k: v for k, v in claim["parameters"].items() if k != "resolutionMethod"})
        assert _tidied(game, claim) == _tidied(game, tie, claim) == _tidied(game, claim, tie) == [plain]
        assert game.xp.problem([plain], game.xp.freeze(game.party)) is None
        assert not game.xp.is_settlement(plain, game.xp.freeze(game.party))
    # Two of one person, or the person joining, is no such thing.
    for odd in (dict(free, parameters=dict(free["parameters"], count=2)), _parley(oid, "joined")):
        assert _tidied(game, odd) == [odd]
    assert apply(2, _tidied(game, free)[0]["parameters"])
    assert (find()["count"], find()["tally"]) == (0, [{"outcome": "departed", "count": 1, "reason": "goes home"}])
    assert game.each() == [0, 0]
    # Gone is gone: there is nobody left to tie up.
    assert _tidied(game, tie) == [tie] and game.xp.problem([tie], game.xp.freeze(game.party)) == game.xp.INVALID


@CAMP
def test_a_guardian_who_lies_beaten_is_settled_with_the_puzzle_that_waits_for_it(group_game, tmp_path):
    game = group_game
    _, _, yields, gorvek = _with_puzzles(game, tmp_path)
    assert game.occupants.apply_dm_action(
        "resolveOccupant", {"occupantId": gorvek, "outcome": "defeated", "reason": "x"}, "dm:1", game.module, "TW05")["ok"]
    assert _tidied(game, yields) == [yields]  # the open puzzle hangs on him


@pytest.mark.parametrize("group_game", ["The_Thornwood_Watch", ("My_Own_Module", "RO06", ("Smith", 3, 5))], indirect=True)
def test_a_group_that_went_two_ways_has_no_one_fate_to_repeat(group_game):
    """Two left and two gave up. A row that says "departed" now may mean those who gave up, so it is judged as before."""
    game = group_game
    game.engine('count occupant "%s" as 4;')
    game.settle(2)
    game.settle(2, "surrendered", "submission")
    assert [(entry["outcome"], entry["count"]) for entry in game.row()["tally"]] == [("departed", 2), ("surrendered", 2)]
    assert game.row()["count"] == 0 and game.xp.freeze(game.party).cleared == ()
    for row in (game.action(2), game.action(2, "surrendered", "submission")):
        assert _tidied(game, row) == [row]


@pytest.mark.parametrize("outcome, method", [
    ("departed", "parley"), ("surrendered", "submission"), ("defeated", "takedown"), ("died", "takedown"), ("fled", "flight")])
def test_a_group_pays_the_same_without_a_method(bargain, outcome, method):
    """The reviewer is told that the engine adds the method. That has to hold for a group as for one."""
    import json

    game, origin = bargain, bargain.xp.freeze(bargain.party)
    act = game.action(2, outcome, None)
    assert _tidied(game, act) == [act] and game.xp.is_settlement(act, origin)
    # A number that cannot be is no settlement: the engine takes the row and says what is wrong with it.
    for outside in (0, 5, True, "2"):
        assert not game.xp.is_settlement(game.action(outside, outcome, None), origin)
        assert game.xp.problem([game.action(outside, outcome, None)], origin) is None
    apply = lambda count: game.occupants.apply_dm_action(
        "resolveOccupant", game.action(count, outcome, None)["parameters"], "dm:1", game.module, "RO06")
    assert not apply(5)["ok"] and "count" not in game.row()
    game.play(act)
    assert game.each() == [25, 25] and [(e["outcome"], e["count"]) for e in game.row()["tally"]] == [(outcome, 2)]
    with open("modules/event_xp.json") as stream:
        paid, = json.load(stream)["subjects"].values()
    assert paid == {"source": "settlement", "xp": 50, "method": method, "methodSource": "derived"}


SOLO = pytest.mark.parametrize("group_game", [("The_Three_Smithies", "RO06", ("Rival", 1, 1))], indirect=True)
# What a draft may say of the method: nothing, the ones that were refused in turn, and nonsense.
SAID = pytest.mark.parametrize("said", [None, "parley", "submission", "takedown", "flight", "", 5, ["parley"]], ids=str)


def _flight(oid, said=None, **more):
    params = {"occupantId": oid, "outcome": "fled", "reason": "ran from the noise", **more}
    return {"action": "resolveOccupant", "parameters": params if said is None else dict(params, resolutionMethod=said)}


@SAID
def test_two_that_run_are_paid_once_whatever_method_the_draft_names(bargain, said):
    """Seat 39, calls 213 to 225: two rats scared off by a shout. The first draft had no method and the later ones the
    wrong one, and two turns were lost. A method that stood in the draft was read as a claim (kit 126, #2577)."""
    game = bargain
    act, = _tidied(game, _flight(game.oid, said, count=2))
    assert act == _flight(game.oid, count=2)
    game.play(act)
    assert game.each() == [25, 25] and game.row()["count"] == 0
    assert game.row()["tally"] == [{"outcome": "fled", "count": 2, "reason": "ran from the noise"}]
    # They come back and run again: that is on the record, for nothing.
    game.engine('return occupant "%s" from fled "ran from the noise";')
    again, = _tidied(game, _flight(game.oid, said, count=2))
    origin = game.xp.freeze(game.party)
    assert again == act and game.xp.problem([again], origin) is None and not game.xp.is_settlement(again, origin)
    game.play(again)
    assert game.each() == [25, 25] and game.row()["count"] == 0
    # And back once more, to be beaten: nobody pays twice.
    game.engine('return occupant "%s" from fled "ran from the noise";')
    assert game.fight(1, 2) == 0 and game.each() == [25, 25]


@SMITHS
def test_one_of_a_group_runs_and_the_rest_are_beaten(bargain):
    """An adventure nobody ships: each of the three pays once, however they went."""
    game = bargain
    game.play(*_tidied(game, _flight(game.oid, count=1)))
    assert game.each() == [12, 12] and game.row()["count"] == 2
    game.engine('return occupant "%s" from fled "ran from the noise";')
    assert game.row()["count"] == 3 and game.fight(1, 3) == 50 // 2


@SOLO
@SAID
def test_a_single_foe_that_runs_pays_what_a_parley_pays(bargain, said):
    game = bargain
    game.play(*_tidied(game, _flight(game.oid, said)))
    assert game.each() == [12, 12] and game.row()["tally"][0]["outcome"] == "fled"


@SOLO
def test_a_parley_pays_the_same_as_a_flight(bargain):
    bargain.play(bargain.action())
    assert bargain.each() == [12, 12]


@POST
@SAID
def test_nobody_is_paid_for_who_is_no_threat_and_runs(group_game, said):
    game = group_game
    elen, clock = "occ:%s/RO01/ranger_elen" % game.module, {"action": "updateTime", "parameters": {"timeEstimate": 5}}
    acts, origin = _tidied(game, _flight(elen, said), clock), game.xp.freeze(game.party)
    assert acts == [_flight(elen), clock] and game.xp.problem(acts, origin) is None
    assert not any(game.xp.is_settlement(act, origin) for act in acts)
    assert game.occupants.apply_dm_action("resolveOccupant", acts[0]["parameters"], "dm:1", game.module, "RO01")["ok"]
    assert game.each() == [0, 0]


def _roll(game, what):
    """One thing that happened before the foes went, booked as the game books it. The Stealth roll is the player's own."""
    from types import SimpleNamespace
    from core.managers import checks_runtime, checks_state

    if what in ("hides", "fails to hide", "hid elsewhere"):
        record = checks_runtime._stealth_record("Mara", "skill:stealth", SimpleNamespace(success=what != "fails to hide"))
        assert record["place"] == {"module": game.module, "locationId": "RO06"}
        if what == "hid elsewhere":
            record["place"]["locationId"] = "RO01"
        checks_state.add_result(what, stealth=record)
    elif what in ("is no longer hostile", "is hostile again"):
        attitude = "indifferent" if what == "is no longer hostile" else "hostile"
        assert game.occupants.apply_dm_action("setOccupantAttitude", {"occupantId": game.oid, "attitude": attitude},
                                              "dm:" + attitude, game.module, "RO06")["ok"]
    else:
        stat, won = {"persuades": ("skill:persuasion", True), "persuades in vain": ("skill:persuasion", False),
                     "looks": ("skill:perception", True), "searched elsewhere": ("skill:investigation", True)}[what]
        checks_state.add_result(what, won=dict(
            stat=stat, total=14, dc=11, reason=what, place=[game.module, "RO01" if "elsewhere" in what else "RO06"],
            **({} if won else {"missed": True})))


@pytest.mark.parametrize("before, claim, paid", [
    (["hides"], {}, False),
    (["persuades in vain", "hides"], {}, False),  # what was tried before it is over
    (["hides", "looks"], {}, False),
    (["hides", "searched elsewhere"], {}, False),
    (["hides", "persuades", "hides"], {}, False),
    ([], {}, True),
    (["fails to hide"], {}, True),
    (["hides", "fails to hide"], {}, True),
    (["hid elsewhere"], {}, True),
    (["hides", "persuades"], {}, True),
    (["hides", "persuades in vain"], {}, True),
    (["hides", "is no longer hostile"], {}, True),
    (["hides", "is no longer hostile", "is hostile again"], {}, False),
    (["hides"], {"outcome": "fled"}, True),
    (["hides"], {"method": "parley"}, True),
], ids=lambda value: "-".join(value) or "nothing" if isinstance(value, list) else None)
def test_foes_that_pass_by_a_hidden_party_are_recorded_and_pay_nothing(bargain, monkeypatch, before, claim, paid):
    """#2577: only the engine's own record says that the party was not noticed. In doubt the foes pay."""
    import json
    import main

    game = bargain
    for what in before:
        _roll(game, what)
    act = game.action(2, **{"method": None, **claim})
    seen = []
    monkeypatch.setattr(main, "load_validation_prompt", lambda: "unused")
    monkeypatch.setattr(main, "validate_ai_response", lambda *a, **k: (seen.append(a[0]), (True, a[0]))[1])
    if not claim.get("method"):  # a follow-up that names a method first gets the list of who counts here
        result = main._review_fresh_membership_candidate(
            json.dumps({"narration": "They go.", "actions": [act]}), game.party, [], player_input="We wait.",
            require_full_review=True)
        assert result["status"] == "accepted" and json.loads(seen[0])["actions"] == [act]  # read as it was written
        assert ("event_xp_approval" in result) is paid
    game.play(act)
    assert game.each() == ([25, 25] if paid else [0, 0])
    assert game.row()["count"] == 0 and game.row()["tally"] == [
        {"outcome": claim.get("outcome", "departed"), "count": 2, "reason": "agreed to go"}]


@SAID
@pytest.mark.parametrize("outcome, fits, booked", [
    ("departed", ("parley",), "parley"), ("surrendered", ("parley", "submission"), "submission"),
    ("defeated", ("takedown",), "takedown"), ("died", ("takedown",), "takedown")])
def test_a_method_that_does_not_fit_counts_as_none(bargain, said, outcome, fits, booked):
    """Seat 43, calls 49 to 64: a shout drove two bandits off. The reviewer wanted "submission" for it, the engine took no
    such departure, and three lines of the player were lost. What became of them stands, and the engine books it."""
    import json

    game = bargain
    given = isinstance(said, str) and said in fits
    named = lambda method: game.action(2, outcome, method)
    draft = named(None) if said is None else named("x")
    if said is not None:
        draft["parameters"]["resolutionMethod"] = said
    act, = _tidied(game, draft)
    assert act == (named(said) if given else named(None))
    assert game.xp.problem([act], game.xp.freeze(game.party)) is None
    game.play(act)
    assert game.each() == [25, 25] and [(e["outcome"], e["count"]) for e in game.row()["tally"]] == [(outcome, 2)]
    with open("modules/event_xp.json") as stream:
        paid, = json.load(stream)["subjects"].values()
    assert paid == {"source": "settlement", "xp": 50, "method": said if given else booked,
                    "methodSource": "given" if given else "derived"}


@pytest.mark.parametrize("said", ["submission", "takedown"])
def test_a_misfit_still_says_that_the_foes_were_dealt_with(bargain, said):
    """Without a method foes that go pay nothing where the party hides, or in the reply in which it leaves."""
    game = bargain
    move = {"action": "transitionLocation", "parameters": {"newLocation": "RO03"}}
    # In the reply in which the party leaves it stays a parley, and so it is paid.
    assert _tidied(game, game.action(2, "departed", said), move)[0] == game.action(2, "departed", "parley")
    _roll(game, "hides")
    act, = _tidied(game, game.action(2, "departed", said))
    assert act == game.action(2, "departed", "parley")
    game.play(act)
    assert game.each() == [25, 25]


@pytest.mark.parametrize("said", ["", None, "none", "hid", 5, ["parley"]], ids=str)
def test_a_method_that_is_none_of_the_engines_says_nothing_of_the_foes(bargain, said):
    """An empty or invented method names no way of dealing with them: where the party hides or leaves they only passed by."""
    game = bargain
    move = {"action": "transitionLocation", "parameters": {"newLocation": "RO03"}}
    draft = game.action(2, "departed", "x")
    draft["parameters"]["resolutionMethod"] = said
    bare = game.action(2, "departed", None)
    acts, origin = _tidied(game, draft, move), game.xp.freeze(game.party)
    assert bare in acts and game.xp.left_behind(bare, acts) and game.xp.problem(acts, origin) is None
    _roll(game, "hides")
    act, = _tidied(game, draft)
    assert act == bare and not game.xp.is_settlement(act, game.xp.freeze(game.party))
    game.play(act)
    assert game.each() == [0, 0] and game.row()["count"] == 0


@POST
def test_a_misfit_for_somebody_who_is_no_foe_goes_back_as_before(group_game):
    game = group_game
    claim = _parley("occ:%s/RO01/ranger_elen" % game.module, "departed", "submission")
    assert _tidied(game, claim) == [claim]
    assert game.xp.problem([claim], game.xp.freeze(game.party)) == game.xp.INVALID


@pytest.mark.parametrize("kept, paid", [([], False), (["persuades"], True)])
def test_a_save_that_did_not_count_the_checks_before_the_hiding_pays_in_doubt(bargain, kept, paid):
    from core.managers import checks_state

    for what in [*kept, "hides"]:
        _roll(bargain, what)
    state = checks_state.load_checks_state()
    assert state["placeStealth"].pop("after") == len(kept)
    checks_state.write_checks_state(state)
    bargain.play(bargain.action(2, method=None))
    assert bargain.each() == ([25, 25] if paid else [0, 0])


def test_a_record_of_the_hiding_that_cannot_be_read_pays(bargain):
    from core.managers import checks_state

    _roll(bargain, "persuades"), _roll(bargain, "hides")
    state = checks_state.load_checks_state()
    state["placeStealth"]["after"] = "x"
    checks_state.write_checks_state(state)
    bargain.play(bargain.action(2, method=None))
    assert bargain.each() == [25, 25]


@SMITHS
def test_who_passed_by_a_hidden_party_still_pays_when_beaten_later(bargain):
    """In an adventure nobody has written yet: two of a group walk on. The others are dealt with, and then those two."""
    game = bargain
    _roll(game, "hides")
    game.engine('count occupant "%s" as 4;')
    game.play(game.action(2, method=None))
    assert game.each() == [0, 0] and game.row()["count"] == 2
    _roll(game, "persuades")
    game.play(game.action(2, method=None))
    assert game.each() == [25, 25] and [entry["count"] for entry in game.row()["tally"]] == [4]
    assert game.fight(1, 2) == 25  # each member's share for two of them
    assert game.fight(2, 2) == 0


def test_the_method_of_a_flight_is_taken_out_and_else_only_one_that_does_not_fit(group_game):
    import json
    from dataclasses import replace

    game = group_game
    origin = game.xp.freeze(game.party)
    away, nobody = "occ:%s/RO01/ranger_elen" % game.module, "occ:nobody"
    other = lambda outcome: dict(_flight(game.oid), parameters=dict(_flight(game.oid, "parley")["parameters"], outcome=outcome))
    for left in (_flight(away), _flight(away, "parley"), _flight(nobody, "parley"), _flight([game.oid], "parley"),
                 _flight(None, "parley"), dict(_flight(game.oid), parameters=None),
                 dict(_flight(game.oid, "parley"), action="moveOccupant"),
                 *map(other, ("departed", "surrendered", "joined", "gone", None, ["fled"]))):
        assert _tidied(game, left, origin=origin) == [left]
    for misfit in map(other, ("defeated", "died")):
        bare = {key: value for key, value in misfit["parameters"].items() if key != "resolutionMethod"}
        assert _tidied(game, misfit, origin=origin) == [dict(misfit, parameters=bare)]
    # Written loosely it is still a flight.
    loose = _flight(" %s " % game.oid, "parley", count=2)
    loose["parameters"]["outcome"] = " Fled"
    act, = _tidied(game, loose, origin=origin)
    assert "resolutionMethod" not in act["parameters"] and game.xp.is_settlement(act, origin)
    assert game.xp.problem([act], origin) is None
    # In a fight, and where the place could not be read, nothing is touched.
    for blind in (None, replace(origin, eligible=(), standing=(), foes=())):
        assert game.xp.plain_departures([_flight(game.oid, "parley")], blind) == [_flight(game.oid, "parley")]
    assert game.xp.needs_origin(_flight(game.oid))
    # Text that is right already goes on as it was written.
    import main
    text = '{"narration":"They ran.","actions":[%s]}' % json.dumps(_flight(game.oid), separators=(",", ":"))
    assert main._normalize_dm_candidate(text, game.party, event_origin=origin)[1]["candidate"] == text


def test_who_runs_is_settled_before_the_party_goes_on(group_game):
    game = group_game
    move, origin = {"action": "transitionLocation", "parameters": {"newLocation": "RO03"}}, game.xp.freeze(game.party)
    acts = _tidied(game, move, _flight(game.oid, "parley", count=2), origin=origin)
    assert acts == [_flight(game.oid, count=2), move] and game.xp.problem(acts, origin) is None


@CAMP
def test_a_puzzle_drives_its_foe_away(group_game, tmp_path):
    """The crab of seat 39 ran after its basket. A puzzle that only an end can solve still asks for that end."""
    from dataclasses import replace

    game = group_game
    origin, solve, _, gorvek = _with_puzzles(game, tmp_path)
    for name in ("lock", "password"):
        acts = _tidied(game, solve[name], _flight(gorvek, "parley"), origin=origin)
        assert acts[1] == _flight(gorvek)
        assert game.xp.problem(acts, origin) == (None if name == "lock" else game.xp.PUZZLE_LINK)
    eased = replace(origin, puzzles=tuple(replace(p, resolution="flight" if p.linked_id else p.resolution) for p in origin.puzzles))
    assert game.xp.problem(_tidied(game, solve["password"], _flight(gorvek), origin=eased), eased) is None


@pytest.mark.parametrize("said", [None, "parley"])
def test_the_reviewer_sees_no_method_for_a_flight_and_that_is_what_is_approved(group_game, monkeypatch, said):
    import json
    import main

    game, seen = group_game, []
    monkeypatch.setattr(main, "load_validation_prompt", lambda: "unused")
    monkeypatch.setattr(main, "validate_ai_response", lambda *a, **k: (seen.append(a[0]), (True, a[0]))[1])
    draft = json.dumps({"narration": "They run.", "actions": [_flight(game.oid, said, count=2)]})
    result = main._review_fresh_membership_candidate(draft, game.party, [], player_input="Boo!")
    assert result["status"] == "accepted" and seen == [result["candidate"]]
    assert json.loads(seen[0])["actions"] == [_flight(game.oid, count=2)]
    assert result["event_xp_approval"].candidate == result["candidate"]


@CAMP
@pytest.mark.parametrize("claim", [("departed", "parley"), ("departed", None), ("died", "takedown")])
def test_a_single_creature_that_surrendered_may_still_leave(group_game, claim):
    """The engine brings it back first, as it does a person (#1837), and records what became of it. Nothing is paid."""
    import json
    game, gorvek = group_game, "occ:%s/TW05/bandit_captain_gorvek" % group_game.module
    send = lambda oid, n, outcome, **more: game.occupants.apply_dm_action("resolveOccupant", dict(
        occupantId=oid, outcome=outcome, reason="x%d" % n, **more), "dm:%d" % n, game.module, "TW05")["ok"]
    find = lambda oid: next(r for r in game.occupants.request(view=(game.place,))["live_state"]["occupants"] if r["id"] == oid)
    assert send(gorvek, 1, "surrendered")
    row = _parley(gorvek, *claim)
    if claim[1] is None:
        del row["parameters"]["resolutionMethod"]
    row, = _tidied(game, row)
    assert "resolutionMethod" not in row["parameters"] and game.xp.problem([row], game.xp.freeze(game.party)) is None
    assert game.occupants.apply_dm_action("resolveOccupant", row["parameters"], "dm:2", game.module, "TW05")["ok"]
    assert (find(gorvek)["count"], find(gorvek)["tally"]) == (0, [{"outcome": claim[0], "count": 1, "reason": "goes home"}])
    assert game.each() == [0, 0]
    # Whoever left or fell stays gone, a group is counted as before, and a creature joins as someone new.
    assert not send(gorvek, 3, "surrendered") and not send(gorvek, 4, "fled")
    assert send(game.oid, 5, "surrendered") and not send(game.oid, 6, "departed")
    assert find(game.oid)["tally"][0]["outcome"] == "surrendered"


@pytest.mark.parametrize("group_game", [("The_Thornwood_Watch", "TW05"), ("My_Own_Module", "TW05"),
                                        ("The_Three_Smithies", "RO06", ("Rival", 1, 1))], indirect=True)
@pytest.mark.parametrize("claim", [("died", None), ("died", "takedown"), ("departed", None), ("departed", "parley")])
def test_a_beaten_creature_may_be_killed_or_set_free(group_game, claim):
    """Malarok lay beaten and the player stabbed him five times: the right id was refused each time (#2577). It pays
    nothing, a retried turn counts once, and nobody who was beaten stands here again (#1953). The rival is listed under
    monsters and marked as nothing, as villains of created adventures are."""
    game, spot = group_game, group_game.place[-4:]
    foe = game.oid if spot == "RO06" else "occ:%s/TW05/bandit_captain_gorvek" % game.module
    send = lambda n, **more: game.occupants.apply_dm_action("resolveOccupant", dict(
        {"occupantId": foe, "reason": "x"}, **more), "dm:%d" % n, game.module, spot)
    find = lambda: next(r for r in game.occupants.request(view=(game.place,))["live_state"]["occupants"] if r["id"] == foe)
    back = lambda n, outcome: game.occupants.apply_dm_action(
        "returnOccupant", {"occupantId": foe, "outcome": outcome}, "dm:%d" % n, game.module, spot)
    assert send(1, outcome="defeated")["ok"] and game.xp.freeze(game.party).beaten == ((foe, 1),)
    row = _parley(foe, *claim)
    if claim[1] is None:
        del row["parameters"]["resolutionMethod"]
    row, = _tidied(game, row)
    assert "resolutionMethod" not in row["parameters"] and game.xp.problem([row], game.xp.freeze(game.party)) is None
    assert not back(2, "defeated")["ok"]
    # Nothing else becomes of him, and he is one.
    for n, claimed in enumerate(({"outcome": "fled"}, {"outcome": "surrendered"}, {"outcome": "defeated"},
                                 {"outcome": claim[0], "count": 2}), 3):
        refused = send(n, **claimed)
        assert not refused["ok"] and find()["tally"] == [{"outcome": "defeated", "count": 1, "reason": "x"}]
    assert "Recorded at this location: %s [%s]: 1 defeated (x)." % (find()["name"], foe) in refused["correction"]
    for _ in range(2):  # the turn is retried
        assert send(9, **{k: v for k, v in row["parameters"].items() if k != "occupantId"}) == {"ok": True, "correction": None}
        assert (find()["count"], find()["tally"]) == (0, [{"outcome": claim[0], "count": 1, "reason": "goes home"}])
    assert game.each() == [0, 0] and game.xp.freeze(game.party).beaten == () and not back(10, "defeated")["ok"]
    for n, outcome in enumerate(("died", "departed"), 11):
        assert not send(n, outcome=outcome)["ok"] and find()["count"] == 0


@SMITHS
def test_some_of_a_beaten_group_may_be_killed_or_set_free(group_game, tmp_path, monkeypatch):
    """The same in an adventure nobody has written yet: the fight pays for its smiths, and nothing later pays again."""
    from core.generators import combat_builder
    from updates.save_game_manager import SaveGameManager

    game, turns = group_game, iter(range(100))
    game.engine('count occupant "%s" as 5;')
    assert game.fight(1, 4) == 4 * 25 // 2 and game.row()["count"] == 1
    entry = lambda outcome, n, **more: dict({"outcome": outcome, "count": n}, **more)
    x = {"reason": "agreed to go"}

    def send(count, outcome, turn=None):
        row, = _tidied(game, game.action(count, outcome, "takedown" if outcome == "died" else "parley"))
        method = "resolutionMethod" in row["parameters"]
        assert method == (game.xp.problem([row], game.xp.freeze(game.party)) == game.xp.INVALID)
        turn = "turn:%d" % next(turns) if turn is None else turn
        return not method and game.occupants.apply_dm_action("resolveOccupant", row["parameters"], turn, game.module, "RO06")["ok"]

    # While one stands, an outcome means whoever stands, and is paid for as before.
    assert game.xp.freeze(game.party).beaten == () and game.settle(1) is None and game.each() == [12, 12]
    assert game.row()["tally"] == [entry("defeated", 4), entry("departed", 1, **x)]
    assert game.xp.freeze(game.party).beaten == ((game.oid, 4),)
    # More than lie there, or none, goes back before the player reads of it.
    for wrong in (game.action(5, "died", "takedown"), game.action(0, "died", "takedown"), game.action(1, "joined")):
        assert _tidied(game, wrong) == [wrong] and game.xp.problem([wrong], game.xp.freeze(game.party)) == game.xp.INVALID
    for _ in range(2):
        assert send(2, "died", "stab")
        assert (game.row()["count"], game.row()["tally"]) == (0, [
            entry("defeated", 2), entry("departed", 1, **x), entry("died", 2, **x)])
    made, said = SaveGameManager().create_save_game("Two smiths lie there.")
    assert made, said
    for _ in range(2):  # played on, then loaded and played on again
        assert not send(3, "died") and send(1, "departed") and send(None, "died")
        assert (game.row()["count"], game.row()["tally"]) == (0, [entry("departed", 2, **x), entry("died", 3, **x)])
        assert game.xp.freeze(game.party).beaten == () and not send(1, "died") and not send(None, "departed")
        loaded, said = SaveGameManager().restore_save_game(SaveGameManager().list_save_games()[0]["save_folder"])
        assert loaded, said
    # A fight that names the group finds only the one who left; the beaten do not come back to it.
    monkeypatch.setattr(combat_builder, "load_json", lambda path: game.party)
    for slots, returns in ((1, [{"occupantId": game.oid, "outcome": "departed", "count": 1}]), (2, None)):
        fight = {"monsters": ["Smith"] * slots, "occupantIds": {"monster:%d" % n: game.oid for n in range(slots)}}
        rows = combat_builder.recorded_resolved_rows(fight, game.occupants.request(view=(game.place,)), "RO06")
        assert combat_builder.auto_return_entries(rows) == returns
    # One of the beaten is set free, comes back and fights: the first fight has paid for all but one, and that one is paid.
    assert send(2, "departed")
    game.engine('return occupant "%s" from departed "agreed to go";')
    assert game.row()["count"] == 3 and game.settle(1) == game.xp.INVALID and game.each() == [12, 12]


@SMITHS
def test_a_group_beaten_again_after_it_was_set_free_is_paid_once(group_game):
    """In an adventure nobody has written yet: only the one who was never beaten is still owed."""
    game = group_game
    game.engine('count occupant "%s" as 3;')
    assert game.fight(1, 2) == 2 * 25 // 2 and game.row()["count"] == 1
    # The third leaves, the beaten are let go, and all are back; then the three beaten are let go and are back.
    for number, (going, owed) in enumerate((((1, 2), 25 // 2), ((3,), 0)), 2):
        for count in going:
            freed = game.action(count, method=None)["parameters"]
            turn = "free:%d:%d" % (number, count)
            assert game.occupants.apply_dm_action("resolveOccupant", freed, turn, game.module, "RO06")["ok"]
        game.engine('return occupant "%s" from departed "agreed to go" by 3;')
        assert game.row()["count"] == 3 and game.fight(number, 3) == owed and game.row()["count"] == 0
    # Nobody of them came back: foes of the same kind who come to this place are others.
    assert game.fight(4, 2, bind=False) == 2 * 25 // 2


@SMITHS
def test_a_fight_older_than_the_count_of_a_group_takes_no_pay_from_the_next(group_game, tmp_path):
    import json

    game, folder = group_game, tmp_path / "modules" / "encounters"
    folder.mkdir()
    foe = {"type": "enemy", "name": "Smith_1", "monsterType": game.oid.rsplit("/", 1)[1], "status": "dead"}
    (folder / "encounter_RO06-E1.json").write_text(json.dumps({"encounterId": "RO06-E1", "creatures": [foe]}))
    assert "count" not in game.row() and game.fight(2, 2) == 2 * 25 // 2


@SMITHS
@pytest.mark.parametrize("count, left", [(1, [("defeated", 2)]), (2, [("defeated", 1)]), (None, [])])
def test_the_beaten_of_two_fights_are_taken_in_turn_and_once(group_game, count, left):
    """A retried turn finds the first of them gone and would name others: the record shows that it is done."""
    game = group_game
    game.engine('count occupant "%s" as 3;')
    game.engine('resolve occupant "%s" as defeated by 2 because "at the gate";')
    game.engine('resolve occupant "%s" as defeated;')
    row = dict(game.action(count, "died", None)["parameters"])
    for _ in range(2):
        assert game.occupants.apply_dm_action("resolveOccupant", row, "turn", game.module, "RO06")["ok"]
        assert [(e["outcome"], e["count"]) for e in game.row()["tally"]] == left + [("died", count or 3)]
        assert game.row()["count"] == 0
    # The same turn with a greater number is not what was done.
    assert not game.occupants.apply_dm_action("resolveOccupant", dict(row, count=4), "turn", game.module, "RO06")["ok"]


@SMITHS
def test_the_record_names_the_beaten_by_their_id_and_the_storyteller_is_told_so(group_game):
    """Seat 38: the record said "Malarok the Corruptor: 1 defeated", the storyteller had to guess the id, and the
    reviewer called the right one invented (#2577). Both read this one line."""
    from pathlib import Path

    game, here = group_game, []
    name = "%s [%s]: " % (game.row()["name"], game.oid)

    def record():
        read = game.occupants.location_record("RO06", game.module)["rosterRecord"]
        assert read == game.occupants.module_roster(game.module)["RO06"]["rosterRecord"]
        return read

    before = [line for line in record() if game.oid in line]
    game.engine('count occupant "%s" as 3;')
    for line, told in (('resolve occupant "%s" as defeated by 2 because "a fight";', "2 defeated (a fight); 1 still here"),
                       ('resolve occupant "%s" as defeated because "a fight";', "3 defeated (a fight)")):
        game.engine(line)
        here.append([line for line in record() if game.oid in line])
        assert before == [] and here[-1] == [name + told]
    # The id on the line is one that the engine takes; the dead keep it too, and killing them again changes nothing.
    ident = here[-1][0].partition("[")[2].partition("]")[0]
    kill = lambda turn, **more: game.occupants.apply_dm_action("resolveOccupant", dict(  # noqa: E731
        {"occupantId": ident, "outcome": "died", "reason": "stabbed"}, **more), turn, game.module, "RO06")["ok"]
    assert kill("one", count=1) and record() == [name + "2 defeated (a fight), 1 died (stabbed)"]
    assert kill("rest") and record() == [name + "3 died (stabbed)"]
    assert not kill("again") and record() == [name + "3 died (stabbed)"]

    for prompt in ("system_prompt.txt", "system_prompt_compressed.txt"):
        text = (Path(__file__).resolve().parents[1] / "prompts" / prompt).read_text(encoding="utf-8")
        assert text.count("A creature group's rosterRecord line shows its id. Members recorded defeated stay beaten: an act "
                          "that kills or frees them is a resolveOccupant on that id, with count when it is not all of them. "
                          "Members who fled, departed or surrendered may come back: if they come back to fight,") == 1
        assert "shows its id only when" not in text and "never resolveOccupant a group by that id" not in text


@CAMP
def test_what_the_record_already_holds_is_not_entered_again(group_game, tmp_path):
    """The two drafts of the lost turn: the solved ritual and Sir Garran's surrender, both entered once more (#2577)."""
    import json
    game = group_game
    origin, solve, yields, gorvek = _with_puzzles(game, tmp_path)
    clock = {"action": "updateTime", "parameters": {"timeEstimate": 5}}
    assert _tidied(game, solve["password"], yields) == [solve["password"], yields]  # the first time it counts
    plain = {"action": "resolveOccupant", "parameters": {"occupantId": gorvek, "outcome": "surrendered", "reason": "again"}}
    assert game.occupants.apply_dm_action("resolveOccupant", plain["parameters"], "dm:1", game.module, "TW05")["ok"]
    # The puzzle that hangs on him is still open: his row stays with it.
    assert _tidied(game, solve["password"], yields) == [solve["password"], yields]
    origin = game.xp.freeze(game.party)
    from dataclasses import replace
    origin = replace(origin, puzzles=tuple(replace(p, solved=p.puzzle_id == "password") for p in origin.puzzles))
    tidy = lambda *rows: _tidied(game, *rows, origin=origin)
    assert tidy(solve["password"], yields) == [] and tidy(yields, clock, solve["password"]) == [clock]
    assert tidy(plain, clock) == [clock]  # without a method the engine refused it after the text was shown
    assert tidy(solve["password"], solve["lock"]) == [solve["lock"]]
    # Anything else about him, or a claim the record does not hold, stands as written.
    back = {"action": "returnOccupant", "parameters": {"occupantId": gorvek, "outcome": "surrendered"}}
    other = json.loads(json.dumps(yields).replace("surrendered", "departed").replace("submission", "parley"))
    two = json.loads(json.dumps(yields).replace('"reason"', '"count": 2, "reason"'))
    for rows in ([back, yields], [two], [_parley(game.oid)], [{"action": "resolvePuzzle", "parameters": {}}]):
        assert tidy(*rows) == rows
    del other["parameters"]["resolutionMethod"]
    assert tidy(json.loads(json.dumps(yields).replace("surrendered", "departed").replace("submission", "parley"))) == [other]


@POST
def test_a_goodbye_to_someone_who_is_not_in_the_party_is_told_what_fits(group_game):
    """Merchant Kael was sent home with updatePartyNPCs and the game answered with the party's list (#2577); with these
    words 5 of 5 next drafts let Kael go (replay76)."""
    import main
    game = group_game
    elen, far = "occ:%s/RO01/ranger_elen" % game.module, "occ:%s/TW06/merchant_kael" % game.module
    ask = lambda oid: main._party_change_refusal([{"action": "updatePartyNPCs", "parameters": {
        "operation": "remove", "occupantId": oid, "lifecycleContext": {"reason": "carries word home"}}}], game.party, None, False)
    name = next(row["name"] for row in game.occupants.request(view=(game.place,))["live_state"]["occupants"] if row["id"] == elen)
    assert ask(elen) == (
        f"{name} is not in the party but one of the people here. Leave updatePartyNPCs out. If {name} goes away, use "
        "resolveOccupant with outcome departed, or moveOccupant to a known place.")
    for oid in (far, "occ:%s/RO01/nobody" % game.module):  # not here: the party's list, as before
        text = ask(oid)
        assert text.startswith("updatePartyNPCs remove for the companion: No companion in the party carries %s. " % oid)
        assert text.endswith(". Correct that action from the people listed, or drop it and narrate why it cannot happen.")
    assert game.occupants.apply_dm_action("resolveOccupant", {
        "occupantId": elen, "outcome": "departed", "reason": "goes home"}, "dm:1", game.module, "RO01")["ok"]
    assert ask(elen).startswith("updatePartyNPCs remove for the companion: No companion")


def test_a_listed_threat_is_never_a_bystander(group_game):
    game = group_game
    origin, act = game.xp.freeze(game.party), game.action(2)
    assert game.oid in origin.standing and origin.bystanders == ()
    assert _tidied(game, act) == [act] and game.xp.is_settlement(act, origin)
    # Made friendly for nothing, it still does not leave by a parley the check refuses.
    game.occupants.apply_dm_action("setOccupantAttitude", {"occupantId": game.oid, "attitude": "friendly"}, "dm:1", game.module, "RO06")
    assert game.row()["attitude"] == "friendly" and game.xp.freeze(game.party).bystanders == ()
    assert _tidied(game, act) == [act] and game.settle(2) == game.xp.INVALID and game.each() == [0, 0]


@pytest.mark.parametrize("group_game", [("The_Thornwood_Watch", "NC02")], indirect=True)
def test_a_rated_person_who_is_no_enemy_at_first_is_a_threat_and_no_bystander(group_game):
    """Sylara is indifferent and has a challenge rating: a parley with her pays, so it stays a settlement."""
    game = group_game
    sylara = "occ:%s/NC02/thorn_touched_dryad_sylara" % game.module
    origin, act = game.xp.freeze(game.party), _parley(sylara)
    assert sylara in origin.standing and sylara in dict(origin.eligible) and origin.bystanders == ()
    assert _tidied(game, act) == [act] and game.xp.is_settlement(act, origin) and game.xp.problem([act], origin) is None


def test_a_threat_that_leaves_beside_a_bystander_is_paid_alone(group_game):
    game = group_game
    guest = "occ:%s/RO01/ranger_marcus" % game.module
    assert game.occupants.apply_dm_action(
        "moveOccupant", {"occupantId": guest, "locationId": "RO06"}, "dm:1", game.module, "RO01")["ok"]
    origin = game.xp.freeze(game.party)
    assert origin.bystanders == (guest,)
    acts = _tidied(game, _parley(guest), game.action(2), origin=origin)
    assert game.xp.problem(acts, origin) is None
    assert [game.xp.is_settlement(act, origin) for act in acts] == [
        act["parameters"]["occupantId"] == game.oid for act in acts]


@POST
def test_a_guard_away_from_home_goes_along_by_the_id_that_a_reply_gets_wrong(group_game):
    """Seat 48, screen 065, with the engine itself: Bex of RO03 stands at RO01, and the reply says RO01/caravan_guard_bex."""
    import json
    import main

    game, occupants = group_game, group_game.occupants
    bex, wrong = ("occ:%s/%s/caravan_guard_bex" % (game.module, place) for place in ("RO03", "RO01"))
    act = lambda oid, to, ident: occupants.apply_dm_action(  # noqa: E731
        "moveOccupant", {"occupantId": oid, "locationId": to}, ident, game.module, "RO01")
    assert act(bex, "RO01", "dm:1")["ok"]
    refusal = act(wrong, "RO03", "dm:2")["correction"]
    assert "; the ids on record with that last part: %s. " % bex in refusal
    assert occupants.escort_problem({"occupantId": wrong, "locationId": "RO03"}, game.module, "RO01", "RO03")
    party = dict(game.party, worldConditions=dict(game.party["worldConditions"], currentLocationId="RO01"))
    for action, more in (("moveOccupant", {"locationId": "RO03"}), ("setOccupantAttitude", {"attitude": "friendly"}),
                         ("resolveOccupant", {"outcome": "departed", "reason": "home"})):
        draft = json.dumps({"narration": "Bex nods.", "actions": [{"action": action, "parameters": {"occupantId": wrong, **more}}]})
        text, written = main._people_by_record(draft, party)
        assert written == {bex: wrong} and text == draft.replace(wrong, bex)
        # A follow-up of the storyteller's own, which nobody reviews, is read alike.
        assert main._review_fresh_membership_candidate(draft, party, [], player_input="Come.")["candidate"] == text
    assert occupants.escort_problem({"occupantId": bex, "locationId": "RO03"}, game.module, "RO01", "RO03") is None
    assert act(bex, "RO03", "dm:3")["ok"]


@POST
def test_the_reviewer_sees_the_plain_departure_and_it_is_what_is_approved(group_game, monkeypatch):
    import json
    import main

    game, seen = group_game, []
    monkeypatch.setattr(main, "load_validation_prompt", lambda: "unused")
    monkeypatch.setattr(main, "validate_ai_response", lambda *a, **k: (seen.append(a[0]), (True, a[0]))[1])
    draft = json.dumps({"narration": "She goes.", "actions": [_parley("occ:%s/RO01/ranger_elen" % game.module)]})
    result = main._review_fresh_membership_candidate(draft, game.party, [], player_input="Farewell.")
    assert result["status"] == "accepted" and seen == [result["candidate"]] and "event_xp_approval" not in result
    assert "resolutionMethod" not in result["candidate"] and "departed" in result["candidate"]


def test_a_settlement_beside_an_action_that_must_wait_is_told_which_one(group_game):
    game = group_game
    origin, settle = game.xp.freeze(game.party), game.action(2)
    join = {"action": "updatePartyNPCs", "parameters": {"operation": "add", "npc": {"name": "Ranger Marcus"}}}
    move = {"action": "transitionLocation", "parameters": {"newLocation": "RO03"}}
    told = ("resolveOccupant cannot share a reply with: %s. Keep resolveOccupant as it is. Leave the other action and its "
            "result out of the narration, and let the player take it up next turn.")
    look = _check("skill:investigation")
    for actions, names in (([settle, join], "updatePartyNPCs"), ([settle, move, join], "updatePartyNPCs"),
                           ([look, settle, join, join], "updatePartyNPCs"), ([settle, look, move], "rollCheck"),
                           ([settle, look, move, join], "rollCheck, updatePartyNPCs")):
        text = game.xp.problem(actions, origin)
        assert text == told % names and game.xp.is_correction(text)
    # Where the settlement itself is wrong, or only stands on the wrong side of the move, or is a
    # stand-down, the words stay as they were.
    for actions in ([game.action(9), join], [move, settle], [stand_down(game.oid), join]):
        assert game.xp.problem(actions, origin) == game.xp.INVALID
    assert game.xp.is_correction(game.xp.STALE) and not game.xp.is_correction("Something else.")
    assert not game.xp.is_correction(None)


def _check(stat, name="Mara", **more):
    return {"action": "rollCheck", "parameters": {"characterName": name, "stat": stat, "dc": 12, "reason": "looking around", **more}}


@CAMP
def test_a_check_that_may_decide_is_asked_before_anybody_is_settled(group_game):
    """The old words kept the settlement and dropped the die that it hangs on: told so, the storyteller let the
    band go without a roll (#2577)."""
    game = group_game
    origin, ids = game.xp.freeze(game.party), camp(game)[0]
    band, peace = [_parley(oid) for oid in ids], [stand_down(oid) for oid in ids]
    move, look = {"action": "transitionLocation", "parameters": {"newLocation": "TW02"}}, _check("skill:investigation")
    rest = {"action": "updatePartyNPCs", "parameters": {"operation": "add", "npc": {"name": "Ranger Marcus"}}}
    one = "%s cannot share a reply with: rollCheck. Ask for the check, and leave %s and its result out until it is scored."
    both = ("%s and %s cannot share a reply with: rollCheck. Ask for the check, and leave both and their results out "
            "until it is scored.")
    away, stay = "resolveOccupant", "setOccupantAttitude"
    for roll in (_check("skill:persuasion"), _check("skill:investigation", hazardId="pit")):
        for acts, want in ((band, one % (away, away)), (peace, one % (stay, stay)), ([band[0], peace[1]], both % (away, stay)),
                           ([peace[0], *band[1:]], both % (stay, away))):
            # Wherever the check stands and whatever else is there, the die is what the reply is told about.
            for actions in ([*acts, roll], [roll, *acts], [*acts, roll, move], [*acts, look, roll], [rest, *acts, roll]):
                text = game.xp.problem(actions, origin)
                assert text == want and game.xp.is_correction(text)
    # A settlement that is wrong in itself is still told so first.
    assert game.xp.problem([band[0], band[0], _check("skill:persuasion")], origin) == game.xp.INVALID


@CAMP
def test_a_search_may_wait_beside_a_settlement_and_no_other_check_may(group_game, tmp_path):
    """Seat 41, calls 837 to 850: the reviewer asked for the band's departure and for an Investigation check in one reply,
    the engine refused exactly that, two turns were lost and the band was never recorded as gone (#2577)."""
    from core.nql import checks

    game = group_game
    origin, band = game.xp.freeze(game.party), [_parley(oid) for oid in camp(game)[0]]
    clock, coins = {"action": "updateTime", "parameters": {"timeEstimate": 10}}, {
        "action": "updateCharacterInfo", "parameters": {"characterName": "Mara", "changes": "Adds 5 silver."}}
    told = ("resolveOccupant cannot share a reply with: %s. Keep resolveOccupant as it is. Leave the other action and its "
            "result out of the narration, and let the player take it up next turn.")
    first = ("resolveOccupant cannot share a reply with: rollCheck. Ask for the check, and leave resolveOccupant and its "
             "result out until it is scored.")
    searches = {"skill:investigation", "skill:perception"}
    for stat in checks.STATS:
        want = None if stat in searches else first
        for roll in (_check(stat), _check(stat, roller="engine")):
            assert game.xp.problem([*band, clock, roll], origin) == want, stat
    assert game.xp.problem([*band, _check("Skill: Perception")], origin) is None  # the same name, in other letters (#2577)
    look = _check("skill:investigation")
    # Wherever the reply lists it, whoever is settled is settled first; what the settlement carries stays with it.
    for actions in ([*band, look], [look, *band], [band[0], look, *band[1:]], [clock, look, *band]):
        acts = _tidied(game, *actions, origin=origin)
        assert acts[:3] == band and look in acts[3:] and game.xp.problem(acts, origin) is None
    assert _tidied(game, *band, coins, look, origin=origin) == [*band, coins, look]
    assert game.xp.problem([*band, coins, look], origin) is None
    peace = [stand_down(oid) for oid in camp(game)[0]]
    assert game.xp.problem([*peace, look], origin) is None and _tidied(game, look, *peace, origin=origin) == [*peace, look]
    # A hazard's own check brings damage, an unreadable one says nothing, and a trip goes on without either.
    for roll in (_check("skill:investigation", hazardId="pit"), _check(["skill:investigation"]), _check("Investigation"),
                 _check(None), {"action": "rollCheck"}, {"action": "rollCheck", "parameters": []}):
        assert game.xp.problem([*band, roll], origin) == first
    decides = _check("skill:persuasion")
    assert _tidied(game, decides, band[0], origin=origin) == [decides, band[0]]
    move = {"action": "transitionLocation", "parameters": {"newLocation": "TW02"}}
    assert game.xp.problem([*band, look, move], origin) == told % "rollCheck"
    assert game.xp.problem([*band, look, {"action": "rest", "parameters": {}}], origin) == told % "rest"
    # The search does not make a wrong settlement right, and a solved puzzle still waits for every check.
    assert game.xp.problem([_parley(game.oid, "fled"), look], origin) == game.xp.INVALID
    origin, solve, yields, _ = _with_puzzles(game, tmp_path)
    assert game.xp.problem([solve["lock"], look], origin).startswith("resolvePuzzle cannot share a reply with: rollCheck. Ask")


def _with_puzzles(game, tmp_path):
    """Two puzzles at the camp: a password that ends Gorvek's part, and a lock nobody hangs on."""
    import json
    path = tmp_path / "modules" / game.module / "module_declaration.json"
    declared = json.loads(path.read_text(encoding="utf-8"))
    declared["puzzles"] = [
        {"id": "password", "locationId": "TW05", "label": "The password",
         "rewardOccupant": {"id": "bandit_captain_gorvek", "resolution": "terminal"}},
        {"id": "lock", "locationId": "TW05", "label": "The lock", "xpTier": "minor"}]
    path.write_text(json.dumps(declared), encoding="utf-8")
    gorvek = "occ:%s/TW05/bandit_captain_gorvek" % game.module
    solve = {name: {"action": "resolvePuzzle", "parameters": {"puzzleId": name}} for name in ("password", "lock")}
    yields = {"action": "resolveOccupant", "parameters": {
        "occupantId": gorvek, "outcome": "surrendered", "reason": "he yields", "resolutionMethod": "submission"}}
    return game.xp.freeze(game.party), solve, yields, gorvek


@CAMP
@pytest.mark.parametrize("step, params", [
    ("updateCharacterInfo", {"characterName": "Mara", "changes": "Remove 1 Amulet from inventory."}),
    ("updatePartyNPCs", {"operation": "add", "npc": {"name": "Ranger Marcus"}}),
    ("setOccupantAttitude", {"occupantId": None, "attitude": "friendly"})], ids=["amulet", "joining", "attitude"])
def test_a_solved_puzzle_beside_an_action_that_must_wait_is_told_which_one(group_game, tmp_path, step, params):
    """The right ID was once answered with "Use a listed local puzzle ID."; in replays the storyteller then changed it, or
    wrote the same steps again, until the turn was lost."""
    game = group_game
    origin, solve, yields, gorvek = _with_puzzles(game, tmp_path)
    other = {"action": step, "parameters": {key: gorvek if value is None else value for key, value in params.items()}}
    told = ("resolvePuzzle cannot share a reply with: %s. Leave out only %s and its result, and let the player take it up "
            "next turn. Keep every other action and the puzzle ID as they are.")
    more = ("resolvePuzzle cannot share a reply with: %s. Leave out only %s and their results, and let the player take them "
            "up next turn. Keep every other action and the puzzle ID as they are.")
    leave, rest = {"action": "transitionLocation", "parameters": {"newLocation": "TW04"}}, {"action": "rest", "parameters": {}}
    for right in ([solve["password"], yields], [yields, solve["password"]], [solve["lock"]]):
        assert game.xp.problem(right, origin) is None
        for actions in (right + [other], [other] + right, right + [other, other]):
            text = game.xp.problem(actions, origin)
            assert text == told % (step, step) and game.xp.is_correction(text)
        text = game.xp.problem([other] + right + [leave], origin)
        assert text == more % (step + ", transitionLocation", step + " and transitionLocation") and game.xp.is_correction(text)
        assert game.xp.problem([other] + right + [leave, rest], origin) == more % (
            step + ", transitionLocation, rest", step + ", transitionLocation and rest")


@CAMP
def test_a_puzzle_beside_a_check_waits_for_the_check(group_game, tmp_path):
    """The check may be what solves it, so the roll must never be the step that is dropped."""
    game = group_game
    origin, solve, yields, _ = _with_puzzles(game, tmp_path)
    roll = {"action": "rollCheck", "parameters": {"characterName": "Mara", "stat": "skill:arcana", "dc": 16}}
    sheet = {"action": "updateCharacterInfo", "parameters": {"characterName": "Mara", "changes": "Remove 1 Amulet."}}
    for actions in ([solve["password"], yields, roll], [roll, solve["lock"]], [sheet, solve["lock"], roll]):
        text = game.xp.problem(actions, origin)
        assert text == ("resolvePuzzle cannot share a reply with: rollCheck. Ask for the check, and leave the solve and its "
                        "result out of the narration until it is scored.") and game.xp.is_correction(text)


@CAMP
def test_every_other_refusal_of_a_puzzle_keeps_its_words(group_game, tmp_path):
    from dataclasses import replace
    game = group_game
    origin, solve, yields, gorvek = _with_puzzles(game, tmp_path)
    sheet = {"action": "updateCharacterInfo", "parameters": {"characterName": "Mara", "changes": "Remove 1 Amulet."}}
    wrong = {"action": "resolvePuzzle", "parameters": {"puzzleId": "pass_word"}}
    more = {"action": "resolvePuzzle", "parameters": {"puzzleId": "lock", "note": "x"}}
    # A wrong ID is told as such, alone and beside a step that must wait.
    for bad in ([wrong], [more], [solve["lock"], solve["lock"]], [solve["lock"], wrong], [{"action": "resolvePuzzle"}]):
        for actions in (bad, bad + [sheet], [sheet] + bad):
            assert game.xp.problem(actions, origin) == game.xp.PUZZLE_ID == "Use a listed local puzzle ID."
    for nowhere in (None, replace(origin, puzzles=())):
        for actions in ([solve["lock"]], [solve["lock"], sheet]):
            assert game.xp.problem(actions, nowhere) == game.xp.PUZZLE_ID
    # So is a guardian who does not end with it.
    joined = {"action": "resolveOccupant", "parameters": dict(yields["parameters"], outcome="defeated")}
    for actions in ([solve["password"], joined], [solve["password"], yields, yields]):
        assert game.xp.problem(actions, origin) == game.xp.PUZZLE_LINK == (
            "Settle the linked occupant before recording the solve.")
    # Said again after it was solved, it asks for nothing and stands in nobody's way.
    done = replace(origin, puzzles=tuple(replace(puzzle, solved=True) for puzzle in origin.puzzles))
    for actions in ([solve["lock"]], [solve["lock"], sheet]):
        assert game.xp.problem(actions, done) is None
    # A step that may stand beside a solve still may.
    plot = {"action": "updatePlot", "parameters": {"plotPointId": "PP001", "newStatus": "in progress", "plotImpact": "x"}}
    assert game.xp.problem([solve["password"], yields, plot], origin) is None
    # The words for resolveOccupant are untouched.
    assert game.xp._beside(["rest"]) == (
        "resolveOccupant cannot share a reply with: rest. Keep resolveOccupant as it is. Leave the other action and its "
        "result out of the narration, and let the player take it up next turn.")


@pytest.fixture
def bargain(group_game, monkeypatch):
    """Two bandits here, and a stand-in for the sheet updater: "5" gives the named one five silver,
    whether the change goes with the payment or follows it as any other."""
    import json
    import main
    from core.managers import effects_runtime
    from core.nql import experience

    game = group_game
    game.order, game.shown, game.fail = [], [], None

    def sheet(name):
        with open("characters/%s.json" % name.lower()) as stream:
            return json.load(stream)

    def prepare(name, changes, party, *, base_sheet=None, action_context, **kwargs):
        if game.fail:
            raise game.fail
        game.order.append(("worked out", action_context["current_index"], len(action_context["actions"])))
        before = base_sheet or sheet(name)
        after = dict(before, silver=before.get("silver", 0) + int(changes), experience_points=999)
        return {"kind": "updateCharacterInfo", "owner": name, "path": "characters/%s.json" % name.lower(),
                "before": before, "after": after}

    def update(name, changes, party, **kwargs):
        if game.fail:
            raise game.fail
        game.order.append(("followed", list(game.shown)))
        with open("characters/%s.json" % name.lower(), "r+") as stream:
            after = json.load(stream)
            after["silver"] = after.get("silver", 0) + int(changes)
            stream.seek(0), json.dump(after, stream), stream.truncate()
        return True

    award = experience.award
    monkeypatch.setattr(experience, "award", lambda *a, **k: (game.order.append("paid"), award(*a, **k))[1])
    monkeypatch.setattr(effects_runtime, "prepare_character_update", prepare)
    monkeypatch.setattr(effects_runtime, "update_character_with_effects", update)
    monkeypatch.setattr(main, "display_dm_narration", lambda text, *a, **k: game.shown.append(text))

    def give(name, silver):
        return {"action": "updateCharacterInfo", "parameters": {"characterName": name, "changes": str(silver)}}

    def play(*actions):
        origin, history = game.xp.freeze(game.party), [{"role": "user", "content": "Player: Then go."}]
        reply = json.dumps({"narration": "They go.", "actions": list(actions)})
        assert game.xp.problem(list(actions), origin) is None
        result = main.process_ai_response(
            reply, game.party, {}, history, player_input="Then go.",
            review_context={"candidate": reply, "event_xp_approval": game.xp.Approval(reply, origin)})
        return result, history

    def purses():
        return [(sheet(name)["experience_points"], sheet(name).get("silver", 0)) for name in ("Mara", "Hilda")]

    game.give, game.play, game.purses, game.sheet = give, play, purses, sheet
    return game


def test_what_changes_hands_in_a_bargain_is_written_with_its_payment(bargain, tmp_path):
    import json

    game = bargain
    (tmp_path / "characters" / "oskar.json").write_text(json.dumps({"name": "Oskar", "level": 1, "hitPoints": 4}))
    result, history = game.play(game.action(2), game.give("Mara", 5), game.give("Oskar", -3), game.give("Mara", 2),
                                {"action": "updateTime", "parameters": {"timeEstimate": 1}})
    oskar = game.sheet("Oskar")  # outside the party: no share of the experience
    assert oskar["armorClass"] == 10  # and the sheet was looked at again, as after any change
    assert game.purses() == [(25, 7), (25, 0)] and (oskar["silver"], oskar.get("experience_points", 0)) == (-3, 0)
    assert game.row()["count"] == 0 and game.shown == ["They go."]
    # Each is worked out once, before anything is paid.
    assert game.order == [("worked out", 1, 5), ("worked out", 2, 5), ("worked out", 3, 5), "paid", "paid"]
    assert len(json.loads(result["content"])["actions"]) == 5


@pytest.mark.parametrize("group_game", ["The_Thornwood_Watch", ("My_Own_Module", "RO06", ("Smith", 3, 5))], indirect=True)
def test_who_leaves_is_paid_once_before_the_search_is_rolled(bargain):
    """The die comes a line later: a save, a load and a failed roll in between change nothing for those who left."""
    from core.managers import checks_runtime, checks_state
    from updates.save_game_manager import SaveGameManager

    game, look, saves = bargain, _check("skill:investigation", dc=30), SaveGameManager()
    everyone = game.row()["range"]["min"]
    result, _ = game.play(game.action(everyone), look)
    paid = game.each()
    assert paid == [everyone * 25 // 2] * 2 and game.row()["count"] == 0 and game.shown == ["They go."]
    waits = lambda: [(row["stat"], row["dc"]) for row in checks_state.pending_checks()]
    assert waits() == [("skill:investigation", 30)] and "rollCheck" in result["content"]
    made, said = saves.create_save_game("The band is gone, the die lies on the table.")
    assert made, said
    for _ in range(2):  # rolled, then loaded and rolled again
        checks_runtime.settle_pending_rolls("roll", [])
        assert waits() == [] and "fails" in checks_runtime.check_results_note()
        assert game.each() == paid and game.row()["count"] == 0
        loaded, said = saves.restore_save_game(saves.list_save_games()[0]["save_folder"])
        assert loaded, said
        assert waits() == [("skill:investigation", 30)] and game.each() == paid and game.row()["count"] == 0


@pytest.mark.parametrize("plan_ok", [True, False])
def test_what_changes_hands_is_written_before_the_party_leaves(bargain, monkeypatch, plan_ok):
    import json
    from types import SimpleNamespace
    import main

    game, seen = bargain, []
    settle, coins = game.action(2), game.give("Mara", 5)
    move, clock = {"action": "transitionLocation", "parameters": {"newLocation": "RO03"}}, {"action": "updateTime", "parameters": {"timeEstimate": 8}}
    reply = json.dumps({"narration": "They agree and go.", "actions": [settle, coins, move, clock]})

    def travel(action, *args, transition_deferred_actions=None, **kwargs):
        seen.append((action["action"], game.purses(), [a["action"] for a in transition_deferred_actions]))
        return {"status": "error", "success": False, "response_data": {
            "retryable": True, "error_code": "transition_plan_stale", "error_message": "changed"}}

    monkeypatch.setattr(main.action_handler, "verify_approved_transition_plan", lambda *a, **k: (plan_ok, None if plan_ok else "changed"))
    monkeypatch.setattr(main.action_handler, "plan_after_settlement", lambda plan: plan)
    monkeypatch.setattr(main.action_handler, "process_action", travel)
    history = [{"role": "user", "content": "Player: Then go."}]
    result = main.process_ai_response(
        reply, game.party, {}, history, player_input="Then go.", approved_transition_plan=SimpleNamespace(travel_minutes=8),
        review_context={"candidate": reply, "player_line": "Then go.", "event_xp_approval": game.xp.Approval(reply, game.xp.freeze(game.party))})
    again = result["review_context"]["candidate"]
    if not plan_ok:
        assert seen == [] and game.purses() == [(0, 0), (0, 0)] and again == reply and game.shown == []
        return
    assert seen == [("transitionLocation", [(25, 5), (25, 0)], ["updateTime"])] and game.shown == ["They agree and go."]
    # The move alone goes back to review, and the story keeps what was paid and handed over.
    assert [a["action"] for a in json.loads(again)["actions"]] == ["transitionLocation", "updateTime"]
    assert json.loads(history[-1]["content"])["actions"] == [settle, coins]


@pytest.mark.parametrize("beside", ["nothing", "a peace", "a check with damage"])
def test_an_accepted_trip_is_carried_on_only_when_nothing_was_settled_before_it(bargain, monkeypatch, beside):
    """The place where the whole trip takes over: its plan, its time and its places are what is carried out."""
    import json
    from types import SimpleNamespace
    import main
    from core.managers import check_damage

    game, seen = bargain, []
    short, whole = SimpleNamespace(travel_minutes=8), SimpleNamespace(travel_minutes=75)
    move = {"action": "transitionLocation", "parameters": {"newLocation": "RO03", "toward": "TW01"}}
    clock = {"action": "updateTime", "parameters": {"timeEstimate": 8}}
    far = dict(move, parameters={"newLocation": "TW01"})
    actions = [move, clock] if beside != "a peace" else [game.action(2), move, clock]
    reply = json.dumps({"narration": "They go.", "actions": actions})

    def travel(action, *args, approved_transition_plan=None, transition_deferred_actions=None, **kwargs):
        seen.append((action, approved_transition_plan, transition_deferred_actions))
        return {"status": "error", "success": False, "response_data": {
            "retryable": True, "error_code": "transition_plan_stale", "error_message": "changed"}}

    monkeypatch.setattr(main.action_handler, "verify_approved_transition_plan", lambda *a, **k: (True, None))
    monkeypatch.setattr(main.action_handler, "plan_after_settlement", lambda plan: plan)
    monkeypatch.setattr(main.action_handler, "process_action", travel)
    monkeypatch.setattr(main.action_handler, "carry_on_past_known_stop",
                        lambda plan, rows, party: (whole, [far if row == move else row for row in rows]))
    if beside == "a check with damage":
        packet = {"rows": [{"checkId": "check-1"}], "T067": True, "T065": True}
        monkeypatch.setattr(check_damage, "live_packet", lambda: packet)
    main.process_ai_response(
        reply, game.party, {}, [{"role": "user", "content": "Player: Then go."}], player_input="Then go.",
        approved_transition_plan=short,
        review_context={"candidate": reply, "player_line": "Then go.", "event_xp_approval": game.xp.Approval(reply, game.xp.freeze(game.party))})
    timed = {"action": "updateTime", "parameters": {"timeEstimate": 75}}
    assert seen == [(far, whole, [timed]) if beside == "nothing" else (move, short, [clock])]


@pytest.mark.parametrize("beside,counted", [("nothing", 0), ("a peace", 1), ("a check with damage", 1)])
def test_an_offer_shown_before_the_move_stays_counted(bargain, monkeypatch, beside, counted):
    """#2577: the travel text hides the reply's words, but not those that were shown before the party left."""
    import json
    from types import SimpleNamespace
    import main
    from core.managers import check_damage, checks_runtime, checks_state
    from utils.capture import live_provider_call

    game = bargain
    move = {"action": "transitionLocation", "parameters": {"newLocation": "RO03"}}
    reply = json.dumps({"narration": "Do you want to advance now?", "actions": [game.action(2), move] if beside == "a peace" else [move]})

    def travel(*args, **kwargs):
        trip = dict(operation_id="t1", narration=dict(status="retained", text="You arrive.", message_id="m1"))
        assert main._publish_transition_narration(trip, None, True, None)
        return {"status": "error", "success": False, "response_data": {
            "retryable": True, "error_code": "transition_plan_stale", "error_message": "changed"}}

    shown = []
    monkeypatch.setattr(main, "display_dm_narration", lambda text, *a, **k: shown.append(text))
    monkeypatch.setattr(live_provider_call, "_check_live_authority", lambda *a: None)
    monkeypatch.setattr(main.action_handler, "_write_location_transition_checkpoint", lambda checkpoint: None)
    monkeypatch.setattr(main.action_handler, "verify_approved_transition_plan", lambda *a, **k: (True, None))
    monkeypatch.setattr(main.action_handler, "plan_after_settlement", lambda plan: plan)
    monkeypatch.setattr(main.action_handler, "carry_on_past_known_stop", lambda plan, rows, party: (plan, rows))
    monkeypatch.setattr(main.action_handler, "process_action", travel)
    if beside == "a check with damage":
        monkeypatch.setattr(check_damage, "live_packet", lambda: {"rows": [{"checkId": "check-1"}], "T067": True, "T065": True})
    monkeypatch.setattr(checks_runtime, "LAST_LEVELUP_OFFER", None)
    monkeypatch.setattr(checks_runtime, "_levelup_player", lambda party: dict(name="Mara", level=1, levelUpsPending=1, hitPoints=9))
    assert "ADVANCEMENT" in checks_runtime.levelup_offer_note(game.party, 5, quiet=True)
    main.process_ai_response(
        reply, game.party, {}, [{"role": "user", "content": "Player: Then go."}], player_input="Then go.",
        approved_transition_plan=SimpleNamespace(travel_minutes=8),
        review_context={"candidate": reply, "player_line": "Then go.", "event_xp_approval": game.xp.Approval(reply, game.xp.freeze(game.party))})
    assert shown == ["Do you want to advance now?"][:counted] + ["You arrive."]
    assert checks_state.levelup_offer()["issues"] == counted
    assert bool(checks_runtime.levelup_offer_note(game.party, 6, quiet=True)) is not bool(counted)


@pytest.mark.parametrize("plan_ok", [True, False])
def test_damage_from_a_check_is_told_before_the_party_leaves(bargain, monkeypatch, plan_ok):
    """The travel texts know nothing of it, and the hero lost hit points without a word (#2577)."""
    import json
    from types import SimpleNamespace
    import main
    from core.managers import check_damage, checks_state

    game, asked, told = bargain, [], []
    move, clock = {"action": "transitionLocation", "parameters": {"newLocation": "RO03"}}, {"action": "updateTime", "parameters": {"timeEstimate": 8}}
    reply = json.dumps({"narration": "The ice strikes your shoulder. You go on.", "actions": [move, clock]})
    packet = {"rows": [{"checkId": "check-1"}], "T067": True, "T065": True}

    def travel(action, *args, action_context=None, **kwargs):
        asked.append((game.shown[:], told[:], action_context["player_line"]))
        return {"status": "error", "success": False, "response_data": {
            "retryable": True, "error_code": "transition_plan_stale", "error_message": "changed"}}

    monkeypatch.setattr(check_damage, "live_packet", lambda: packet)
    monkeypatch.setattr(checks_state, "acknowledge_damage_ids", told.extend)
    monkeypatch.setattr(main.action_handler, "verify_approved_transition_plan", lambda *a, **k: (plan_ok, None if plan_ok else "changed"))
    monkeypatch.setattr(main.action_handler, "carry_on_past_known_stop", Mock(side_effect=AssertionError("the words may tell of this stop")))
    monkeypatch.setattr(main.action_handler, "process_action", travel)
    history, context = [{"role": "user", "content": "Player: Out!"}], {"candidate": reply, "player_line": "Out!"}
    play = lambda: main.process_ai_response(reply, game.party, {}, history, player_input="Out!", review_context=context,
                                            approved_transition_plan=SimpleNamespace(travel_minutes=8))
    assert check_damage.untold() and play()["status"] == "transition_plan_stale"
    if not plan_ok:
        assert asked == [] and game.shown == [] and told == [] and len(history) == 1 and check_damage.untold()
        return
    words = "The ice strikes your shoulder. You go on."
    assert asked == [([words], ["check-1"], None)]
    assert [json.loads(row["content"]) for row in history[1:]] == [{"narration": words, "actions": []}]
    # The move goes back to review as a plain one: what was told is not told twice.
    assert not check_damage.untold()
    monkeypatch.setattr(main.action_handler, "carry_on_past_known_stop", lambda plan, rows, party: (plan, rows))
    play()
    assert game.shown == [words] and told == ["check-1"] and len(history) == 2


@pytest.mark.parametrize("unread", [True, False])
@pytest.mark.parametrize("ends", ["fails", "is stale"])
def test_words_of_a_move_that_nobody_reviewed_are_not_kept(bargain, monkeypatch, unread, ends):
    """The reviewer read one line in their place, so a move that fails leaves its actions alone in the story.
    A draft that goes back to review keeps its words, and the next pass knows again whether they were read."""
    import json
    from types import SimpleNamespace
    import main

    game, told = bargain, []
    move, clock = {"action": "transitionLocation", "parameters": {"newLocation": "RO03"}}, {"action": "updateTime", "parameters": {"timeEstimate": 8}}
    reply = json.dumps({"narration": "They go and find the mill burnt.", "actions": [move, clock]})
    stale = {"retryable": True, "error_code": "transition_plan_stale", "error_message": "changed"}

    def travel(action, party, place, history, *args, action_context=None, **kwargs):
        told.append((action_context["departure_narration"], json.loads(history[-1]["content"])["narration"]))
        return {"status": "error", "success": False, "response_data": stale if ends == "is stale" else {}}

    monkeypatch.setattr(main.action_handler, "carry_on_past_known_stop", lambda plan, rows, party: (plan, rows))
    monkeypatch.setattr(main.action_handler, "process_action", travel)
    history = [{"role": "user", "content": "Player: To the mill."}]
    context = {"candidate": reply, "player_line": "To the mill.", "player_input": "To the mill.", "words_unread": unread,
               "accepted_history": list(history), "party_snapshot": game.party, "npc_voice_batch": None,
               "review_feedback": None, "campaign_end": False, "player_turn": True}
    result = main.process_ai_response(reply, game.party, {}, history, player_input="To the mill.", review_context=context,
                                      approved_transition_plan=SimpleNamespace(travel_minutes=8))
    words = "" if unread else "They go and find the mill burnt."
    assert told == [(words, words)] and game.shown == []
    if ends == "fails":
        kept = [json.loads(row["content"]) for row in history if row["role"] == "assistant"]
        assert kept == [{"narration": words, "actions": [move, clock]}] and history[-1]["role"] == "system"
        return
    assert len(history) == 1 and result["review_context"]["candidate"] == reply
    with monkeypatch.context() as refused:
        refused.setattr(game.xp, "problem", lambda *a: "Not now.")
        back = main.process_ai_response(reply, game.party, {}, history, player_input="To the mill.", review_context=context,
                                        approved_transition_plan=SimpleNamespace(travel_minutes=8))
    assert (back["status"], back["error"], back["candidate"]) == ("invalid_transition_actions", "Not now.", reply)
    passed = []

    def review(candidate, **kwargs):
        assert candidate == reply
        return {"status": "accepted", "candidate": reply, "review_feedback": None, "player_turn": True,
                "approved_transition_plan": None, "words_unread": unread}

    monkeypatch.setattr(main, "_review_dm_candidate", review)
    monkeypatch.setattr(main, "load_validation_prompt", lambda: "V")
    monkeypatch.setattr(main, "prepare_conversation_for_ai_request", lambda rows: {
        "party_tracker_data": game.party, "module_snapshot": None, "installed_module_references": ""})
    monkeypatch.setattr(main, "get_location_data_from_party_tracker", lambda party: {})
    monkeypatch.setattr(main, "process_ai_response", lambda *a, review_context=None, **k: (
        passed.append(review_context["words_unread"]), {"status": "continue"})[1])
    main.resolve_retryable_ai_result(result, game.party, {}, history, player_input="To the mill.")
    assert passed == [unread]


def test_what_changes_hands_goes_behind_the_settlement_wherever_it_is_listed(bargain):
    import json
    import main

    game = bargain
    settle, coins, more = game.action(2), game.give("Mara", 5), game.give("Hilda", 1)
    clock = {"action": "updateTime", "parameters": {"timeEstimate": 5}}
    move = {"action": "transitionLocation", "parameters": {"newLocation": "RO03"}}
    quest = {"action": "updatePlot", "parameters": {"plotPointId": "PP001", "newStatus": "in progress", "plotImpact": "Peace."}}
    early = {"action": "updatePlot", "parameters": dict(quest["parameters"], plotPointId="PP005", newStatus="completed")}
    take = {"action": "acquireItem", "parameters": {"characterName": "Mara", "itemName": "Rope", "quantity": 1}}
    origin = game.xp.freeze(game.party)

    def review(*actions, event_origin=origin):
        ok, normal = main._normalize_dm_candidate(
            json.dumps({"narration": "They go.", "actions": actions}), game.party, event_origin=event_origin)
        assert ok
        return json.loads(normal["candidate"])["actions"]

    assert review(coins, settle) == [settle, coins] == review(coins, settle, event_origin=None)
    assert review(coins, settle, clock, more) == [settle, coins, more, clock]
    assert review(settle, quest, clock, coins) == [settle, coins, quest, clock]
    assert review(coins, settle, move, clock) == [settle, coins, move, clock]
    # Not past something the change may build on, nor where the reply would be sent back in that order too.
    for actions in ([settle, take, coins], [take, settle, coins], [early, settle, coins], [clock, settle, coins, move]):
        assert review(*actions) == actions
    # With nothing to carry, the order of the reply is its own.
    assert review(clock, settle) == [clock, settle]
    result, _ = game.play(*review(quest, coins, settle))
    assert game.purses() == [(25, 5), (25, 0)] and game.row()["count"] == 0


@pytest.mark.parametrize("group_game", [("My_Own_Module", "TW05")], indirect=True)
def test_every_stand_down_is_kept_and_coins_beside_it_follow(bargain):
    import json

    game = bargain
    ids, _ = camp(game)
    result, _ = game.play(stand_down(ids[0]), stand_down(ids[1]), game.give("Hilda", 5))
    assert game.purses() == [(125, 0), (125, 5)] and game.shown == ["They go."]
    assert [attitude for attitude, _ in camp(game)[1]] == ["indifferent", "indifferent", "hostile"]
    # Already paid once: the coins still change hands, for no experience.
    game.occupants.request('set occupant "%s" attitude hostile;' % ids[0], "again", view=(game.place,))
    game.play(stand_down(ids[0]), game.give("Mara", 1))
    assert game.purses() == [(125, 1), (125, 5)]


@pytest.mark.parametrize("group_game", [("My_Own_Module", "TW05")], indirect=True)
@pytest.mark.parametrize("cause", ["no answer", "provider"])
def test_a_heal_that_cannot_be_made_costs_the_heal_and_never_the_peace(bargain, cause):
    import json
    import main
    from core.managers.effects_runtime import CharacterProposalDropped

    game = bargain
    ids, _ = camp(game)
    game.fail = {"no answer": CharacterProposalDropped("Mara"), "provider": RuntimeError("down")}[cause]
    other = {"action": "setOccupantAttitude", "parameters": {"occupantId": ids[2], "attitude": "friendly"}}
    quest = {"action": "updatePlot", "parameters": {"plotPointId": "PP002", "newStatus": "in progress", "plotImpact": "Peace."}}
    origin, heal = game.xp.freeze(game.party), game.give("Mara", 1)

    def review(*actions):
        ok, normal = main._normalize_dm_candidate(
            json.dumps({"narration": "Peace.", "actions": actions}), game.party, event_origin=origin)
        assert ok
        return json.loads(normal["candidate"])["actions"]

    # A heal that fails ends the reply, so it is not taken past the quest either.
    assert review(stand_down(ids[0]), quest, heal) == [stand_down(ids[0]), quest, heal]
    reply = review(heal, other, stand_down(ids[0]), stand_down(ids[1]))
    assert reply == [stand_down(ids[0]), stand_down(ids[1]), other, heal]
    assert game.xp.carried(reply, origin) == [other]
    game.play(*reply)
    assert [attitude for attitude, _ in camp(game)[1]] == ["indifferent", "indifferent", "friendly"]
    assert game.purses() == [(225, 0), (225, 0)] and game.shown == ["They go."]


@pytest.mark.parametrize("cause", ["refused", "after a fight", "no answer", "provider"])
def test_a_change_that_cannot_be_made_leaves_the_bargain_unmade(bargain, tmp_path, cause):
    import json
    from core.managers.effects_runtime import CharacterProposalDropped
    from updates.update_character_info import EngineRefusedChange, PostCombatReplayRefused

    game = bargain
    game.fail = {"refused": EngineRefusedChange("Mara has only 3 silver"), "no answer": CharacterProposalDropped("Mara"),
                 "after a fight": PostCombatReplayRefused("currency after the fight needs the player's next action"),
                 "provider": RuntimeError("down")}[cause]
    files = ["live_state.json", "characters/mara.json", "characters/hilda.json"]
    before = [(tmp_path / name).read_bytes() for name in files]
    result, history = game.play(game.action(2), game.give("Mara", -5))
    assert [(tmp_path / name).read_bytes() for name in files] == before and game.shown == []
    assert json.loads((tmp_path / "modules" / "event_xp.json").read_text())["subjects"] == {}
    if cause in ("refused", "after a fight"):  # back to the storyteller, with the reason of the rules
        assert result["status"] == "invalid_transition_actions" and result["error"] == str(game.fail.reason)
        assert json.loads(result["candidate"])["actions"] == [game.action(2), game.give("Mara", -5)]
    else:
        assert result["status"] == "error" and json.loads(history[-2]["content"]) == {"narration": "", "actions": []}


def test_a_sheet_that_changed_meanwhile_stops_the_bargain(bargain, monkeypatch, tmp_path):
    import json
    from core.ai import action_handler

    game, prepare = bargain, action_handler.prepare_carried_changes

    def meanwhile(*args, **kwargs):
        prepared = prepare(*args, **kwargs)
        (tmp_path / "characters" / "mara.json").write_text(json.dumps(dict(game.sheet("Mara"), silver=1)))
        return prepared

    monkeypatch.setattr(action_handler, "prepare_carried_changes", meanwhile)
    result, _ = game.play(game.action(2), game.give("Mara", 5))
    assert result["status"] == "invalid_transition_actions" and result["error"] == game.xp.STALE
    assert game.purses() == [(0, 1), (0, 0)] and "count" not in game.row()
    # Nor is a settlement made without the changes it carries.
    with pytest.raises(game.xp.SettlementChanged):
        commit_all(game, [game.action(2), game.give("Mara", 5)])
    assert game.purses() == [(0, 1), (0, 0)] and "count" not in game.row()


@pytest.mark.parametrize("files", range(5))
def test_a_bargain_stopped_halfway_is_made_once(bargain, monkeypatch, files):
    game, written = bargain, []
    apply = game.xp._EventTransactions._apply_snapshot

    class Stop(BaseException):
        """The process ends here."""

    def counted(self, path, snapshot):
        if len(written) == files:
            raise Stop
        apply(self, path, snapshot)
        written.append(path)

    with monkeypatch.context() as patch:
        patch.setattr(game.xp._EventTransactions, "_apply_snapshot", counted)
        patch.setattr(game.xp._EventTransactions, "_boundary", lambda self, name, *a: name == "after_participant_write"
                      and len(written) == files == 4 and (_ for _ in ()).throw(Stop()))
        with pytest.raises(Stop):
            game.play(game.action(2), game.give("Mara", 5))
    game.xp.recover_at_start()
    if files < 4:  # as if the reply had never been made
        assert game.purses() == [(0, 0), (0, 0)] and "count" not in game.row()
        assert game.xp.freeze(game.party).context() is not None
        game.play(game.action(2), game.give("Mara", 5))
    assert game.purses() == [(25, 5), (25, 0)] and game.row()["count"] == 0
    assert game.xp.problem([game.action(2)], game.xp.freeze(game.party)) == game.xp.INVALID


@pytest.mark.parametrize("group_game", [("My_Own_Module", "TW05")], indirect=True)
@pytest.mark.parametrize("files", range(4))
@pytest.mark.parametrize("stays", [True, False])
def test_an_unrated_peace_with_something_beside_it_is_made_once(bargain, stat_block_route, monkeypatch, stays, files):
    """No stat block could be made. A group that stays is owed its pay, in one write with the other
    group's change of heart; one that leaves hands over its coins for nothing."""
    import json

    game, route, written = bargain, stat_block_route, []
    monkeypatch.setattr(route.live, "_active_scope", route.live.LiveTurnScope())
    route.silent = True
    ids, before = camp(game)
    if stays:
        reply = [stand_down(ids[1]), {"action": "setOccupantAttitude", "parameters": {
            "occupantId": ids[2], "attitude": "indifferent"}}]
        after, purse, record = ["hostile", "indifferent", "indifferent"], 0, {"version": 1, "subjects": {}, "owed": [ids[1]]}
    else:
        reply = [{"action": "resolveOccupant", "parameters": {
            "occupantId": ids[1], "outcome": "departed", "reason": "paid to go", "count": 2, "resolutionMethod": "parley"}},
            game.give("Mara", 5)]
        after, purse, record = ["hostile", "hostile", "hostile"], 5, {"version": 1, "subjects": {}}
    apply = game.xp._EventTransactions._apply_snapshot

    class Stop(BaseException):
        """The process ends here."""

    def counted(self, path, snapshot):
        if len(written) == files:
            raise Stop
        apply(self, path, snapshot)
        written.append(path)

    def state():
        with open("modules/event_xp.json", encoding="utf-8") as stream:
            ledger = json.load(stream)
        ledger.pop("quests", None)
        return [attitude for attitude, _ in camp(game)[1]], camp(game)[1][1][1], game.purses(), ledger

    stopped = False
    with monkeypatch.context() as patch:
        patch.setattr(game.xp._EventTransactions, "_apply_snapshot", counted)
        try:
            game.play(*reply)
        except Stop:
            stopped = True
    game.xp.recover_at_start()
    assert stopped is (files < 2)  # two files each: the record or the sheet, and the world
    if stopped:  # as if the reply had never been made
        assert camp(game)[1] == before and game.purses() == [(0, 0), (0, 0)]
        game.play(*reply)
    assert state() == (after, 2 if stays else 0, [(0, purse), (0, 0)], record)
    if stays:  # still owed: paid once when they settle again
        route.silent = False
        game.play(stand_down(ids[1], "friendly"))
        assert game.purses() == [(450, 0), (450, 0)]
        assert ids[1] not in dict(game.xp.freeze(game.party).eligible)


def test_a_stopped_bargain_is_not_taken_back_over_a_later_change(bargain, monkeypatch, tmp_path):
    import json

    game = bargain
    apply = game.xp._EventTransactions._apply_snapshot

    class Stop(BaseException):
        """The process ends here."""

    def sheets_only(self, path, snapshot):
        if path.endswith("live_state.json"):
            raise Stop
        apply(self, path, snapshot)

    with monkeypatch.context() as patch:
        patch.setattr(game.xp._EventTransactions, "_apply_snapshot", sheets_only)
        with pytest.raises(Stop):
            game.play(game.action(2), game.give("Mara", 5))
    (tmp_path / "characters" / "mara.json").write_text(json.dumps(dict(game.sheet("Mara"), silver=9)))
    game.xp.recover_at_start()
    assert game.purses() == [(25, 9), (25, 0)] and "count" not in game.row()
    # They may still leave, and nobody is paid for them again.
    game.play(game.action(2))
    assert game.purses() == [(25, 9), (25, 0)] and game.row()["count"] == 0


def test_the_travel_correction_keeps_the_settlement_that_opens_the_reply(group_game, monkeypatch):
    import json
    import main
    from utils.location_path_finder import LocationGraph
    from utils.module_path_manager import ModulePathManager

    game, asked = group_game, []
    graph = LocationGraph()
    graph.load_module_data()
    game.party["worldConditions"]["currentArea"] = "Ranger Outpost"
    move = {"action": "transitionLocation", "parameters": {"newLocation": "RO03"}}
    hand = {"action": "transferItem", "parameters": {"fromCharacter": "Mara", "toCharacter": "Hilda", "itemName": "Rope"}}
    words = "and return only %stransitionLocation plus travel-owned updateTime/updatePlot bookkeeping"

    monkeypatch.setattr(main, "location_graph", graph)
    monkeypatch.setattr(main, "validate_ai_response", lambda *args, **kwargs: (True, args[0]))
    for lead, listed in (([game.action(2)], "the resolveOccupant actions already listed first, then "),
                         ([stand_down(game.oid)], "")):
        asked.clear()

        def write(history, **kwargs):
            asked.append(str(history[-1]))
            return json.dumps({"narration": "They go.", "actions": [*lead, move] + [hand] * (len(asked) == 1)})

        monkeypatch.setattr(main, "_get_live_ai_response", write)
        main._review_dm_candidate(
            None, accepted_history=[], player_input="Then go.", party=game.party, validation_prompt="unused",
            npc_voice_batch=None, invocation_claim=None, live_turn_scope=None,
            path_manager=ModulePathManager(game.module), location_graph=graph, campaign_end=False)
        assert words % listed in asked[1] and "cannot execute after arrival: transferItem." in asked[1]


def test_only_leading_settlements_may_share_a_reply_with_the_move(group_game):
    game = group_game
    origin, settle = game.xp.freeze(game.party), game.action(2)
    move, clock = {"action": "transitionLocation", "parameters": {"newLocation": "RO03"}}, {"action": "updateTime", "parameters": {"timeEstimate": 8}}
    assert game.xp.problem([settle, move, clock], origin) is None
    for actions in ([move, settle], [settle, clock, move], [settle, move, move], [clock, settle, move],
                    [game.action(5), move], [settle, settle, move]):
        assert game.xp.problem(actions, origin) == game.xp.INVALID
    sheet = {"action": "updateCharacterInfo", "parameters": {"characterName": "Mara", "changes": "Mara has a scratch."}}
    assert game.xp.problem([settle, move, sheet], origin) is None
    # What changes hands in the bargain goes with it, before the move, and nothing may come between.
    assert game.xp.problem([settle, sheet, sheet, move, clock], origin) is None
    assert game.xp.settled_before_travel([settle, sheet, sheet, move, clock], origin) == 3
    assert game.xp.carried([settle, sheet, clock, sheet], origin) == [sheet]
    nameless = {"action": "updateCharacterInfo", "parameters": {"characterName": " ", "changes": "A scratch."}}
    empty = {"action": "updateCharacterInfo", "parameters": {"characterName": "Mara", "changes": ""}}
    for actions in ([sheet, settle], [settle, clock, sheet], [settle, nameless], [settle, empty], [sheet]):
        assert game.xp.carried(actions, origin) == []
    for actions in ([settle, clock, sheet], [settle, nameless], [settle, empty]):
        assert "updateCharacterInfo" in game.xp.problem(actions, origin)
    for actions in ([sheet, settle, move], [settle, sheet, settle, move], [settle, clock, sheet, move]):
        assert game.xp.settled_before_travel(actions, origin) == 0
    # Leaving with no method is recorded where they stood, before the move. It pays nothing then.
    assert game.xp.settled_before_travel([game.action(2, method=None), move], origin) == 1


@pytest.mark.parametrize("plan_ok", [True, False])
def test_settlement_is_paid_and_shown_before_the_move(group_game, monkeypatch, plan_ok, player_lines):
    import json
    from types import SimpleNamespace
    import main

    game, seen = group_game, []
    settle = game.action(2)
    move, clock = {"action": "transitionLocation", "parameters": {"newLocation": "RO03"}}, {"action": "updateTime", "parameters": {"timeEstimate": 8}}
    reply = json.dumps({"narration": "They agree and go.", "actions": [settle, move, clock]})

    def travel(action, *args, transition_deferred_actions=None, action_context=None, **kwargs):
        assert action_context["player_line"] is None  # the shown words answered it
        seen.append((action["action"], game.each(), [a["action"] for a in transition_deferred_actions]))
        return {"status": "error", "success": False, "response_data": {
            "retryable": True, "error_code": "transition_plan_stale", "error_message": "changed"}}

    monkeypatch.setattr(main.action_handler, "verify_approved_transition_plan", lambda *a, **k: (plan_ok, None if plan_ok else "changed"))
    monkeypatch.setattr(main.action_handler, "plan_after_settlement", lambda plan: plan)
    monkeypatch.setattr(main.action_handler, "process_action", travel)
    monkeypatch.setattr(main, "display_dm_narration", lambda text, *a, **k: seen.append(text))
    history = [{"role": "user", "content": "Player: Then go. I walk back."}]
    result = main.process_ai_response(
        reply, game.party, {}, history, player_input="Then go. I walk back.",
        approved_transition_plan=SimpleNamespace(travel_minutes=8),
        review_context={"candidate": reply, "player_line": "Then go. I walk back.", "event_xp_approval": game.xp.Approval(reply, game.xp.freeze(game.party))})
    assert result["status"] == "transition_plan_stale"
    again = result["review_context"]["candidate"]
    if not plan_ok:
        assert seen == [] and game.each() == [0, 0] and again == reply
        assert not player_lines
        return
    assert player_lines == [("system", "Each of you gains 25 experience: trouble settled without a fight.")]
    assert seen == ["They agree and go.", ("transitionLocation", [25, 25], ["updateTime"])]
    # The move alone goes back to review; what was paid stays in the story.
    assert [a["action"] for a in json.loads(again)["actions"]] == ["transitionLocation", "updateTime"]
    assert result["review_context"]["event_xp_approval"] is None and result["review_context"]["player_line"] is None
    assert [a["action"] for a in json.loads(history[-1]["content"])["actions"]] == ["resolveOccupant"]


@pytest.mark.parametrize("player_turn", [True, False])
def test_who_is_settled_here_is_settled_before_the_move_wherever_listed(group_game, player_turn):
    import json
    import main

    game = group_game
    settle = game.action(2)
    move, clock = {"action": "transitionLocation", "parameters": {"newLocation": "RO03"}}, {"action": "updateTime", "parameters": {"timeEstimate": 8}}
    tracker = {"action": "updatePartyTracker", "parameters": {"currentLocationId": "RO03"}}
    plot = {"action": "createEncounter", "parameters": {}}
    there = json.loads(json.dumps(settle).replace("RO06", "RO03"))
    origin = game.xp.freeze(game.party)

    def review(actions, event_origin=origin):
        ok, record = main._normalize_dm_candidate(
            json.dumps({"narration": "They go.", "actions": actions}), game.party,
            player_history=[] if player_turn else None, event_origin=event_origin)
        assert ok, record
        return json.loads(record["candidate"])["actions"], record["movement"]

    for actions in ([settle, move, clock], [move, settle, clock], [move, clock, settle], [tracker, settle, clock]):
        assert review(actions) == ([settle, move, clock], None)
    assert review([move, settle], None) == ([settle, move], None)
    # An escort comes along in either order; the travel checks own it.
    escort = {"action": "moveOccupant", "parameters": {"occupantId": "occ:x/RO01/ranger_marcus", "locationId": "RO03"}}
    for actions in ([settle, move, escort], [move, settle, escort], [move, escort, settle]):
        assert review(actions) == ([settle, move, escort], None)
        assert game.xp.problem(review(actions)[0], origin) is None
    # A settlement nobody could commit is no reason to lose the move.
    listed = game.action(2)
    listed["parameters"]["occupantId"] = [game.oid]
    along = {"action": "moveOccupant", "parameters": {"occupantId": game.oid, "locationId": "RO03"}}
    for unusable in ([move, game.action(5)], [move, game.action(2, "joined")], [move, listed], [move, settle, along]):
        actions, movement = review(unusable)
        if player_turn:
            assert settle not in actions and actions[0] == move
            assert movement == {"droppedActionTypes": ["resolveOccupant"]}
        else:
            assert actions == unusable
    # "Died" by a parley can be committed: they died, and the engine adds how that is booked.
    assert review([move, game.action(2, "died")]) == ([game.action(2, "died", None), move], None)
    if player_turn:
        # Someone at the destination, or any later action, stays dropped as before.
        assert review([move, there, clock]) == ([move, clock], {"droppedActionTypes": ["resolveOccupant"]})
        kept, movement = review([move, plot, settle, clock])
        assert review([move, settle, settle]) == ([settle, move], {"droppedActionTypes": ["resolveOccupant"]})
        assert kept == [settle, move, clock] and movement == {"droppedActionTypes": ["createEncounter"]}
    else:
        assert review([move, there, clock])[0] == [move, there, clock]


@pytest.fixture
def quest_game(group_game, tmp_path, monkeypatch):
    """The game above with side quests finished in the engine's own record (D-XP-9)."""
    import json
    from pathlib import Path
    from core.nql import quest_xp
    from utils import quest_record

    game = group_game
    game.quests, game.now = quest_xp, 0

    def record(verb, ident):
        game.now += 1
        for part in quest_record.played_parts(".", game.module).get(ident, ()) if verb == "complete" else ():
            assert game.occupants.request('complete quest "quest:%s/%s" impact "Part.";' % (game.module, part),
                                          "quest-test:" + part)["ok"]  # a quest with parts ends with them
        line = '%s quest "quest:%s/%s" %s "Done.";' % (
            verb, game.module, ident, "because" if verb == "reopen" else "impact")
        reply = game.occupants.request(line, "quest-test:%d" % game.now)
        assert reply["ok"], reply

    def sheet(name, xp=0):
        path = tmp_path / "characters" / (name.lower() + ".json")
        path.write_text(json.dumps({"name": name, "level": 1, "experience_points": xp, "hitPoints": 10, "maxHitPoints": 10}))
        return path

    def xp(*names):
        return [json.loads((tmp_path / "characters" / (n.lower() + ".json")).read_text())["experience_points"]
                for n in names or ("Mara", "Hilda")]

    def tracker(**changes):
        world = changes.pop("world", {})
        game.party.update(changes)
        game.party["worldConditions"].update(world)
        (tmp_path / "party_tracker.json").write_text(json.dumps(game.party))

    def plot(change):
        path = tmp_path / "modules" / game.module / "module_plot_BU.json"
        data = json.loads(path.read_text())
        for ident, parent, entry in quest_record.entries(data):
            change(ident, parent, entry)
        path.write_text(json.dumps(data))

    game.record, game.sheet, game.xp_of, game.tracker, game.plot = record, sheet, xp, tracker, plot
    game.ledger = lambda: json.loads((tmp_path / "modules" / "event_xp.json").read_text())
    game.root = tmp_path
    return game


def test_a_quest_note_that_repeats_the_record_leaves_the_move(quest_game, monkeypatch):
    """#2577: beside a move, a note that names the status on record is taken out before the review and
    listed there. One that changes the status stays, and so does any note of a turn without a move."""
    import json
    import main
    from utils import quest_record

    game = quest_game
    game.record("start", "PP001"), game.record("complete", "PP001"), game.record("start", "PP002")
    move, clock = {"action": "transitionLocation", "parameters": {"newLocation": "RO03"}}, {"action": "updateTime", "parameters": {"timeEstimate": 8}}
    escort = {"action": "moveOccupant", "parameters": {"occupantId": "occ:x/RO01/ranger_marcus", "locationId": "RO03"}}

    def note(ident, status):
        return {"action": "updatePlot", "parameters": {
            "plotPointId": ident, "newStatus": status, "plotImpact": "The party goes on."}}

    def review(*actions, player_turn=True, origin=None):
        ok, record = main._normalize_dm_candidate(
            json.dumps({"narration": "They go.", "actions": actions}), game.party,
            player_history=[] if player_turn else None, event_origin=origin)
        assert ok, record
        return json.loads(record["candidate"])["actions"], (record["movement"] or {}).get("droppedActionTypes")

    before = (game.root / "live_state.json").read_bytes()
    same = note("PP002", "in progress")
    written_out = [note(lead + game.module + "/PP002", "in progress") for lead in ("", "quest:")]
    for repeated in (same, *written_out, note(" PP002 ", "In  Progress"), note("PP001", "completed")):
        assert review(move, clock, escort, repeated) == ([move, clock, escort], ["updatePlot"])
        assert review(move, repeated, clock) == ([move, clock], ["updatePlot"])
    changes = [note("PP002", "completed"), note("PP002", "failed"), note("PP003", "in progress"),
               note("PP001", "reopened"), note("PP001", "in progress"), note("PP999", "in progress"),
               note("Another_Module/PP002", "in progress"), note("quest:Another_Module/PP002", "in progress")]
    for change in changes:
        assert review(move, clock, change) == ([move, clock, change], [])
        assert review(move, same, clock, change) == ([move, clock, change], ["updatePlot"])
    # After another note of the same quest it repeats nothing: the record is another one by then.
    for pair in ((note("PP001", "reopened"), note(" PP001", "completed")), (note("PP002", "completed"), same),
                 (note("PP002", "completed"), written_out[0]), (note("quest:%s/PP002" % game.module, "completed"), same)):
        assert review(move, clock, *pair) == ([move, clock, *pair], [])
        assert review(move, clock, pair[0], note("PP003", "in progress"), pair[1])[1] == []
    assert review(move, same, clock, note(" PP002 ", "In  Progress")) == ([move, clock], ["updatePlot"] * 2)
    assert review(move, clock, note("PP001", "reopened"), same) == ([move, clock, note("PP001", "reopened")], ["updatePlot"])
    # Who is settled here still goes first, and the note is listed beside that too.
    settle = game.action(2)
    assert review(move, clock, settle, same, origin=game.xp.freeze(game.party)) == ([settle, move, clock], ["updatePlot"])
    # No move, or no player's turn: the note stays, whatever it says.
    for stays in ([same], [clock, same], [same, clock]):
        assert review(*stays) == (stays, None)
    assert review(move, clock, same, player_turn=False) == ([move, clock, same], None)
    assert (game.root / "live_state.json").read_bytes() == before
    # A record that cannot be read takes nothing out.
    monkeypatch.setattr(quest_record, "quest_view", lambda *a, **k: None)
    assert review(move, clock, same) == ([move, clock, same], [])


@pytest.fixture
def helper_reply(quest_game, monkeypatch):
    """Marcus is here as PP002's helper, with one foe and a group. A reply goes through the
    game's own structure step and processor on the real engine."""
    import json
    import main
    from core.nql import party_helpers

    game = quest_game
    home, here = "occ:%s/" % game.module, "loc:%s/RO06" % game.module
    marcus, captain = home + "RO01/ranger_marcus", home + "TW05/bandit_captain_gorvek"
    task = "quest:%s/PP002" % game.module

    def engine(line):
        game.now += 1
        reply = game.occupants.request(line, "helper-test:%d" % game.now, view=(here,))
        assert reply["ok"], reply

    game.record("start", "PP001"), game.record("complete", "PP001"), game.record("start", "PP002")
    for who in (marcus, captain):
        engine('move occupant "%s" to "%s";' % (who, here))
    game.sheet("Ranger_Marcus").write_text(json.dumps({
        "name": "Ranger Marcus", "level": 1, "experience_points": 0, "hitPoints": 10, "maxHitPoints": 10,
        "status": "alive", "condition": "none"}))
    from core.ai.action_handler import build_lines
    for line in build_lines("join", marcus, "Ranger Marcus", game.module, "RO06", party_helpers.primary()):
        engine(line)
    game.tracker(partyNPCs=[
        dict(name="Ranger Marcus", role="Ranger", occupantId=marcus, helperTaskId=task)])
    game.shown = []
    monkeypatch.setattr(main, "display_dm_narration", lambda text, *a, **k: game.shown.append(text))
    game.done = {"action": "updatePlot", "parameters": {
        "plotPointId": "PP002", "newStatus": "completed", "plotImpact": "Done."}}
    game.one = {"action": "resolveOccupant", "parameters": {
        "occupantId": captain, "outcome": "departed", "reason": "agreed to go", "resolutionMethod": "parley"}}

    def reply(*actions):
        origin = game.xp.freeze(game.party)
        ok, record = main._normalize_dm_candidate(
            json.dumps({"narration": "They go.", "actions": list(actions)}), game.party,
            player_history=[], event_origin=origin)
        assert ok, record
        candidate = record["candidate"]
        assert game.xp.problem(json.loads(candidate)["actions"], origin) is None
        result = main.process_ai_response(
            candidate, game.party, {}, [{"role": "user", "content": "Player: Then go."}], player_input="Then go.",
            review_context={"candidate": candidate, "player_line": "Then go.",
                            "event_xp_approval": game.xp.Approval(candidate, origin)})
        return [action["action"] for action in json.loads(candidate)["actions"]], result

    def state():
        live, tracker = party_helpers.primary(), json.loads((game.root / "party_tracker.json").read_text())
        return dict(task=next(q["status"] for q in live["quests"] if q["id"] == task),
                    helpers=[row["name"] for row in tracker["partyNPCs"]],
                    marcus=party_helpers.person(live, marcus)["count"], xp=game.xp_of("Mara", "Hilda", "Ranger_Marcus"),
                    paid=sorted(k for k in game.ledger()["subjects"]) if (game.root / "modules/event_xp.json").exists() else [])

    game.reply, game.state, game.captain = reply, state, captain
    return game


@pytest.mark.parametrize("foe", ["one", "group", "both"])
@pytest.mark.parametrize("quest_first", [True, False])
def test_a_finished_task_sends_its_helper_home_after_the_settlement(helper_reply, foe, quest_first):
    game = helper_reply
    foes = {"one": [game.one], "group": [game.action(2)], "both": [game.action(2), game.one]}[foe]
    order, result = game.reply(*([game.done, *foes] if quest_first else [*foes, game.done]))
    assert order == ["resolveOccupant"] * len(foes) + ["updatePlot"] and result["role"] == "assistant"
    share = {"one": 200 // 3, "group": 50 // 3, "both": 200 // 3 + 50 // 3}[foe]
    paid = {"one": [game.captain], "group": [game.oid + "#1-2"], "both": [game.oid + "#1-2", game.captain]}[foe]
    assert game.state() == dict(task="completed", helpers=[], marcus=1, xp=[share] * 3, paid=paid)
    assert game.shown == ["They go."]


def test_a_refusal_beside_a_finished_task_applies_nothing(helper_reply, monkeypatch):
    game, before = helper_reply, helper_reply.state()
    real = game.occupants._present_person_hp
    alive = lambda row, *a: 7 if row and row["id"] == game.captain else real(row, *a)  # noqa: E731
    dead = {"action": "resolveOccupant", "parameters": dict(
        game.one["parameters"], outcome="died", resolutionMethod="takedown")}
    with monkeypatch.context() as patch:
        patch.setattr(game.occupants, "_present_person_hp", alive)
        for actions in ([game.done, dead], [game.done, game.action(2), dead], [game.action(2), dead, game.done]):
            _, result = game.reply(*actions)
            assert result["status"] == "invalid_transition_actions" and result["error"] == game.xp.STALE
            assert game.state() == before and game.shown == []


def test_only_a_quest_update_the_record_takes_lets_a_settlement_go_first(helper_reply):
    game = helper_reply
    origin, foe = game.xp.freeze(game.party), game.action(2)
    early = {"action": "updatePlot", "parameters": dict(game.done["parameters"], plotPointId="PP005")}
    unknown = {"action": "updatePlot", "parameters": dict(game.done["parameters"], plotPointId="PP999")}
    sheet = {"action": "updateCharacterInfo", "parameters": {"characterName": "Mara", "changes": "A scratch."}}
    live = (game.root / "live_state.json").read_bytes()
    first = lambda *actions, party=game.party: game.xp.settlements_before_goodbyes(list(actions), party, origin)  # noqa: E731
    assert first(game.done, foe) == [foe]
    written_out = {"action": "updatePlot", "parameters": dict(
        game.done["parameters"], plotPointId=game.module + "/PP002")}
    assert first(written_out, foe) == [foe]
    for actions in ([early, foe], [unknown, foe], [foe, game.done], [game.done], [game.done, sheet, foe],
                    [game.done, game.action(9)]):
        assert first(*actions) == []
    assert first(game.done, foe, party=dict(game.party, partyNPCs=[dict(name="Kira")])) == []
    assert (game.root / "live_state.json").read_bytes() == live


@pytest.mark.parametrize("group_game", ["The_Thornwood_Watch"], indirect=True)
def test_the_helped_hart_ends_its_quest_and_then_walks_along(helper_reply, monkeypatch):
    """SQ005: the storyteller closes it when the Hart is helped. Where the Hart goes afterwards decides nothing."""
    import json
    import shutil
    from utils import quest_player_formatter, quest_record

    game = helper_reply
    monkeypatch.setattr(quest_player_formatter, "format_quests_for_player", lambda module: True)
    folder, hart = game.root / "modules" / game.module, "occ:%s/NC03/the_withered_hart" % game.module
    shutil.copy(folder / "module_plot_BU.json", folder / "module_plot.json")
    game.record("complete", "PP002"), game.record("start", "PP003")
    # The Hollow's text and the reviewer's list of quests the engine closes agree on who ends it.
    (hollow,) = [room for room in json.loads((folder / "areas" / "NCW001_BU.json").read_text())["locations"]
                 if room["locationId"] == "NC03"]
    assert "the DM closes its quest (SQ005) with updatePlot" in hollow["dmInstructions"]
    assert "SQ005" not in quest_record.typed_open_ids(game.module) and "PP003" in quest_record.typed_open_ids(game.module)
    game.quests.settle()
    helped = {"action": "updatePlot", "parameters": {
        "plotPointId": "SQ005", "newStatus": "completed", "plotImpact": "The Hart is steadied."}}
    status = lambda: next(entry["status"] for ident, _, entry in quest_record.entries(  # noqa: E731
        quest_record.module_plot(game.module)) if ident == "SQ005")
    assert status() == "not started"
    game.reply(helped)
    assert status() == "completed"
    game.quests.settle()
    assert game.xp_of() == [100, 100]
    reply = game.occupants.request('move occupant "%s" to "loc:%s/NC05";' % (hart, game.module), "hart-walks")
    assert reply["ok"], reply
    quest_record.apply_typed_completions(game.module)
    game.quests.settle()
    assert status() == "completed" and game.xp_of() == [100, 100]


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_walking_into_a_smithy_mends_no_forge(quest_game, monkeypatch):
    """A creator's entries name rooms as `visited`. Being there neither ends nor pays them; a foe they name does.
    Only an entry the author lists in `arrivals` ends by being there."""
    import json
    from utils import quest_player_formatter, quest_record

    game = quest_game
    monkeypatch.setattr(quest_player_formatter, "format_quests_for_player", lambda module: True)
    foe = {"locationId": "RO06", "occupant": "bandit"}
    side = lambda ident, title, **done: dict(  # noqa: E731
        id=ident, title=title, description="", involvedLocations=[], status="not started", plotImpact="",
        completion=dict(version=1, impact="It is done.", **done))
    plot = {"plotTitle": "Three Cold Forges", "mainObjective": "Mend them.", "plotPoints": [{
        "id": "PP001", "title": "The road to the forges", "description": "", "location": "RO06", "nextPoints": [],
        "status": "not started", "plotImpact": "",
        "completion": {"version": 1, "visited": ["RO06"], "impact": "The party reached the forges."},
        "sideQuests": [side("SQ001", "Mend three forges", visited=["RO06", "RO04", "RO05"]),
                       side("SQ002", "The thief at the forge", visited=["RO06"], resolved=[foe])]}]}
    for name in ("module_plot_BU.json", "module_plot.json"):
        (game.root / "modules" / game.module / name).write_text(json.dumps(plot))
    status = lambda: {ident: entry["status"] for ident, _, entry in quest_record.entries(  # noqa: E731
        quest_record.module_plot(game.module))}
    declaration = game.root / "modules" / game.module / "module_declaration.json"
    said = json.loads(declaration.read_text())
    declare = lambda marks: declaration.write_text(json.dumps(dict(  # noqa: E731
        {key: value for key, value in said.items() if key != "arrivals"}, **marks)))
    game.quests.settle()
    for marks in ({}, {"arrivals": None}, {"arrivals": 7}, {"arrivals": ["PP009", None]}):
        declare(marks)
        assert quest_record.typed_open_ids(game.module) == ["SQ002"]
        assert quest_record.apply_typed_completions(game.module) == []
    declare({"arrivals": ["PP001"]})
    assert quest_record.typed_open_ids(game.module) == ["PP001", "SQ002"]
    assert quest_record.apply_typed_completions(game.module) == ["PP001"]
    game.quests.settle()
    assert status() == {"PP001": "completed", "SQ001": "not started", "SQ002": "not started"}
    assert game.xp_of() == [0, 0]
    game.settle()
    assert quest_record.apply_typed_completions(game.module) == ["SQ002"]
    done = quest_record.apply_update(
        {"plotPointId": "SQ001", "newStatus": "completed", "plotImpact": "All three burn."}, "forges", game.module)
    assert done["outcome"] == "applied" and set(status().values()) == {"completed"}


@pytest.mark.parametrize("group_game", ["The_Thornwood_Watch"], indirect=True)
def test_a_begun_game_keeps_the_steps_that_arriving_completes(quest_game):
    """The shipped adventures list every entry they meant to end by being there. A game
    begun before the list reads it from the installed copy."""
    import json
    from pathlib import Path
    from utils import quest_record

    for folder in (Path(__file__).resolve().parents[1] / "modules").iterdir():
        if (folder / "module_declaration.json").is_file():
            assert json.loads((folder / "module_declaration.json").read_text())["arrivals"] == [
                ident for ident, _, entry in quest_record.entries(json.loads((folder / "module_plot_BU.json").read_text()))
                if (entry.get("completion") or {}).get("visited")]
    folder = quest_game.root / "modules" / quest_game.module
    said = json.loads((folder / "module_declaration.json").read_text())
    del said["arrivals"]
    (folder / "module_declaration.json").write_text(json.dumps(said))
    (folder / "module_plot.json").write_text((folder / "module_plot_BU.json").read_text())
    assert {"PP001", "PP002", "PP003"} <= set(quest_record.typed_open_ids(quest_game.module))


@pytest.mark.parametrize("lead", ["", "quest:"])
def test_a_quest_written_out_with_its_module_is_that_quest(quest_game, lead):
    """The list of started tasks writes "quest:<module>/SQ005", and a reply wrote "<module>/SQ005"."""
    from utils import quest_record

    game = quest_game
    game.record("complete", "PP001"), game.record("complete", "PP002"), game.record("start", "PP003")
    game.quests.settle()
    status = lambda ident: quest_record.quest_view(game.module)[ident]["status"]  # noqa: E731

    def update(ident, newStatus, now=[0]):
        now[0] += 1
        return quest_record.apply_update(
            {"plotPointId": ident, "newStatus": newStatus, "plotImpact": "So it is."}, "out:%d" % now[0], game.module)

    own = lead + game.module + "/"
    odd = [lead + "Another_Module/SQ005", lead + game.module.lower() + "/SQ005", own + "SQ099", own + "sq005", own,
           lead + game.module.replace("_", " ") + "/SQ005", own + own + "SQ005", own + "SQ005/", "quest:SQ005", "/SQ005"]
    before = (game.root / "live_state.json").read_bytes()
    for ident in odd:
        answer = update(ident, "completed")
        assert (answer["outcome"], answer["ident"]) == ("refused", ident)
        assert "%s is not a quest of %s" % (ident, game.module) in answer["correction"]
        assert quest_record.prepare_travel_update(
            {"plotPointId": ident, "newStatus": "completed"}, "t:1", game.module)["quest_status"] == "refused"
    assert (game.root / "live_state.json").read_bytes() == before
    # On the way somewhere it is staged under its own id.
    staged = [quest_record.prepare_travel_update(
        {"plotPointId": ident, "newStatus": "completed", "plotImpact": "So it is."}, "t:1", game.module)
        for ident in ("SQ005", own + "SQ005")]
    assert staged[0] == staged[1] and staged[0]["ident"] == "SQ005" and staged[0]["quest_status"] == "prepared"
    # It is closed, paid once, and known as closed however it is written afterwards.
    assert update(own + "SQ005", "completed") == {"ok": True, "outcome": "applied", "ident": "SQ005", "correction": None}
    assert status("SQ005") == "completed" and game.quests.settle() and game.xp_of() == [100, 100]
    for ident in ("SQ005", own + "SQ005"):
        assert quest_record.repeats_status({"plotPointId": ident, "newStatus": "completed"}, game.module)
        assert update(ident, "completed")["outcome"] == update(ident, "in progress")["outcome"] == "no_change"
    assert not game.quests.settle() and game.xp_of() == [100, 100]


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_each_reply_of_a_turn_may_report_a_quest(forges):
    """A turn with a fight or a roll has two replies, and both may begin with a report on the same quest: the second
    one is no repeat of the first. A reply that is sent again is."""
    from utils import quest_record

    game = forges
    game.begin(None)
    report = lambda text, status="in progress": quest_record.apply_update(  # noqa: E731
        dict(plotPointId="SQ001", newStatus=status, plotImpact=text), "dm:turn-1:0:updatePlot", game.module)
    log = lambda: [entry["text"] for entry in quest_record.quest_view(game.module)["SQ001"]["log"]]  # noqa: E731
    told = ["The party stands in the first forge.", "The smith was freed, and the smith knows a way up."]
    assert report(told[0])["outcome"] == "applied" and report(told[1])["outcome"] == "applied"
    assert [report(text)["outcome"] for text in (told[1], told[0], told[1])].count("applied") == 0 and log() == told
    # The end of the quest is a report of its own, whatever its words, and also without any.
    assert report(told[1], "completed")["outcome"] == "applied" and log() == told + told[1:]
    game.anew(None)
    assert report(None)["outcome"] == "applied" and report(None, "completed")["outcome"] == "applied"
    assert game.row()["status"] == "completed"


def test_what_is_told_of_a_quest_that_the_game_closed_is_kept(quest_game, monkeypatch):
    """The third smith is found, and the game closes the quest; then somebody tells where the smith had been.
    The engine's log takes no more of it, so the words stand beside it, and the reply goes on."""
    from core.managers import checks_state
    from utils import quest_player_formatter, quest_record
    from utils.capture.live_provider_call import LiveProviderSuperseded

    game, module, numbers = quest_game, quest_game.module, iter(range(99))
    folder = game.root / "modules" / module
    (folder / "module_plot.json").write_bytes((folder / "module_plot_BU.json").read_bytes())

    def tell(ident, newStatus, impact):
        return quest_record.apply_update(dict(plotPointId=ident, newStatus=newStatus, plotImpact=impact),
                                         "late:%d" % next(numbers), module)["outcome"]

    def log(ident):
        """For the journal writer. Every other reader has the engine's own log, and both the engine's last words."""
        mine, theirs = (next(entry for key, _, entry in quest_record.entries(quest_record.module_plot(module, told=told))
                             if key == ident) for told in (True, False))
        words = [(row["kind"], row["text"]) for row in mine["log"]]
        engine = [(row["kind"], row.get("text") or "") for row in quest_record.quest_view(module)[ident]["log"]]
        assert [(row["kind"], row["text"]) for row in theirs.pop("log")] == engine == [row for row in words if row in engine]
        assert mine.pop("log") and mine == theirs and mine["status"] in ("completed", "failed")
        assert mine["plotImpact"] == engine[-1][1]
        return words

    journal = lambda: quest_record.plot_digest(quest_record.module_plot(module, told=True))  # noqa: E731

    game.quests.settle()
    staged = [quest_record.prepare_travel_update(dict(plotPointId="SQ005", newStatus=word, plotImpact=text), "way:" + word, module)
              for word, text in (("in progress", "The mill is dark."), ("completed", "The mill is lit."))]
    assert tell("SQ005", "in progress", "You ask for the smith.") == "applied"
    digests = [journal()]
    assert tell("SQ005", "completed", "The third smith is found.") == "applied" and game.quests.settle() and game.xp_of() == [100, 100]
    said = ["Bram told you that the smith hid in the mill.", "The smith had fled from the wardens."]
    assert tell("SQ005", "in progress", said[0]) == "applied" == tell("SQ005", "completed", said[1])
    assert tell("SQ005", "in progress", said[0]) == "no_change" == tell("SQ005", "completed", "The third smith is found.")
    head = [("started", "You ask for the smith."), ("completed", "The third smith is found.")]
    assert log("SQ005") == head + [("note", text) for text in said]
    # What was staged before a move that then closed it is kept as well, once.
    assert [quest_record.apply_travel_receipt(receipt) for receipt in staged] == ["committed"] * 2
    assert log("SQ005") == head + [("note", text) for text in said + ["The mill is dark.", "The mill is lit."]]
    late = quest_record.prepare_travel_update(dict(plotPointId="SQ005", newStatus="in progress", plotImpact="The mill is empty."), "way:3", module)
    assert late["line"] == "" and quest_record.apply_travel_receipt(late) == "committed"
    assert log("SQ005") == head + [("note", text) for text in [said[1], "The mill is dark.", "The mill is lit.", "The mill is empty."]]
    # Words that cannot be written are lost, and neither the arrival nor the reply is.
    with monkeypatch.context() as full:
        full.setattr(checks_state, "write_checks_state", Mock(side_effect=OSError("disk full")))
        late = [quest_record.prepare_travel_update(dict(plotPointId="SQ005", newStatus="in progress", plotImpact="Rain."), "way:4", module),
                dict(staged[0], quest_status="prepared", impact="Snow.")]
        assert [quest_record.apply_travel_receipt(receipt) for receipt in late] == ["committed", "refused"]
        assert tell("SQ005", "in progress", "Hail.") == "no_change"
        full.setattr(checks_state, "write_checks_state", Mock(side_effect=LiveProviderSuperseded("a newer turn")))
        with pytest.raises(LiveProviderSuperseded):  # that is no fault of the file: the turn ends
            tell("SQ005", "in progress", "Hail.")
    digests += [journal(), quest_player_formatter._capture_plot_source(str(folder), str(folder / "module_plot.json"))["digest"]]
    monkeypatch.setattr(quest_player_formatter, "format_quest_batch", lambda quests: {key: "Told." for key in quests})
    assert quest_player_formatter.apply_staged_player_quests(quest_player_formatter.prepare_player_quests(module)) == "committed"
    assert len(set(digests)) == 2 and digests[1] == digests[2] and not game.quests.settle() and game.xp_of() == [100, 100]
    # Taken up again, it goes on behind them. A lost quest takes no such words: it is not over by the game.
    assert tell("SQ005", "reopened", "The smith is gone again.") == "applied" == tell("SQ005", "failed", "The smith is dead.")
    assert log("SQ005")[-3:] == [("note", "The mill is empty."), ("reopened", ""), ("failed", "The smith is dead.")]
    assert tell("SQ005", "in progress", "The smith waves.") == "refused"
    # One with parts still to do is not closed: what is told of it as done is not kept.
    assert tell("SQ001", "completed", "Every bell rings.") == "no_change"
    assert {row["quest"] for row in checks_state.load_checks_state()["questTold"]} == {"quest:%s/SQ005" % module}


GROVE = pytest.mark.parametrize("group_game", [("The_Thornwood_Watch", "NC02"), ("My_Own_Module", "NC02")], indirect=True)


@pytest.fixture
def sylara_game(quest_game, monkeypatch, tmp_path):
    """Sylara's grove. Each step is one reply through the game's own structure step and processor, or a fight."""
    import json
    import main

    game = quest_game
    game.oid, game.fought = "occ:%s/NC02/thorn_touched_dryad_sylara" % game.module, 0
    game.record("complete", "PP001"), game.record("complete", "PP002"), game.record("start", "PP003")
    game.sheet("thorn_touched_dryad_sylara").write_text(json.dumps({"name": SYLARA, "hitPoints": 20, "maxHitPoints": 20}))
    monkeypatch.setattr(main, "display_dm_narration", lambda *a, **k: None)
    rows = {
        "freed": {"action": "updatePlot", "parameters": {
            "plotPointId": "SQ007.rite", "newStatus": "completed", "plotImpact": "The grove is clean and Sylara is free."}},
        "calmed": {"action": "updatePlot", "parameters": {
            "plotPointId": "SQ007", "newStatus": "in progress", "plotImpact": "Sylara weeps the tears."}},
        "freed-long": {"action": "updatePlot", "parameters": {
            "plotPointId": game.module + "/SQ007.rite", "newStatus": "completed", "plotImpact": "Sylara is free."}},
        "peace": stand_down(game.oid),
        "goes": {"action": "resolveOccupant", "parameters": {
            "occupantId": game.oid, "outcome": "departed", "reason": "agreed to go", "resolutionMethod": "parley"}},
        "joins": {"action": "resolveOccupant", "parameters": {
            "occupantId": game.oid, "outcome": "joined", "reason": "Freed; she offers to aid the party."}},
        "talk": {"action": "updateTime", "parameters": {"timeEstimate": 5}}}

    def step(names):
        if names in ("fight", "lost fight"):
            game.fought += 1
            return 2 * sylara_fight(game, monkeypatch, tmp_path, game.fought, status="dead" if names == "fight" else "alive")
        before, origin = sum(game.xp_of()), game.xp.freeze(game.party)
        ok, record = main._normalize_dm_candidate(
            json.dumps({"narration": "So it is.", "actions": [rows[name] for name in names.split()]}), game.party,
            player_history=[], event_origin=origin)
        assert ok, record
        candidate = record["candidate"]
        assert game.xp.problem(json.loads(candidate)["actions"], origin) is None
        result = main.process_ai_response(
            candidate, game.party, {}, [{"role": "user", "content": "Player: Go on."}], player_input="Go on.",
            review_context={"candidate": candidate, "player_line": "Go on.",
                            "event_xp_approval": game.xp.Approval(candidate, origin)})
        assert (result or {}).get("status") not in ("error", "invalid_transition_actions"), result
        game.quests.settle()
        return sum(game.xp_of()) - before

    game.step = step
    return game


@GROVE
@pytest.mark.parametrize("steps, paid", [
    (["talk", "calmed", "freed"], [0, 0, 200]), (["freed", "talk", "freed"], [200, 0, 0]),
    (["freed peace"], [200]), (["peace freed"], [200]), (["freed goes"], [200]), (["goes freed"], [200]),
    (["freed", "peace", "goes"], [200, 0, 0]), (["freed", "fight", "fight"], [200, 0, 0]),
    (["peace", "freed", "fight"], [200, 0, 0]), (["goes", "freed"], [200, 0]),
    (["fight", "freed", "freed"], [200, 0, 0]), (["lost fight", "freed"], [0, 200]),
    (["freed-long peace", "freed", "fight"], [200, 0, 0]), (["fight", "freed-long"], [200, 0]),
    (["talk"], [0]), (["calmed", "fight"], [0, 200]), (["fight"], [200])])
def test_sylara_is_paid_for_once_however_it_ends(sylara_game, steps, paid):
    """SQ007 names her: freeing her, a peace with her and a fight with her are one deed."""
    import json

    game = sylara_game
    game.quests.settle()
    assert [game.step(names) for names in steps] == paid
    live = json.loads((game.root / "live_state.json").read_text())
    (row,) = [row for row in live["occupants"] if row["id"] == game.oid]
    assert row["count"] == (0 if "goes" in " ".join(steps) else 1)  # what the reply said of her still holds


@GROVE
@pytest.mark.parametrize("steps, paid", [
    (["freed joins", "joins", "peace"], [200, 0, 0]), (["joins freed", "fight"], [200, 0]),
    (["joins", "freed"], [0, 200]), (["joins", "peace"], [0, 200]), (["peace", "joins", "goes"], [200, 0, 0])])
def test_a_person_said_to_have_joined_stays_where_they_are(sylara_game, monkeypatch, steps, paid):
    """Three replayed replies said so of Sylara, who only offered help: she left her grove and was nowhere."""
    import json
    import main
    from core.ai import action_handler

    game = sylara_game
    monkeypatch.setattr(main, "get_ai_response", lambda *a, **k: pytest.fail("the storyteller was asked again"))
    game.quests.settle()
    for names, pay in zip(steps, paid):
        assert game.step(names) == pay
        here = [person["id"] for person in game.occupants.location_record("NC02", game.module)["occupants"]]
        assert (game.oid in here) == ("goes" not in names)
    live = json.loads((game.root / "live_state.json").read_text())
    assert action_handler.party_note_lines(game.party, live, None)[1] == ""


@GROVE
@pytest.mark.parametrize("order", ["add", "add joined", "joined add"])
def test_a_person_joins_by_the_party_change_with_or_without_the_other_action(sylara_game, order):
    import json
    from core.ai import action_handler

    game = sylara_game
    for number, act in enumerate(order.split()):
        live = json.loads((game.root / "live_state.json").read_text())
        if act == "joined":
            assert game.occupants.apply_dm_action(
                "resolveOccupant", {"occupantId": game.oid, "outcome": " Joined "}, "dm:%d" % number, game.module,
                "NC02") == {"ok": True, "correction": None}
            continue
        change = action_handler.plan_party_change(
            [], {"operation": "add", "occupantId": game.oid, "npc": {"name": SYLARA}}, live, turn_roster=None,
            module=game.module, location="NC02", request_id="add")
        assert change["kind"] == "join" and game.occupants.party_change(change["engine_lines"], "add")["ok"]
    live = json.loads((game.root / "live_state.json").read_text())
    row = game.occupants.world_occupant(live, game.oid)
    assert row["count"] == 0 and [entry["outcome"] for entry in row["tally"]] == ["joined"]


@GROVE
def test_joined_is_answered_as_before_for_everybody_else(sylara_game):
    """A creature that joins leaves its place (it joins as someone new), and a person may depart; who is unknown, gone or
    yielded is refused."""
    import json

    game = sylara_game

    def joined(oid, number, outcome="joined"):
        return game.occupants.apply_dm_action("resolveOccupant", {
            "occupantId": oid, "outcome": outcome, "reason": "so it is"}, "dm:%d" % number, game.module, "NC02")

    def left(oid):
        live = json.loads((game.root / "live_state.json").read_text())
        return game.occupants.world_occupant(live, oid)["count"]

    shrub = "occ:%s/NC02/awakened_shrub" % game.module
    assert joined(shrub, 1)["ok"] and left(shrub) == 0
    assert "Occupant Error" in joined("occ:%s/NC02/nobody" % game.module, 2)["correction"]
    assert joined(game.oid, 5, "departed")["ok"] and left(game.oid) == 0
    assert game.occupants.request('return occupant "%s" from departed;resolve occupant "%s" as surrendered;' % (
        game.oid, game.oid), "test:yields")["ok"]
    assert "only through updatePartyNPCs add" in joined(game.oid, 3)["correction"]
    assert game.occupants.request('return occupant "%s" from surrendered;resolve occupant "%s" as died;' % (
        game.oid, game.oid), "test:dies")["ok"]
    assert "Occupant Error" in joined(game.oid, 4)["correction"] and left(game.oid) == 0


@pytest.mark.parametrize("group_game, linked, left", [
    (("The_Thornwood_Watch", "NC02"), "thorn_touched_dryad_sylara", 1), (("My_Own_Module", "NC02"), "thorn_touched_dryad_sylara", 1),
    (("The_Thornwood_Watch", "TW05"), "bandit_captain_gorvek", 0)], indirect=["group_game"])
@pytest.mark.parametrize("puzzle_first", [True, False])
def test_a_puzzle_pays_beside_somebody_said_to_have_joined(group_game, monkeypatch, tmp_path, linked, left, puzzle_first):
    import json
    import main

    game = group_game
    spot = game.party["worldConditions"]["currentLocationId"]
    oid = "occ:%s/%s/%s" % (game.module, spot, linked)
    path = tmp_path / "modules" / game.module / "module_declaration.json"
    declared = json.loads(path.read_text(encoding="utf-8"))
    declared["puzzles"] = [{"id": "riddle", "locationId": spot, "label": "The riddle",
                            "rewardOccupant": {"id": linked, "resolution": "standDown"}}]
    if left:  # A puzzle may name a person only if the module calls them hostile and their sheet has a rating.
        declared["dispositions"][0]["disposition"] = "hostile"
        (tmp_path / "characters" / (linked + ".json")).write_text(json.dumps({"name": SYLARA, "challengeRating": 1}))
    path.write_text(json.dumps(declared), encoding="utf-8")
    acts = [{"action": "resolvePuzzle", "parameters": {"puzzleId": "riddle"}},
            {"action": "resolveOccupant", "parameters": {"occupantId": oid, "outcome": "joined"}}]
    origin = game.xp.freeze(game.party)
    reply = json.dumps({"narration": "Well said.", "actions": acts if puzzle_first else acts[::-1]})
    assert game.xp.problem(json.loads(reply)["actions"], origin) is None
    monkeypatch.setattr(main, "display_dm_narration", lambda *a, **k: None)
    main.process_ai_response(reply, game.party, {}, [{"role": "user", "content": "Player: Moonrise."}], player_input="Moonrise.",
                             review_context={"candidate": reply, "event_xp_approval": game.xp.Approval(reply, origin)})
    live = json.loads((tmp_path / "live_state.json").read_text())
    assert game.occupants.world_occupant(live, oid)["count"] == left and game.each() == [100, 100]


@GROVE
def test_sylaras_quest_as_the_module_writes_it(sylara_game):
    """Her place's text, the parts of her quest and the reviewer's list of quests the engine closes agree on who ends it."""
    import json
    from utils import quest_record

    game = sylara_game
    folder = game.root / "modules" / game.module
    (grove,) = [room for room in json.loads((folder / "areas" / "NCW001_BU.json").read_text())["locations"]
                if room["locationId"] == "NC02"]
    assert "The rite frees her; calming her does not." in grove["dmInstructions"] and "updatePlot" not in grove["dmInstructions"]
    assert list(quest_record.played_parts(".", game.module)["SQ007"]) == ["SQ007.reach", "SQ007.heartwood", "SQ007.rite"]
    assert "SQ007" not in quest_record.typed_open_ids(game.module)
    for name in ("module_context.json", "module_context_BU.json"):
        assert json.loads((folder / name).read_text())["plot_scopes"]["SQ007"] == "NCW001"
    live = json.loads((game.root / "live_state.json").read_text())
    assert game.quests._reward_occupant(".", game.module, "SQ007", live) == (game.oid, False)


@GROVE
@pytest.mark.parametrize("end", ["freed", "peace", "freed peace"])
@pytest.mark.parametrize("side, how, paid", [
    ("hostile", dict(status="dead"), 0), ("hostile", dict(status="alive", resolution="fled"), 0),
    ("hostile", dict(status="alive"), 200), ("party", dict(status="unconscious"), 200),
    ("party", dict(status="alive", resolution="fled"), 200)])
def test_only_a_recorded_fight_against_sylara_counts_as_her_defeat(sylara_game, side, how, paid, end):
    """The record of a fight from before the XP record. At the party's side she may fall or flee, and nobody beat her."""
    import json

    game = sylara_game
    folder = game.root / "modules" / "encounters"
    folder.mkdir(exist_ok=True)
    (folder / "encounter_NC02-E1.json").write_text(json.dumps({"encounterId": "NC02-E1", "creatures": [
        dict({"type": "npc", "faction": side, "name": SYLARA, "occupantId": game.oid}, **how)]}))
    game.occupants.resolve_combat("NC02-E1")
    game.quests.settle()
    assert [game.step(end), game.step("freed"), game.step("peace")] == [paid, 0, 0]


@GROVE
@pytest.mark.parametrize("named", [True, False])
def test_a_creature_beaten_in_an_old_fight_counts_without_a_side(sylara_game, named):
    """Old records of a fight give no side."""
    import json

    game = sylara_game
    shrub = "occ:%s/NC02/awakened_shrub" % game.module
    assert shrub in dict(game.xp.freeze(game.party).eligible)
    folder = game.root / "modules" / "encounters"
    folder.mkdir(exist_ok=True)
    (folder / "encounter_NC02-E1.json").write_text(json.dumps({"encounterId": "NC02-E1", "creatures": [
        dict({"type": "enemy", "name": "Awakened Shrub", "monsterType": "awakened_shrub", "status": "dead"},
             **({"occupantId": shrub} if named else {}))]}))
    assert shrub not in dict(game.xp.freeze(game.party).eligible)


@GROVE
@pytest.mark.parametrize("link", [None, "sylara", {}, dict(locationId="NC02", occupant="nobody"),
                                  dict(locationId="NC01", occupant="thorn_touched_dryad_sylara")])
def test_a_link_to_nobody_leaves_the_quest_its_own_pay(sylara_game, link):
    game = sylara_game
    game.plot(lambda ident, parent, entry: ident == "SQ007" and entry.update(rewardOccupant=link))
    game.quests.settle()
    assert [game.step("freed"), game.step("peace")] == [200, 200]


@GROVE
@pytest.mark.parametrize("stop_after", [0, 1, 2, 3])
def test_a_stop_while_paying_for_sylara_books_her_with_her_quest(sylara_game, monkeypatch, stop_after):
    from utils import state_transaction

    game, written, write = sylara_game, [], state_transaction._durable_write_json
    game.quests.settle()
    game.record("complete", "SQ007")

    class Stop(BaseException):
        """The process ends here."""

    def counted(path, value, *args, **kwargs):
        if str(path).endswith(("event_xp.json", "mara.json", "hilda.json")):
            if len(written) == stop_after:
                raise Stop
            written.append(str(path))
        elif len(written) == stop_after == 3:
            raise Stop
        return write(path, value, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(state_transaction, "_durable_write_json", counted)
        with pytest.raises(Stop):
            game.quests.settle()
    game.xp.recover_at_start()
    game.quests.settle()
    assert sum(game.xp_of()) == [200, 200, 100, 200][stop_after]
    assert {game.oid, "quest:%s/SQ007" % game.module} <= set(game.ledger()["subjects"])
    assert [game.step("peace"), game.step("fight")] == [0, 0]


def _play_quest_plot(game):
    folder = game.root / "modules" / game.module
    played = folder / "module_plot.json"
    played.write_bytes((folder / "module_plot_BU.json").read_bytes())
    game.record("start", "PP001")
    return played


@SMITHS
@pytest.mark.parametrize("pending", [False, True])
def test_fight_receipt_and_quest_share_one_notice_and_recovery_never_repeats_it(quest_game, player_lines, pending, monkeypatch):
    import json
    import main
    from utils import xp_notice
    from core.managers.combat_transaction import apply_combat_rewards

    game = quest_game
    game.tracker(partyMembers=["Mara"])
    game.plot(lambda ident, parent, entry: ident == "SQ001" and entry.update(title="Mend the Bell", xpTier="minor"))
    _play_quest_plot(game)
    assert not game.quests.settle()
    game.record("complete", "SQ001")
    path = game.root / "encounter.json"
    completion = {"pendingRewards": {"Mara": {"before": 0, "after": 50}}} if pending else {}
    path.write_text(json.dumps({"encounterId": "iron", "creatures": [{"type": "player", "name": "Mara"}],
                                "combatState": {"completion": completion}}))
    paths = {"Mara": str(game.root / "characters" / "mara.json")}
    monkeypatch.setattr(main, "display_dm_narration", lambda text: player_lines.append(("story", text)))
    with xp_notice.batch():
        apply_combat_rewards(str(path), paths, 999 if pending else 50)
        assert not player_lines
        # The quest is booked at the start of this follow-up, before its story.
        monkeypatch.setattr(main.action_handler, "process_action", lambda *a, **k: {"status": "continue"})
        reply = json.dumps({"narration": "It is over.", "actions": [
            {"action": "updateTime", "parameters": {"timeEstimate": 1}}]})
        main.process_ai_response(reply, game.party, {}, [{"role": "user", "content": "Done."}])
    apply_combat_rewards(str(path), paths, 50)
    assert not game.quests.settle() and game.xp_of() == [150, 0]
    assert player_lines == [("story", "It is over."), ("system", "You gain 150 experience: the fight (50), Mend the Bell (100).")]


def test_xp_notice_has_its_own_web_box_beside_the_travel_warning(game, monkeypatch):
    from utils import xp_notice
    from utils.travel_map import member_id
    from web import shared_state

    web, _ = game
    monkeypatch.setattr(shared_state, "_player_output_sink", web._queue_safe_player_output)
    monkeypatch.setattr(web, "game_output_queue", Queue())
    monkeypatch.setattr(web.dm_main.action_handler, "_write_location_transition_checkpoint", lambda _: None)
    party = {"partyMembers": ["Val"]}
    hero, ally = ("a", member_id("Val")), ("b", member_id("Jo"))
    checkpoint = {"narration": {"text": "Across.", "notice": "Warning.", "message_id": "passage", "status": "retained"}}
    with xp_notice.batch():
        xp_notice.shared(party, [hero], 0, "a puzzle solved")
        xp_notice.shared(party, [ally], 5, "a puzzle solved")
        xp_notice.shared(party, [hero], 12, "trouble settled without a fight")
        assert web.dm_main._publish_transition_narration(checkpoint, None, True, None)
    sent = []
    web._emit_pending_game_output(lambda name, payload: sent.append(payload))
    assert [row["content"] for row in sent] == [
        "Across.", "Warning.", "You gain 12 experience: trouble settled without a fight."]
    assert [row["type"] for row in sent[1:]] == ["system", "system"]
    assert len({row["message_id"] for row in sent}) == 3


@SMITHS
def test_xp_notice_for_overdue_quests_waits_for_story_but_not_a_second_reply(quest_game, player_lines):
    from contextlib import ExitStack
    from utils import xp_notice
    from utils.capture.live_provider_call import LiveTurnScope

    game = quest_game
    game.plot(lambda ident, parent, entry: ident in ("SQ001", "SQ002") and entry.update(
        title={"SQ001": "Mend the Bell", "SQ002": "Find the Ore"}[ident]))
    _play_quest_plot(game)
    assert not game.quests.settle()
    game.record("complete", "SQ001")
    with ExitStack() as turn:
        turn.enter_context(xp_notice.batch(scope=LiveTurnScope()))
        assert game.quests.settle()
        game.record("complete", "SQ002")
        assert game.quests.settle()
        assert not player_lines
        xp_notice.finish_reply()
        assert player_lines == [("system", "Each of you gains 275 experience: Mend the Bell (225), Find the Ore (50).")]
        assert game.settle(1) is None
    assert player_lines[1:] == [("system", "Each of you gains 12 experience: trouble settled without a fight.")]


@SMITHS
@pytest.mark.parametrize("quit_at_prompt", [False, True])
def test_xp_notice_precedes_the_first_fight_prompt_even_on_quit(quest_game, player_lines, quit_at_prompt):
    from core.managers.combat_manager import _display_combat_opening
    from utils import xp_notice
    from utils.capture.live_provider_call import LiveTurnScope

    game, scope = quest_game, LiveTurnScope()
    game.tracker(partyMembers=["Mara"])
    assert not game.quests.settle()
    game.record("complete", "SQ002")
    first = [("narration", "Roll initiative."), ("system", "You gain 100 experience: a side quest completed.")]
    with xp_notice.batch(scope=scope):
        assert game.quests.settle() and not player_lines
        _display_combat_opening("Roll initiative.", None)
        assert player_lines == first
        if quit_at_prompt:
            assert scope.request_supersession("quit")["accepted"]
        else:
            xp_notice.fight({"creatures": [{"type": "player", "name": "Mara"}]}, {"Mara": 8})
            assert player_lines == first
    if quit_at_prompt:
        assert not game.quests.settle() and player_lines == first
    else:
        assert player_lines == first + [("system", "You gain 8 experience: the fight.")]


@pytest.mark.parametrize("group_game", [("The_Thornwood_Watch", "TW06")], indirect=True)
@pytest.mark.parametrize("damage", ["deep", "oversized"])
def test_xp_notice_damaged_journal_cannot_block_payment_before_save(quest_game, player_lines, damage):
    import json
    import main
    from utils import quest_record

    g = quest_game
    played = _play_quest_plot(g)
    g.record("complete", "PP001")
    g.record("start", "PP002")
    assert not g.quests.settle()
    g.record("complete", "SQ004")
    # Only the played journal is damaged. The authored price is intact.
    if damage == "deep":
        played.write_bytes(played.read_bytes().rstrip()[:-1] + b',"extra":' + b"[" * 3000 + b"0" + b"]" * 3000 + b"}")
    else:
        plot = json.loads(played.read_bytes())
        side = next(row for key, _, row in quest_record.entries(plot) if key == "SQ004")
        side["title"] = "Z" * 1048576
        played.write_text(json.dumps(plot))
    reply = json.dumps({"narration": "", "actions": [{"action": "saveGame", "parameters": {}}]})
    for attempt in (1, 2):
        history = [{"role": "user", "content": "Player: Save."}]
        main.process_ai_response(reply, g.party, {}, history, player_input="Save.")
        assert player_lines.count(("system", "Game saved.")) == attempt
        assert g.xp_of() == [50, 50]
        saves = list(played.parent.glob("saved_games/save_*/characters"))
        assert saves
        for folder in saves:
            for name in ("mara.json", "hilda.json"):
                assert json.loads((folder / name).read_bytes())["experience_points"] == 50
        assert player_lines.count(("system", "Each of you gains 50 experience: a side quest completed.")) == 1


@SMITHS
@pytest.mark.parametrize("visible,title", [
    (False, "Save the Smiths"), (True, "Save the Smiths"),
    (True, "\u00e9" * 256), (True, "\u00e9" * 256 + "x"),
], ids=["hidden", "renamed", "512-bytes", "513-bytes"])
def test_xp_notice_uses_only_the_played_side_title_shown_by_the_journal(quest_game, game, monkeypatch, visible, title):
    import json
    from utils import quest_record
    from web import shared_state

    g, (web, _) = quest_game, game
    played = _play_quest_plot(g)
    plot = json.loads(played.read_bytes())
    side = next(row for key, _, row in quest_record.entries(plot) if key == "SQ004")
    side.update(title=title, xpTier="none")  # the authored price still applies
    played.write_text(json.dumps(plot))
    if visible:
        g.record("complete", "PP001")
        g.record("start", "PP002")
    assert not g.quests.settle()
    monkeypatch.setattr(shared_state, "_player_output_sink", web._queue_safe_player_output)
    monkeypatch.setattr(web, "game_output_queue", Queue())
    client = web.socketio.test_client(web.app)
    try:
        client.get_received()
        g.record("complete", "SQ004")
        assert g.quests.settle() and g.xp_of() == [50, 50]
        web._emit_pending_game_output(web.socketio.emit)
        lines = [row["args"][0]["content"] for row in client.get_received() if row["name"] == "game_output"]
        client.emit("request_plot_data", {})
        plot = received(client, "plot_data_response")["data"]
        titles = [sq["title"] for point in plot["plotPoints"] if point["status"] != "not started"
                  for sq in point["sideQuests"] if sq["id"] == "SQ004" and sq["status"] != "not started"]
        assert titles == ([title] if visible else [])
        reason = title if visible and len(title.encode("utf-8")) <= 512 else "a side quest completed"
        assert lines == [f"Each of you gains 50 experience: {reason}."]
    finally:
        client.disconnect()


def test_side_quest_pays_once_through_reopening_and_load(quest_game, player_lines):
    import json

    game, files = quest_game, ("live_state.json", "modules/event_xp.json", "characters/mara.json", "characters/hilda.json")
    game.record("complete", "SQ002")  # finished before this rule met the save: never paid
    assert not game.quests.settle() and "SQ002" in game.ledger()["quests"]["closed"][game.module]
    game.record("complete", "SQ001")
    game.record("complete", "PP001")  # the main story pays nothing
    unpaid = {name: (game.root / name).read_bytes() for name in files}
    assert game.quests.settle() and game.xp_of() == [225, 225]
    assert len(player_lines) == 1
    row = game.ledger()["subjects"]["quest:%s/SQ001" % game.module]
    assert (row["source"], row["xp"], [r["xp"] for r in row["recipients"]]) == ("quest", 450, [225, 225])
    game.record("reopen", "SQ001")
    assert not game.quests.settle()
    game.record("complete", "SQ001")
    game.record("reopen", "SQ002")
    game.record("complete", "SQ002")
    assert not game.quests.settle() and game.xp_of() == [225, 225]
    paid = {name: (game.root / name).read_bytes() for name in files}
    for saved, before in ((unpaid, [0, 0]), (paid, [225, 225])):  # Load restores record, receipt and sheets together
        for name, data in saved.items():
            (game.root / name).write_bytes(data)
        assert game.xp_of() == before
        game.quests.settle()
        assert not game.quests.settle() and game.xp_of() == [225, 225]
    assert set(json.loads(paid["modules/event_xp.json"])) == {"version", "subjects", "quests"}
    assert len(player_lines) == 2 and player_lines[0] == player_lines[1]


@pytest.mark.parametrize("stop_after", ["nothing", "receipt", "one sheet", "all"])
def test_a_stop_while_paying_never_pays_twice(quest_game, monkeypatch, stop_after):
    """The writes land in order: receipt, then the sheets."""
    from utils import state_transaction

    game = quest_game
    game.quests.settle()
    game.record("complete", "SQ001")
    written = []
    allowed = {"nothing": 0, "receipt": 1, "one sheet": 2, "all": 3}[stop_after]

    class Stop(BaseException):
        """The process ends here."""

    write = state_transaction._durable_write_json

    def counted(path, value, *args, **kwargs):
        if str(path).endswith(("event_xp.json", "mara.json", "hilda.json")):
            if len(written) == allowed:
                raise Stop
            written.append(str(path))
        elif len(written) == allowed == 3:
            raise Stop
        return write(path, value, *args, **kwargs)

    monkeypatch.setattr(state_transaction, "_durable_write_json", counted)
    with pytest.raises(Stop):
        game.quests.settle()
    monkeypatch.setattr(state_transaction, "_durable_write_json", write)
    game.xp.recover_at_start()
    game.quests.settle()
    game.quests.settle()
    total = sum(game.xp_of())
    assert total == {"nothing": 450, "receipt": 450, "one sheet": 225, "all": 450}[stop_after]


def test_who_shares_is_fixed_before_the_reply_and_a_fight_waits(quest_game):
    game = quest_game
    game.sheet("Kira"), game.sheet("Marcus"), game.sheet("Gareth")
    kira, marcus = dict(name="Kira"), dict(name="Marcus", helperTaskId="quest:%s/PP002" % game.module)
    game.tracker(partyMembers=["Mara"], partyNPCs=[kira, marcus])
    game.record("start", "PP002")
    game.quests.hold([dict(action="updatePlot")])
    # The reply finishes the quest, adds a companion, and a fight begins; the game is stopped and started.
    game.record("complete", "SQ004")
    game.tracker(partyNPCs=[kira, marcus, dict(name="Gareth")], world=dict(activeCombatEncounter="RO06-E1"))
    assert not game.quests.settle() and game.xp_of("Mara", "Kira") == [0, 0]
    game.tracker(world=dict(activeCombatEncounter=""))
    assert game.quests.settle()
    assert game.xp_of("Mara", "Kira", "Marcus", "Gareth") == [50, 50, 0, 0]
    game.quests.hold([dict(action="updateTime")])  # from the next reply on, Gareth has his part
    game.record("complete", "SQ001")
    assert game.quests.settle() and game.xp_of("Mara", "Kira", "Marcus", "Gareth") == [200, 200, 0, 150]
    game.quests.hold([])
    (game.root / "characters" / "gareth.json").unlink()  # a share that can no longer be paid does not stay stuck
    game.record("complete", "SQ002")
    assert not game.quests.settle()
    game.tracker(partyNPCs=[kira])
    game.quests.hold([dict(action="updateTime")])
    assert game.quests.settle() and game.xp_of("Mara", "Kira") == [250, 250]


def test_a_reply_that_finishes_a_quest_and_adds_a_companion(quest_game, monkeypatch, player_lines):
    """Seat 29's SQ004 reply: the newcomer has no part. Only the player gets the notice."""
    import json
    import main
    from core.ai import action_handler
    from utils import quest_record

    game, seen = quest_game, []
    game.sheet("Gareth")
    game.quests.settle()

    def apply(action, party, *args, **kwargs):
        seen.append((action["action"], game.xp_of("Mara", "Hilda", "Gareth")))
        if action["action"] == "updatePartyNPCs":
            game.tracker(partyNPCs=[dict(name="Gareth")])
        elif action["action"] == "updatePlot":
            assert quest_record.apply_update(action["parameters"], "reply:1", game.module)["ok"]
        return action_handler.create_return() if hasattr(action_handler, "create_return") else {"status": "continue"}

    monkeypatch.setattr(main.action_handler, "process_action", apply)
    shown = []
    monkeypatch.setattr(main, "display_dm_narration", lambda text, *a, **k: shown.append(text))
    monkeypatch.setattr(main, "show_player_notice", lambda text, *a, **k: shown.append(text))
    reply = json.dumps({"narration": "He is safe.", "actions": [
        {"action": "updatePartyNPCs", "parameters": {"operation": "add"}},
        {"action": "updatePlot", "parameters": {"plotPointId": "SQ004", "newStatus": "completed", "plotImpact": "Safe."}},
        {"action": "saveGame", "parameters": {}}]})
    history = [{"role": "user", "content": "Player: Come with us."}]
    main.process_ai_response(reply, game.party, {}, history, player_input="Come with us.")
    assert seen == [("updatePartyNPCs", [0, 0, 0]), ("updatePlot", [0, 0, 0]), ("saveGame", [50, 50, 0])]
    assert shown == ["He is safe."] and "XP" not in json.dumps(history)
    assert len(player_lines) == 1 and player_lines[0][1].startswith("Each of you gains 50 experience: ")
    assert player_lines[0][1] not in json.dumps(history)


def test_a_busy_record_waits(quest_game, monkeypatch):
    from contextlib import nullcontext

    game = quest_game
    game.quests.settle()
    game.record("complete", "SQ002")
    with monkeypatch.context() as busy:
        busy.setattr("core.managers.campaign_manager._bounded_transition_lock", lambda *a, **k: nullcontext(None))
        assert not game.quests.settle()
        game.quests.hold([dict(action="updatePlot")])
    assert game.quests.settle() and game.xp_of() == [50, 50]


@pytest.mark.parametrize("where", ["record", "sheet"])
@pytest.mark.parametrize("fault", [RecursionError, IndexError, MemoryError])
def test_an_unexpected_fault_costs_only_the_payment_for_now(quest_game, monkeypatch, where, fault):
    from utils.transient_filesystem import ReadOnlySaveStop

    game = quest_game
    game.quests.settle()
    game.record("complete", "SQ002")
    before = game.ledger()

    def broken(error):
        def fail(*args, **kwargs):
            raise error

        name = "_ledger" if where == "record" else "_sheet_parts"
        return lambda patch: patch.setattr(game.xp, name, fail)

    with monkeypatch.context() as patch:
        broken(fault("odd"))(patch)
        assert game.quests.settle() is False
        game.quests.hold([dict(action="updateTime")])
    assert game.ledger()["subjects"] == before["subjects"] == {} and game.xp_of() == [0, 0]
    with monkeypatch.context() as patch:
        broken(ReadOnlySaveStop("live_state.json"))(patch)
        with pytest.raises(ReadOnlySaveStop):
            game.quests.settle()
    assert game.quests.settle() and game.xp_of() == [50, 50]


@pytest.mark.parametrize("tier, total", [("none", 0), ("minor", 100), ("standard", 200), ("major", 450),
                                         ("milestone", 1100), ("huge", 100), (None, 100)])
@pytest.mark.parametrize("party", [1, 2, 3])
def test_side_quest_sizes_and_shares(quest_game, tier, total, party, player_lines):
    game, names = quest_game, ["Mara", "Kira", "Tam"][:party]
    for name in names:
        game.sheet(name)
    game.tracker(partyMembers=["Mara"], partyNPCs=[dict(name=name) for name in names[1:]])
    game.plot(lambda ident, parent, entry: ident == "SQ001" and (
        entry.pop("xpTier") if tier is None else entry.update(xpTier=tier)))
    game.quests.settle()
    game.record("complete", "SQ001")
    assert game.quests.settle() is (total > 0)
    assert game.xp_of(*names) == [total // party] * party
    assert game.ledger()["subjects"]["quest:%s/SQ001" % game.module]["xp"] == total
    assert len(player_lines) == int(total > 0)


def test_a_module_without_sizes_gets_them_from_its_own_data(quest_game):
    import json

    game = quest_game
    game.plot(lambda ident, parent, entry: entry.pop("xpTier", None))
    folder = game.root / "modules" / game.module

    def sizes(level):
        for path in (folder / "areas").glob("*.json"):
            area = json.loads(path.read_text())
            area.pop("recommendedLevel", None)
            path.write_text(json.dumps(dict(area, recommendedLevel=level) if level else area))
        return [price for _, price in game.quests._prices(".", game.module, ["SQ001", "SQ003", "SQ004", "SQ005", "PP001"])]

    # SQ003 and SQ004 end with creatures that pay their own XP, SQ001 and SQ005 with none.
    assert [sizes(level) for level in (None, 1, 2, 3, 4, 5, 9)] == [
        [100] * 4, [100] * 4, [100] * 4, [200, 100, 100, 200], [200, 100, 100, 200], [450, 100, 100, 450], [450, 100, 100, 450]]


def test_quest_xp_earns_the_level_the_storyteller_offers(quest_game):
    import json

    game = quest_game
    path = game.sheet("Mara", 100)
    path.write_text(json.dumps(dict(json.loads(path.read_text()), abilities={"strength": 17, "dexterity": 13},
                                    currency={"gold": 1, "copper": 2})))
    order = list(json.loads(path.read_text()))
    game.tracker(partyMembers=["Mara"])
    game.quests.settle()
    game.record("complete", "SQ001")
    assert game.quests.settle()
    sheet = json.loads(path.read_text())
    # A model reads the sheet as before, but for the XP and level facts.
    assert [key for key in sheet if key in order] == order
    assert (list(sheet["abilities"]), list(sheet["currency"])) == (["strength", "dexterity"], ["gold", "copper"])
    assert (sheet["experience_points"], sheet["level"], sheet["levelUpsPending"]) == (550, 1, 1)


@CAMP
def test_the_engine_rolls_for_a_single_creature_that_is_here(group_game, monkeypatch):
    """Sir Garran's saving throw (#2577): the storyteller wrote it six times and the name check refused each."""
    import json
    import main as dm
    from core.managers import checks_runtime, checks_state

    game, gorvek = group_game, "Bandit Captain Gorvek"
    # The players' own sheets are test stubs; the check itself runs in the real engine.
    ask = lambda name, stat="save:wisdom", **more: dict(characterName=name, stat=stat, dc=30, roller="engine", **more)
    refused = lambda name, **more: dm.normalize_character_names_in_response(json.dumps(
        {"narration": "x", "actions": [{"action": "rollCheck", "parameters": ask(name, **more)}]}), game.party)[0] is None
    assert not refused(gorvek) and not refused("bandit_captain_gorvek") and not refused("Mara")
    # A near name, a group, somebody who stands elsewhere, a person without a stat block, a listed hazard.
    for name in ("Gorvek", "Captain Gorvek", "Bandit Sentry", "Malarok the Corruptor", "Scout Kira"):
        assert refused(name) and checks_runtime.stat_block_here(name, game.party) is None
    assert refused(gorvek, hazardId="pit")
    # Only rollCheck: nobody changes this creature's sheet or hands it things.
    for action, field in (("updateCharacterInfo", "characterName"), ("acquireItem", "characterName"), ("transferItem", "toCharacter")):
        assert dm.normalize_character_names_in_response(json.dumps(
            {"narration": "x", "actions": [{"action": action, "parameters": {field: gorvek}}]}), game.party)[0] is None

    told = checks_runtime.stage_roll_check(ask("bandit_captain_gorvek", reason="at the pit"))["resolved"]
    assert told.startswith(gorvek + " Wisdom saving throw: the game rolled ") and "vs DC 30: fails" in told and "[at the pit]" in told
    assert checks_runtime.check_results_note(4).count(told) == 1
    assert not checks_state.failed_for_turn(4)  # his failure is not the party's: the turn keeps its leads
    assert not checks_state.load_checks_state().get("pending")

    path = "modules/%s/monsters/bandit_captain_gorvek.json" % game.module
    with open(path, encoding="utf-8") as stream:
        shipped = json.load(stream)

    def bonus(**changes):
        with open(path, "w", encoding="utf-8") as stream:
            json.dump(dict(shipped, **changes), stream)
        block = checks_runtime.stat_block_here(gorvek, game.party)
        return block and checks_runtime.checks.resolve(block, "save:wisdom", dc=10).bonus

    assert bonus() == 0 and bonus(savingThrows=["wisdom"]) == 2
    assert [bonus(savingThrows=["wisdom"], challengeRating=cr) for cr in (0.5, 5, 13, 24, 30)] == [2, 3, 5, 7, 9]
    assert bonus(abilities=None) is None
    with open(path, "w", encoding="utf-8") as stream:
        stream.write("{")
    assert checks_runtime.stat_block_here(gorvek, game.party) is None  # an unreadable block: refused as before
    bonus()
    oid = "occ:%s/TW05/bandit_captain_gorvek" % game.module
    for outcome, rolls in (("surrendered", True), ("departed", False)):
        game.occupants.request('return occupant "%s" from surrendered;' % oid, "back:" + outcome, view=(game.place,))
        assert game.occupants.apply_dm_action("resolveOccupant", {
            "occupantId": oid, "outcome": outcome, "reason": "x"}, "dm:" + outcome, game.module, "TW05")["ok"]
        assert (checks_runtime.stat_block_here(gorvek, game.party) is not None) is rolls
    monkeypatch.setattr(game.occupants, "request", lambda *a, **k: None)
    assert refused(gorvek)  # the engine cannot be asked


def _forges(parts, **side):
    """The plot of an adventure nobody has written yet: three forges, one quest, `parts` as given."""
    return {"plotTitle": "Three Cold Forges", "mainObjective": "Mend them.", "plotPoints": [{
        "id": "PP001", "title": "The road to the forges", "description": "", "location": "RO001", "nextPoints": [],
        "status": "not started", "plotImpact": "", "sideQuests": [dict({
            "id": "SQ001", "title": "Mend three forges", "description": "", "involvedLocations": ["RO04", "RO05", "RO06"],
            "status": "not started", "plotImpact": "", "xpTier": "standard", "parts": parts}, **side)]}]}


def _won(module, room, stat="skill:athletics", dc=12, **more):
    return dict(stat=stat, total=15, dc=dc, reason="%s %s" % (stat, dc), place=[module, room], placeName=room,
                logged={}, **more)


@pytest.fixture
def forges(quest_game, monkeypatch):
    """The game above, begun in that adventure."""
    import json
    from utils import quest_player_formatter, quest_record

    game = quest_game
    game.journals = []
    monkeypatch.setattr(quest_player_formatter, "format_quests_for_player", lambda module: game.journals.append(module) or True)

    def begin(parts, played=True, **side):
        for name in ("module_plot_BU.json",) + (("module_plot.json",) if played else ()):
            (game.root / "modules" / game.module / name).write_text(json.dumps(_forges(parts, **side)))
        game.quests.settle()

    def anew(parts):
        from core.managers import checks_state

        (game.root / "live_state.json").unlink()
        checks_state.write_checks_state(checks_state._empty())
        quest_record._VIEW_CACHE.clear()
        assert game.occupants.request(view=("loc:%s/RO06" % game.module,))["ok"]
        begin(parts)

    game.begin, game.anew = begin, anew
    game.tell = lambda ident, status, **more: quest_record.apply_update(  # noqa: E731
        dict(plotPointId=ident, newStatus=status, plotImpact=more.pop("impact", "It happened."), **more),
        "forges:%s" % len(game.told), game.module) if game.told.append(ident) is None else None
    game.told = []
    game.look = lambda: quest_record.apply_typed_completions(game.module)
    game.row = lambda: next(e for i, _, e in quest_record.entries(quest_record.module_plot(game.module)) if i == "SQ001")
    game.states = lambda: {k.partition(".")[2]: v["status"] for k, v in quest_record.quest_view(game.module).items() if "." in k}
    return game


# #2577: the words of kit 236, byte for byte.
_LEFT_OPEN = (
    'Engine note for this review. The quest "%s" (%s) is in progress on the game\'s record, and the game cannot see its end by '
    'itself: only updatePlot with "completed" for %s closes it, and this draft sends none. If this draft tells, or the story '
    'before it shows, that its aim is reached, the draft needs that action: reject it when it is missing. If its aim is not '
    'reached yet, the draft needs none: do not reject it for that.')
_FORGES_OPEN = _LEFT_OPEN % ("Mend three forges", "SQ001", "SQ001")


@pytest.fixture
def open_quest(told_turn, forges):
    """The third smithy, its foes gone, and the quest for all three: an adventure whose author wrote no parts for it."""
    game = forges
    game.settle()

    def start(parts=(), **side):
        game.begin(list(parts), **side)
        game.tell("SQ001", "in progress")

    def told(*actions):
        game.turn(list(actions))
        return game.reads[-1][-3]["content"]

    game.start, game.hears = start, told
    game.report = lambda status="completed", ident="SQ001": {"action": "updatePlot", "parameters": {
        "plotPointId": ident, "newStatus": status, "plotImpact": "All three forges burn."}}
    return game


@THIRD_SMITHY
def test_a_quest_that_only_the_storyteller_can_end_is_closed_and_paid_once(open_quest):
    """Seat 42: the keeper was home, no draft said so, and the quest stood open for good. The whole way: the draft that only
    tells it, the refusal, the draft that records it, the pay."""
    import json
    import main

    game = open_quest
    game.start()
    before = game.each()
    result = game.turn([], [game.report()], verdicts=(False, True))
    first, second = game.reads
    assert first[-3] == {"role": "system", "content": "R " + _FORGES_OPEN} and first[-2]["content"] == "Then go."
    assert second[-3] == {"role": "system", "content": "R"}  # the draft that ends it gets no such words
    assert not any("cannot see its end" in ask for ask in game.asks)
    for _ in "ab":
        main.process_ai_response(result["candidate"], game.party, {}, [{"role": "user", "content": "Player: Then go."}],
                                 player_input="Then go.", review_context={"candidate": result["candidate"]})
        game.quests.settle()
        assert [now - then for now, then in zip(game.each(), before)] == [100, 100]
    assert game.hears() == "R"  # it is over
    assert json.loads(result["candidate"])["actions"] == [game.report()]


@THIRD_SMITHY
@pytest.mark.parametrize("case", ["its end names only places", "its area", "names no place", "told on", "another one ends"])
def test_the_reviewer_hears_of_such_a_quest_here(open_quest, case):
    game = open_quest
    game.start(**{"its end names only places": {"completion": {"version": 1, "visited": ["RO06"], "impact": "Mended."}},
                  "its area": {"involvedLocations": ["RO001"]}, "names no place": {"involvedLocations": []}}.get(case, {}))
    acts = {"told on": [game.report("in progress")], "another one ends": [game.report("completed", "PP001")]}.get(case, [])
    assert game.hears(*acts) == "R " + _FORGES_OPEN


@THIRD_SMITHY
@pytest.mark.parametrize("case", [
    "not begun", "over", "failed", "has parts", "its end names a foe", "being there ends it", "elsewhere", "this draft ends it",
    "this draft ends it by its long id", "this draft gives it up", "no turn of the player", "unread", "unusable"])
def test_without_a_quest_left_to_the_story_the_request_is_what_it_was(open_quest, monkeypatch, case):
    """Byte for byte. A record that cannot be read costs the note and never the turn."""
    import json
    import main
    from utils import quest_record

    game, acts, more = open_quest, [], {}
    side = {"its end names a foe": {"completion": {"version": 1, "resolved": [{"locationId": "RO04", "occupant": "x"}], "impact": "x"}},
            "being there ends it": {"completion": {"version": 1, "visited": ["RO04"], "impact": "Mended."}},
            "elsewhere": {"involvedLocations": ["RO04", "TW001"]}}.get(case, {})
    if case == "being there ends it":
        path = game.root / "modules" / game.module / "module_declaration.json"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), arrivals=["SQ001"])))
    if case == "not begun":
        game.begin([])
    else:
        game.start([{"id": "upper", "label": "Mend the upper forge", "done": {"visited": ["RO04"]}}] if case == "has parts" else (), **side)
    if case in ("over", "failed"):
        game.tell("SQ001", "completed" if case == "over" else "failed")
    elif case.startswith("this draft"):
        acts = [game.report("failed" if "gives" in case else "completed", "quest:%s/SQ001" % game.module if "long" in case else "SQ001")]
    elif case == "no turn of the player":
        more = {"player_turn": False}
    elif case == "unread":
        monkeypatch.setattr(quest_record, "quest_view", lambda *a, **k: None)
    elif case == "unusable":
        monkeypatch.setattr(quest_record, "_played_blocks", lambda *a: 1 / 0)
    game.turn(acts, **more)
    monkeypatch.setattr(main, "_quest_left_open", lambda *a: None)
    game.turn(acts, **more)
    assert game.reads[0] == game.reads[1] and "cannot see its end" not in str(game.reads[0])


@THIRD_SMITHY
def test_such_quests_take_turns_and_a_review_names_one(open_quest):
    """Kits 244 and 247: two such notes in one review misled it, one did not. An adventure nobody ships, with three of them."""
    import json
    from core.managers import checks_state
    from utils.capture.live_provider_call import LiveTurnScope

    game = open_quest
    game.begin([])
    named = {"SQ001": "Mend three forges", "SQ002": "Bring the coke", "SQ003": "Wake the smith"}
    for name in ("module_plot_BU.json", "module_plot.json"):
        path = game.root / "modules" / game.module / name
        plot = json.loads(path.read_text())
        side = plot["plotPoints"][0]["sideQuests"]
        side += [dict(side[0], id=ident, title=named[ident]) for ident in ("SQ002", "SQ003")]
        path.write_text(json.dumps(plot))
    for ident in ("PP001", "SQ001", "SQ003"):
        game.tell(ident, "in progress")
    note = {ident: "R " + _LEFT_OPEN % (title, ident, ident) for ident, title in named.items()}
    line = lambda: [ident.rsplit("/", 1)[1] for ident in checks_state.load_checks_state()["questsAsked"]]
    assert "questsAsked" not in checks_state.load_checks_state()  # an older save
    # Every review of one turn names the same quest, also when the turn is reviewed again.
    scope = LiveTurnScope()
    game.turn([], [], verdicts=(False, True), scope=scope)
    game.turn([], scope=scope)
    assert [read[-3]["content"] for read in game.reads[-3:]] == [note["SQ001"]] * 3 and line() == ["SQ003", "SQ001"]
    # A new one joins at the end, though the adventure lists it before SQ003. Never the main step.
    game.tell("SQ002", "in progress")
    assert [game.hears() for _ in range(5)] == [note[ident] for ident in ("SQ003", "SQ001", "SQ002", "SQ003", "SQ001")]
    # The draft that ends this turn's quest gets no note, not one for another.
    assert game.hears(game.report("completed", "SQ002")) == "R" and line() == ["SQ003", "SQ001", "SQ002"]
    # One that ends another does. What is over is passed by.
    assert game.hears(game.report()) == note["SQ003"]
    game.tell("SQ001", "completed")
    assert [game.hears() for _ in range(3)] == [note[ident] for ident in ("SQ002", "SQ003", "SQ002")]
    # Over before the same turn is reviewed again: nothing is asked.
    scope = LiveTurnScope()
    game.turn([], scope=scope)
    game.tell("SQ003", "completed")
    game.turn([], scope=scope)
    assert [read[-3]["content"] for read in game.reads[-2:]] == [note["SQ003"], "R"]


def test_the_line_of_quests_is_kept_in_the_save(tmp_path, monkeypatch):
    import json
    from core.managers import checks_state

    monkeypatch.chdir(tmp_path)
    ask, path = checks_state.next_to_ask, tmp_path / checks_state.CHECKS_STATE_PATH
    assert ask([]) is None and not path.exists()
    assert [ask(["a", "b"]) for _ in "123"] == ["a", "b", "a"]
    # Two places in turn: whoever is elsewhere keeps its place, so nobody is passed over for good.
    assert [ask(here) for here in (["c"], ["a", "b"], ["c"], ["a", "b"])] == ["c", "b", "c", "a"]
    # A load brings the line of that save back.
    kept = path.read_bytes()
    assert ask(["a", "b", "c"]) == "b"
    path.write_bytes(kept)
    assert ask(["a", "b", "c"]) == "b"
    # A single one writes nothing new; what else the save holds stays.
    before, write = path.read_bytes(), checks_state.write_checks_state
    monkeypatch.setattr(checks_state, "write_checks_state", lambda state: 1 / 0)
    assert ask(["b"]) == "b"
    monkeypatch.setattr(checks_state, "write_checks_state", write)
    for unusable in (None, "a", {"a": 1}, [1, None]):
        state = dict(json.loads(before), questsAsked=unusable, wonResults=["x"])
        path.write_text(json.dumps(state))
        assert ask(["a", "b"]) == "a" and checks_state.load_checks_state() == dict(state, questsAsked=["b", "a"])


@SMITHS
def test_the_quest_is_named_after_the_foes(told_turn, forges):
    game = forges
    game.begin([])
    game.tell("SQ001", "in progress")
    game.turn([])
    assert game.reads[0][-3]["content"] == "R " + _STILL % ("Smiths [%s]" % game.oid) + " " + _FORGES_OPEN


RIVAL = pytest.mark.parametrize("group_game", [("The_Three_Smithies", "RO06", ("Rival", 1, 1))], indirect=True)
TALKS = ("skill:animal-handling", "skill:persuasion", "skill:intimidation")


@pytest.fixture
def rivals(forges):
    """A rival bars the third forge, and a step of the quest can be done by a check on them. `roll` makes one through the
    game's own steps: the game rolls it, or the die waits for the player's word."""
    import json
    from core.managers import checks_runtime, checks_state

    game = forges

    def step(stat, dc=1, room="RO06", foe="RO06", ident="upper", **more):
        done = {"checks": [dict(locationId=room, stat=stat, dc=dc, **more)]}
        if foe:
            done["resolved"] = [{"locationId": foe, "occupant": "rival"}]
        return {"id": ident, "label": "Reach the %s forge" % ident, "done": done}

    def roll(stat, dc=1, waits=False):
        roll = {"characterName": "Mara", "stat": stat, "dc": dc, "reason": "facing the rival"}
        out = checks_runtime.stage_roll_check(roll if waits else dict(roll, roller="engine"))
        if waits:
            assert out["pending"] and checks_runtime.settle_pending_rolls("roll", [])["settled"]
        return [row["dc"] for row, _ in checks_state.kept_checks(checks_state.load_checks_state(), "placeWon")]

    def feels():
        live = json.loads((game.root / "live_state.json").read_text())
        return next(row for row in live["occupants"] if row["id"] == game.oid)["attitude"]

    game.step, game.roll, game.feels = step, roll, feels
    return game


@RIVAL
@pytest.mark.parametrize("waits", [True, False])
@pytest.mark.parametrize("stat", TALKS)
def test_a_won_check_that_a_step_ties_to_a_foe_deals_with_them(rivals, monkeypatch, tmp_path, stat, waits):
    """The owner, 2026-12-22: a foe neutralised without a fight pays. The storyteller need not say so; what it says
    afterwards is taken and pays no more, nor does a second check, a LOAD or a fight after a betrayal."""
    from updates.save_game_manager import SaveGameManager

    game, saves = rivals, SaveGameManager()
    game.begin([game.step(stat), game.step("skill:athletics", foe=None, ident="lower")])
    game.tell("SQ001", "in progress")
    before = game.each()
    made, said = saves.create_save_game("Before the talk.")
    assert made, said
    for turn in range(2):  # played, then loaded and played again
        assert game.each() == before and game.feels() == "hostile"
        assert game.roll(stat, waits=waits) == [1]
        paid = game.each()
        assert [now - then for now, then in zip(paid, before)] == [25 // 2] * 2 and game.feels() == "indifferent"
        if turn == 0:
            loaded, said = saves.restore_save_game(saves.list_save_games()[0]["save_folder"])
            assert loaded, said
    game.roll(stat, waits=waits)
    game.look()
    assert [name for name, state in game.states().items() if state == "completed"] == ["upper"]
    for act in (stand_down(game.oid), befriend(game.oid), GOES(game.oid, "departed", "parley")):
        origin = game.xp.freeze(game.party)
        assert game.xp.problem([act], origin) is None
    assert commit_all(game, [stand_down(game.oid)]) is None
    game.engine('set occupant "%s" attitude hostile;')
    game.roll(stat, waits=waits)
    assert game.fight(1, 1) == 0 and game.each() == paid


def test_the_name_of_a_check_is_read_with_capitals_spaces_and_underlines():
    """Evening 47, calls 420 to 423: the reviewer asked for "skill:Animal Handling", and the question stood on the screen
    without a check behind it (#2577)."""
    from core.nql import checks

    for stat in checks.STATS:
        kind, _, name = stat.partition(":")
        spaced = name.replace("-", " ")
        for said in (stat, stat.upper(), stat.title(), "%s:%s" % (kind, spaced.title()), "%s: %s " % (kind.title(), spaced),
                     " %s :%s" % (kind, name.replace("-", "_"))) if name else (stat, stat.title(), " INITIATIVE "):
            assert checks.stat_id(said) == stat, said
    for odd in ("Animal Handling", "animal-handling", "skill:animalhandling", "skill:animal", "skill:strength", "check:athletics",
                "skill:Animal Handling (Wisdom)", "skill:thieves' tools", "tool:thieves-tools", "skill:", ":", "", "skill::stealth",
                "skill:skill:stealth", "Animal Handling: skill", None, 5, ["skill:stealth"], {"stat": "skill:stealth"}):
        assert checks.stat_id(odd) is None, odd


@RIVAL
@pytest.mark.parametrize("waits", [True, False])
@pytest.mark.parametrize("said", ["skill:Animal Handling", "Skill:animal_handling"])
def test_a_check_named_in_plain_letters_is_the_same_check(rivals, said, waits):
    """The player's die has a check behind it, which does what the step says of it."""
    game = rivals
    game.begin([game.step("skill:animal-handling")])
    game.tell("SQ001", "in progress")
    assert game.roll(said, waits=waits) == [1] and game.feels() == "indifferent"
    game.look()
    assert game.states() == {"upper": "completed"}


@RIVAL
def test_the_player_sees_the_dice_before_the_foe_is_settled(rivals, monkeypatch):
    """A foe without a stat block gets one first, and that can take half a minute."""
    from core.managers import checks_runtime

    game, order = rivals, []
    game.begin([game.step("skill:persuasion")])
    game.tell("SQ001", "in progress")
    settle = game.xp.dealt_with
    monkeypatch.setattr(checks_runtime, "_show_check_receipt", lambda *a, **k: order.append("dice"))
    monkeypatch.setattr(game.xp, "dealt_with", lambda won: (order.append("foe"), settle(won))[1])
    game.roll("skill:persuasion", waits=True)
    assert order == ["dice", "foe"] and game.feels() == "indifferent"


@RIVAL
@pytest.mark.parametrize("case", ["other kind", "lost", "other number", "other room", "nobody named", "foe elsewhere",
                                  "not begun", "step done", "its thing is missing", "no foe any more"])
def test_any_other_check_leaves_the_foe_as_they_are(rivals, monkeypatch, case):
    from core.nql import checks
    from utils import quest_parts

    game, stat, rolls = rivals, "skill:persuasion", [("skill:persuasion", 1)]
    step = game.step(stat)
    if case == "other kind":
        kinds = [kind for kind in checks.STATS if kind not in TALKS and not kind.startswith("save:")]
        step["done"]["checks"] = [{"locationId": "RO06", "stat": kind, "dc": 1} for kind in kinds]
        rolls = [(kind, 1) for kind in ("skill:survival", "skill:nature", "skill:deception", "skill:stealth", "skill:athletics")]
    elif case == "lost":
        step, rolls = game.step(stat, dc=40, missedToo=True), [(stat, 40)]
    elif case == "other number":
        rolls = [(stat, 2)]
    elif case == "other room":
        step = game.step(stat, room="RO05")
    elif case == "nobody named":
        step = game.step(stat, foe=None)
    elif case == "foe elsewhere":
        step = game.step(stat, foe="RO05")
    elif case == "its thing is missing":
        monkeypatch.setattr(quest_parts.Seen, "ready", lambda self, check: False)
    game.begin([step, game.step("skill:athletics", foe=None, ident="lower")])
    if case != "not begun":
        game.tell("SQ001", "in progress")
    if case == "step done":
        game.tell("SQ001.upper", "completed")
    if case == "no foe any more":
        game.engine('set occupant "%s" attitude indifferent;')
    before, felt = game.each(), game.feels()
    for kind, number in rolls:
        game.roll(kind, number)
    assert game.each() == before and game.feels() == felt == ("indifferent" if case == "no foe any more" else "hostile")
    assert game.oid not in game.ledger()["subjects"]


@RIVAL
def test_a_step_that_ends_without_its_check_pays_for_no_foe(rivals):
    """Seat 44: such a step was closed while its beast sat there untouched."""
    game = rivals
    game.begin([game.step("skill:animal-handling")])
    game.tell("SQ001", "in progress")
    before = game.each()
    game.tell("SQ001.upper", "completed")
    game.look()
    assert game.states() == {"upper": "completed"} and game.each() == before and game.feels() == "hostile"


@RIVAL
def test_a_check_stands_when_its_foe_cannot_be_read(rivals, monkeypatch):
    from utils import quest_parts

    game = rivals
    game.begin([game.step("skill:persuasion")])
    game.tell("SQ001", "in progress")
    before = game.each()
    monkeypatch.setattr(quest_parts, "standing", lambda *a, **k: 1 / 0)
    assert game.roll("skill:persuasion") == [1] and game.each() == before


@pytest.fixture
def crowded(rivals):
    """The third forge with others in it. `fill` puts people ({name: how they feel}) and beasts there and ties the named ones
    to the check of the step; `ids` are theirs."""
    import json

    game = rivals
    path = game.root / "modules" / game.module / "areas" / "RO001_BU.json"

    def fill(stat, foes, people=(), beasts=(), dc=1):
        area = json.loads(path.read_text(encoding="utf-8"))
        room = next(room for room in area["locations"] if room["locationId"] == "RO06")
        rival = room["monsters"][0]
        room.update(npcs=[dict(name=name, description="Soot on both hands.", disposition=feels) for name, feels in dict(people).items()],
                    monsters=[dict(rival, name=name) for name in beasts])
        path.write_text(json.dumps(area), encoding="utf-8")
        block = json.loads((game.root / "modules" / game.module / "monsters" / "rival.json").read_text(encoding="utf-8"))
        for name in beasts:
            (game.root / "modules" / game.module / "monsters" / (name.lower() + ".json")).write_text(
                json.dumps(dict(block, name=name)), encoding="utf-8")
        step = game.step(stat, dc=dc)
        slugs = [name.lower().replace(" ", "_") for name in foes]
        step["done"]["resolved"] = [{"locationId": "RO06", "occupant": slug} for slug in slugs]
        game.anew([step, game.step("skill:athletics", foe=None, ident="lower")])
        game.tell("SQ001", "in progress")
        game.ids = {name: "occ:%s/RO06/%s" % (game.module, name.lower().replace(" ", "_")) for name in [*dict(people), *beasts]}
        assert set(feelings()) == set(game.ids)

    def feelings():
        live = json.loads((game.root / "live_state.json").read_text())
        rows = {row["id"]: row for row in live["occupants"]}
        return {name: rows[oid]["attitude"] for name, oid in game.ids.items() if oid in rows}

    def act(action, name, **more):
        assert game.occupants.apply_dm_action(action, dict(occupantId=game.ids[name], **more), "crowd:%s" % name, game.module, "RO06")["ok"]

    game.fill, game.feelings, game.act = fill, feelings, act
    return game


@RIVAL
def test_the_villain_is_not_dealt_with_when_the_player_persuades_the_one_beside_him(crowded):
    """Evening 47, screens 110 to 112: Persuasion DC 13 was asked for a talk with Lysa, and the reeve who stood there too was
    paid for, 100 XP. Later the party really deals with him: that pays, once."""
    from core.managers import checks_runtime

    game, talk = crowded, dict(characterName="Mara", stat="skill:persuasion", dc=13,
                               reason="presenting your plan to protect witnesses and bring them together")
    game.fill("skill:persuasion", ["Reeve Harlan Wexley"], {"Reeve Harlan Wexley": "hostile", "Lysa Crowl": "indifferent"}, dc=13)
    before = game.each()
    assert checks_runtime.stage_roll_check(talk)["pending"] and checks_runtime.settle_pending_rolls("18", [])["settled"]
    assert game.each() == before and game.feelings() == {"Reeve Harlan Wexley": "hostile", "Lysa Crowl": "indifferent"}
    assert game.ids["Reeve Harlan Wexley"] not in game.ledger()["subjects"]
    assert commit_all(game, [stand_down(game.ids["Reeve Harlan Wexley"])]) is None
    assert min(now - then for now, then in zip(game.each(), before)) > 0


HOSTILE, KIND = "hostile", "friendly"


@RIVAL
@pytest.mark.parametrize("stat, foes, people, beasts, dealt", [
    ("skill:persuasion", ["Harl"], {"Harl": HOSTILE}, [], True),
    ("skill:intimidation", ["Harl"], {"Harl": HOSTILE}, [], True),
    ("skill:persuasion", ["Harl"], {"Harl": HOSTILE, "Edda": KIND}, [], False),
    ("skill:intimidation", ["Harl"], {"Harl": HOSTILE, "Edda": HOSTILE}, [], False),
    ("skill:persuasion", ["Harl", "Edda"], {"Harl": HOSTILE, "Edda": HOSTILE}, [], True),
    ("skill:persuasion", ["Harl"], {"Harl": HOSTILE}, ["Boar"], True),
    ("skill:animal-handling", ["Boar"], {"Edda": KIND}, ["Boar"], True),
    ("skill:animal-handling", ["Boar"], {}, ["Boar", "Goat"], False),
    # A foe whom the game keeps as a creature may talk too: then another of that kind could be meant.
    ("skill:persuasion", ["Boar"], {}, ["Boar"], True),
    ("skill:persuasion", ["Boar"], {}, ["Boar", "Goat"], False),
    ("skill:persuasion", ["Boar"], {"Edda": KIND}, ["Boar"], False),
], ids=str)
def test_a_won_check_deals_with_a_foe_only_when_nobody_else_could_be_meant(crowded, stat, foes, people, beasts, dealt):
    game = crowded
    game.fill(stat, foes, people, beasts)
    before, felt = game.each(), game.feelings()
    assert game.roll(stat) == [1]
    assert game.feelings() == {**felt, **({name: "indifferent" for name in foes} if dealt else {})}
    assert (game.each() != before) is dealt
    game.look()
    assert game.states()["upper"] == "completed"  # what the step makes of the check is as it was


@RIVAL
@pytest.mark.parametrize("case, dealt", [
    ("left", True), ("died", True), ("went to the next forge", True), ("joined the hero", True), ("is a companion", True),
    ("left and came back", False), ("the record is gone", False), ("the engine is down", False)])
def test_who_is_there_is_read_when_the_check_is_settled(crowded, monkeypatch, case, dealt):
    """The die was asked for while Edda stood there. What counts is the record at the moment of the answer."""
    import json
    from core.managers import checks_runtime

    game, stat = crowded, "skill:persuasion"
    game.fill(stat, ["Harl"], {"Harl": HOSTILE, "Edda": KIND})
    assert checks_runtime.stage_roll_check(dict(characterName="Mara", stat=stat, dc=1, reason="facing Harl"))["pending"]
    before = game.each()
    if case.startswith("left"):
        game.act("resolveOccupant", "Edda", outcome="departed", reason="went home")
    elif case == "died":
        game.act("resolveOccupant", "Edda", outcome="died", reason="fell ill")
    elif case.startswith("went"):
        game.act("moveOccupant", "Edda", locationId="RO05")
    elif case == "joined the hero":
        reply = game.occupants.request('resolve occupant "%s" as joined because "came along";' % game.ids["Edda"], "crowd:joins")
        assert reply["ok"], reply
    if case in ("joined the hero", "is a companion"):
        game.party.update(partyNPCs=[dict(name="Edda", occupantId=game.ids["Edda"])])
        (game.root / "party_tracker.json").write_text(json.dumps(game.party))
        (game.root / "characters" / "edda.json").write_text(json.dumps(
            dict(name="Edda", level=1, experience_points=0, hitPoints=9, maxHitPoints=9)))
    if case.endswith("came back"):
        reply = game.occupants.request('return occupant "%s" from departed "went home";' % game.ids["Edda"], "crowd:back")
        assert reply["ok"], reply
    read = game.occupants.request
    if case.startswith("the "):
        answer = None if case == "the record is gone" else {"ok": False}
        monkeypatch.setattr(game.occupants, "request", lambda *a, **k: answer if k.get("view") and not a else read(*a, **k))
    assert checks_runtime.settle_pending_rolls("20", [])["settled"]
    assert (game.feelings()["Harl"], game.each() != before) == (("indifferent", True) if dealt else ("hostile", False))


def _with_a_guard(game):
    """The Rival at RO06 guards the upper forge, and lets the party pass who answers a riddle."""
    import json

    path = game.root / "modules" / game.module / "module_declaration.json"
    declared = json.loads(path.read_text(encoding="utf-8"))
    declared["puzzles"] = [{"id": "riddle", "locationId": "RO06", "label": "The riddle",
                            "rewardOccupant": {"id": "rival", "resolution": "standDown"}}]
    path.write_text(json.dumps(declared), encoding="utf-8")

    def solve():
        act = {"action": "resolvePuzzle", "parameters": {"puzzleId": "riddle"}}
        origin, reply = game.xp.freeze(game.party), json.dumps({"narration": "Well said.", "actions": [act]})
        assert game.xp.problem([act], origin) is None
        game.xp.commit_puzzle(reply, 0, game.xp.Approval(reply, origin), current=lambda: None)

    return solve


GUARD = {"resolved": [{"locationId": "RO06", "occupant": "rival"}]}
TALKED_DOWN = {"resolved": [{"locationId": "RO06", "occupant": "rival", "standsDown": True}]}


@RIVAL
@pytest.mark.parametrize("done", [GUARD, {"solved": ["riddle"]}], ids=["foe", "puzzle"])
@pytest.mark.parametrize("way", ["fight", "departed", "riddle", "fled", "fight, then riddle", "fled, then riddle"])
def test_a_foe_and_its_puzzle_are_one_deed_of_a_quest(forges, done, way):
    """Kit 189: the last fight won, the last quest stayed open, for only the puzzle was its deed; and the puzzle was
    refused, for the foe was gone. Whoever fled can come back: that is the storyteller's to say. Paid once."""
    game, solve = forges, _with_a_guard(forges)
    game.begin([{"id": "upper", "label": "Reach the upper forge", "done": done}])
    game.tell("SQ001", "in progress")
    before, paid = game.each(), 0
    if way.startswith("fight"):
        paid = game.fight(1, 1)
    elif way.startswith("departed"):
        assert game.settle() is None
    elif way.startswith("fled"):
        assert game.settle(None, "fled", None) is None
    if way.endswith("riddle"):
        solve()
        assert "riddle" in game.xp.solved_puzzles(game.module)
    game.look()
    assert game.states() == {"upper": "unstarted" if way == "fled" else "completed"}
    assert paid * 2 + sum(game.each()) - sum(before) in (24, 25)  # one bandit, whatever was done, and never twice


@RIVAL
def test_a_foe_and_its_puzzle_stay_two_deeds_where_the_author_wrote_two(forges):
    """One step ends with the riddle and another with the guard: neither does the other."""
    game, solve = forges, _with_a_guard(forges)
    game.begin([{"id": "words", "label": "Answer the riddle", "done": {"solved": ["riddle"]}},
                {"id": "guard", "label": "Be rid of the guard", "done": GUARD}])
    game.tell("SQ001", "in progress")
    solve()
    game.look()
    assert game.states() == {"words": "completed", "guard": "unstarted"}
    game.fight(1, 1)
    game.look()
    assert game.states() == {"words": "completed", "guard": "completed"}


@pytest.mark.parametrize("group_game", [("The_Three_Smithies", "RO06", ("Rival", number, number)) for number in (1, 2)], indirect=True)
@pytest.mark.parametrize("form", ["parts", "completion"])
@pytest.mark.parametrize("attitude", ["indifferent", "friendly"])
def test_a_foe_who_stands_down_ends_the_step_once_and_for_good(forges, attitude, form):
    """The owner wants trouble settled by talk to count: it was paid, and the quest stayed open. Read from the engine's
    own record of the settlement; an attitude alone is none."""
    from utils import quest_record

    game = forges
    if form == "parts":
        game.begin([{"id": "upper", "label": "Reach the upper forge", "done": TALKED_DOWN}])
    else:
        game.begin([], completion={"version": 1, "impact": "The way is free.", **TALKED_DOWN})
    game.tell("SQ001", "in progress")
    state = lambda: quest_record.quest_view(game.module)["SQ001"]["status"]  # noqa: E731
    before = game.each()
    game.engine('set occupant "%s" attitude friendly;')  # no settlement: the word of nobody who was paid for it
    game.look()
    assert state() == "started" and game.each() == before
    game.engine('set occupant "%s" attitude hostile;')
    assert commit_all(game, [stand_down(game.oid, attitude)]) is None
    game.engine('set occupant "%s" attitude hostile;')  # hostile again before the game looks, and after
    game.look()
    assert state() == "completed" and sum(game.each()) - sum(before) in (24, 25, 50)  # one bandit, or two
    game.quests.settle()  # and the quest's own pay
    paid = game.each()
    game.engine('set occupant "%s" attitude friendly;')
    game.engine('set occupant "%s" attitude hostile;')
    game.look(), game.quests.settle()
    assert state() == "completed" and game.each() == paid


@RIVAL
def test_a_foe_whose_worth_nobody_knows_ends_the_step_by_standing_down(forges):
    """Nothing is paid then, and the record of it is another one."""
    game = forges
    (game.root / "modules" / game.module / "monsters" / "rival.json").unlink()
    game.begin([{"id": "upper", "label": "Reach the upper forge", "done": TALKED_DOWN}])
    game.tell("SQ001", "in progress")
    assert commit_all(game, [stand_down(game.oid)]) is None and "subjects" in game.ledger() and game.ledger()["owed"] == [game.oid]
    game.look()
    assert game.states() == {"upper": "completed"}


@RIVAL
@pytest.mark.parametrize("link", [None, "terminal", "standDown"])
@pytest.mark.parametrize("form", ["foe", "puzzle", "completion"])
def test_a_truce_ends_only_a_step_whose_author_says_so(forges, form, link):
    """A truce with the villain is not "Defeat the villain", and his author wrote no more than his name. Only the mark
    says that it is enough. A puzzle that makes him stand down does not: there are old adventures with such puzzles."""
    import json
    from utils import quest_record

    game = forges
    if link:
        _with_a_guard(game)
        path = game.root / "modules" / game.module / "module_declaration.json"
        declared = json.loads(path.read_text(encoding="utf-8"))
        declared["puzzles"][0]["rewardOccupant"]["resolution"] = link
        path.write_text(json.dumps(declared), encoding="utf-8")
    if form == "completion":
        game.begin([], completion={"version": 1, "impact": "The way is free.", **GUARD})
    else:
        game.begin([{"id": "upper", "label": "Reach the upper forge", "done": GUARD if form == "foe" else {"solved": ["riddle"]}}])
    game.tell("SQ001", "in progress")
    assert commit_all(game, [stand_down(game.oid)]) is None
    game.look()
    assert quest_record.quest_view(game.module)["SQ001"]["status"] == ("started")


@pytest.mark.parametrize("group_game", [("The_Three_Smithies", "RO06", ("Rival", 2, 2))], indirect=True)
def test_one_of_two_foes_talked_into_leaving_is_no_truce_with_the_other(forges):
    game = forges
    game.begin([{"id": "upper", "label": "Reach the upper forge", "done": TALKED_DOWN}])
    game.tell("SQ001", "in progress")
    assert game.settle(1) is None and game.each() != [0, 0]
    game.look()
    assert game.states() == {"upper": "unstarted"}
    assert commit_all(game, [stand_down(game.oid)]) is None
    game.look()
    assert game.states() == {"upper": "completed"}


@pytest.mark.parametrize("group_game", [("The_Thornwood_Watch", "TW05")], indirect=True)
def test_no_shipped_step_ends_with_a_truce(quest_game):
    """Whatever an adventure of ours asks for by the name of a foe, it asks for the end of them."""
    import json
    import pathlib
    from utils import quest_parts, quest_record

    for module in ("The_Thornwood_Watch", "Keep_of_Doom"):
        folder = pathlib.Path(__file__).resolve().parents[1]
        plot = json.loads((folder / "modules" / module / "module_plot_BU.json").read_text(encoding="utf-8"))
        rows = [row for _, block in quest_record._played_blocks(plot, module, folder) for row in block.get("resolved") or []]
        rows += [row for own in quest_record.played_parts(folder, module).values() for part in own.values()
                 for row in quest_parts.ways(part).get("resolved", ())]
        assert rows and not any("standsDown" in row for row in rows)


@RIVAL
@pytest.mark.parametrize("done", [GUARD, {"solved": ["riddle"]}, None], ids=["foe", "puzzle", "completion"])
def test_a_won_fight_ends_the_step_though_the_xp_record_cannot_be_read(forges, done):
    from utils import quest_record

    game = forges
    _with_a_guard(game)
    if done:
        game.begin([{"id": "upper", "label": "Reach the upper forge", "done": done}])
    else:
        game.begin([], completion={"version": 1, "impact": "The way is free.", **GUARD})
    game.tell("SQ001", "in progress")
    game.fight(1, 1)
    (game.root / "modules" / "event_xp.json").write_text('{"version": 1, "subjects": {"occ:x": {"xp": "many"}}}', encoding="utf-8")
    game.look()
    assert quest_record.quest_view(game.module)["SQ001"]["status"] == "completed"


@RIVAL
@pytest.mark.parametrize("done, how, shown", [
    (TALKED_DOWN, "truce", False), (TALKED_DOWN, "word", True),
    (GUARD, "riddle", False), ({"solved": ["riddle"], **GUARD}, "riddle", False), (GUARD, "fight", True), (GUARD, "word", True),
    ({"solved": ["riddle"]}, "riddle", True),  # its writer was not told of the foe
    ({"checks": [{"locationId": "RO06", "stat": "skill:athletics", "dc": 12}], **GUARD}, "riddle", True)])  # told that they may be here
def test_no_finished_text_tells_of_a_foe_as_gone_who_stands_there(forges, done, how, shown):
    import json
    from utils import completed_scenes

    game, solve = forges, _with_a_guard(forges)
    game.begin([{"id": "upper", "label": "Reach the upper forge", "locationId": "RO06", "done": done}])
    game.tell("SQ001", "in progress")
    text = "The forge is quiet, and its door stands open."
    (game.root / "modules" / game.module / completed_scenes.PLACES_FILE).write_text(json.dumps(dict(
        completed_scenes.no_places(), places=[dict(locationId="RO06", after=["SQ001.upper"], description=text, dmInstructions="All is done here.")])), encoding="utf-8")
    see = lambda: completed_scenes.project(game.module, dict(locationId="RO06", description="Somebody bars the forge.", dmInstructions="They ask a riddle."))["description"]  # noqa: E731
    assert see() != text
    dict(truce=lambda: commit_all(game, [stand_down(game.oid)]), riddle=solve, fight=lambda: game.fight(1, 1), word=lambda: game.tell("SQ001.upper", "completed"))[how]()
    game.look()
    assert game.states() == {"upper": "completed"} and (see() == text) is shown
    game.engine('resolve occupant "%s" as departed because "gone";') if how != "fight" else None
    assert see() == text


@RIVAL
def test_the_puzzle_of_a_foe_who_went_unpaid_pays_nothing(forges):
    """The record has them gone and nobody was paid for it: the riddle is solved, and is no way to the pay."""
    game, solve = forges, _with_a_guard(forges)
    before = game.each()
    game.engine('resolve occupant "%s" as departed because "gone";')
    solve()
    assert "riddle" in game.xp.solved_puzzles(game.module) and game.each() == before


@RIVAL
def test_a_foe_whom_two_main_steps_meet_is_not_over_with_the_puzzle(forges):
    from utils import quest_record

    _with_a_guard(forges)
    step = lambda ident, form="completion": dict(id=ident, title=ident, **(  # noqa: E731
        dict(completion=dict(GUARD, version=1)) if form == "completion" else dict(parts=[dict(id="d1", label="Pass the guard", done=GUARD)])))
    pairs = lambda *idents: quest_record._puzzles_of_foes({"plotPoints": [step(i) for i in idents]}, forges.module, ".")  # noqa: E731
    assert pairs("PP001") == [("riddle", "RO06", "rival")] and pairs("PP001", "PP002") == []
    for forms in (("parts", "completion"), ("parts", "parts")):
        plot = {"plotPoints": [step(ident, form) for ident, form in zip(("PP001", "PP002"), forms)]}
        assert quest_record._puzzles_of_foes(plot, forges.module, ".") == []


@RIVAL
@pytest.mark.parametrize("linked", [True, False])
def test_a_step_that_names_only_a_foe_ends_with_the_puzzle_of_that_foe(forges, linked):
    """The same for `completion`, the form of a step without parts; without the link nothing changes."""
    import json
    from utils import quest_record

    game, solve = forges, _with_a_guard(forges)
    path = game.root / "modules" / game.module / "module_declaration.json"
    if not linked:
        declared = json.loads(path.read_text(encoding="utf-8"))
        declared["puzzles"][0].pop("rewardOccupant")
        declared["puzzles"][0]["xpTier"] = "minor"
        path.write_text(json.dumps(declared), encoding="utf-8")
    game.begin([], completion={"version": 1, "impact": "The way is free.", **GUARD})
    game.tell("SQ001", "in progress")
    solve()
    assert game.look() == (["SQ001"] if linked else [])


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_a_quest_with_parts_closes_with_its_last_one(forges):
    """Three forges to mend. The engine keeps one entry for each; the quest is completed, and paid once, when the
    last is done, and a word too early changes nothing and costs no new draft."""
    from core.managers import checks_state
    from utils import quest_parts, quest_record

    game = forges
    game.begin([{"id": "upper", "label": "Mend the upper forge", "done": {"checks": [
                    {"locationId": "RO04", "stat": "skill:athletics", "dc": 12}]}},
                {"id": "river", "label": "Mend the river forge", "done": {"checks": [
                    {"locationId": "RO05", "stat": "skill:arcana", "dc": 12},
                    {"locationId": "RO05", "stat": "skill:religion", "dc": 12, "missedToo": True}]}},
                {"id": "gate", "label": "Mend the gate forge"}])
    # A deed done before anybody asked for it counts, but it does not offer the quest: that is the storyteller's.
    checks_state.add_result("a roll", won=_won(game.module, "RO04"))
    assert game.look() == [] and game.states()["upper"] == "completed"
    assert game.row()["status"] == "not started" and quest_parts.journal(game.module) == {}
    (game.root / "live_state.json").unlink()
    checks_state.write_checks_state(checks_state._empty())
    quest_record._VIEW_CACHE.clear()
    assert game.occupants.request(view=("loc:%s/RO06" % game.module,))["ok"] and quest_record.quest_view(game.module, create=True)
    # A reader of the plot sees the quest as before: no parts, none of them a requirement, ready to begin.
    row = game.row()
    assert "parts" not in row and row["requires"] == row["open"] == [] and row["ready"] is True
    assert game.states() == dict.fromkeys(("upper", "river", "gate"), "unstarted")
    assert game.look() == [] and quest_parts.journal(game.module) == {}
    # What is told of a part that is not done belongs to the quest.
    assert game.tell("SQ001.gate", "in progress", impact="The smith asked for help.")["outcome"] == "applied"
    assert game.row()["status"] == "in progress" and game.row()["ready"] is True
    assert game.states()["gate"] == "unstarted"

    early = game.tell("SQ001", "completed", impact="All three burn.")
    assert early == {"ok": True, "outcome": "no_change", "ident": "SQ001", "correction": None}
    assert game.tell("SQ001", "completed", aheadReason="They say so.")["outcome"] == "no_change"
    assert not quest_record.refused({"plotPointId": "SQ001", "newStatus": "completed"}, game.module)
    assert game.row()["status"] == "in progress" and "All three burn." not in str(game.row()["log"])

    # Another place, skill or DC is another deed; the right one closes the part and nothing else.
    for other in (_won(game.module, "RO05"), _won(game.module, "RO04", dc=10), _won(game.module, "RO04", "skill:arcana"),
                  _won("Some_Other_Module", "RO04"), _won(game.module, "RO04", missed=True)):
        checks_state.add_result("a roll", won=other)
    assert game.look() == [] and set(game.states().values()) == {"unstarted"}
    checks_state.add_result("a roll", won=_won(game.module, "RO04"))
    assert game.look() == [] and game.states() == {"upper": "completed", "river": "unstarted", "gate": "unstarted"}
    assert game.journals == []
    rows = quest_parts.journal(game.module)["SQ001"]
    assert rows == [{"label": "Mend the upper forge", "state": "done"}, {"label": "Mend the river forge", "state": "open"},
                    {"label": "Mend the gate forge", "state": "open"}]
    # The storyteller reports the one that only they can see, and says it twice.
    assert game.tell("SQ001.gate", "completed")["outcome"] == "applied"
    assert game.tell("SQ001.gate", "completed")["outcome"] == "no_change"
    assert game.row()["status"] == "in progress" and game.xp_of() == [0, 0]
    # A missed check does the last one here, at a price; the quest closes in the same pass and is paid once.
    checks_state.add_result("a roll", won=_won(game.module, "RO05", "skill:religion", missed=True))
    assert game.look() == ["SQ001"] and game.journals == [game.module]
    game.quests.settle()
    assert game.row()["status"] == "completed" and game.xp_of() == [100, 100]
    (note,) = checks_state.consume_quest_notes(1)
    assert note.startswith("QUEST: SQ001 is complete in the quest record")
    assert game.tell("SQ001", "completed")["outcome"] == "no_change"
    assert game.look() == [] and quest_parts.journal(game.module) == {}
    game.quests.settle()
    assert game.xp_of() == [100, 100]


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_a_later_deed_brings_the_ones_it_needs(forges):
    """The bellows are mended with the hide: who mended them has found it, whoever saw that. A part that the
    storyteller opens again stays open."""
    import json
    from core.managers import checks_state
    from utils import quest_parts

    game = forges
    parts = [{"id": "ask", "label": "Ask what the river forge needs"},
             {"id": "hide", "label": "Find a whole tanned hide", "after": ["ask"]},
             {"id": "bellows", "label": "Mend the bellows", "after": ["hide"], "done": {"checks": [
                 {"locationId": "RO05", "stat": "skill:sleight-of-hand", "dc": 12}]}},
             {"id": "gate", "label": "Mend the gate forge"}]
    game.begin(parts)
    faults = lambda *after: quest_parts.faults(_forges([dict(parts[0], after=after[0]), *parts[1:]]), {}, None, (), ())  # noqa: E731
    known = quest_parts.faults(_forges(parts), {}, None, (), ())
    for odd in ("ask", ["ask"], ["Gate"], ["gate", "gate"], ["SQ001.gate"], [7], [["gate"]], None, ["bellows"]):
        assert any("`after`" in line and "SQ001.ask" in line for line in faults(odd)), odd
    assert faults(["gate"]) == known and not any("`after`" in line for line in known)
    assert game.tell("SQ001.hide", "completed")["outcome"] == "applied" and game.look() == []
    assert game.states() == dict(ask="completed", hide="completed", bellows="unstarted", gate="unstarted")
    game.tell("SQ001.ask", "reopened"), game.look()
    assert game.states()["ask"] == "started"
    checks_state.add_result("a roll", won=_won(game.module, "RO05", "skill:sleight-of-hand"))
    assert game.look() == [] and game.states()["ask"] == "started" and game.states()["bellows"] == "completed"
    game.tell("SQ001.ask", "completed")
    assert game.tell("SQ001.gate", "completed", impact="Tolm lights the gate forge.")["outcome"] == "applied"
    game.look()
    assert game.row()["status"] == "completed"

    # Whoever closed it first, what the storyteller opens again stays open.
    game.anew(parts)
    game.tell("SQ001.ask", "completed"), game.tell("SQ001.ask", "reopened"), game.tell("SQ001.hide", "completed")
    game.look()
    assert game.states()["ask"] == "started" and game.states()["hide"] == "completed"
    # The last deed closes them all, and the quest ends with its own words, not with those of the deeds before it.
    game.anew([{"id": "bellows", "label": "Mend the bellows", "after": ["hide"]}] + parts[:2])
    assert game.tell("SQ001.bellows", "completed", impact="Dagny's bellows breathe again.")["outcome"] == "applied"
    game.look()
    assert game.row()["status"] == "completed" and set(game.states().values()) == {"completed"}
    assert game.row()["log"][-1]["text"] == "Dagny's bellows breathe again.", json.dumps(game.row()["log"])


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_a_check_is_a_deed_only_after_what_its_part_needs(forges):
    """The same check that mends the bellows is won for feeling them over, before anybody has the hide."""
    import json
    from core.managers import checks_state
    from core.nql.item_catalog import module_catalog_id
    from utils import quest_parts

    game = forges
    at = lambda stat: {"checks": [{"locationId": "RO05", "stat": "skill:" + stat, "dc": 12}]}  # noqa: E731
    parts = [{"id": "bellows", "label": "Mend the bellows", "after": ["hide"], "done": at("sleight-of-hand")},
             {"id": "ask", "label": "Ask what the river forge needs"},
             {"id": "hide", "label": "Find a whole tanned hide", "after": ["ask"], "done": dict(at("survival"), found=["iron_charm"])},
             {"id": "gate", "label": "Mend the gate forge"}]

    def win(*stats, why=""):
        for stat in stats:
            row = _won(game.module, "RO05", "skill:" + stat)
            checks_state.add_result("a roll", won=dict(row, reason=why or row["reason"]))
        assert game.look() == []
        return [key for key, status in game.states().items() if status == "completed"]

    game.begin(parts)
    game.tracker(world={"currentLocationId": "RO05"})
    assert win("sleight-of-hand", why="feeling the bellows over") == []  # nobody has asked for anything yet
    game.tell("SQ001", "in progress")
    told = lambda: [' Here "%s"' % row["label"] in side for side in quest_parts.notes(game.module) for row in (parts[0], parts[2])]  # noqa: E731
    assert win("sleight-of-hand", why="looking for a loose plate") == [] and told() == [False, True] * 2
    # What was won before does not count now either; the next one does, for the same words too.
    assert win("survival") == ["ask", "hide"] and win() == ["ask", "hide"] and told() == [True, False] * 2
    assert win("sleight-of-hand", why="feeling the bellows over") == ["bellows", "ask", "hide"]
    state = checks_state.load_checks_state()
    assert state["placeNumbers"] == {"placeWon": [2, 3, 4]} and state["placeCount"] == 4
    assert all(set(row) == {"stat", "total", "dc", "reason", "place", "placeName", "logged"} for row in state["placeWon"])

    # Two in one turn: in their order both are deeds, the other way round only the first need is.
    game.anew(parts)
    assert win("survival", "sleight-of-hand") == ["bellows", "ask", "hide"]
    game.anew(parts)
    assert win("sleight-of-hand", "survival") == ["ask", "hide"] and win() == ["ask", "hide"]
    # Found once is found: a second search changes nothing.
    game.anew(parts)
    for stat, why in (("survival", "the hide"), ("sleight-of-hand", "sewing it on"), ("survival", "a second hide")):
        checks_state.add_result("a roll", won=dict(_won(game.module, "RO05", "skill:" + stat), reason=why))
    assert win() == ["bellows", "ask", "hide"]
    game.anew(parts)
    assert win("sleight-of-hand", "survival") == ["ask", "hide"]
    assert win("sleight-of-hand") == ["bellows", "ask", "hide"]
    # The hide came in a way without a check, told or on record.
    game.anew(parts)
    assert win("sleight-of-hand") == [] and game.tell("SQ001.hide", "completed")["outcome"] == "applied"
    assert win() == ["ask", "hide"] and win("sleight-of-hand") == ["bellows", "ask", "hide"]
    game.anew(parts)
    checks_state.add_result("a roll", won=_won(game.module, "RO05", "skill:sleight-of-hand"))
    pack, charm = game.root / "characters/mara.json", module_catalog_id(game.module, "iron_charm")
    before = pack.read_bytes()
    pack.write_text(json.dumps(dict(json.loads(before), acquisitions=[
        {"catalogId": charm, "quantity": 1, "source": {"locationId": "RO05"}}])))
    assert win() == ["bellows", "ask", "hide"]
    pack.write_bytes(before)
    # Only what the game can see is waited for, and the storyteller may tell the later one alone.
    game.anew([parts[0], dict(parts[2], done={}, after=[]), *parts[1:2], parts[3]])
    assert win("sleight-of-hand") == ["bellows", "hide"]
    game.anew(parts)
    assert game.tell("SQ001.bellows", "completed")["outcome"] == "applied" and win() == ["bellows", "ask", "hide"]
    # Opened again, it waits for a new one; so does what comes after it.
    game.anew(parts)
    assert win("survival") == ["ask", "hide"] and game.tell("SQ001.hide", "reopened")["outcome"] == "applied"
    assert win("sleight-of-hand") == ["ask"] and game.tell("SQ001.hide", "completed")["outcome"] == "applied"
    assert win() == ["ask", "hide"] and win("sleight-of-hand") == ["bellows", "ask", "hide"]
    # Kept by a game that did not count them yet: they come before all others.
    old = {"placeWon": ["a", "b", "c"], "placeNumbers": {"placeWon": [7]}}
    assert checks_state.kept_checks(old, "placeWon") == [("a", 0), ("b", 0), ("c", 7)]
    assert checks_state.kept_checks({}, "placeWon") == checks_state.kept_checks({"placeWon": []}, "placeWon") == []


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_every_finished_part_has_its_own_text_for_the_room(forges):
    """Two deeds in one room: after the first the author's words for it, after the second those for both, and what
    either took away stays away. Another quest with words for the same room takes them from all. A game begun without
    the parts has no words to choose."""
    import copy
    import json
    from utils import completed_scenes, quest_record

    game = forges
    scene = lambda text, **more: dict(locationId="RO04", description=text, omit=dict(dcChecks=[0]), **more)  # noqa: E731
    parts = [{"id": "upper", "label": "Mend the upper forge", "completedScenes": [scene("The upper forge burns.")]},
             {"id": "bell", "label": "Hang the forge's bell", "completedScenes": [
                 dict(scene("The upper forge burns, and its bell rings."), omit=dict(dcChecks=[0, 1]))]},
             {"id": "gate", "label": "Mend the gate forge"}]
    room = dict(locationId="RO04", description="Cold.", dcChecks=["Athletics DC 12: Heave", "Athletics DC 10: Hang", "Arcana DC 9: Read"])
    see = lambda: (lambda view: (view["description"], len(view["dcChecks"])))(  # noqa: E731
        completed_scenes.project(game.module.replace("_", " "), room))
    game.begin(parts)
    assert see() == ("Cold.", 3)
    game.tell("SQ001.upper", "completed")
    assert see() == ("The upper forge burns.", 2)
    game.tell("SQ001.bell", "completed")
    assert see() == ("The upper forge burns, and its bell rings.", 1)
    game.tell("SQ001.upper", "reopened")
    assert see() == ("The upper forge burns, and its bell rings.", 1)
    game.tell("SQ001.bell", "reopened")
    assert see() == ("Cold.", 3)
    for ident in ("upper", "bell", "gate"):
        game.tell("SQ001." + ident, "completed")
    game.look()
    assert game.row()["status"] == "completed" and see() == ("The upper forge burns, and its bell rings.", 1)
    # In any order: the last of the list tells the room, and nothing that the other one took away comes back.
    own = [dict(parts[0], completedScenes=[dict(scene("The upper forge burns."), omit=dict(dcChecks=[0], features=[1]))]),
           dict(parts[1], completedScenes=[dict(scene("The bell rings."), omit=dict(dcChecks=[1]))]), parts[2]]
    room["features"] = ["Anvil", "Cold hearth"]
    left = lambda: [completed_scenes.project(game.module, room)[key] for key in ("description", "dcChecks", "features")]  # noqa: E731
    game.anew(own)
    game.tell("SQ001.bell", "completed")
    assert left() == ["The bell rings.", [room["dcChecks"][0], room["dcChecks"][2]], room["features"]]
    game.tell("SQ001.upper", "completed")
    assert left() == ["The bell rings.", room["dcChecks"][2:], ["Anvil"]]
    del room["features"]
    game.anew([dict(row, completedScenes=[{k: v for k, v in s.items() if k != "omit"} for s in row.get("completedScenes", [])])
               for row in own])
    game.tell("SQ001.bell", "completed"), game.tell("SQ001.upper", "completed")
    assert see() == ("The bell rings.", 3)
    game.begin(parts, completedScenes=[scene("Three forges burn.")])
    for ident in ("upper", "bell", "gate"):
        game.tell("SQ001." + ident, "completed")
    assert see() == ("Three forges burn.", 2)
    plot = _forges(parts)
    folder = game.root / "modules" / game.module
    for row in plot["plotPoints"][0]["sideQuests"]:
        del row["parts"]
    (folder / "module_plot.json").write_text(json.dumps(plot))
    (folder / "module_plot_BU.json").write_text(json.dumps(_forges(parts)))
    assert quest_record.played_parts(".", game.module) == {} and see() == ("Cold.", 3)
    (folder / "module_plot_BU.json").write_text(json.dumps(_forges([parts[0], parts[2]])))
    assert see() == ("The upper forge burns.", 2)
    plot = _forges(copy.deepcopy(parts))
    plot["plotPoints"][0]["completedScenes"] = [scene("The road is clear.")]
    assert completed_scenes.clean_scenes(plot, ["RO04"]) == ["PP001", "SQ001.upper", "SQ001.bell"]
    parts[0]["completedScenes"] *= 2
    assert completed_scenes.clean_scenes(_forges(parts), ["RO04"]) == ["SQ001.upper", "SQ001.upper", "SQ001.bell"]


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_what_a_finished_deed_brings_to_a_place_is_told_once(forges, monkeypatch):
    """The author's line follows the arrival text the first time the party comes there with the deed done, while the
    one it warns of is still there. Not before, not twice, and not after a road that was walked in between."""
    import copy
    import main
    from pathlib import Path
    from core.nql import occupants
    from core.validation.validate_module_files import ModuleValidator
    from utils import completed_scenes

    game = forges
    line = "Smoke rises over the Upper Forge again. The thieves on this road have seen it too."
    parts = [{"id": "upper", "label": "Mend the upper forge", "completedScenes": [
                 dict(locationId="RO06", description="The road.", onArrival=dict(text=line))]},
             {"id": "gate", "label": "Mend the gate forge"}]
    journal, here = [], []
    monkeypatch.setattr(occupants, "view", lambda places, **kw: [dict(id=places[0], present=[
        dict(id="occ:%s/RO06/%s" % (game.module, name)) for name in here])])
    ask = occupants.request
    monkeypatch.setattr(occupants, "request", lambda *a, **kw: dict(ok=True, journal=dict(entries=[
        e for e in journal if e["place"] == kw["journal_view"]["place"]])) if "journal_view" in kw else ask(*a, **kw))
    party = dict(module=game.module.replace("_", " "), worldConditions=dict(currentLocationId="RO06"))
    told = lambda text="You arrive.\n": main._append_transition_outcomes(text, dict(), party)  # noqa: E731

    def left(room, tick):
        journal.append(dict(kind="departure", place=occupants.place_id(game.module, room), tick=tick))

    game.begin(parts)
    assert told() == "You arrive.\n"
    game.tell("SQ001.upper", "completed")
    since = completed_scenes.quest_record.quest_view(game.module)["SQ001.upper"]["log"][-1]["tick"]
    left("RO06", since - 1), left("RO05", since + 1)
    assert told() == "You arrive.\n\n" + line
    monkeypatch.setattr(main, "_transition_outcome_lines", lambda *a: ["Kira comes with you."])
    assert told() == "You arrive.\n\n" + line + "\n\nKira comes with you."
    party["worldConditions"]["currentLocationId"] = "RO05"
    assert told() == "You arrive.\n\nKira comes with you."
    party["worldConditions"]["currentLocationId"] = "RO06"
    left("RO06", since)
    assert told() == "You arrive.\n\nKira comes with you."
    journal.clear()
    game.tell("SQ001.upper", "reopened")
    assert line not in told()

    watched = copy.deepcopy(parts)
    watched[0]["completedScenes"][0]["onArrival"]["present"] = ["thief", "thief_chief"]
    game.begin(watched)
    game.tell("SQ001.upper", "completed")
    assert line not in told()  # whom it warns of is gone
    check = ModuleValidator(game.root / "modules" / game.module, Path(main.__file__).parent / "schemas")
    check.validate_typed_facts()
    assert "SQ001.upper: 'thief_chief' is not an occupant of RO06" in check.results["typed_facts"]["errors"]
    here.append("thief_chief")
    assert line in told()
    for odd in (dict(text=""), dict(text="x" * 241), dict(text="Rauch \u00fcber"), dict(text=line, present=[]), dict(text=line, present="thief"),
                dict(text=line, who=["thief"]), dict(present=["thief"]), line, None):
        plot = _forges(copy.deepcopy(parts))
        plot["plotPoints"][0]["sideQuests"][0]["parts"][0]["completedScenes"][0]["onArrival"] = odd
        assert completed_scenes.clean_scenes(plot, ["RO06"]) == ["SQ001.upper"], odd
    assert completed_scenes.clean_scenes(_forges(copy.deepcopy(watched)), ["RO06"]) == []
    assert main._append_transition_outcomes("You arrive.", dict(), None) == "You arrive.\n\nKira comes with you."


@pytest.mark.parametrize("order", [("SQ001.gate", "SQ001"), ("SQ001", "SQ001.gate")])
@pytest.mark.parametrize("leaving", [False, True])
@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_the_last_part_and_its_quest_in_one_reply(forges, order, leaving):
    """Whichever comes first, at the place or with the move away: both are completed, one payment, nothing refused."""
    from core.managers import checks_state
    from utils import quest_record

    game = forges
    game.begin([{"id": "upper", "label": "Mend the upper forge"}, {"id": "gate", "label": "Mend the gate forge"}])
    assert game.tell("SQ001.upper", "completed")["outcome"] == "applied"
    if leaving:
        staged = [quest_record.prepare_travel_update({"plotPointId": ident, "newStatus": "completed", "plotImpact": "It burns."},
                                                     "leave:" + ident, game.module) for ident in order]
        for receipt in staged:
            game.look()  # the arrival's own pass runs before each
            assert quest_record.apply_travel_receipt(receipt) == "committed"
    else:
        assert all(game.tell(ident, "completed")["ok"] for ident in order)
    game.look(), game.quests.settle()
    assert game.row()["status"] == "completed" and set(game.states().values()) == {"completed"}
    assert game.xp_of() == [100, 100] and not [note for note in checks_state.consume_quest_notes(1) if "refused" in note]


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_a_part_is_done_by_what_the_game_has_on_record(forges):
    """A thing handed over, a thing taken, a foe gone and a puzzle solved each close their part, where they happened."""
    import json
    from core.nql import things
    from core.nql.item_catalog import module_catalog_id
    from utils import quest_parts

    game = forges
    crystal, charm = (module_catalog_id(game.module, key) for key in ("harmonic_crystal", "iron_charm"))
    assert crystal and charm
    game.begin([{"id": "hide", "label": "Hand over the hide", "done": {"handedOver": [
                    {"itemKey": "harmonic_crystal", "locationId": "RO06"}]}},
                {"id": "charm", "label": "Find the charm", "done": {"found": ["iron_charm"]}},
                {"id": "thief", "label": "Deal with the thief", "done": {"resolved": [{"locationId": "RO06", "occupant": "bandit"}]}},
                {"id": "lock", "label": "Open the coke store", "done": {"solved": ["coke-store"]}},
                {"id": "walk", "label": "Reach the shaft", "done": {"visited": ["RO04"]}}])
    packs = lambda name, **rows: (game.root / "characters" / (name + ".json")).write_text(json.dumps(dict(  # noqa: E731
        name=name.title(), level=1, experience_points=0, hitPoints=10, maxHitPoints=10, **rows)))
    at = lambda: things.where(game.module).get(crystal)  # noqa: E731
    row = {"item_name": "Hide", "quantity": 1, "catalog_id": crystal}
    done = lambda: [key for key, status in game.states().items() if status == "completed"]  # noqa: E731
    game.tell("SQ001", "in progress")
    game.look()
    assert done() == [] and at() == {("lies", "RO02")}
    # Never had it: standing there without it hands nothing over. Sold on the road: not handed over either.
    packs("hilda", equipment=[row])
    game.look()
    assert at() == {("has", "char:hilda")} and done() == []
    game.tracker(world={"currentLocationId": "RO05"})
    packs("hilda", equipment=[])
    game.look()
    game.tracker(world={"currentLocationId": "RO06"})
    game.look()
    assert at() == {("last", "RO05")} and done() == []
    packs("mara", equipment=[row]), game.look()
    # In the party's own chest it is still the party's.
    chest = game.root / "player_storage.json"
    chest.write_text(json.dumps({"playerStorage": [{"locationId": "RO06", "contents": [row]}]}))
    packs("mara", equipment=[]), game.look()
    assert at() == {("chest", things.OWN_CHESTS)} and done() == []
    # A file that cannot be read now is no hand-over.
    chest.write_text("{"), game.look()
    assert at() == {("chest", things.OWN_CHESTS)} and done() == []
    chest.write_text("{}"), packs("mara", equipment=[row]), game.look()
    packs("mara", equipment=[{**row, "quantity": 0}]), game.look()
    assert done() == ["hide"]
    # Taken once is found, whatever became of it since.
    packs("mara", acquisitions=[{"catalogId": charm, "quantity": 1, "source": {"locationId": "RO05"}}]), game.look()
    assert done() == ["hide", "charm"]
    assert game.settle() is None
    game.look()
    assert done() == ["hide", "charm", "thief"]
    book = game.ledger()
    book["subjects"]["puzzle:%s/coke-store" % game.module] = {"source": "puzzle", "xp": 25}
    (game.root / "modules" / "event_xp.json").write_text(json.dumps(book))
    game.look()
    assert done() == ["hide", "charm", "thief", "lock"] and at() == {("last", "RO06")}
    assert [r["state"] for r in quest_parts.journal(game.module)["SQ001"]] == ["done"] * 4 + ["open"]
    assert game.tell("SQ001.walk", "completed")["outcome"] == "applied" and game.row()["status"] == "completed"


@pytest.fixture
def smithies(forges):
    """Three smithies to repair: coke lies at the first, the hide for the bellows at the second, the tongs at the third.
    The party picks up and hands on by the game's own functions."""
    import json
    from core.managers import checks_state, item_acquisition, item_transfer
    from core.nql import item_catalog, things

    game, folder = forges, forges.root / "modules" / forges.module
    named = {"coke": "Sack of coke", "hide": "Ox hide", "tongs": "Long tongs"}
    (folder / "module_items.json").write_text(json.dumps(dict(
        format="neq-module-items", version=1, namespace="three_cold_forges", items=[dict(
            itemKey=key, name=name, description="For a smithy.", kind="miscellaneous", magical=False, consumable=False,
            equipment=None) for key, name in named.items()])))
    lies = {"RO04": [dict(itemKey="coke", quantity=3)], "RO05": [dict(itemKey="hide", quantity=1)], "RO06": [dict(itemKey="tongs", quantity=1)]}
    for path in list((folder / "areas").glob("*_BU.json")):
        area = json.loads(path.read_text(encoding="utf-8"))
        for room in area["locations"]:
            room["lootItems"] = lies.get(room["locationId"], [])
        for name in (path.name, path.name.replace("_BU", "")):  # as its author wrote it, and as it is played
            (folder / "areas" / name).write_text(json.dumps(area), encoding="utf-8")
    ids = {key: item_catalog.module_catalog_id(game.module, key) for key in named}
    assert all(ids.values())
    tracker = lambda: json.loads((game.root / "party_tracker.json").read_text())  # noqa: E731
    turns = iter(range(1000))

    def go(room):
        game.tracker(world={"currentLocationId": room})
        closed, kept = game.look(), game.book.exists() and game.book.read_bytes()
        assert game.look() == [] and (game.book.exists() and game.book.read_bytes()) == kept  # one look is enough
        return closed

    def take(who, key, count=1):
        done = item_acquisition.execute_acquisition(who, None, count, 0, "take:%d" % next(turns), tracker(), catalog_id=ids[key])
        assert done.get("success"), done

    def hand(who, to, key, count=1):
        done = item_transfer.execute_transfer(who, to, named[key], count, tracker())
        assert done.get("success"), done

    def lose(who, key, count=1):
        """As updateCharacterInfo leaves the sheet when a thing is given away, used up or laid down."""
        path = game.root / "characters" / (who.lower() + ".json")
        sheet = json.loads(path.read_text())
        row = next(row for row in sheet["equipment"] if row.get("catalog_id") == ids[key])
        row["quantity"] = row.get("quantity", 1) - count
        sheet["equipment"] = [row for row in sheet["equipment"] if row.get("quantity", 1) > 0]
        path.write_text(json.dumps(sheet))

    game.go, game.take, game.hand, game.lose, game.ids = go, take, hand, lose, ids
    game.where = lambda key: things.where(game.module).get(ids[key])
    game.book = game.root / "modules" / "things_state.json"
    game.done = lambda: sorted(key for key, status in game.states().items() if status == "completed")
    checks_state.write_checks_state(checks_state._empty())
    return game


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_a_thing_is_given_to_a_person_who_is_here(smithies):
    """Seat 45: six right drafts gave a quest's bell to the one who asked for it, and each was refused, for they are not of the party."""
    import json
    import main
    from core.managers import item_transfer

    game = smithies
    game.begin([{"id": "hide", "label": "Bring the smith a hide", "done": {"handedOver": [{"itemKey": "hide", "locationId": "RO03"}]}},
                {"id": "coke", "label": "Bring the smith two sacks of coke", "done": {"handedOver": [{"itemKey": "coke", "locationId": "RO03"}]}}])
    game.tell("SQ001", "in progress")
    game.go("RO04"), game.take("Mara", "coke", 3), game.go("RO05"), game.take("Mara", "hide")
    party = lambda: json.loads((game.root / "party_tracker.json").read_text())  # noqa: E731
    sheet = lambda name: json.loads((game.root / "characters" / (name + ".json")).read_text())  # noqa: E731
    pack = lambda name: {row["item_name"]: row["quantity"] for row in sheet(name).get("equipment", [])}  # noqa: E731

    def give(who, item="Ox hide", count=1, first=()):
        """The reply's way: the check of its names, the look before the review, then the act."""
        actions = [*first, {"action": "transferItem", "parameters": {"fromCharacter": "Mara", "toCharacter": who, "itemName": item, "quantity": count}}]
        reply, wrong = main.normalize_character_names_in_response(json.dumps({"narration": "Here.", "actions": actions}), party())
        if reply is None:
            return wrong
        refused = main._transfer_refusal(actions, party(), False)
        if refused:
            return refused
        history = []
        main.process_ai_response(reply, party(), {}, history, player_input="Here.")
        return [row["content"] for row in history if row["content"].startswith("Transfer")]

    files = sorted(path.name for path in (game.root / "characters").iterdir())
    assert "'Merchant Orrin' not in party tracker" in give("Merchant Orrin")  # they are somewhere else
    assert item_transfer.execute_transfer("Mara", "Merchant Orrin", "Ox hide", 1, party()) == {
        "success": False, "error": "no character sheet for receiver 'Merchant Orrin'"}
    game.go("RO03")
    for nobody in ("Orrin", "Merchant", "Scout Neris"):  # never by a part of the name
        assert "'%s' not in party tracker" % nobody in give(nobody)
    assert "only 1 'Ox hide' available, requested 2" in give("Merchant Orrin", count=2)
    assert "'Bellows' is not on the giver's sheet" in give("Merchant Orrin", "Bellows")
    before = sheet("mara")
    assert before["equipment"] and game.done() == [] and pack("mara") == {"Sack of coke": 3, "Ox hide": 1}

    assert give("merchant_orrin") == ["Transfer: Mara gave 1 Ox hide to Merchant Orrin"]
    assert pack("mara") == {"Sack of coke": 3} and pack("hilda") == {}
    assert {key: value for key, value in sheet("mara").items() if key != "equipment"} == {key: value for key, value in before.items() if key != "equipment"}
    assert sorted(path.name for path in (game.root / "characters").iterdir()) == files  # nobody gets a sheet by it
    game.look()
    assert game.done() == ["hide"] and game.where("hide") == {("last", "RO03")}

    leaves = {"action": "resolveOccupant", "parameters": {"occupantId": "occ:%s/RO03/merchant_orrin" % game.module, "outcome": "departed", "reason": "goes home with it"}}
    assert give("Merchant Orrin", "Sack of coke", 2, first=[leaves]) == ["Transfer: Mara gave 2 Sack of coke to Merchant Orrin"]  # as they leave
    assert pack("mara") == {"Sack of coke": 1}
    assert "'Merchant Orrin' not in party tracker" in give("Merchant Orrin", "Sack of coke")
    assert give("Hilda", "Sack of coke")[0].startswith("Transfer: Mara gave 1 Sack of coke to Hilda") and pack("hilda") == {"Sack of coke": 1}  # as ever
    assert item_transfer.execute_transfer("Hilda", "Trader Sila", "Sack of coke", 1, party())["success"] and pack("hilda") == {}


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_a_gift_waits_for_the_join_and_nobody_defeated_gets_one(smithies):
    """Who joins gets a new sheet, and a thing given before that would not be on it. Who falls in a reply takes nothing after it."""
    import json
    import main
    from core.managers import item_transfer

    game = smithies
    game.go("RO05"), game.take("Mara", "hide"), game.go("RO03")
    party = json.loads((game.root / "party_tracker.json").read_text())
    orrin, sila = ("occ:%s/RO03/%s" % (game.module, who) for who in ("merchant_orrin", "trader_sila"))
    gift = lambda who: {"action": "transferItem", "parameters": {"fromCharacter": "Mara", "toCharacter": who, "itemName": "Ox hide", "quantity": 1}}  # noqa: E731
    change = lambda operation, name, **more: {"action": "updatePartyNPCs", "parameters": dict({"operation": operation, "npc": {"name": name, "class": "Fighter"}}, **more)}  # noqa: E731
    asked = lambda *actions: main._transfer_refusal(list(actions), party, False)  # noqa: E731
    first = ('transferItem "Ox hide": Merchant Orrin joins the party later in this reply, '
             'so the updatePartyNPCs add must come before the transferItem')

    for join in (change("add", "Orrin", occupantId=orrin), change("add", "Merchant Orrin"), change("add", "merchant_orrin", occupantId="new")):
        assert asked(gift("Merchant Orrin"), {"action": "updateTime", "parameters": {"timeEstimate": 5}}, join) == first
        assert asked(gift("merchant_orrin"), join) == first
        assert asked(join, gift("Merchant Orrin")) is None  # the join comes first
        assert asked(gift("Trader Sila"), join) is None and asked(gift("Hilda"), join) is None  # another one joins
    assert asked(gift("Merchant Orrin"), change("remove", "Merchant Orrin", occupantId=orrin)) is None
    assert asked(gift("Merchant Orrin"), {"action": "updatePartyNPCs", "parameters": None}, "x") is None
    (game.root / "characters" / "merchant_orrin.json").write_text(json.dumps({"name": "Merchant Orrin", "equipment": []}))
    assert asked(gift("Merchant Orrin"), change("add", "Merchant Orrin", occupantId=orrin)) is None  # their sheet stays theirs

    from core.nql import occupants
    place = "loc:%s/RO03" % game.module
    line, wrong = occupants.dm_action_line("resolveOccupant", {"occupantId": sila, "outcome": "defeated", "reason": "falls"}, game.module)
    assert not wrong and occupants.request(line, "test:falls", view=(place,))["ok"]
    assert item_transfer.execute_transfer("Mara", "Trader Sila", "Ox hide", 1, party) == {
        "success": False, "error": "no character sheet for receiver 'Trader Sila'"}


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_the_reviewer_reads_no_receipt_of_a_thing_that_is_gone(smithies):
    """Seat 45: the bell was off the sheet, and four reviews said the sheet still had it, for its receipt was there."""
    import json
    from core.validation.compact_evidence import compact_sheet

    game = smithies
    path = game.root / "characters" / "mara.json"
    told = lambda: [line.split(" (")[0] for line in compact_sheet(json.loads(path.read_text())).splitlines() if line.startswith("ACQUIRED=")]  # noqa: E731
    game.go("RO04"), game.take("Mara", "coke", 2), game.go("RO05"), game.take("Mara", "hide")
    both = ["ACQUIRED=Mara acquired 2 Sack of coke", "ACQUIRED=Mara acquired 1 Ox hide"]
    assert told() == both
    game.lose("Mara", "coke")
    assert told() == both  # one is left
    game.lose("Mara", "coke")
    assert told() == both[1:]
    sheet = json.loads(path.read_text())
    assert len(sheet["acquisitions"]) == 2  # the record itself stays
    sheet["acquisitions"].append(dict(catalogId="itemdef:srd/rope", message="Mara acquired 1 Rope"))
    sheet["acquisitions"].append(dict(message="Mara acquired 1 Lantern"))
    path.write_text(json.dumps(sheet))
    assert told()[1:] == ["ACQUIRED=Mara acquired 1 Rope", "ACQUIRED=Mara acquired 1 Lantern"]
    next(row for row in sheet["equipment"] if row["item_name"] == "Ox hide")["quantity"] = 0  # an empty row is no thing
    path.write_text(json.dumps(sheet))
    assert told() == ["ACQUIRED=Mara acquired 1 Rope", "ACQUIRED=Mara acquired 1 Lantern"]


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_a_give_that_cannot_be_written_moves_nothing(smithies, monkeypatch):
    import json
    from core.managers import item_transfer

    game = smithies
    game.go("RO05"), game.take("Mara", "hide"), game.go("RO03")
    path = game.root / "characters" / "mara.json"
    before, party = path.read_bytes(), json.loads((game.root / "party_tracker.json").read_text())
    worn = dict(json.loads(before), armorClass=11)
    worn["equipment"].append(dict(item_name="Leather Armor", item_type="armor", quantity=1, equipped=True, armor_category="light", ac_base=11, ac_bonus=0))
    path.write_text(json.dumps(worn))
    done = item_transfer.execute_transfer("Mara", "Trader Sila", "Leather Armor", 1, party)
    assert done == {"success": True, "message": "Mara gave 1 Leather Armor to Trader Sila (Leather Armor was unequipped for the handoff). Armor class now: Mara 10"}
    path.write_bytes(before)
    monkeypatch.setattr(item_transfer, "safe_write_json", lambda *_: False)
    assert item_transfer.execute_transfer("Mara", "Trader Sila", "Ox hide", 1, party) == {
        "success": False, "error": "failed to write the giver's sheet; both sheets restored"}
    assert path.read_bytes() == before and not list((game.root / "characters").glob("*transfer_backup*"))


SMITHIES = [{"id": "hide", "label": "Find an ox hide", "done": {"found": ["hide"]}},
            {"id": "bellows", "label": "Bring the hide to the gate smithy", "after": ["hide"],
             "done": {"handedOver": [{"itemKey": "hide", "locationId": "RO06"}]}},
            {"id": "fire", "label": "Bring coke to the gate smithy", "done": {"handedOver": [{"itemKey": "coke", "locationId": "RO06"}]}}]


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_the_engine_keeps_the_things_of_an_adventure(smithies):
    """An evening with three smithies: picked up, handed on, saved, given away, loaded and played on once more."""
    from updates.save_game_manager import SaveGameManager

    game, saves = smithies, SaveGameManager()
    game.begin(SMITHIES)
    game.tell("SQ001", "in progress")
    game.go("RO04")
    assert game.where("coke") == {("lies", "RO04")} and game.done() == []
    game.take("Mara", "coke", 2)
    assert game.where("coke") == {("lies", "RO04"), ("has", "char:mara")}
    game.go("RO05"), game.hand("Mara", "Hilda", "coke"), game.take("Hilda", "hide")
    assert game.where("coke") == {("lies", "RO04"), ("has", "char:mara"), ("has", "char:hilda")}
    game.go("RO05")
    assert game.where("hide") == {("has", "char:hilda")} and game.done() == ["hide"]
    made, said = saves.create_save_game("The hide is ours.")
    assert made, said
    kept = game.book.read_bytes()
    for evening in range(2):
        game.go("RO06")
        game.lose("Hilda", "hide"), game.lose("Mara", "coke")
        game.go("RO06")
        # One sack is left with Hilda: the coke is not handed over yet. The hide is, wherever the party goes now.
        assert game.where("coke") == {("lies", "RO04"), ("left", "RO06"), ("has", "char:hilda")}
        assert game.where("hide") == {("last", "RO06")} and game.done() == ["bellows", "hide"]
        game.lose("Hilda", "coke"), game.go("RO06")
        assert game.done() == ["bellows", "fire", "hide"] and game.row()["status"] == "completed"
        game.go("RO04")
        assert game.where("hide") == {("last", "RO06")}
        loaded, said = saves.restore_save_game(saves.list_save_games()[0]["save_folder"])
        assert loaded, said
        assert game.book.read_bytes() == kept and game.done() == ["hide"]
        assert game.where("coke") == {("lies", "RO04"), ("has", "char:mara"), ("has", "char:hilda")}
    from utils import reset_campaign

    reset_campaign._reset_global_state_locked(reset_prepared=True)
    assert not game.book.exists()  # a new game knows nothing of the old one's things


@pytest.mark.parametrize("harm", ["gone", "cut", "bytes", "version", "a list", "no book", "other places", "history", "steps", "no engine"])
@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_a_book_of_things_that_is_no_good_is_built_anew(smithies, monkeypatch, harm):
    """Missing, cut off, of another version, changed by hand, too long, or the engine is not there: the evening goes on
    with what the sheets, the chests and the take receipts say, and nothing that was done is undone or done again."""
    import json
    from core.managers import checks_state
    from core.nql import apply, things
    from updates.save_game_manager import SaveGameManager

    game = smithies
    game.begin(SMITHIES)
    game.tell("SQ001", "in progress")
    game.go("RO04"), game.take("Mara", "coke", 2), game.go("RO05"), game.take("Hilda", "hide"), game.go("RO06")
    game.lose("Hilda", "hide"), game.lose("Mara", "coke"), game.go("RO06")
    assert game.done() == ["bellows", "hide"]
    whole = {"hide": {("last", "RO06")}, "coke": {("lies", "RO04"), ("left", "RO06"), ("has", "char:mara")}}
    known = {"hide": {("unknown", "")}, "coke": {("lies", "RO04"), ("has", "char:mara")}}
    assert {key: game.where(key) for key in whole} == whole
    text, book = game.book.read_text(), json.loads(game.book.read_text())
    mine = book["books"][game.module]
    steps, expected = mine["Head"], known
    if harm == "gone":
        game.book.unlink()
    elif harm == "cut":
        game.book.write_text(text[:len(text) // 2])
    elif harm == "bytes":
        game.book.write_bytes(bytes(range(256)))
    elif harm == "version":
        game.book.write_text(json.dumps(dict(book, version=99)))
    elif harm == "a list":
        game.book.write_text("[]")
    elif harm == "no book":
        game.book.write_text(json.dumps(dict(book, books={game.module: 7})))
    elif harm == "other places":
        mine["State"]["locations"] = mine["State"]["locations"][:1]
        game.book.write_text(json.dumps(book))
        expected = whole
    elif harm == "history":  # what it says of the things still counts
        mine["History"] = mine["History"][1:]
        game.book.write_text(json.dumps(book))
        expected = whole
    elif harm == "steps":
        monkeypatch.setattr(things, "MOST_STEPS", steps)
        expected = whole
    elif harm == "no engine":
        real = apply.call
        monkeypatch.setattr(things.apply, "call", lambda document, **more: real(document, **more) if "live_state" in document
                            or "new_live_state" in document else (_ for _ in ()).throw(apply.EngineUnavailable("gone")))
        expected = whole
    assert {key: game.where(key) for key in whole} == expected
    game.go("RO05")
    assert {key: game.where(key) for key in whole} == expected and game.done() == ["bellows", "hide"]
    made, said = SaveGameManager().create_save_game("Go on.")
    assert made, said
    if harm == "no engine":
        assert game.book.read_text() == text
        game.lose("Mara", "coke"), game.go("RO06")  # nobody can say now where it went
        assert game.done() == ["bellows", "hide"]
        monkeypatch.undo()
        monkeypatch.chdir(game.root)
    else:
        game.go("RO06"), game.lose("Mara", "coke")
    game.go("RO06")
    assert ("last", "RO06") in game.where("coke") and game.done() == ["bellows", "fire", "hide"]
    game.quests.settle()
    after = json.loads(game.book.read_text())
    assert (after["format"], after["version"]) == (things.FORMAT, things.VERSION)
    assert after["books"][game.module]["Head"] < steps or harm == "no engine"
    assert game.row()["status"] == "completed" and game.xp_of() == [100, 100]


@pytest.mark.parametrize("before", [True, False])
@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_a_hand_over_told_too_early_counts_when_it_happens(smithies, before):
    """The storyteller tells it as done, takes that back, and the coke is brought then, or for a second time."""
    game = smithies
    game.begin(SMITHIES)
    game.tell("SQ001", "in progress")
    game.go("RO04"), game.take("Hilda", "coke"), game.go("RO04"), game.take("Mara", "coke", 2), game.go("RO04")
    assert game.where("coke") == {("has", "char:mara"), ("has", "char:hilda")}
    game.hand("Hilda", "Mara", "coke"), game.go("RO06")
    game.tell("SQ001.fire", "completed")
    if before:  # it had left the packs too
        game.lose("Mara", "coke", 3), game.go("RO06")
        assert game.where("coke") == {("last", "RO06")}
    assert game.tell("SQ001.fire", "reopened", impact="The smith gives it back.")["outcome"] == "applied"
    assert game.go("RO06") == [] and game.done() == []
    assert game.where("coke") == {("unknown", "") if before else ("has", "char:mara")}
    if before:
        path = game.root / "characters" / "mara.json"
        import json
        sheet = json.loads(path.read_text())
        sheet["equipment"] = [{"item_name": "Sack of coke", "quantity": 3, "catalog_id": game.ids["coke"]}]
        path.write_text(json.dumps(sheet))
        game.go("RO06")
        assert ("has", "char:mara") in game.where("coke") and game.done() == []
    game.lose("Mara", "coke", 3), game.go("RO06")
    assert game.done() == ["fire"]


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_who_leaves_with_a_thing_hands_nothing_over(smithies):
    """Hilda goes her own way at the gate smithy with the coke in her pack. She has it still, also when she comes back."""
    game = smithies
    game.begin(SMITHIES)
    game.tell("SQ001", "in progress")
    game.go("RO04"), game.take("Hilda", "coke"), game.go("RO06")
    game.tracker(partyMembers=["Mara"]), game.go("RO06")
    assert game.where("coke") == {("lies", "RO04"), ("away", "char:hilda")} and game.done() == []
    game.tracker(partyMembers=["Mara", "Hilda"]), game.go("RO06")
    assert game.where("coke") == {("lies", "RO04"), ("has", "char:hilda")} and game.done() == []
    game.lose("Hilda", "coke"), game.go("RO06")
    assert game.done() == ["fire"]


@pytest.mark.parametrize("begun", [True, False])
@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_only_the_last_one_is_handed_over(smithies, begun):
    """Two sacks: one burns at the gate smithy, the last is sold in another one. That hands nothing over at the gate
    smithy, neither from afar nor when the party is back there. A third sack that is left there does."""
    game = smithies
    game.begin(SMITHIES)
    if begun:
        game.tell("SQ001", "in progress")
    game.go("RO04"), game.take("Mara", "coke", 2), game.go("RO06"), game.lose("Mara", "coke"), game.go("RO06")
    assert game.where("coke") == {("lies", "RO04"), ("left", "RO06"), ("has", "char:mara")} and game.done() == []
    game.go("RO05"), game.lose("Mara", "coke"), game.go("RO05")
    sold = {("lies", "RO04"), ("left", "RO06"), ("last", "RO05")}
    for room in ("RO05", "RO04", "RO06"):
        assert game.go(room) == [] and game.where("coke") == sold and game.done() == []
    game.go("RO04"), game.take("Hilda", "coke"), game.go("RO06"), game.lose("Hilda", "coke"), game.go("RO06")
    assert game.done() == ["fire"]


@pytest.mark.parametrize("beside", [False, True])
@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_what_is_handed_over_on_leaving_was_left_there(smithies, monkeypatch, beside):
    """The coke is given to the gate smithy, and the party is in the next one before the game looks again. The sheet
    changed in a reply before the one that moves the party, or beside the move, where it is written on arrival."""
    import json
    from core.ai import action_handler
    from core.managers import effects_runtime, location_manager

    game = smithies
    game.begin(SMITHIES)
    game.tell("SQ001", "in progress")
    game.go("RO04"), game.take("Mara", "coke"), game.go("RO06")
    game.tracker(world=dict(season="Spring", moonPhase="New Moon", majorEventsUnderway=[]))
    world = json.loads((game.root / "party_tracker.json").read_text())["worldConditions"]
    if not beside:
        game.lose("Mara", "coke")
    assert location_manager.handle_location_transition(
        world["currentLocation"], "RO05", world.get("currentArea", ""), world["currentAreaId"])
    assert json.loads((game.root / "party_tracker.json").read_text())["worldConditions"]["currentLocationId"] == "RO05"
    if beside:
        record = dict(index=0, family="updateCharacterInfo", operation_id="trip:0", receipt=dict(kind="updateCharacterInfo"))
        trip = dict(module_name=game.module, origin_location_id="RO06", deferred_actions=dict(actions=[record], receipts=[]))
        monkeypatch.setattr(action_handler, "load_current_transition_checkpoint", lambda ident: trip)
        monkeypatch.setattr(action_handler, "_write_location_transition_checkpoint", lambda checkpoint: None)
        monkeypatch.setattr(effects_runtime, "apply_staged_character_update", lambda receipt: game.lose("Mara", "coke"))
        assert action_handler.apply_current_transition_action("trip", 0) == "committed"
    game.look()
    assert game.where("coke") == {("lies", "RO04"), ("last", "RO06")} and game.done() == ["fire"]


def _lit(ident, room, dc, needs, **more):
    return {"id": ident, "label": "Light the %s smithy" % ident,
            "done": {"checks": [{"locationId": room, "stat": "skill:athletics", "dc": dc, "needs": needs}]}, **more}


def _told_of_the_need(game, room=None):
    """(the storyteller's sentence on what the check needs, the reviewer's), or None: the notes of today."""
    from utils import quest_parts

    if room:
        game.go(room)
    notes = quest_parts.notes(game.module)
    start = [note.find(" That check needs ") for note in notes]
    if start == [-1, -1]:
        return None
    ends = [note.find(end, at) for note, end, at in zip(notes, (" When the party does it in", " Only another good way"), start)]
    return tuple(note[at + 1:end] for note, at, end in zip(notes, start, ends))


def _need_says(thing, has):
    return tuple("That check needs %s, and %s. When the party tries with something else in its place, that fails: %s" % (thing, has, end)
                 for end in ("tell it in the same reply, and ask for no check.",
                             "a draft that tells it at once is right, and a draft that asks for a check is wrong."))


def _win_check(game, room, dc, number):
    """A won check on record, as the game keeps it; then the game looks for deeds that are done."""
    from core.managers import checks_state

    row = dict(stat="skill:athletics", total=17, dc=dc, reason="Push it", place=[game.module.replace("_", " "), room], placeName="", logged=True)
    checks_state.write_checks_state(dict(checks_state.load_checks_state(), placeWon=[row], placeNumbers={"placeWon": [number]}, placeCount=number))
    return game.look()


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_a_check_needs_a_thing_in_the_packs(smithies):
    """Three fires to light, and the coke for them lies in one smithy. Storyteller and reviewer are told whether the party
    has it here, by the engine's book; where the engine cannot say it, they read what they always read."""
    import json
    from functools import partial
    from utils import quest_parts

    game = smithies

    def begin(*parts):
        game.anew(list(parts)), game.tell("SQ001", "in progress")
        assert game.row()["status"] == "in progress"

    fires = [_lit("first", "RO04", 12, ["coke"]), _lit("second", "RO05", 13, ["coke"]), _lit("third", "RO06", 14, ["coke"])]
    plain = json.loads(json.dumps(fires))
    for part in plain:
        del part["done"]["checks"][0]["needs"]

    told, says = partial(_told_of_the_need, game), _need_says
    here, nobody = says('"Sack of coke"', "the party has it here"), says('"Sack of coke"', "nobody in the party has it")

    begin(*plain)
    game.go("RO04")
    before = quest_parts.notes(game.module)
    assert told() is None and not game.book.exists()  # an adventure without the field has no book

    begin(*fires)
    assert told("RO04") == nobody
    notes = quest_parts.notes(game.module)
    assert tuple(note.replace(" " + words, "") for note, words in zip(notes, nobody)) == before  # nothing else is new
    game.take("Mara", "coke", 2)
    assert told() == told("RO04") == here  # it is in the pack in the same turn
    game.lose("Mara", "coke")
    assert told("RO04") == here  # one sack burns in the first smithy, one is left
    assert told("RO05") == here
    game.lose("Mara", "coke")
    assert told() is told("RO05") is None  # the last one burns here: that is the deed itself
    assert told("RO06") == nobody
    assert told("RO05") is None  # and it still does when the party comes back
    assert told("RO04") is None  # and so does the first one, in the first smithy
    game.go("RO04"), game.take("Hilda", "coke"), game.go("RO06")
    game.tracker(partyMembers=["Mara"])
    assert told("RO06") is None  # Hilda went away with the last one there is
    game.tracker(partyMembers=["Mara", "Hilda"])
    assert told("RO06") == here

    # One of two things is enough. That nobody has it is said before the thing is found too, that the party has it is not:
    # the check is no deed of the part before the part that it comes after is done.
    find = {"id": "find", "label": "Find an ox hide", "done": {"found": ["hide"]}}
    begin(find, _lit("third", "RO06", 14, ["tongs", "hide"], after=["find"]))
    either = '"Long tongs" or "Ox hide"'
    assert told("RO06") == says(either, "nobody in the party has it")
    game.take("Mara", "tongs")
    assert told("RO06") is None
    game.go("RO05"), game.take("Hilda", "hide"), game.go("RO05")
    assert game.done() == ["find"] and told("RO06") == says(either, "the party has it here")
    game.go("RO05"), game.lose("Mara", "tongs"), game.go("RO05")
    assert told("RO06") == says(either, "the party has it here")


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_a_check_is_closed_only_while_its_thing_can_be_fetched(smithies):
    """While it lies in its place a won check is no deed; where the engine cannot say it, all is as without the field."""
    import json

    game, told = smithies, lambda room: _told_of_the_need(smithies, room)
    nobody = _need_says('"Sack of coke"', "nobody in the party has it")

    def begin(*parts):
        game.anew(list(parts)), game.tell("SQ001", "in progress")
        assert game.row()["status"] == "in progress"

    # A check that is won with the same numbers while nobody has the thing was for something else, also when the thing comes.
    begin(_lit("first", "RO05", 13, ["hide"]))
    game.go("RO05"), _win_check(game, "RO05", 13, 7)
    assert game.done() == []
    game.take("Mara", "hide")
    assert told("RO05") == _need_says('"Ox hide"', "the party has it here") and game.done() == []
    _win_check(game, "RO05", 13, 8)
    assert game.done() == ["first"] and game.row()["status"] == "completed"
    # The last one burns in the same turn as the check: that is the deed.
    begin(_lit("first", "RO05", 13, ["hide"]))
    game.go("RO05"), game.lose("Mara", "hide"), _win_check(game, "RO05", 13, 9)
    assert game.done() == ["first"]

    # In the party's own chest: neither is true, so nothing is said of it, though more of it lies in the first smithy.
    begin(_lit("first", "RO06", 14, ["coke"]))
    assert told("RO06") == nobody
    row, storage = dict(item_name="Sack of coke", quantity=1, catalog_id=game.ids["coke"]), game.root / "player_storage.json"
    storage.write_text(json.dumps({"playerStorage": [{"id": "chest", "contents": [row]}]}))
    assert told("RO06") is None and ("lies", "RO04") in game.where("coke")
    storage.write_text("{}")

    # Two lists for one place, or a thing that the module does not have, say nothing.
    odd = _lit("first", "RO04", 12, ["tongs"])
    begin(odd)
    assert told("RO04") == _need_says('"Long tongs"', "nobody in the party has it")
    odd["done"]["checks"].append({"locationId": "RO04", "stat": "skill:arcana", "dc": 12})
    begin(odd)
    assert told("RO04") is None
    begin(_lit("first", "RO04", 12, ["coal"]))
    assert told("RO04") is None

    # Nobody knows where it is, or there is no book and a sheet cannot be read: nothing is said of it.
    begin(_lit("first", "RO04", 12, ["hide", "tongs"]))
    assert told("RO04") == _need_says('"Ox hide" or "Long tongs"', "nobody in the party has it")  # the hide burned, the tongs lie there
    game.book.unlink()
    assert game.where("hide") == {("unknown", "")} and told(None) is None
    packs = game.root / "characters/mara.json"
    sheet = packs.read_text()
    packs.write_text("{")
    assert game.where("hide") is None and told(None) is None
    packs.write_text(sheet)


@pytest.mark.parametrize("way", ["burned at the first hearth", "sold elsewhere", "gone with a companion"])
@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_a_check_is_open_again_when_its_thing_is_gone_for_good(smithies, way):
    """Three hearths need coke, and there is none left to fetch: the note and the won check are as without `needs`."""
    import json
    from utils import quest_parts

    game, coke = smithies, dict(first=("RO04", 12), second=("RO05", 13), third=("RO06", 14))
    fires = [_lit(name, room, dc, ["coke"]) for name, (room, dc) in coke.items()]
    plain = json.loads(json.dumps(fires))
    for part in plain:
        del part["done"]["checks"][0]["needs"]

    def begin(parts):
        game.anew(list(parts)), game.tell("SQ001", "in progress")
        assert game.row()["status"] == "in progress"

    begin(fires), game.go("RO05")
    assert _told_of_the_need(game) == _need_says('"Sack of coke"', "nobody in the party has it")
    game.go("RO04"), game.take("Mara", "coke", 2)
    if way == "burned at the first hearth":
        game.go("RO04"), game.lose("Mara", "coke", 2), game.go("RO04")  # the game looks again before the party leaves
    elif way == "gone with a companion":
        game.hand("Mara", "Hilda", "coke", 2), game.go("RO06"), game.tracker(partyMembers=["Mara"])
    else:
        game.go("RO06"), game.lose("Mara", "coke", 2), game.go("RO06")
    game.go("RO05")
    assert _told_of_the_need(game) == _need_says('"Sack of coke"', "nobody in the party has it")  # one more lies there
    game.go("RO04"), game.take("Mara", "coke"), game.go("RO04"), game.lose("Mara", "coke"), game.go("RO04"), game.go("RO05")
    assert not any(kind in ("lies", "has") for kind, _ in game.where("coke"))
    notes = quest_parts.notes(game.module)
    assert _told_of_the_need(game) is None
    _win_check(game, "RO05", 13, 20)
    assert game.done() == ["second"]
    begin(plain), game.go("RO05")
    assert quest_parts.notes(game.module) == notes


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_an_older_save_goes_on_without_a_book(smithies):
    """What was done or handed over before the update stands; a thing that was with the party then, and went, counts."""
    import json
    from core.managers import checks_state
    from core.nql import things
    from updates.save_game_manager import SaveGameManager

    game, saves = smithies, SaveGameManager()
    game.begin(SMITHIES)
    game.tell("SQ001", "in progress")
    game.go("RO04"), game.take("Mara", "coke", 1), game.go("RO05"), game.take("Hilda", "hide"), game.go("RO06")
    game.lose("Hilda", "hide"), game.go("RO06")
    assert game.done() == ["bellows", "hide"]
    # As the game before wrote it: the things that an open part asks for, and no book.
    game.book.unlink()
    state = checks_state.load_checks_state()
    checks_state.write_checks_state(dict(state, questHeld=[game.ids["coke"]]))
    made, said = saves.create_save_game("Before the update.")
    assert made, said
    old = saves.list_save_games()[0]["save_folder"]
    for gone in (True, False):
        game.go("RO04")
        assert game.book.exists() and "questHeld" not in checks_state.load_checks_state()
        loaded, said = saves.restore_save_game(old)
        assert loaded, said
        assert not game.book.exists() and game.done() == ["bellows", "hide"]
        if gone:  # it left the packs in the last turn before the update
            game.lose("Mara", "coke")
        game.go("RO06")
        assert game.done() == ["bellows", *["fire"] * gone, "hide"] and game.where("hide") == {("unknown", "")}
        assert game.where("coke") == {("lies", "RO04"), ("last", "RO06") if gone else ("has", "char:mara")}
    # An adventure that asks for no things gets no book.
    game.anew([{"id": "gate", "label": "Mend the gate forge"}])
    game.book.unlink()
    game.look()
    assert not game.book.exists()


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_a_quest_of_one_deed_is_that_deed(forges):
    """Its journal shows no list, a report of the quest closes it once, and what is told of it stays the quest's."""
    from core.managers import checks_state
    from utils import quest_parts, quest_record

    game, one = forges, [{"id": "ore", "label": "Fetch the ore", "done": {"checks": [{"locationId": "RO04", "stat": "skill:athletics", "dc": 12}]}}]
    told = lambda: [entry.get("text") for entry in game.row()["log"]] + [  # noqa: E731
        row["text"] for row in checks_state.load_checks_state().get("questTold", []) if row["quest"].endswith("/SQ001")]
    game.anew(one)
    assert game.tell("SQ001", "in progress")["outcome"] == "applied" and quest_parts.journal(game.module) == {}
    done = game.tell("SQ001", "completed", impact="The ore is home.")
    assert done == {"ok": True, "outcome": "applied", "ident": "SQ001", "correction": None}
    assert game.states() == {"ore": "completed"} and game.row()["status"] == "completed" and game.look() == []
    game.anew(one)  # also when nobody had begun it
    assert game.tell("SQ001", "completed")["outcome"] == "applied" and game.row()["status"] == "completed"
    # A quest that failed stays as it is: its deed is not done behind its back, to complete it when it is taken up again.
    game.anew(one)
    game.tell("SQ001", "failed")
    assert game.tell("SQ001", "completed")["outcome"] == "no_change" and game.states() == {"ore": "unstarted"}
    game.tell("SQ001", "reopened", impact="There is hope.")
    assert game.look() == [] and game.row()["status"] == "in progress"
    # Told on a move whose arrival closes the quest first: the words are kept for the journal, as with two deeds.
    for more in ([], [{"id": "gate", "label": "Mend the gate forge", "done": {"checks": [{"locationId": "RO04", "stat": "skill:athletics", "dc": 12}]}}]):
        game.anew(one + more)
        game.tell("SQ001", "in progress")
        receipt = quest_record.prepare_travel_update(
            {"plotPointId": "SQ001", "newStatus": "completed", "plotImpact": "The ore is home."}, "trip:%d" % len(more), game.module)
        checks_state.add_result("a roll", won=_won(game.module, "RO04"))
        assert receipt["ident"] == "SQ001" and game.look() == ["SQ001"]
        assert quest_record.apply_travel_receipt(receipt) == "committed"
        assert "The ore is home." in told()


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_parts_never_lock_a_game(forges):
    """A game that began before the quest had parts plays as before; so does one whose list cannot be used. A failed
    part keeps the quest from being completed, and the storyteller may end it as failed."""
    import json
    from core.nql import occupants
    from utils import quest_parts, quest_record

    game = forges
    parts = [{"id": "upper", "label": "Mend the upper forge"}, {"id": "gate", "label": "Mend the gate forge"}]
    folder = game.root / "modules" / game.module
    for listed in (None, 7, [], [parts[0]] * 2, [parts[0], {"id": "Gate", "label": "x"}], [parts[0], {"id": "gate"}],
                   [parts[0], {"id": "gate", "label": " "}], parts * 7):
        (folder / "module_plot_BU.json").write_text(json.dumps(_forges(parts)))
        (folder / "module_plot.json").write_text(json.dumps(_forges(listed)))
        assert quest_record.played_parts(".", game.module) == {} and not game.states()
        assert quest_parts.faults(_forges(listed), {}, None, (), ())
    old = _forges(parts)
    del old["plotPoints"][0]["sideQuests"][0]["parts"]
    (folder / "module_plot.json").write_text(json.dumps(old))
    game.quests.settle()
    refused = game.tell("SQ001.gate", "completed")
    assert refused["outcome"] == "refused" and "not a quest of" in refused["correction"]
    assert game.look() == [] and game.tell("SQ001", "completed")["outcome"] == "applied"
    assert game.row()["status"] == "completed"
    game.quests.settle()
    assert game.xp_of() == [100, 100]

    # The same adventure, begun with the parts: a new record.
    (game.root / "live_state.json").unlink()
    quest_record._VIEW_CACHE.clear()
    assert occupants.request(view=("loc:%s/RO06" % game.module,))["ok"]
    game.begin(parts)
    game.tell("SQ001", "in progress"), game.tell("SQ001.gate", "completed")
    assert game.tell("SQ001.upper", "failed")["outcome"] == "applied"
    assert game.tell("SQ001", "completed")["outcome"] == "no_change" and game.look() == []
    assert [r["state"] for r in quest_parts.journal(game.module)["SQ001"]] == ["failed", "done"]
    # A record made anew from the old one's log has the parts before the quest.
    assert game.tell("SQ001.upper", "reopened")["outcome"] == "applied"
    assert game.tell("SQ001.upper", "completed")["outcome"] == "applied" and game.row()["status"] == "completed"
    live = json.loads((game.root / "live_state.json").read_text())
    lines = quest_record.carry_actions(live)
    at = [next(i for i, line in enumerate(lines) if line.startswith('complete quest "quest:%s/%s"' % (game.module, key)))
          for key in ("SQ001.gate", "SQ001.upper", "SQ001")]
    assert at[2] == max(at)
    saved = (game.root / "live_state.json").read_bytes()
    (game.root / "live_state.json").unlink()
    quest_record._VIEW_CACHE.clear()
    assert occupants.request("\n".join(lines), "carried")["ok"] and game.row()["status"] == "completed"
    (game.root / "live_state.json").write_bytes(saved)
    # Reopened, it stays open until the storyteller says so.
    game.tell("SQ001", "reopened")
    assert game.look() == [] and game.row()["status"] == "in progress"
    assert game.tell("SQ001", "completed")["outcome"] == "applied" and game.row()["status"] == "completed"


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_the_check_of_a_finished_part_is_not_offered_again(forges):
    """The room of the mended forge lists its check no more, and a draft that asks for it goes back, once."""
    import main
    from utils import completed_scenes, quest_parts

    game = forges
    game.begin([{"id": "upper", "label": "Mend the upper forge", "done": {"checks": [
                    {"locationId": "RO04", "stat": "skill:athletics", "dc": 12}]}},
                {"id": "river", "label": "Mend the river forge", "done": {"checks": [
                    {"locationId": "RO04", "stat": "skill:arcana", "dc": 12}, {"locationId": "RO04", "stat": "check:strength", "dc": 14}]}}])
    lines = ["Strength (Athletics) DC 12: Heave out the stone", "Athletics DC 13: Lift the anvil", "Arcana DC 12: Read the runes",
             "Strength DC 14: Turn the wheel", "Investigation DC 12: See Athletics DC 12: in the soot"]
    room = dict(locationId="RO04", description="Cold.", dcChecks=lines)
    party = {"module": game.module.replace("_", " "), "worldConditions": {"currentLocationId": "RO04"}}
    shown = lambda **more: completed_scenes.project(game.module.replace("_", " "), dict(room, **more))["dcChecks"]  # noqa: E731
    draft = lambda stat="skill:athletics", dc=12, **more: [  # noqa: E731
        "odd", {"action": "rollCheck", "parameters": dict(characterName="Hilda", stat=stat, dc=dc, **more)}]
    back = lambda told, *a, last=False, **kw: main._spent_check_refusal(draft(*a, **kw), party, told, last)  # noqa: E731
    game.tell("SQ001", "in progress")
    assert shown() == lines and back(set()) is None
    game.tell("SQ001.upper", "completed")
    assert shown() == lines[1:] and room["dcChecks"] is lines
    assert shown(dcChecks=["Athletics DC 12: Heave out the stone"]) == [] and shown(locationId="RO05") == lines
    assert shown(dcChecks=lines + ["Athletics DC 12: Pull out the cart"]) == lines + ["Athletics DC 12: Pull out the cart"]
    assert shown(dcChecks=None) is None
    told = set()
    assert back(told, last=True) is None and not told
    assert back(told) == ('rollCheck skill:athletics DC 12 is the check for "Mend the upper forge", and that is over. Nobody '
                          "does it a second time: leave the check out and tell what the character finds. If the player tries "
                          "something else here, keep the check.")
    assert back(told) is None  # the storyteller may know of another deed
    for odd in (dict(dc=13), dict(stat="skill:arcana"), dict(hazardId="H01"), dict(stat=["skill:athletics"]), dict(dc="12"), dict(dc=[12])):
        assert back(set(), **odd) is None
    party["worldConditions"]["currentLocationId"] = "RO05"
    assert back(set()) is None
    party["worldConditions"]["currentLocationId"] = "RO04"
    # Failed for good is over too; a check that an open part shares stays.
    game.tell("SQ001.river", "failed")
    assert shown() == [lines[1], lines[4]] and "Mend the river forge" in back(set(), "check:strength", 14)
    game.begin([{"id": "upper", "label": "A", "done": {"checks": [{"locationId": "RO04", "stat": "skill:athletics", "dc": 12}]}},
                {"id": "gate", "label": "B", "done": {"checks": [{"locationId": "RO04", "stat": "skill:athletics", "dc": 12}]}}])
    assert shown() == lines and back(set()) is None
    (game.root / "live_state.json").write_text("{")
    assert shown() == lines and back(set()) is None
    assert quest_parts.deed("skill:sleight-of-hand") == "Sleight of Hand"


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_what_is_told_of_the_parts(forges):
    """The words that were replayed, from the engine's record, for the quests of this place."""
    import json
    from core.nql import occupants
    from core.nql.item_catalog import entry, module_catalog_id
    from utils import quest_parts, quest_record

    game = forges
    begin = lambda **side: game.begin([  # noqa: E731
        {"id": "upper", "label": "Mend the  upper forge", "done": {"checks": [
            {"locationId": "RO04", "stat": "skill:athletics", "dc": 12}, {"locationId": "RO04", "stat": "check:strength", "dc": 14},
            {"locationId": "RO05", "stat": "skill:arcana", "dc": 9}]}},
        {"id": "river", "label": "Mend the river forge", "done": {"handedOver": [{"itemKey": "harmonic_crystal", "locationId": "RO06"}]}},
        {"id": "gate", "label": "Mend the gate forge"}], **side)
    begin()
    at = lambda place: game.tracker(world={"currentLocationId": place}) or quest_parts.notes(game.module)  # noqa: E731
    assert at("RO04") is None  # not begun
    game.tell("SQ001", "in progress")
    title = quest_parts.standing(game.module)[0][1]
    only = lambda ident, label: (' Only you can tell when "%s" is done: send updatePlot with plotPointId "SQ001.%s" and '  # noqa: E731
                                 '"completed" in the reply that tells it.' % (label, ident))
    head = 'he quest "%s" (SQ001) has parts, and the game keeps them.' % title
    stays = (" A part that is done stays done: the people there know it, and nobody does it a second time. An open part is not "
             "done, whatever was said before.")
    leave = (' The game marks a part when it happens and closes the quest with the last one: send no updatePlot with '
             '"completed" for SQ001.')
    all_open = (' Still open: "Mend the upper forge" (SQ001.upper), "Mend the river forge" (SQ001.river), "Mend the gate '
                'forge" (SQ001.gate).')
    told, review = at("RO04")
    assert told == ("Engine note: t" + head + all_open + stays + leave
                    + ' Here "Mend the upper forge" is done by a won check: Athletics DC 12 or Strength DC 14. When the party does '
                    'it in another good way that needs no such check, send updatePlot with plotPointId "SQ001.upper" and '
                    '"completed" in the reply that tells it.' + only("gate", "Mend the gate forge"))
    judged = (" A done part may be told, shown and used, without a check, and needs no updatePlot. A draft that says an open part is "
              "done is wrong, unless "
              "the party does it in this turn; it then sends updatePlot with that part's id and \"completed\", and if only that "
              "is missing, ask for it.")
    closes = (' The game closes the quest itself: ask for no updatePlot with "completed" for SQ001, and never reject a draft only '
              "because it sends one.")
    assert review == ("Engine note for this review. T" + head + all_open + judged + ' Here "Mend the upper forge" needs a won '
                      "check first: Athletics DC 12 or Strength DC 14. Only another good way, one that needs no such check, goes "
                      "without it." + closes)
    # A thing that only the story knows cannot be seen by the game; the real one can.
    assert at("RO06")[0].endswith(leave + only("river", "Mend the river forge") + only("gate", "Mend the gate forge"))
    row = {"item_name": "Hide", "quantity": 1, "catalog_id": module_catalog_id(game.module, "harmonic_crystal")}
    (game.root / "characters/hilda.json").write_text(json.dumps(dict(name="Hilda", level=1, equipment=[row])))
    told, review = at("RO06")
    gives = (' Here "Mend the river forge" is done when the party hands over the %s: the reply that tells it records that with transferItem, '
             'also to somebody outside the party, or with updateCharacterInfo where nobody takes it, and the game marks the part. Only when '
             'the party does it in another good way, without handing it over, send updatePlot with plotPointId "SQ001.river" and '
             '"completed" in the reply that tells it.')
    assert gives.split("%s")[0] in told and gives.split("%s")[1] in told and only("river", "Mend the river forge") not in told
    assert (": the game sees that itself, so ask for no updatePlot then, and never reject a draft only because it sends one." + closes) in review
    game.tell("SQ001.upper", "completed"), game.tell("SQ001.gate", "failed")
    told, review = at("RO04")
    assert ' Done: "Mend the upper forge". Failed: "Mend the gate forge". Still open: "Mend the river forge" (SQ001.river).' in told
    assert told.endswith(' A failed part can never be done, so the quest cannot be completed any more: when its story is over, '
                         'send updatePlot with "failed" for SQ001.') and leave not in told and closes not in review
    assert at("RO02") is None
    begin(involvedLocations=["RO05"])
    assert at("RO02") is None and at("RO05") and at("RO04")

    # What the draft's own action does is marked by the game: nobody has to report it. Seat 45, call 176: three drafts lost.
    stand = " and never reject a draft only because it sends one."
    marks = lambda label, how: ' The game itself marks "%s" as done when %s: ask for no updatePlot then,%s' % (label, how, stand)  # noqa: E731
    game.begin([{"id": "yard", "label": "Reach the smithy yard", "after": ["crystal"],  # its check here is no deed of it yet
                 "done": {"visited": ["RO05"], "checks": [{"locationId": "RO04", "stat": "skill:nature", "dc": 11}]}},
                {"id": "crystal", "label": "Take the crystal", "done": {"found": ["harmonic_crystal", "no_such_thing"]}},
                {"id": "mill", "label": "Mend the gate forge", "done": {"solved": ["PZ1"], "resolved": [{"locationId": "RO06", "occupant": "bandit"}]}},
                {"id": "bell", "label": "Mend the upper forge", "done": {"checks": [{"locationId": "RO05", "stat": "skill:athletics", "dc": 9}]}},
                {"id": "river", "label": "Bring the crystal back", "done": {"handedOver": [{"itemKey": "harmonic_crystal", "locationId": "RO06"}]}},
                {"id": "thanks", "label": "Thank the smith"}])
    game.tell("SQ001", "in progress")
    told, review = at("RO04")
    assert review.endswith(judged + marks("Reach the smithy yard", "transitionLocation brings the party to RO05")
                           + marks("Take the crystal", "acquireItem takes the " + entry(row["catalog_id"])["name"])
                           + marks("Mend the gate forge", "resolvePuzzle solves PZ1") + closes)
    assert "The game itself marks" not in told
    # A check won in this very turn is on record before the draft: calls 1739 and 1928 of seat 44 asked for its report.
    won = ' The game has already marked "Mend the upper forge" as done by the check Athletics DC 9: ask for no updatePlot for it,' + stand
    assert won not in at("RO05")[1]
    _win_check(game, "RO05", 9, 1)
    told, review = at("RO05")
    assert review.count(won) == 1 and "already marked" not in told and "already marked" not in at("RO04")[1]
    game.tell("SQ001.thanks", "completed")
    assert at("RO05")[1].count("already marked") == 1  # done by the storyteller's word: no check to name
    # The game marks a part once. One that was taken back is the storyteller's to report, and so is a foe who only fled.
    parts = [{"id": "yard", "label": "Reach the smithy yard", "done": {"visited": ["RO05"]}},
             {"id": "foe", "label": "Rid the gate forge of its foe", "done": {"resolved": [{"locationId": "RO06", "occupant": "bandit"}]}},
             {"id": "thanks", "label": "Thank the smith"}]
    yard = marks("Reach the smithy yard", "transitionLocation brings the party to RO05")
    game.anew(parts), game.tracker(world={"currentLocationId": "RO04"}), game.tell("SQ001", "in progress")
    assert at("RO04")[1].endswith(judged + yard + closes)
    game.tell("SQ001.yard", "completed"), game.tell("SQ001.yard", "reopened")
    assert yard in at("RO04")[1]  # closed by the storyteller's word: the game can still mark it
    at("RO05"), game.look()
    assert game.states()["yard"] == "completed" and game.tell("SQ001.yard", "reopened")["outcome"] == "applied"
    game.look()
    assert game.states()["yard"] == "started" and at("RO04")[1].endswith(judged + closes)

    # Two such quests at one place: the one with a deed here stands first; the other goes before a name is cut.
    def two(label):
        plot = _forges([{"id": "a", "label": "Ask the reeve"}, {"id": "b", "label": label}])
        side = plot["plotPoints"][0]["sideQuests"]
        side.append(dict(_forges([{"id": "c", "label": "Clear the well", "done": {"visited": ["RO05"], "checks": [
            {"locationId": "RO04", "stat": "skill:nature", "dc": 11}]}}, {"id": "d", "label": "Fill the trough"}])
            ["plotPoints"][0]["sideQuests"][0], id="SQ002", title="The well"))
        for name in ("module_plot_BU.json", "module_plot.json"):
            (game.root / "modules" / game.module / name).write_text(json.dumps(plot))
        (game.root / "live_state.json").unlink()
        quest_record._VIEW_CACHE.clear()
        assert occupants.request(view=("loc:%s/RO04" % game.module,))["ok"]
        game.quests.settle()
        game.tell("SQ001", "in progress"), game.tell("SQ002", "in progress")
        return at("RO04")

    told, review = two("Ask the smith")
    for text in (told, review):
        assert 0 < text.index('he quest "The well" (SQ002)') < text.index(' The quest "%s" (SQ001)' % title)
    assert told.startswith("Engine note: the quest") and review.startswith("Engine note for this review. The quest")
    told, review = two("Ask " + "o" * 400)
    assert "(SQ002)" in told and "(SQ002)" in review and "SQ001" not in told + review


@pytest.mark.parametrize("begun", [True, False], ids=["begun", "nobody said so"])
@pytest.mark.parametrize("ending", ["a blow", "a life"])
@pytest.mark.parametrize("group_game", [("The_Thornwood_Watch", "NC05"), ("My_Own_Module", "NC05")], indirect=True)
def test_the_fall_of_the_villain_does_not_end_what_he_began(quest_game, monkeypatch, ending, begun):
    """Seat 38, screens 307-327: the sorcerer fell, the main step closed, and the stone that made him still stood. Both are
    the step now. What is left is told there, and the journal shows where to go for it. The storyteller of seat 38 never
    began the step: his fall does."""
    import json
    import main
    import shutil
    from pathlib import Path
    from core.ai import conversation_utils
    from core.managers import checks_state
    from utils import completed_scenes, quest_parts, quest_record

    game, module = quest_game, quest_game.module
    folder = game.root / "modules" / module
    shutil.copy(folder / "module_plot_BU.json", folder / "module_plot.json")
    for ident in ("PP001", "PP002", "PP003"):
        game.record("complete", ident)
    status = lambda ident: quest_record.quest_view(module)[ident]["status"]  # noqa: E731
    room = next(r for r in json.loads((folder / "areas/NCW001_BU.json").read_text())["locations"] if r["locationId"] == "NC05")
    see = lambda: completed_scenes.project(module, room)  # noqa: E731
    quest_record.apply_typed_completions(module)
    if begun:
        game.record("start", "PP004")
        assert "Destroy the Voidstone" in quest_parts.notes(module)[0]
    assert see() is room and (status("PP004") == "started") is begun
    # What the last turn left for the storyteller: the room and the plot status, from before the fall.
    party = json.loads(Path("party_tracker.json").read_text())
    party["worldConditions"]["currentAreaId"] = "NCW001"
    Path("party_tracker.json").write_text(json.dumps(party))
    shutil.copy(folder / "areas/NCW001_BU.json", folder / "areas/NCW001.json")
    told = lambda: "\n".join(m["content"] for m in history)  # noqa: E731
    place = conversation_utils._location_context_message(party, "NCW001", "NC05")
    plot = {"role": "system", "content": conversation_utils.format_plot_for_ai(quest_record.module_plot(module))}
    history = [{"role": "system", "content": "The rules."}, plot, place, {"role": "user", "content": "I look around."}]
    assert main._close_met_quests(module, history) == [] and history[1:3] == [plot, place]  # nothing has changed
    assert game.occupants.request('resolve occupant "occ:%s/NC05/malarok_the_corruptor" as defeated;' % module, "falls")["ok"]
    journals = []
    with monkeypatch.context() as patch:
        patch.setattr(quest_record, "journal_after_change", journals.append)
        assert main._close_met_quests(module, history) == [] and journals == [module] * (not begun)
    assert "Malarok is beaten; the Voidstone is not." not in told()
    assert conversation_utils.refresh_stale_context(history) is True and len(history) == 4
    assert "Malarok is beaten; the Voidstone is not." in told() and "Until Malarok is beaten" not in told()
    assert "[ACTIVE]: Confronting the Corruptor (PP004)" in told() and history[0]["content"] == "The rules."
    assert conversation_utils.refresh_stale_context(history) is False
    assert [status(key) for key in ("PP004.malarok", "PP004.stone", "PP004", "PP005")] == [
        "completed", "unstarted", "started", "unstarted"]
    story, review = quest_parts.notes(module)
    for text in (story, review):
        assert 'Done: "Defeat Malarok the Corruptor". Still open: "Destroy the Voidstone" (PP004.stone).' in text
        assert "Athletics DC 12" in text
    left = see()
    assert "still pulses" in left["description"] and len(left["dcChecks"]) == 3 and "offers its own life" in left["dmInstructions"]
    if ending == "a blow":
        checks_state.add_result("a roll", won=_won(module, "NC05"))
        assert quest_record.apply_typed_completions(module) == ["PP004"]
    else:
        answer = quest_record.apply_update(dict(plotPointId="PP004.stone", newStatus="completed",
                                                plotImpact="The Hart gave its life, and the stone is dead."), "life", module)
        assert answer["outcome"] == "applied"
        quest_record.apply_typed_completions(module)
    assert status("PP004") == "completed" and quest_parts.notes(module) is None
    assert "The Voidstone is dead" in see()["description"] and see()["dcChecks"] == [] and "nothing is left to do" in see()["dmInstructions"]


@pytest.fixture
def salt_road(quest_game, monkeypatch):
    """An adventure nobody has written yet, the main steps of which are given as (rooms to visit, whom to beat there or
    None), or as (its place, None): that one the game cannot see done at all, only the storyteller."""
    import json
    from core.managers import checks_state
    from utils import quest_player_formatter, quest_record

    game = quest_game
    game.journals, game.told, ways = [], [], iter(range(1000))
    monkeypatch.setattr(quest_player_formatter, "format_quests_for_player", lambda module: game.journals.append(module) or True)
    game.at = "RO06"

    def begin(*steps, parts={}, boss=False):
        """boss: the author says of the bandits at RO06 that they have to be beaten."""
        points = []
        for number, (rooms, foe) in enumerate(steps, 1):
            block, place = {"version": 1, "impact": "The author's words."}, rooms if isinstance(rooms, str) else "RO001"
            block.update({"visited": rooms} if rooms else {}, **({"resolved": [{"locationId": foe[0], "occupant": foe[1]}]} if foe else {}))
            points.append({"id": "PP00%d" % number, "title": "Step %d" % number, "description": "", "location": place,
                           "nextPoints": ["PP00%d" % (number + 1)] if number < len(steps) else [], "status": "not started",
                           "plotImpact": "", "sideQuests": [], **({} if place == rooms else {"completion": block}),
                           **({"parts": parts[number]} if number in parts else {})})
        folder = game.root / "modules" / game.module
        for name in ("module_plot_BU.json", "module_plot.json"):
            (folder / name).write_text(json.dumps({"plotTitle": "The Salt Road", "mainObjective": "Walk it.", "plotPoints": points}))
        declared = json.loads((folder / "module_declaration.json").read_text())
        declared.pop("arrivals", None)
        declared["bossEncounters"] = [{"locationId": "RO06", "occupant": "bandit"}] if boss else []
        (folder / "module_declaration.json").write_text(json.dumps(declared))
        (game.root / "live_state.json").unlink()
        checks_state.write_checks_state(checks_state._empty())
        quest_record._VIEW_CACHE.clear()
        game.at = "RO06"
        game.tracker(world={"currentLocationId": "RO06", "currentAreaId": "RO001"})
        assert game.occupants.request(view=("loc:%s/RO06" % game.module,))["ok"]
        assert quest_record.quest_view(game.module, create=True)

    def go(room):
        number, place = next(ways), lambda r: '"loc:%s/%s"' % (game.module, r)
        reply = game.occupants.request(
            'record journal "d%d" departure at %s;\nadvance time by 300;\nrecord journal "a%d" arrival at %s;' % (
                number, place(game.at), number, place(room)), "way:%d" % number, align=False)
        assert reply["ok"], reply
        game.at = room
        game.tracker(world={"currentLocationId": room, "currentAreaId": room[:2] + "001"})

    def tell(number, status="in progress", **more):
        game.told.append(number)
        return quest_record.apply_update(dict(plotPointId="PP00%d" % number, newStatus=status, plotImpact="Told %d." % number, **more),
                                         "salt:%d" % len(game.told), game.module)["outcome"]

    def end(outcome):
        who = '"occ:%s/RO06/bandit"' % game.module
        reply = game.occupants.request("count occupant %s as 2;\nresolve occupant %s as %s;" % (who, who, outcome), outcome)
        assert reply["ok"], reply

    def wait():
        reply = game.occupants.request("advance time by 60;", "wait:%d" % next(ways), align=False)
        assert reply["ok"], reply

    game.begin, game.go, game.tell, game.end, game.wait = begin, go, tell, end, wait
    game.look = lambda: quest_record.apply_typed_completions(game.module)
    game.step = lambda number: quest_record.module_plot(game.module)["plotPoints"][number - 1]
    game.ready = lambda: [p["id"][-1] for p in quest_record.module_plot(game.module)["plotPoints"] if p["ready"] and p["status"] == "not started"]
    game.done = lambda: quest_record.module_complete(quest_record.module_plot(game.module))
    return game


_CALLED = {  # the party comes to RO04, where a deed names the smith, who lives at RO01: is the smith there?
    "a step not begun": True, "a step in progress": True, "met at home just before": True, "a side quest": True, "a part": True,
    "after a storyteller moved them to another room of theirs": True, "a refusal of the engine": False, "no engine": False, "no place on the tracker": False,
    "the step is over": False, "no deed names them here": False, "the module keeps nobody once": False, "an unreadable declaration": False,
    "the room has its own record": False, "joined": False, "died": False, "surrendered": False, "departed": False,
    "the story took them elsewhere": False, "cannot walk": False, "in an open fight": False, "a fight here is open": False,
    "sent somewhere with this very move": False, "joins with this very move": False, "a companion has their name": False,
    "a join that was dropped": True}


@pytest.mark.parametrize("group_game", ["The_Salt_Road"], indirect=True)
@pytest.mark.parametrize("case", _CALLED)
def test_whom_a_deed_names_is_in_the_room_when_the_party_comes(salt_road, monkeypatch, case):
    """One smith, one record at home, and a second room where the author shows them: the engine has them there
    when the party comes in, under the same id, once for each arrival, and at home again when the party comes there."""
    import json
    from core.nql import posted_return
    from utils import quest_record
    from utils.module_path_manager import character_sheet_path
    from web import web_interface as web

    game, who, dm = salt_road, "Bryn Ash, smith of the upper forge", web.dm_main
    folder, home = game.root / "modules" / game.module, "occ:%s/RO01/bryn_ash_smith_of_the_upper_forge" % game.module
    for path in (folder / "areas").glob("*.json"):
        area = json.loads(path.read_text(encoding="utf-8"))
        for room in area["locations"]:
            if room["locationId"] in ("RO01", "RO04", "RO05"):
                room.setdefault("npcs", []).append({"name": who, "description": "Soot to the elbows.", "disposition": "friendly"})
        path.write_text(json.dumps(area), encoding="utf-8")
    path = folder / "module_declaration.json"
    declared = json.loads(path.read_text(encoding="utf-8"))
    once = dict(declared, beings=[{"name": who, "home": "RO01", "appearances": ["RO01", "RO04", "RO05"], "aliases": ["Bryn"]}])
    if case not in ("the module keeps nobody once", "the room has its own record"):
        declared = once
    path.write_text(json.dumps(declared), encoding="utf-8")
    deed, asked = ("RO04", "bryn"), iter(range(100))
    own = case not in ("a side quest", "a part", "no deed names them here")
    parts = {1: [{"id": "ask", "label": "Ask the smith", "done": {"resolved": [dict(locationId=deed[0], occupant=deed[1])]}}]}
    game.begin((["RO04"], deed if own else None), (["RO02"], None), parts=parts if case == "a part" else {})
    if case == "a side quest":
        for name in ("module_plot_BU.json", "module_plot.json"):
            plot = json.loads((folder / name).read_text())
            plot["plotPoints"][1]["sideQuests"] = [dict(
                id="SQ001", title="The smith", description="", involvedLocations=[], status="not started", plotImpact="",
                completion=dict(version=1, impact="Done.", resolved=[dict(locationId=deed[0], occupant=deed[1])]))]
            (folder / name).write_text(json.dumps(plot))
        (game.root / "live_state.json").unlink()
        quest_record._VIEW_CACHE.clear()
        assert game.occupants.request(view=("loc:%s/RO06" % game.module,))["ok"] and quest_record.quest_view(game.module, create=True)

    if case == "the room has its own record":  # a game begun before the module kept them once
        path.write_text(json.dumps(once), encoding="utf-8")
        both = [row["id"].split("/")[1] for row in json.loads((game.root / "live_state.json").read_text())["occupants"] if row.get("name") == who]
        assert sorted(both) == ["RO01", "RO04", "RO05"]

    def engine(line):
        assert game.occupants.request(line, "bryn:%d" % next(asked), align=False)["ok"], line

    def smith():
        row = game.occupants.world_occupant(json.loads((game.root / "live_state.json").read_text()), home)
        return row["location"].rsplit("/", 1)[1]

    def arrive(room, name=None, actions=()):
        game.go(room)
        checkpoint = {"operation_id": name or "op-%d" % next(asked), "deferred_actions": {"actions": list(actions)}}
        posted_return.come_to_deeds(checkpoint, game.party if case != "no place on the tracker" else {"module": game.module})
        return checkpoint

    move = lambda room: engine('move occupant "%s" to "loc:%s/%s";' % (home, game.module, room))  # noqa: E731
    actions = ()
    if case == "a step in progress":
        game.tell(1)
    elif case == "met at home just before":
        arrive("RO01")
    elif case == "after a storyteller moved them to another room of theirs":
        move("RO05")
    elif case == "the step is over":
        game.tell(1), game.tell(1, "completed")
    elif case == "an unreadable declaration":
        path.write_text("{")
    elif case in ("joined", "died", "surrendered", "departed"):
        engine('resolve occupant "%s" as %s%s;' % (home, case, ' because "Gone."' if case == "departed" else ""))
    elif case == "the story took them elsewhere":
        move("RO02")
    elif case == "cannot walk":
        sheet = game.root / character_sheet_path(home.rsplit("/", 1)[1])
        sheet.write_text(json.dumps({"name": who, "hitPoints": 0, "maxHitPoints": 9, "status": "unconscious"}))
    elif case == "in an open fight":
        fights = game.root / "modules" / "encounters"
        fights.mkdir(exist_ok=True)
        (fights / "encounter_RO01-E1.json").write_text(json.dumps(dict(encounterId="RO01-E1", creatures=[
            dict(name=who, type="npc", occupantId=home, status="alive", currentHitPoints=9)], combatState={})))
    elif case == "a fight here is open":
        game.tracker(world={"activeCombatEncounter": "RO04-E1"})
    elif case == "sent somewhere with this very move":
        actions = [dict(family="moveOccupant", status="pending", receipt=dict(occupant_id=home))]
    elif case == "joins with this very move":
        actions = [dict(family="updatePartyNPCs", status="staged", receipt=dict(operation="add", occupant_id=home, outcome_kind="join"))]
    elif case == "a join that was dropped":
        actions = [dict(family="updatePartyNPCs", status="staged", receipt=dict(operation="add", npc_status="dropped", owner=who))]
    elif case == "a companion has their name":
        game.tracker(partyNPCs=[dict(name=who, occupantId=home)])
    elif case == "a refusal of the engine":
        real = game.occupants.request
        monkeypatch.setattr(game.occupants, "request", lambda line=None, *a, **kw: (
            {"ok": False} if str(line).startswith("move occupant") else real(line, *a, **kw)))
    before, sent, answers = smith(), [], game.occupants.request

    def engine_is_asked(line=None, *args, **kwargs):
        if str(line).startswith("move occupant"):
            sent.append(line)
            if case == "no engine":
                raise posted_return.apply.EngineUnavailable("gone")
        return answers(line, *args, **kwargs)

    monkeypatch.setattr(game.occupants, "request", engine_is_asked)
    checkpoint = arrive("RO04", actions=actions)
    assert smith() == ("RO04" if _CALLED[case] else before)
    assert len(sent) == (_CALLED[case] or case in ("no engine", "a refusal of the engine"))  # in doubt it is not even asked
    if not _CALLED[case]:
        return
    here = "loc:%s/RO04" % game.module
    assert [row["id"] for row in game.occupants.view([here])[0]["present"] if row["kind"] == "person"].count(home) == 1
    # The arrival is written after that, and it knows the smith.
    seen = {}
    monkeypatch.setattr(dm, "generate_transition_narration", lambda *a, **kw: "You go.")
    monkeypatch.setattr(dm, "generate_seamless_transition_narration", lambda *a, **kw: "You go and arrive.")
    monkeypatch.setattr(dm, "generate_arrival_narration", lambda first, party, history, facts, **kw: seen.update(facts=facts) or "You arrive.")
    monkeypatch.setattr(dm, "_transition_departure_prompt", lambda *a, **kw: "")
    monkeypatch.setattr(dm.location_manager, "get_storage_at_location", lambda place: [])
    forge, = [room for path in (folder / "areas").glob("*_BU.json") for room in json.loads(path.read_text(encoding="utf-8"))["locations"]
              if room["locationId"] == "RO04"]
    monkeypatch.setattr(dm, "get_location_data_from_party_tracker", lambda party: forge)
    arrive("RO03")
    assert smith() == "RO04"  # whom the party only leaves stays there
    move("RO01")
    game.go("RO04")
    dm._run_transition_chain(dict(checkpoint, operation_id="chain"), game.party, [])
    assert smith() == "RO04" and "PRESENT HERE" in seen["facts"] and who in seen["facts"]
    # The same arrival, gone on with after a stop, moves nobody a second time.
    move("RO01")
    posted_return.come_to_deeds(dict(checkpoint, operation_id="chain"), game.party)
    assert smith() == "RO01"
    move("RO04")
    arrive("RO02")
    assert smith() == "RO04"
    arrive("RO01")
    assert smith() == "RO01"


@pytest.mark.parametrize("group_game", ["The_Salt_Road"], indirect=True)
def test_the_storyteller_is_told_when_a_step_is_done_that_the_game_cannot_see(salt_road, monkeypatch):
    """The author's sentence stands in the note in place of the title, for a main step in progress that has neither a
    part nor somebody to beat; and in no request as a field."""
    import json
    from utils import quest_leads, quest_parts, quest_record

    game, note = salt_road, 'Engine note: only you can tell when %s: send updatePlot with plotPointId "%s" and "completed" in the reply that tells it.'
    part = [{"id": "ask", "label": "Ask for the way", "done": {"visited": ["RO05"]}}]
    game.begin(("RO06", None), (["RO05"], None), (["RO05"], ("RO06", "bandit")), ("RO05", None), parts={4: part})
    path = game.root / "modules" / game.module / "module_plot.json"
    plot = json.loads(path.read_text())
    for number, point in enumerate(plot["plotPoints"], 1):
        point["doneWhen"] = "Done when the party has seen  sign %d." % number
        point["sideQuests"] = [dict(id="SQ00%d" % number, title="Aside", description="", involvedLocations=[], status="not started",
                                    plotImpact="", doneWhen="Done when nobody asks.")]
    for name in ("module_plot.json", "module_plot_BU.json"):
        (path.parent / name).write_text(json.dumps(plot))
    (game.root / "live_state.json").unlink()
    quest_record._VIEW_CACHE.clear()
    assert game.occupants.request(view=("loc:%s/RO06" % game.module,))["ok"] and quest_record.quest_view(game.module, create=True)
    assert "doneWhen" not in str(quest_record.module_plot(game.module)) and "doneWhen" not in str(quest_leads.strip(json.loads(path.read_text())))
    assert quest_parts.notes(game.module) is None  # nothing is in progress
    game.tell(1)
    assert quest_parts.notes(game.module) == (note % ("the party has seen sign 1", "PP001"), "")
    # The reviewer's own note stays as it is, and the storyteller's goes on after the others.
    assert quest_leads.with_parts(("Leads.", "For the review."), quest_parts.notes(game.module)) == (
        "Leads. " + note % ("the party has seen sign 1", "PP001"), "For the review.")
    assert quest_record.apply_update(dict(plotPointId="SQ001", newStatus="in progress", plotImpact="Told."), "aside", game.module)["outcome"] == "applied"
    assert quest_record.module_plot(game.module)["plotPoints"][0]["sideQuests"][0]["status"] == "in progress"
    assert quest_parts.notes(game.module)[0] == note % ("the party has seen sign 1", "PP001")  # a side quest has no such words
    game.tell(1, "completed")
    game.tell(2)
    assert quest_parts.notes(game.module)[0] == note % ("the party has seen sign 2", "PP002")
    game.tell(2, "completed")
    game.tell(3)
    assert quest_parts.notes(game.module) is None  # it is over with the bandit
    game.tell(3, "completed")
    game.tell(4)
    told, review = quest_parts.notes(game.module)
    assert "sign 4" not in told and '"Ask for the way" (PP004.ask)' in told and review.startswith("Engine note for this review. The quest")
    # Beside such a step the deeds of the quest at hand are told, however long both are.
    with monkeypatch.context() as patch:
        patch.setattr(quest_parts, "MOST_TOLD", 1)
        patch.setattr(quest_parts, "_by_word", lambda *_: [("only you can tell.", "")])
        assert quest_parts.notes(game.module) == ("Engine note: only you can tell. The" + told[len("Engine note: the"):], review)
    with monkeypatch.context() as patch:
        two = quest_parts.standing(game.module) * 2
        patch.setattr(quest_parts, "standing", lambda *_, **__: two)
        patch.setattr(quest_parts, "_by_word", lambda *_: [("only you can tell" + "." * quest_parts.MOST_TOLD, "")])
        assert quest_parts.notes(game.module)[0].count('"Ask for the way" (PP004.ask)') == len(two) == 2
    # What does not fit is left out whole, the later quest first, and the log names it.
    with monkeypatch.context() as patch:
        from utils import enhanced_logger

        lines, (ident, title, rows) = [], quest_parts.standing(game.module)[0]
        patch.setattr(quest_parts, "standing", lambda *_, **__: [(ident, title, rows), ("SQ008", "Second", rows), ("SQ009", "Third", rows)])
        patch.setattr(enhanced_logger, "info", lambda line, **_: lines.append(line))
        assert quest_parts.notes(game.module)[0].count(" has parts,") == 3 and not lines
        patch.setattr(quest_parts, "MOST_TOLD", 10)
        kept = quest_parts.notes(game.module)
        assert [note.count(" has parts,") for note in kept] == [1, 1] and "(%s)" % ident in kept[0]
        assert lines == ["QUEST PARTS: the turn's note is full (10 bytes); left out: SQ008, SQ009"]
    # An author who writes no such sentence, or one of another form, gets the game as it was.
    for other in ("When it is over.", "", 7, None):
        for point in plot["plotPoints"]:
            point.pop("parts", None)
            point.pop("completion", None)
            point["doneWhen"] = other
        path.write_text(json.dumps(plot))
        assert quest_parts.notes(game.module) is None


@pytest.mark.parametrize("group_game", ["The_Salt_Road"], indirect=True)
def test_a_step_that_nobody_closed_does_not_hold_up_the_story(salt_road):
    """The storyteller only ever says that a step goes on. At its own place the next one is offered; once that is
    begun there, the one before is over, in the words that were told; and the adventure can be finished."""
    from core.managers import checks_state
    from utils.plot_formatting import format_plot_for_ai
    from utils import quest_record

    game = salt_road
    game.begin(("RO06", None), ("RO02", None), ("RO03", None), ("RO04", None))
    game.go("RO02")
    assert game.ready() == ["1"]  # the step before it is not begun
    game.go("RO06")
    assert game.tell(1) == "applied" and game.ready() == [] and game.look() == []
    game.go("RO02")
    assert game.ready() == ["2"] and game.step(2)["open"] == ["PP001"]
    text = format_plot_for_ai(quest_record.module_plot(game.module))
    offered, later = text[text.index("NEXT OBJECTIVES"):].split("LATER OBJECTIVES")
    assert "(PP002)" in offered and "Still requires" not in offered and "Still requires: PP002" in later
    assert game.look() == [] and not game.journals  # offered is not begun
    game.go("RO03")
    assert game.ready() == []  # and it is not offered anywhere else
    game.go("RO02")
    assert game.tell(2) == "applied" and game.look() == ["PP001"] and len(game.journals) == 1
    first = game.step(1)
    assert first["status"] == "completed" and first["plotImpact"] == "Told 1." and "aheadOf" not in first
    assert checks_state.consume_quest_notes() == []  # nothing new is said to the storyteller
    # The storyteller says that it is not over after all: then it stays, until a later step is over.
    game.go("RO06")
    assert game.tell(1, "reopened") == "applied" and game.look() == []
    game.go("RO02")
    assert game.look() == [] and game.step(1)["status"] == "in progress"
    # The next step is begun by hearsay, away from its place: nothing is over yet.
    assert game.tell(3) == "applied" and game.look() == [] and game.step(2)["status"] == "in progress"
    game.go("RO03")
    game.tracker(module="Another Road")
    assert game.look() == [] and game.ready() == []
    game.tracker(module=game.module.replace("_", " "))
    assert game.look() == ["PP001", "PP002"]
    game.go("RO04")
    game.tracker(module="Another Road")
    assert game.ready() == []
    game.tracker(module=game.module)
    assert game.ready() == ["4"] and game.tell(4) == "applied" and game.look() == ["PP003"] and game.done() == (3, 4, False)
    assert game.tell(4, "completed") == "applied" and game.done() == (4, 4, True) and game.look() == []


@pytest.mark.parametrize("group_game", ["The_Salt_Road"], indirect=True)
def test_a_deed_still_undone_is_passed_only_on_new_ground(salt_road):
    """Who goes home again while the enemy of the step stands has not finished it; who found a way round has."""
    game = salt_road
    steps = ((["RO05"], ("RO06", "bandit")), ("RO02", None), ("RO03", None))
    game.begin(*steps)
    game.go("RO02"), game.go("RO06")
    game.tell(1), game.go("RO02")
    assert game.ready() == [] and game.look() == []
    game.tell(2)  # begun all the same: still the enemy stands
    assert game.look() == [] and game.step(1)["status"] == "in progress"
    game.go("RO03")
    assert game.ready() == ["3"]  # nobody ever closes 2, and its place was new to nobody
    game.tell(3)
    assert game.look() == ["PP001", "PP002"]
    # The engine has no record of whom the step names, so nobody can ever do that deed.
    game.begin((["RO05"], ("RO04", "nobody")), ("RO06", None))
    game.tell(1), game.go("RO02"), game.go("RO06")
    assert game.ready() == ["2"]
    assert game.tell(2) == "applied" and game.look() == ["PP001"]
    # Who went elsewhere is on record, and not dealt with.
    game.begin((None, ("RO01", "ranger_elen")), ("RO06", None))
    game.tell(1), game.go("RO02")
    assert game.occupants.request('move occupant "occ:%s/RO01/ranger_elen" to "loc:%s/RO03";' % (game.module, game.module), "off", align=False)["ok"]
    game.go("RO06")
    assert game.ready() == []
    # The place they set out from is no new ground, though the journal begins with leaving it.
    game.begin(steps[0], ("RO06", None))
    game.tell(1), game.wait(), game.go("RO02"), game.go("RO06")
    assert game.ready() == []
    # Nor is the place where the step itself was begun on arrival.
    game.begin((None, ("RO01", "ranger_elen")), ("RO01", None))
    game.go("RO01"), game.tell(1), game.wait()
    assert game.ready() == []
    # Found another way round. An enemy who fled can come back: at home that is not enough.
    game.begin(*steps)
    game.tell(1), game.go("RO02")
    assert game.ready() == ["2"] and game.tell(2) == "applied" and game.look() == ["PP001"]
    game.begin(*steps)
    game.go("RO02"), game.go("RO06"), game.tell(1)
    game.end("fled")
    game.go("RO02")
    assert game.ready() == [] and game.tell(2) == "applied" and game.look() == []


@pytest.mark.parametrize("group_game", ["The_Salt_Road"], indirect=True)
def test_the_main_line_goes_on_only_past_what_is_over(salt_road):
    """What the review of the main line found: none of these may read completed."""
    game = salt_road
    status = lambda: [game.step(number)["status"] for number in (1, 2)]
    # The deed of step 2 was done early; the enemy of step 1 still stands. Passing the old field ends nothing.
    game.begin((None, ("RO01", "ranger_elen")), (None, ("RO06", "bandit")))
    game.end("defeated"), game.go("RO02"), game.tell(1), game.go("RO06")
    assert game.look() == [] and status() == ["in progress", "not started"]
    # A later step that failed says nothing about the one before it.
    game.begin(("RO06", None), ("RO02", None), ("RO03", None))
    game.tell(1), game.go("RO02"), game.tell(2, "failed")
    assert game.look() == [] and status() == ["in progress", "failed"]
    # Reopened in the very minute the next step began, or in any later one: it stays open.
    game.begin((None, ("RO06", "bandit")), ("RO02", None))
    game.tell(1), game.end("defeated"), game.go("RO02")
    assert game.ready() == ["2"] and game.tell(2) == "applied" and game.look() == ["PP001"]
    for _ in range(2):
        assert game.tell(1, "reopened") == "applied" and game.look() == [] and status()[0] == "in progress"
        assert game.tell(1, "completed") == "applied"
        game.wait()
    game.begin(("RO06", None), ("RO02", None))
    game.tell(1), game.go("RO02"), game.tell(2)
    assert game.look() == ["PP001"] and game.tell(1, "reopened") == "applied" and game.look() == []
    game.wait()
    assert game.look() == [] and game.tell(2, "completed", aheadReason="They left it.") == "applied"
    assert game.look() == ["PP001"]  # now a later step is over
    assert game.tell(1, "reopened") == "applied" and game.look() == [] and status()[0] == "in progress"
    # A step that was passed after its deed was done ends once, and in the author's words.
    game.begin(("RO06", None), (None, ("RO06", "bandit")), ("RO02", None))
    game.tell(1), game.tell(2), game.end("defeated"), game.go("RO02"), game.tell(3)
    assert game.look() == ["PP001", "PP002"] and game.step(2)["plotImpact"] == "The author's words."
    assert game.tell(2, "reopened") == "applied" and game.look() == [] and status()[1] == "in progress"
    game.wait(), game.tell(3, "completed", aheadReason="They left it.")
    assert game.look() == ["PP002"]
    # Steps at one and the same place: the next one may be taken up at once, and ends nothing before time has gone by.
    game.begin(("RO06", None), ("RO06", None), ("RO06", None), ("RO02", None))
    game.tell(1)
    assert game.ready() == ["2"] and game.look() == []
    game.tell(2), game.tell(3)
    assert game.look() == [] and status() == ["in progress", "in progress"]
    game.wait()
    assert game.look() == []
    game.go("RO02")
    assert game.ready() == ["4"] and game.tell(4) == "applied"
    assert game.look() == ["PP001", "PP002", "PP003"]
    # A deed done in the room where the step before it began, in the same minute: both end once the party has left.
    game.begin(("RO06", None), (None, ("RO06", "bandit")), ("RO03", None))
    game.tell(1), game.end("defeated")
    assert game.look() == [] and status() == ["in progress", "not started"]
    game.go("RO03")
    assert game.look() == ["PP001", "PP002"] and game.ready() == ["3"]
    # And at once when that step was begun as well: the last room of an adventure has no way on.
    game.begin(("RO06", None), (None, ("RO06", "bandit")))
    game.tell(1), game.tell(2)
    assert game.look() == [] and status() == ["in progress", "in progress"]
    game.end("defeated")
    assert game.look() == ["PP001", "PP002"]
    # While the enemy of the step before still stands neither the deed there nor leaving ends anything.
    game.begin((None, ("RO01", "ranger_elen")), (None, ("RO06", "bandit")), ("RO02", None))
    game.tell(1), game.end("defeated")
    assert game.look() == [] and game.tell(2) == "applied" and game.look() == []
    game.go("RO02")
    assert game.look() == [] and status() == ["in progress", "in progress"]
    # Only the third step does, begun on new ground; and the second ends in the author's words.
    assert game.tell(3) == "applied" and game.look() == ["PP001", "PP002"]
    assert game.step(1)["plotImpact"] == "Told 1." and game.step(2)["plotImpact"] == "The author's words."
    # What failed stays failed, and is in nobody's way: the next step is offered, and its deed counts.
    game.begin(("RO06", None), ("RO02", None), (["RO03"], ("RO06", "bandit")))
    game.tell(1), game.tell(1, "failed")
    assert game.ready() == []
    game.go("RO02")
    assert game.ready() == ["2"] and game.tell(2) == "applied" and game.look() == [] and status() == ["failed", "in progress"]
    game.go("RO06"), game.end("defeated")
    assert game.look() == ["PP002", "PP003"] and status() == ["failed", "completed"]
    game.begin(("RO06", None), (None, ("RO06", "bandit")))
    game.tell(1), game.tell(1, "failed"), game.end("defeated")
    assert game.look() == ["PP002"] and status() == ["failed", "completed"] and game.step(2)["aheadOf"] == ["PP001"]
    assert game.step(2)["plotImpact"] == "The author's words." and game.step(2)["aheadReason"] == "the story went on to Step 2"
    # Left before the step began: that is not leaving it behind. Coming by again later is.
    early = (("RO02", None), (None, ("RO06", "bandit")), ("RO03", None))
    game.begin(*early)
    game.end("defeated"), game.go("RO02"), game.tell(1), game.go("RO04")
    assert game.look() == [] and status() == ["in progress", "not started"]
    game.go("RO06")
    assert game.look() == ["PP001", "PP002"]
    # So is going on: the deed of the second step was done early, so the third one is offered.
    game.begin(*early)
    game.end("defeated"), game.go("RO02")
    assert game.ready() == ["1"]
    game.go("RO03")
    assert game.ready() == ["1"]  # nobody ever took up the first
    game.go("RO02"), game.tell(1), game.go("RO03")
    assert game.look() == [] and game.ready() == ["3"] and game.tell(3) == "applied"
    assert game.look() == ["PP001", "PP002"] and game.step(2)["plotImpact"] == "The author's words."
    game.begin((None, ("RO01", "ranger_elen")), *early[1:])
    game.end("defeated"), game.go("RO03"), game.go("RO02"), game.tell(1), game.go("RO03")
    assert game.ready() == []  # the enemy of the first still stands, and this is no new ground


@pytest.mark.parametrize("group_game", ["The_Salt_Road"], indirect=True)
def test_a_deed_done_there_ends_the_begun_step_before_it(salt_road):
    from utils import quest_record

    game = salt_road
    game.begin(("RO02", None), (None, ("RO06", "bandit")), ("RO03", None))
    game.end("defeated")
    assert game.look() == [] and game.step(2)["status"] == "not started"  # the step before it is not begun
    game.go("RO02"), game.tell(1), game.wait()
    assert game.look() == []  # begun after it, and elsewhere
    game.go("RO06")
    assert game.look() == ["PP001", "PP002"]
    assert game.step(1)["plotImpact"] == "Told 1." and game.step(2)["plotImpact"] == "The author's words."
    assert game.ready() == ["3"] and game.look() == []

    # Two steps ahead by another way: what was begun ends, what was never begun is bypassed, all the way back.
    game.begin(*[(room, None) for room in ("RO06", "RO02", "RO03", "RO04", "RO05")])
    game.tell(1), game.go("RO05")
    assert game.ready() == [] and game.tell(5, "completed") == "refused"
    assert game.tell(5, "completed", aheadReason="They took the salt boat.") == "applied"
    assert [game.step(n)["bypassedBy"] for n in (1, 2, 3, 4)] == [[], ["PP005"], ["PP005"], ["PP005"]]
    assert game.done() == (4, 5, False) and game.look() == ["PP001"] and game.done() == (5, 5, True)
    # Begun out of order: the engine is told why, and the reader sees it.
    game.begin(*[(room, None) for room in ("RO06", "RO02", "RO03")])
    game.tell(2), game.tell(3, "completed", aheadReason="They ran.")
    assert game.look() == ["PP002"] and game.done() == (3, 3, True)
    assert game.step(2)["aheadOf"] == ["PP001"] and game.step(2)["aheadReason"] == "the story went on to Step 3"
    assert quest_record.apply_typed_completions("No_Such_Module") == []


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_the_journal_tells_what_was_done(salt_road, monkeypatch):
    """The first of three smithies: its smith is heard, the bellows stay cold, for the check was lost. The second is freed of
    its bandits before its turn, and the third is begun."""
    from core.managers import checks_state
    from utils import quest_player_formatter, quest_record

    game, sent = salt_road, []
    parts = {1: [{"id": "ask", "label": "Hear the first smith", "done": {"visited": ["RO02"]}},
                 {"id": "bellows", "label": "Mend the bellows of the first smithy", "done": {"checks": [
                     {"locationId": "RO02", "stat": "skill:athletics", "dc": 12}]}}],
             2: [{"id": "free", "label": "Get past the bandits in the second smithy", "done": {"resolved": [
                 {"locationId": "RO06", "occupant": "bandit"}]}}]}

    def journal(outcome="died", said=""):
        """The log of each step as the writer of the journal reads it. said: why the storyteller ends the second one."""
        game.begin(("RO02", None), ("RO06", None), ("RO03", None), parts=parts)
        game.go("RO02"), game.tell(1), game.look()
        checks_state.add_result("a roll", won=_won(game.module, "RO02", missed=True))
        game.go("RO06"), game.tell(2), game.end(outcome), game.look()
        ended = ["PP002"] if said and game.tell(2, "completed", aheadReason=said) == "applied" else []
        game.go("RO03"), game.tell(3)
        assert sorted(game.look() + game.look() + ended) == ["PP001", "PP002"]
        plot = quest_record.module_plot(game.module, told=True)
        monkeypatch.setattr(quest_player_formatter, "format_quest_batch", lambda batch: sent.append(batch) or dict.fromkeys(batch, "Text."))
        built = quest_player_formatter._build_player_quests(game.module, plot, "digest")
        assert built["sourceDigest"] == "digest" and list(built["quests"]) == ["PP001", "PP002", "PP003"]
        return {key: quest_player_formatter._log_projection(row) for key, row in sent[-1].items()}

    log = journal()
    assert log["PP001"] == [
        {"kind": "started", "text": "Told 1."},
        {"kind": "completed", "text": "", "ahead": ["PP001.bellows"], "reason": "the story went on to Step 2"}]
    # Done before its turn: the engine had to be told what stood open, the reader is told what was done.
    freed = "Get past the bandits in the second smithy. How it ended: %s (2 died)."
    name = game.step(2)["plotImpact"].partition(": ")[2].partition(" (")[0]
    done = "Done: %s With that, all of it was done."
    assert log["PP002"] == [{"kind": "started", "text": "Told 2."}, {"kind": "completed", "text": done % (freed % name)}]
    assert name.lower().startswith("bandit") and game.step(2)["plotImpact"] == freed % name
    assert game.step(2)["aheadOf"] == ["PP001"] and game.step(1)["aheadOf"] == ["PP001.bellows"]  # the engine's own record
    assert journal(outcome="surrendered")["PP002"][-1]["text"].endswith(" (2 surrendered). With that, all of it was done.")
    # The storyteller's own reason stays, and what it is the reason for. A label that ends with ! or ? has its end.
    parts[2][0]["label"] = "Free the second smithy!"
    log = journal(said="They took the salt boat past the first smithy.")
    assert log["PP002"][-1] == {"kind": "completed", "text": "Told 2.", "ahead": ["PP001"],
                                "reason": "They took the salt boat past the first smithy."}
    assert journal()["PP002"][-1]["text"] == done % ("Free the second smithy! How it ended: %s (2 died)." % name)
    # A record that cannot be read leaves the journal as it was.
    quests = {"PP002": game.step(2)}
    monkeypatch.setattr(quest_record, "played_parts", lambda *_: 1 / 0)
    assert quest_player_formatter._as_they_ended(game.module, quests) is quests


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_the_journal_tells_a_finished_quest_as_done_part_by_part(salt_road):
    """Seat 48: a part's label is worded as a task, and the journal told it as one that is still open, under a ticked quest."""
    from core.managers import checks_state
    from utils import quest_player_formatter, quest_record

    game = salt_road
    labels = {"bellows": "Mend the bellows of the River Forge", "chimney": "Clear the chimney of the Upper Forge",
              "hearth": "Light the hearth of the Gate Smithy"}
    rooms = {"bellows": "RO02", "chimney": "RO03", "hearth": "RO04"}
    parts = {1: [{"id": part, "label": labels[part], "done": {"checks": [
        {"locationId": room, "stat": "skill:athletics", "dc": 12}]}} for part, room in rooms.items()]}
    count = iter(range(100))

    def say(ident, text, status="completed"):
        return quest_record.apply_update(dict(plotPointId=ident, newStatus=status, plotImpact=text), "say:%d" % next(count), game.module)["outcome"]

    def told():
        quests = quest_player_formatter._begun(quest_record.module_plot(game.module, told=True))
        return [(e["kind"], e["text"]) for e in quest_player_formatter._as_they_ended(game.module, quests)["PP001"]["log"]]

    def play(*order, words={}):
        game.begin((["RO05"], None), ("RO05", None), parts=parts)
        game.tell(1)
        for part in order:
            game.go(rooms[part])
            if part in words:
                assert say("PP001.%s" % part, words[part]) == "applied"
            else:
                checks_state.add_result("a roll", won=_won(game.module, rooms[part]))
            game.look()
        return told()

    begun, end = ("started", "Told 1."), " With that, all of it was done."
    note = lambda part: ("note", "Done: %s." % labels[part])  # noqa: E731
    last = lambda part: ("completed", "Done: %s.%s" % (labels[part], end))  # noqa: E731
    # In the order in which the party did them, and the engine's own record stays as it was.
    assert play("hearth", "chimney", "bellows") == [begun, note("hearth"), note("chimney"), last("bellows")]
    assert game.step(1)["status"] == "completed" and game.step(1)["plotImpact"] == labels["bellows"]
    assert play("bellows", "chimney", "hearth") == [begun, note("bellows"), note("chimney"), last("hearth")]
    # While one is still open nothing is told as finished.
    assert play("bellows", "chimney") == [begun] and game.step(1)["status"] == "in progress"
    # What the storyteller told of a part stays in those words, and an end in the storyteller's words is no bare label.
    sung = "Three travelling smiths patched the bellows for a song."
    assert play("bellows", "chimney", "hearth", words={"bellows": sung}) == [begun, ("note", sung), note("chimney"), last("hearth")]
    before = quest_record.module_plot(game.module)["plotPoints"][0]["log"]
    assert play("chimney", "hearth", "bellows", words={"bellows": sung}) == [begun, ("completed", sung)]
    # The whole quest reopened: it is under way, and its log is told as it stands.
    assert play("bellows", "chimney", "hearth")[-1] == last("hearth") and say("PP001", "The hearth went out.", "reopened") == "applied"
    assert told()[-1][0] == "reopened" and not any("all of it" in text for _, text in told())
    assert [e["kind"] for e in before] == ["started", "completed"]  # none of these notes is in the engine's record
    # An end that went ahead of something keeps its words, and what the log has told already is not told twice.
    own = {part: dict(label=label) for part, label in labels.items()}
    view = {part: dict(log=[dict(kind="completed", tick=n, text=sung if part == "bellows" else label)])
            for n, (part, label) in enumerate(labels.items())}
    log = [dict(kind="note", text=sung), dict(kind="completed", text=labels["hearth"])]
    assert [e["text"] for e in quest_record._told_as_done(own, view, log)] == [sung, note("chimney")[1], last("hearth")[1]]
    log[1]["ahead"] = ["PP002"]
    assert quest_record._told_as_done(own, view, log) is log


@pytest.mark.parametrize("group_game", ["The_Salt_Road"], indirect=True)
def test_a_step_with_two_deeds_is_over_when_both_are_done(salt_road):
    """The foe has fallen and the furnace still burns: the step does not end, whoever says that the next one began."""
    from core.managers import checks_state
    from utils import quest_parts, quest_record

    game = salt_road
    foe = {"id": "foe", "label": "Beat the salt baron", "done": {"resolved": [{"locationId": "RO06", "occupant": "bandit"}]}}
    fire = {"id": "fire", "label": "Put out the furnace", "done": {"checks": [
        {"locationId": "RO06", "stat": "skill:arcana", "dc": 13}]}}
    status = lambda: [game.step(number)["status"] for number in (1, 2)]  # noqa: E731
    put_out = lambda: checks_state.add_result("a roll", won=_won(game.module, "RO06", "skill:arcana", 13))  # noqa: E731
    parts = lambda: [r["state"] for r in quest_parts.journal(game.module)["PP001"]]  # noqa: E731
    parts2 = lambda: [r["state"] for r in quest_parts.journal(game.module)["PP002"]]  # noqa: E731
    home = (["RO05"], ("RO06", "bandit")), ("RO02", None), ("RO03", None)
    game.begin(*home, parts={1: [foe, fire]})
    game.go("RO02"), game.go("RO06"), game.tell(1), game.end("defeated")
    assert game.look() == [] and parts() == ["done", "open"]  # the step's own typed deed waits for its parts
    game.go("RO02")
    assert game.ready() == [] and game.tell(2) == "applied" and game.look() == [] and status() == ["in progress"] * 2
    game.go("RO06"), put_out()
    assert game.look() == ["PP001"] and status() == ["completed", "in progress"]
    assert game.step(1)["plotImpact"] == "Put out the furnace" and "aheadOf" not in game.step(1)
    # On new ground the next step is offered; that it began ends nothing here, only that it is over.
    game.begin((["RO06"], ("RO06", "bandit")), ("RO02", None), parts={1: [foe, fire]})
    game.tell(1), game.end("defeated"), game.go("RO02")
    assert game.ready() == ["2"] and game.tell(2) == "applied" and game.look() == [] and status()[0] == "in progress"
    game.wait(), game.tell(2, "completed", aheadReason="They walled the furnace in.")
    assert game.look() == ["PP001"] and game.done() == (2, 2, True)
    assert game.step(1)["aheadOf"] == ["PP001.fire"] and game.step(1)["aheadReason"] == "the story went on to Step 2"
    # Once a part is lost for good the step can never be done: the story goes on without it.
    game.begin((["RO06"], ("RO06", "bandit")), ("RO02", None), parts={1: [foe, fire]})
    game.tell(1), game.go("RO02")
    assert quest_record.apply_update(dict(plotPointId="PP001.fire", newStatus="failed", plotImpact="The mine fell in."),
                                     "lost", game.module)["outcome"] == "applied"
    assert game.tell(2) == "applied" and game.look() == ["PP001"]

    # The last part of a step is done there, and the step before it was begun and never closed: both are over.
    game.begin(("RO02", None), (None, ("RO06", "bandit")), ("RO03", None), parts={2: [foe, fire]})
    game.go("RO02"), game.tell(1), game.go("RO06"), game.end("defeated")
    assert game.look() == ["PP001"] and status() == ["completed", "in progress"]  # nobody said it: the deed begins the step
    assert game.look() == [] and game.step(1)["plotImpact"] == "Told 1."
    put_out()
    assert game.look() == ["PP002"] and game.ready() == ["3"] and game.look() == []
    # Its turn has not come: one deed done there begins nothing, until it is ready.
    game.begin(("RO02", None), (None, ("RO06", "bandit")), ("RO03", None), parts={2: [foe, fire]})
    game.end("defeated")
    assert game.look() == [] and status() == ["not started"] * 2
    game.tell(1, "completed")
    assert game.look() == [] and status() == ["completed", "in progress"] and parts2() == ["done", "open"]
    game.begin(("RO02", None), (None, ("RO06", "bandit")), parts={2: [foe, fire]})
    game.tell(1, "completed")
    assert game.look() == [] and status() == ["completed", "not started"]  # ready, and nothing is done there yet
    # Not begun: then the step waits, as one with a typed deed does; it closes with the one before it.
    game.begin((None, ("RO06", "bandit")), ("RO06", None), parts={2: [foe, fire]})
    put_out(), game.end("defeated")
    assert game.look() == ["PP001", "PP002"] and game.done() == (2, 2, True)


@pytest.mark.parametrize("group_game", ["The_Salt_Road"], indirect=True)
def test_a_step_of_three_smithies_ends_when_the_last_one_is_left(salt_road, monkeypatch):
    """Seat 39 found no way on: a main step that names only rooms, and a storyteller who reports nothing at all.
    Each stay is the storyteller's; the step ends when the party walks out of the last smithy."""
    from core.managers import checks_state
    from utils import quest_record

    game, refused = salt_road, []
    monkeypatch.setattr(quest_record, "warning", lambda text, **kw: refused.append(text))
    states = lambda: [game.step(number)["status"] for number in (1, 2, 3)]  # noqa: E731
    game.begin((["RO02", "RO03", "RO04"], None), (["RO05"], None), (["RO06"], None))
    assert game.look() == [] and not game.journals and states() == ["not started"] * 3
    game.go("RO02")
    assert game.look() == [] and game.step(1)["status"] == "in progress" and len(game.journals) == 1
    for room in ("RO06", "RO04", "RO02", "RO03"):
        game.go(room)
        assert game.look() == []
        game.wait()
        assert game.look() == [] and states() == ["in progress", "not started", "not started"]
    game.go("RO02")  # back in the first one: out of the last one all the same
    assert game.look() == ["PP001"] and game.step(1)["plotImpact"] == "the party was there and went on"
    assert game.ready() == ["2"] and len(game.journals) == 2 and checks_state.consume_quest_notes() == []
    game.go("RO05")
    assert game.look() == [] and states() == ["completed", "in progress", "not started"]
    assert game.tell(2) == "applied"
    # They were in the last place long ago, before it was asked for: the adventure does not end by that.
    game.go("RO06")
    assert game.look() == ["PP002"] and game.step(2)["plotImpact"] == "Told 2."  # what was told stays
    game.wait()
    assert game.look() == [] and states()[2] == "in progress" and game.done() == (2, 3, False)
    # Nor by looking in and leaving again, however often: how the story ends is the storyteller's to tell.
    for room in ("RO02", "RO06", "RO03"):
        game.go(room)
        assert game.look() == [] and states()[2] == "in progress" and game.done() == (2, 3, False)
    assert game.tell(3, "completed") == "applied" and game.done() == (3, 3, True) and game.look() == []
    assert refused == []  # the engine was asked for nothing that it does not grant


@pytest.mark.parametrize("group_game", ["The_Salt_Road"], indirect=True)
def test_a_visit_counts_from_when_the_step_is_open_to_the_party(salt_road):
    from utils import quest_record

    game, later = salt_road, ("RO05", None)
    # Seen while another step was open: they go again. One of two is not enough.
    game.begin((None, ("RO06", "bandit")), (["RO02", "RO03"], None), later, boss=True)
    for room in ("RO02", "RO03", "RO06"):
        game.go(room)
        assert game.look() == []
    game.end("defeated")
    assert game.look() == ["PP001"] and game.ready() == ["2"]
    for room, ended in (("RO02", []), ("RO06", []), ("RO03", []), ("RO06", ["PP002"])):
        game.go(room)
        assert game.look() == ended
    # It is open to them where they stand: that is a visit, and it ends when they leave.
    game.begin(("RO02", None), (["RO02"], None), later)
    game.go("RO02"), game.tell(1), game.tell(1, "completed")
    assert game.look() == [] and game.step(2)["status"] == "in progress"
    game.wait()
    assert game.look() == []
    game.go("RO06")
    assert game.look() == ["PP002"]
    # The storyteller began it before the one before it was over: from then on.
    game.begin(("RO06", None), (["RO02", "RO03"], None), later)
    game.tell(1), game.go("RO02"), game.tell(2), game.go("RO04")
    assert game.look() == [] and game.step(1)["status"] == "in progress"
    game.tell(1, "completed"), game.go("RO03")
    assert game.look() == []
    game.go("RO04")
    assert game.look() == ["PP002"]
    # But while the one before it is open, no visit ends it, nor begins it.
    game.begin((None, ("RO06", "bandit")), (["RO02"], None), boss=True)
    game.go("RO02")
    assert game.look() == [] and game.step(2)["status"] == "not started"
    game.tell(2), game.go("RO03")
    assert game.look() == [] and [game.step(n)["status"] for n in (1, 2)] == ["not started", "in progress"]
    # Reopened: it takes another visit.
    game.begin((["RO02"], None), (["RO03"], None))
    game.go("RO02"), game.go("RO06")
    assert game.look() == ["PP001"] and game.tell(1, "reopened") == "applied"
    game.wait()
    assert game.look() == [] and game.step(1)["status"] == "in progress"
    game.go("RO02")
    assert game.look() == []
    game.go("RO06")
    assert game.look() == ["PP001"]
    # A log without a time says nothing of when.
    view = {"PP001": {"log": [{"kind": "completed"}]}}
    assert quest_record.open_since({"requires": ["quest:M/PP001"], "open": []}, view) is None
    assert quest_record.open_since({"requires": [], "open": []}, view) == 0
    # It waits for all of them, and is open from the last one on.
    view = {"PP001": {"log": [{"kind": "completed", "tick": 5}]}, "PP002": {"log": [{"kind": "completed", "tick": 9}]}}
    waits = {"requires": ["quest:M/PP001", "quest:M/PP002"]}
    assert quest_record.open_since(dict(waits, open=[]), view) == 9
    assert quest_record.open_since(dict(waits, open=["quest:M/PP002"]), view) is None


@pytest.mark.parametrize("group_game", ["The_Salt_Road"], indirect=True)
def test_only_a_step_of_visits_and_nothing_else_ends_by_leaving(salt_road):
    import json
    from utils import quest_record

    game, later = salt_road, ("RO05", None)
    folder = lambda: game.root / "modules" / game.module  # noqa: E731

    def write(change):
        for name in ("module_plot_BU.json", "module_plot.json"):
            plot = json.loads((folder() / name).read_text())
            change(plot["plotPoints"][0])
            (folder() / name).write_text(json.dumps(plot))

    def walk():
        game.go("RO02")
        first = game.look()
        game.go("RO03")
        return first, game.look()

    # Whom the step names has to be dealt with; and the next step waits.
    game.begin((["RO02"], ("RO06", "bandit")), (["RO03"], None), boss=True)
    assert walk() == ([], []) and [game.step(n)["status"] for n in (1, 2)] == ["not started"] * 2
    # So it does when the engine has no record of them: the step is the storyteller's, and they may still come.
    game.begin((["RO02"], ("RO02", "wolf")), (["RO03"], None))
    assert walk() == ([], []) and [game.step(n)["status"] for n in (1, 2)] == ["not started"] * 2
    game.go("RO02")
    wolf = '"occ:%s/RO02/wolf"' % game.module
    assert game.occupants.request('create occupant %s named "Wolf" at "loc:%s/RO02" { creatures 1; attitude hostile; type "wolf"; };'
                                  % (wolf, game.module), "a wolf")["ok"]
    assert game.look() == [] and game.occupants.request("resolve occupant %s as defeated;" % wolf, "no wolf")["ok"]
    assert game.look() == ["PP001"] and game.step(1)["plotImpact"] == "The author's words."
    # A side quest pays, and is the storyteller's; a step with parts ends with them; a later version is not read.
    side = dict(id="SQ001", title="The Lamp", description="", involvedLocations=[], status="not started", plotImpact="",
                completion={"version": 1, "visited": ["RO02"], "impact": "It is done."})
    for change in (lambda p: p.update(parts=[{"id": "lamp"}]), lambda p: p["completion"].update(version=2)):
        game.begin((["RO02"], None), later)
        write(change)
        assert walk() == ([], []) and game.step(1)["status"] == "not started"
    game.begin((["RO02"], None), later)
    write(lambda p: p.update(sideQuests=[side]))
    (game.root / "live_state.json").unlink()
    quest_record._VIEW_CACHE.clear()
    assert game.occupants.request(view=(game.place,))["ok"] and quest_record.quest_view(game.module, create=True)
    game.go("RO06")
    assert walk() == ([], ["PP001"]) and game.step(1)["sideQuests"][0]["status"] == "not started"
    # What the author lists in `arrivals` ends by being there, as it did.
    game.begin((["RO06"], None))
    declared = json.loads((folder() / "module_declaration.json").read_text())
    (folder() / "module_declaration.json").write_text(json.dumps(dict(declared, arrivals=["PP001"])))
    assert game.look() == ["PP001"] and game.step(1)["plotImpact"] == "The author's words."
    assert game.tell(1, "reopened") == "applied"  # and once only: now it is the storyteller's
    game.go("RO02"), game.go("RO06"), game.go("RO02")
    assert game.look() == [] and game.step(1)["status"] == "in progress"


@pytest.mark.parametrize("group_game", ["The_Salt_Road"], indirect=True)
def test_what_follows_a_step_of_visits(salt_road, monkeypatch):
    from utils import quest_record

    game = salt_road
    # The next one was over long ago, by its deed: both end, and the one after it begins where they stand.
    game.begin((["RO02"], None), (None, ("RO06", "bandit")), (["RO03"], None), (["RO03"], None),
               ("RO05", None))
    game.end("defeated"), game.go("RO02")
    assert game.look() == []
    game.go("RO03")
    assert game.look() == ["PP001", "PP002"] and [game.step(n)["status"] for n in (3, 4)] == ["in progress", "not started"]
    # Two steps at the same place are two visits.
    game.go("RO02")
    assert game.look() == ["PP003"] and game.step(4)["status"] == "not started"
    game.go("RO03")
    assert game.look() == [] and game.step(4)["status"] == "in progress"
    game.go("RO02")
    assert game.look() == ["PP004"] and game.done() == (4, 5, False)
    # The story is past a step that a later one was completed ahead of: it is not begun by coming by.
    game.begin(*[([room], None) for room in ("RO06", "RO02", "RO03")])
    game.tell(2), game.tell(3, "completed", aheadReason="They ran.")
    assert game.look() == ["PP002"] and game.done() == (3, 3, True) and game.step(1)["status"] == "not started"
    # Begun on the road, where the journal is somebody else's: the next turn writes it.
    game.begin((["RO02"], None), ("RO05", None))
    game.go("RO02")
    written = len(game.journals)
    assert quest_record.apply_typed_completions(game.module, journal=False) == [] and len(game.journals) == written
    assert game.step(1)["status"] == "in progress" and game.look() == [] and len(game.journals) == written + 1
    # In another adventure, or in the same minute, or when the engine does not answer: not yet.
    game.go("RO03")
    game.tracker(module="Another Road")
    assert game.look() == []
    game.tracker(module=game.module, world={"currentLocationId": "RO02", "currentAreaId": "RO001"})
    assert game.look() == []
    game.tracker(world={"currentLocationId": "RO03", "currentAreaId": "RO001"})
    real = game.occupants.request
    monkeypatch.setattr(game.occupants, "request", lambda *a, **kw: None if "complete quest" in str(a) else real(*a, **kw))
    assert game.look() == [] and game.step(1)["status"] == "in progress"
    monkeypatch.setattr(game.occupants, "request", real)
    assert game.look() == ["PP001"]
    game.begin((["RO02"], None), ("RO05", None))
    game.go("RO02")
    game.tracker(world={"currentLocationId": "RO03", "currentAreaId": "RO001"})  # the engine has no word of leaving yet
    assert game.look() == []


@pytest.mark.parametrize("group_game", ["The_Salt_Road"], indirect=True)
def test_a_step_is_over_for_a_party_that_got_past_its_beasts(salt_road):
    """Seat 42 found no way on: they drew the beasts away and went by, over ground they knew. The engine has the
    beasts where they were; the party's own ways end the step where the next one is."""
    game, foe = salt_road, ("RO06", "bandit")
    states = lambda: [game.step(number)["status"] for number in (1, 2, 3)]  # noqa: E731
    game.begin((["RO01"], None), (["RO04"], foe), (["RO04", "RO02"], None), (["RO05"], None))
    for room in ("RO02", "RO04", "RO06"):  # every place is known before the step is open
        game.go(room)
        assert game.look() == []
    game.go("RO01")
    assert game.look() == [] and states()[0] == "in progress"
    game.go("RO04")
    assert game.look() == ["PP001"] and game.tell(2) == "applied"
    # Not from the beasts' door, nor where no step leads, nor at a place that both steps name.
    for room in ("RO02", "RO06", "RO03", "RO04"):
        game.go(room)
        assert game.look() == [] and states() == ["completed", "in progress", "not started"]
    game.go("RO02")
    assert game.look() == ["PP002"] and game.step(2)["plotImpact"] == "Told 2."  # what was told stays
    assert game.ready() == [] and states()[2] == "in progress" and "count" not in game.row()  # they still stand there
    # A storyteller who tells nothing holds up nothing either.
    game.begin((None, foe), (["RO02"], None))
    game.go("RO02")
    assert game.look() == ["PP001"] and game.step(1)["plotImpact"] == "the party was there and went on"
    # Nor does a friendly person whom it left where they were.
    game.begin((None, ("RO01", "ranger_elen")), (["RO02"], None), (["RO03"], None))
    assert game.occupants.request('set occupant "occ:%s/RO01/ranger_elen" attitude friendly;' % game.module, "friend", align=False)["ok"]
    for room, over in (("RO03", []), ("RO01", []), ("RO03", []), ("RO02", ["PP001"])):
        game.go(room)
        assert game.look() == over
    # The last step keeps nobody from going on: nor does the adventure end by leaving.
    game.begin((["RO02"], foe))
    for room in ("RO02", "RO06", "RO03"):
        game.go(room)
        assert game.look() == [] and game.done() == (0, 1, False)


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_a_smithy_with_deeds_and_beasts_waits_for_the_deeds(smithies, salt_road):
    """Three smithies, a book of things and beasts by the road: a step with parts ends by them alone, whoever still
    stands there; one with beasts only when the party has got past them; one with neither when it was there and went on."""
    from utils import quest_leads, quest_record

    game, foe = salt_road, ("RO06", "bandit")
    minutes = iter(range(100))
    states = lambda: [game.step(number)["status"] for number in (1, 2)]  # noqa: E731

    def signpost():  # as a turn has it: the engine knows by then where everybody stands
        assert game.occupants.request("advance time by 60;", "stand:%d" % next(minutes))["ok"]
        return quest_leads.leads(game.module, quest_record.module_plot(game.module))[0]

    parts = [{"id": "hide", "label": "Find an ox hide", "done": {"found": ["hide"]}},
             {"id": "fire", "label": "Bring coke to the gate smithy", "done": {"handedOver": [{"itemKey": "coke", "locationId": "RO06"}]}}]
    steps = (["RO05"], foe), (["RO04"], None), (["RO02"], None)

    game.begin(*steps)  # beasts, and no parts
    game.tell(1)
    for room, over in (("RO05", []), ("RO06", []), ("RO04", ["PP001"]), ("RO02", ["PP002"])):
        game.go(room)
        assert game.look() == over
        if room == "RO06":
            assert signpost().startswith("Main quest: Step 2. Head toward ")

    game.begin(*steps, parts={1: parts})
    game.tell(1)
    game.go("RO04"), game.take("Mara", "coke")
    assert game.look() == []
    game.go("RO05"), game.take("Hilda", "hide")
    assert game.look() == [] and game.where("hide") == {("has", "char:hilda")}
    for room in ("RO06", "RO04", "RO02"):  # past the beasts, at the next step's place and beyond it: the coke is owed
        game.go(room)
        assert game.look() == [] and states()[0] == "in progress"
        assert signpost().startswith("Main quest: Bring coke to the gate smithy. " + ("You're at " if room == "RO06" else "Head "))
    game.go("RO06")
    assert game.look() == []
    game.lose("Mara", "coke")
    assert game.look() == ["PP001"] and game.where("coke") == {("lies", "RO04"), ("last", "RO06")}
    game.go("RO04")  # neither parts nor beasts
    assert game.look() == [] and states() == ["completed", "in progress"]
    game.go("RO02")
    assert game.look() == ["PP002"]


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_the_signpost_leads_to_a_thing_that_a_step_gives_away(smithies, salt_road):
    """The gate smithy wants coke, a hide and tongs, and no main step finds them: the way leads to each where it lies, by
    the step's title, and back when the party has it. What the thing is and who else looks for it is not told."""
    from utils import quest_leads, quest_record

    game, minutes = salt_road, iter(range(100))

    def signpost():
        assert game.occupants.request("advance time by 60;", "stand:%d" % next(minutes))["ok"]
        return quest_leads.leads(game.module, quest_record.module_plot(game.module))[0]

    def gives(key, **other):
        return {"id": key, "label": "Give the %s to the smith" % key, "done": dict(
            handedOver=[{"itemKey": key, "locationId": "RO06"}], **other)}

    steps, to = ((["RO06"], None), (["RO02"], None)), lambda key: "Main quest: Give the %s to the smith. " % key  # noqa: E731
    game.begin(*steps, parts={1: [gives("coke"), gives("hide")]})
    assert signpost().startswith("Main quest: Step 1. You're at ")  # not begun: first where the step is told
    game.tell(1)
    first = signpost()
    game.go("RO04")
    here = signpost()
    assert first.startswith("Main quest: Step 1. Head ") and here.startswith("Main quest: Step 1. You're at ")
    assert here.partition("You're at ")[2].rstrip(".") in first
    note = quest_leads.notes(game.module, quest_record.module_plot(game.module))
    assert "(1) Step 1 at " in note[0] and not any("coke" in words.lower() for words in note)
    game.take("Mara", "coke")
    game.look()
    assert signpost().startswith(to("coke") + "Head ")
    game.go("RO06"), game.look()
    assert signpost().startswith(to("coke") + "You're at ")
    game.lose("Mara", "coke")
    game.look()
    assert signpost().startswith("Main quest: Step 1. Head ")  # the hide is still where it lies
    game.go("RO05"), game.take("Hilda", "hide"), game.look()
    assert signpost().startswith(to("hide") + "Head ")
    game.go("RO06"), game.lose("Hilda", "hide")
    assert game.look() == ["PP001"]

    game.begin(*steps, parts={1: [gives("coke", checks=[{"locationId": "RO06", "stat": "skill:athletics", "dc": 12}])]})
    game.tell(1)
    assert signpost().startswith(to("coke") + "You're at ")  # a check does it too: nothing has to be fetched


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_the_signpost_names_only_an_open_place_where_the_thing_still_lies(smithies, salt_road):
    import json
    from utils import quest_leads, quest_record

    game, minutes = salt_road, iter(range(100))

    def signpost():
        assert game.occupants.request("advance time by 60;", "stand:%d" % next(minutes))["ok"]
        return quest_leads.leads(game.module, quest_record.module_plot(game.module))[0]

    steps = dict(parts={1: [{"id": "coke", "label": "Give the coke to the smith", "done": {
        "handedOver": [{"itemKey": "coke", "locationId": "RO06"}]}}, {"id": "look", "label": "Look at the river smithy", "done": {"visited": ["RO05"]}}]})
    game.begin((["RO06"], None), (["RO02"], None), **steps)
    game.tell(1), game.go("RO05"), game.look(), game.go("RO06")
    fetch = signpost()
    assert fetch.startswith("Main quest: Step 1. Head ")
    game.go("RO04"), game.take("Mara", "coke"), game.look(), game.go("RO02"), game.lose("Mara", "coke"), game.look(), game.go("RO06")
    assert game.where("coke") == {("lies", "RO04"), ("last", "RO02")}
    assert signpost() == fetch  # not to what the party has laid down
    path = game.root / "modules" / game.module / "module_declaration.json"
    path.write_text(json.dumps(dict(json.loads(path.read_text()), hiddenWays=[
        {"from": room, "to": "RO04"} for room in ("RO01", "RO02", "RO03", "RO05")])))
    hidden = path.read_bytes()
    game.begin((["RO06"], None), (["RO02"], None), **steps)  # anew: a way that was walked is no secret
    path.write_bytes(hidden)
    game.tell(1), game.go("RO05"), game.look(), game.go("RO02")
    assert signpost().startswith("Main quest: Give the coke to the smith. Head ")
    game.go("RO06")
    assert signpost().startswith("Main quest: Give the coke to the smith. You're at ")  # no open way: none is given away


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_a_search_is_told_of_its_goal_and_not_of_the_thing_it_needs(smithies, salt_road):
    import json
    from utils import quest_leads, quest_record

    game, minutes = salt_road, iter(range(100))

    def seen():
        assert game.occupants.request("advance time by 60;", "stand:%d" % next(minutes))["ok"]
        way = quest_leads._read(game.module, quest_record.module_plot(game.module), str(game.root), quest_leads._rows)[0][0][2]
        return way["destinationLocationId"], way.get("heard")

    game.begin((["RO06"], None), parts={1: [{"id": "coke", "label": "Give the coke to the smith", "done": {
        "handedOver": [{"itemKey": "coke", "locationId": "RO02"}]}}]})
    for name in ("module_plot_BU.json", "module_plot.json"):
        path = game.root / "modules" / game.module / name
        plot = json.loads(path.read_text())
        plot["plotPoints"][0]["tells"] = ["RO05"]
        path.write_text(json.dumps(plot))
    assert seen() == ("RO05", True)
    game.tell(1)
    assert seen() == ("RO04", None)
    game.go("RO04"), game.take("Mara", "coke"), game.look()
    assert seen() == ("RO05", True)


@pytest.mark.parametrize("group_game", ["The_Salt_Road"], indirect=True)
@pytest.mark.parametrize("who", ["a person", "the boss", "nobody on record", "arrivals"])
def test_nobody_gets_past_whom_the_story_needs(salt_road, who):
    import json

    game = salt_road
    foe = {"a person": ("RO01", "ranger_elen"), "nobody on record": ("RO06", "wolf")}.get(who, ("RO06", "bandit"))
    game.begin((None, foe), (["RO02"], None), (["RO03"], None), boss=who == "the boss")
    if who == "the boss":  # a truce with the great enemy ends no story
        line = 'set occupant "occ:%s/%s/%s" attitude friendly;' % (game.module, *foe)
        assert game.occupants.request(line, "truce", align=False)["ok"]
    if who == "arrivals":  # this author has said which steps end by coming there; so the others do not
        path = game.root / "modules" / game.module / "module_declaration.json"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), arrivals=["PP003"])))
    game.go("RO02"), game.go(foe[0]), game.tell(1)
    for room in ("RO02", "RO03", "RO02"):
        game.go(room)
        assert game.look() == [] and game.step(1)["status"] == "in progress"


@pytest.mark.parametrize("group_game", ["The_Salt_Road"], indirect=True)
@pytest.mark.parametrize("says", ["nothing", "arrivals", "the boss", "no file"])
@pytest.mark.parametrize("fault", ["in use", "half written", "a linked folder"])
def test_what_the_author_says_and_nobody_can_read_lets_nobody_pass(salt_road, monkeypatch, fault, says):
    """A file that another program holds for one turn is not an author who says nothing."""
    import builtins
    import json

    game, foe = salt_road, ("RO06", "bandit")
    modules = game.root / "modules"
    path, elsewhere = modules / game.module / "module_declaration.json", game.root / "elsewhere"
    game.begin((None, foe), (["RO02"], None), (["RO03"], None), boss=says == "the boss")
    if says == "arrivals":
        path.write_text(json.dumps(dict(json.loads(path.read_text()), arrivals=["PP003"])))
    game.go("RO02"), game.go("RO06"), game.tell(1), game.go("RO02")
    if says == "no file":  # an adventure of long ago
        path.unlink()
    whole, opened, refused = path.read_bytes() if path.exists() else None, builtins.open, []

    def held(file, *args, **kwargs):
        if str(file).endswith("module_declaration.json"):
            refused.append(file)
            raise PermissionError(13, "in use", str(file))
        return opened(file, *args, **kwargs)

    if whole is not None or fault == "a linked folder":
        if fault == "in use":
            monkeypatch.setattr(builtins, "open", held)
        elif fault == "half written":
            path.write_bytes(whole[:40])
        else:
            modules.rename(elsewhere)
            try:
                modules.symlink_to(elsewhere, target_is_directory=True)
            except OSError:
                elsewhere.rename(modules)
                pytest.skip("symlinks unavailable")
        assert game.look() == [] and game.step(1)["status"] == "in progress"
        assert bool(refused) == (fault == "in use")
        monkeypatch.setattr(builtins, "open", opened)
        if fault == "half written":
            path.write_bytes(whole)
        elif fault == "a linked folder":
            modules.unlink()
            elsewhere.rename(modules)
    # Now it can be read, and the story goes on where the author has nothing against it.
    over = says in ("nothing", "no file")
    assert game.look() == (["PP001"] if over else [])
    assert game.step(1)["status"] == ("completed" if over else "in progress")


@pytest.mark.parametrize("group_game", ["The_Salt_Road"], indirect=True)
def test_the_module_check_tells_the_author_which_steps_can_be_walked_past(salt_road, capsys):
    import json
    from pathlib import Path
    from core.validation.validate_module_files import ModuleValidator

    game, foe, elen = salt_road, ("RO06", "bandit"), ("RO01", "ranger_elen")
    folder = game.root / "modules" / game.module

    def hints():
        check = ModuleValidator(folder, Path(__file__).parents[1] / "schemas")
        check.validate_typed_facts()
        check.print_report()
        assert capsys.readouterr().out.count("Story step advisory: ") == len(check.passable_step_advisories)
        assert not check.results["typed_facts"]["errors"]  # a hint fails no adventure
        return [note.split(":")[0] for note in check.passable_step_advisories]

    steps = (None, foe), (None, elen), (["RO02"], None), (["RO02"], foe), (None, foe)
    game.begin(*steps)
    assert hints() == ["PP001", "PP004"]  # not for a person, nor for the last step: nobody walks past that one
    game.begin(*steps, boss=True)
    assert hints() == []
    game.begin(*steps)
    path = folder / "module_declaration.json"
    path.write_text(json.dumps(dict(json.loads(path.read_text()), arrivals=["PP003"])))
    assert hints() == []
    path.unlink()
    assert hints() == ["PP001", "PP004"]


@pytest.mark.parametrize("group_game", ["The_Lantern_Fair"], indirect=True)
def test_a_step_waits_for_whom_the_engine_keeps_at_home(salt_road):
    """The warden has one record, at home, by the full name. A step that names them short, in another of their places,
    waits for that one: it is over when they were dealt with there, and not because the party looked in and left."""
    import json
    from utils import quest_parts, quest_record
    from utils.roster_conversion import declared_homes

    game, who = salt_road, "Osk, warden of the great lantern"
    folder = game.root / "modules" / game.module
    for path in (folder / "areas").glob("*.json"):
        area = json.loads(path.read_text())
        for room in area["locations"]:
            if room["locationId"] in ("RO01", "RO04"):
                room.setdefault("npcs", []).append({"name": who, "description": "Guards the lantern.", "disposition": "hostile"})
        path.write_text(json.dumps(area))
    declared = json.loads((folder / "module_declaration.json").read_text())
    declared["beings"] = [{"name": who, "home": "RO01", "appearances": ["RO01", "RO04"], "aliases": ["Osk"]}]
    (folder / "module_declaration.json").write_text(json.dumps(declared))
    home = '"occ:%s/RO01/osk_warden_of_the_great_lantern"' % game.module
    asked = iter(range(100))

    def tell_engine(line):
        assert game.occupants.request(line, "osk:%d" % next(asked), align=False)["ok"]

    bring = 'move occupant %s to "loc:%s/%%s";' % (home, game.module)
    steps = (["RO04"], ("RO04", "osk")), (["RO02"], None), ("RO05", None)
    game.begin(*steps)
    tell_engine(bring % "RO04")
    for room in ("RO04", "RO03", "RO04"):
        game.go(room)
        assert game.look() == [] and game.step(1)["status"] == "not started"
    # Who fled can come back; who yielded there is dealt with.
    tell_engine("resolve occupant %s as surrendered;" % home)
    assert game.look() == ["PP001"] and game.step(1)["plotImpact"] == "The author's words."
    # What became of them at home is another deed. Then nobody can do this one: the step ends by the party's ways.
    game.begin(*steps)
    blocks = lambda: dict(quest_record._played_blocks(quest_record.played_plot(".", game.module), game.module, "."))  # noqa: E731
    deed = lambda: quest_record._deed("PP001", blocks(), {}, game.module, ".")  # noqa: E731
    assert deed() == "undone"
    tell_engine("resolve occupant %s as joined;" % home)
    assert deed() == "gone" and game.look() == [] and game.step(1)["status"] == "not started"
    game.go("RO04")
    assert game.look() == [] and game.step(1)["status"] == "in progress"
    game.go("RO02")
    assert game.look() == ["PP001"] and game.step(1)["plotImpact"] == "the party was there and went on"
    assert game.step(2)["status"] == "in progress"
    # Two are named, and one of them still stands, or is not on record.
    for other in ({"locationId": "RO06", "occupant": "bandit"}, {"locationId": "RO04", "occupant": "nobody"}):
        game.begin(*steps)
        for name in ("module_plot_BU.json", "module_plot.json"):
            plot = json.loads((folder / name).read_text())
            plot["plotPoints"][0]["completion"]["resolved"].append(other)
            (folder / name).write_text(json.dumps(plot))
        tell_engine("resolve occupant %s as joined;" % home)
        assert deed() == ("undone" if other["occupant"] == "bandit" else "untold")
        for room in ("RO04", "RO06", "RO02"):
            game.go(room)
        # Beasts may be got past; somebody without a record may still come.
        assert game.look() == (["PP001"] if other["occupant"] == "bandit" else [])
    # Nor does the story end so.
    game.begin(steps[1], steps[0])
    tell_engine("resolve occupant %s as died;" % home)
    for room in ("RO02", "RO04", "RO03"):
        game.go(room), game.look()
    assert [game.step(n)["status"] for n in (1, 2)] == ["completed", "in progress"]
    # A later step that meets them there again is not over by the first meeting.
    game.begin(steps[0], (["RO04"], ("RO04", "osk")), ("RO05", None))
    tell_engine(bring % "RO04"), tell_engine("resolve occupant %s as surrendered;" % home), game.go("RO04")
    assert game.look() == ["PP001"] and game.look() == [] and game.step(2)["status"] == "not started" and game.ready() == ["2"]
    # A part of a quest finds them at home as well.
    there = "loc:%s/RO04" % game.module
    seen = quest_parts.Seen(game.module, {there: quest_record._by_place(game.occupants.request(view=(there,)))[there]})
    dealt_with = lambda room: quest_parts.met(  # noqa: E731
        {"done": {"resolved": [{"locationId": room, "occupant": "osk"}]}}, seen, quest_record._completion_met)
    assert dealt_with("RO04") == quest_parts.NOT_BY_CHECK and dealt_with("RO01") is None
    # In another room it is another meeting; and a side quest may ask for the same one as the main line.
    game.begin(steps[0], (None, ("RO01", "osk")), ("RO05", None))

    def side_quest(step, room):
        row = dict(id="SQ001", title="The Lamp", description="", involvedLocations=[], status="not started", plotImpact="",
                   completion={"version": 1, "resolved": [{"locationId": room, "occupant": "osk"}], "impact": "It is lit."})
        for name in ("module_plot_BU.json", "module_plot.json"):
            plot = json.loads((folder / name).read_text())
            plot["plotPoints"][step - 1]["sideQuests"] = [row]
            (folder / name).write_text(json.dumps(plot))
        (game.root / "live_state.json").unlink()
        quest_record._VIEW_CACHE.clear()
        assert game.occupants.request(view=(game.place,))["ok"] and quest_record.quest_view(game.module, create=True)

    side_quest(2, "RO01")
    game.tell(1), game.tell(1, "completed"), tell_engine("resolve occupant %s as surrendered;" % home)
    assert game.look() == ["PP002", "SQ001"]
    # Such a side quest goes with the main step it hangs on: one of a later step is not over, nor paid, by the first meeting.
    # It is the same whether that step names the warden too, or nobody at all.
    for step, last, closed in ((1, ("RO05", None), ["PP001", "SQ001"]), (3, ("RO05", None), ["PP001"]),
                               (3, (["RO04"], ("RO04", "osk")), ["PP001"]), (3, ("RO001", None), ["PP001"])):
        game.begin(steps[0], steps[1], last)
        side_quest(step, "RO04")
        tell_engine(bring % "RO04"), tell_engine("resolve occupant %s as surrendered;" % home)
        assert game.look() == closed and game.look() == [], (step, last)
    # Nor does a side quest take the deed from a later main step.
    game.begin(steps[1], steps[0], ("RO05", None))
    side_quest(1, "RO04")
    game.tell(1), game.tell(1, "completed"), tell_engine(bring % "RO04"), tell_engine("resolve occupant %s as died;" % home)
    assert game.look() == ["SQ001", "PP002"]
    # A step that names nobody's place but theirs.
    game.begin((None, ("RO04", "osk")), ("RO05", None))
    tell_engine("resolve occupant %s as died;" % home)
    game.go("RO03")
    assert game.look() == []
    game.go("RO04"), game.go("RO03")
    assert game.look() == ["PP001"]
    # Two of the name on record: the one with the step's own id has to be dealt with as well.
    game.begin(*steps)
    tell_engine('create occupant "occ:%s/RO04/osk" named "Osk" at "loc:%s/RO04" { person; attitude hostile; };' % (game.module, game.module))
    tell_engine(bring % "RO04"), tell_engine("resolve occupant %s as surrendered;" % home)
    assert deed() == "undone" and game.look() == []
    # Fled from there: undone.
    game.begin(*steps)
    tell_engine(bring % "RO04"), tell_engine("resolve occupant %s as fled;" % home)
    assert deed() == "undone" and game.look() == []

    # The one lookup, for whoever else asks: their own record first, then the one at home.
    people = quest_record.declared_people(game.module)
    known = {o["id"]: o for o in game.occupants.request(view=(game.place,))["live_state"]["occupants"]}
    row, own = {"locationId": "RO04", "occupant": "osk"}, "occ:%s/RO04/osk" % game.module
    assert quest_record.on_record(row, game.module, known, people)["id"] == home.strip('"')
    assert quest_record.on_record(row, game.module, dict(known, **{own: {"id": own}}), people)["id"] == own
    assert quest_record.on_record(row, game.module, known) is None is quest_record.on_record(
        {"locationId": "RO03", "occupant": "osk"}, game.module, known, people)

    # What the declaration has to say, or nothing.
    osk = {"name": "Osk", "home": "RO01", "appearances": ["RO01", "RO04"], "names": {"RO04": "The Warden"}, "aliases": ["Oskar", 7]}
    one = "occ:M/RO01/osk"
    assert declared_homes([osk], "M") == {(place, name): one for place, name in (
        ("RO01", "osk"), ("RO01", "oskar"), ("RO04", "osk"), ("RO04", "oskar"), ("RO04", "the_warden"))}
    twin = {"name": "Tove", "home": "RO05", "appearances": ["RO05", "RO04"], "aliases": ["The Warden"]}
    both = declared_homes([osk, twin], "M")
    assert ("RO04", "the_warden") not in both and both["RO05", "the_warden"] == both["RO04", "tove"] == "occ:M/RO05/tove"
    assert set(declared_homes([dict(osk, names={"RO01": "Old Osk"})], "M").values()) == {"occ:M/RO01/old_osk"}
    for odd in (None, {}, [None, "Osk", {"name": "Osk"}, {"name": 1, "home": "RO01", "appearances": ["RO01"]},
                           {"name": "Osk", "home": "RO09", "appearances": ["RO01"]}, {"name": "Osk", "home": "RO01"},
                           {"name": "Osk", "home": "RO01", "appearances": 7}]):
        assert declared_homes(odd, "M") == {}
    assert declared_homes([{"name": "Osk", "home": "RO01", "appearances": ["RO01", None], "aliases": "Oskar", "names": {"RO01": 7}}], "M") == {
        ("RO01", "osk"): one}


@pytest.mark.parametrize("group_game", ["The_Three_Cold_Forges"], indirect=True)
def test_a_smith_who_is_talked_into_leaving_is_recorded_where_the_party_met_him(salt_road):
    """A smith whom the author places at two forges stands once in the record, at his home. The storyteller reports that
    he left the second one, by the id he has or by the one that this place would give: it is recorded there."""
    import json

    game, name, asked = salt_road, "Tolm Ash, smith", iter(range(100))
    folder = game.root / "modules" / game.module
    for path in (folder / "areas").glob("*.json"):
        area = json.loads(path.read_text())
        for room in area["locations"]:
            if room["locationId"] in ("RO01", "RO04"):
                room.setdefault("npcs", []).append({"name": name, "description": "Mends bellows.", "disposition": "friendly"})
        path.write_text(json.dumps(area))
    declared = json.loads((folder / "module_declaration.json").read_text())
    declared["beings"] = [{"name": name, "home": "RO01", "appearances": ["RO01", "RO04"], "names": {"RO04": "Tolm"}}]
    (folder / "module_declaration.json").write_text(json.dumps(declared))
    home, second = ("occ:%s/%s" % (game.module, end) for end in ("RO01/tolm_ash_smith", "RO04/tolm"))

    def say(oid, room, outcome="departed", number=None, reason="The party talked him into going home."):
        return game.occupants.apply_dm_action("resolveOccupant", {"occupantId": oid, "outcome": outcome, "reason": reason},
                                              "dm:%d" % (next(asked) if number is None else number), game.module, room)

    def smith():
        answer = game.occupants.request(view=(game.place,), align=False)
        return next(o for o in answer["live_state"]["occupants"] if o["id"] == home)

    place = "loc:%s/%%s" % game.module
    for oid in (home, second):
        game.begin((["RO04"], ("RO04", "tolm")), ("RO05", None))
        game.go("RO04")
        assert say(oid, "RO04", "joined")["ok"] and smith()["location"] == place % "RO01"  # that is updatePartyNPCs' to do
        assert game.look() == []
        assert say(oid, "RO04", number=50) == {"ok": True, "correction": None}
        assert (smith()["location"], smith()["count"]) == (place % "RO04", 0)
        assert say(oid, "RO04", number=50) == {"ok": True, "correction": None}  # the reply sent again
        assert [row["count"] for row in smith()["tally"]] == [1] and game.look() == ["PP001"]
    # He walks off from his own forge: that is not the deed at the other one.
    game.begin((["RO04"], ("RO04", "tolm")), ("RO05", None))
    game.go("RO01")
    assert say(home, "RO01")["ok"] and smith()["location"] == place % "RO01"
    game.go("RO04")
    assert game.look() == [] and not say(second, "RO04", "died")["ok"] and smith()["location"] == place % "RO01"
    # Where the author does not place him, nothing is made up.
    game.begin((["RO04"], ("RO04", "tolm")), ("RO05", None))
    game.go("RO03")
    assert not say("occ:%s/RO03/tolm" % game.module, "RO03")["ok"] and smith()["count"] == 1
    assert say(home, "RO03")["ok"] and smith()["location"] == place % "RO01"
    # Nor does he come back from his own forge, where he had yielded, to leave the other one.
    game.begin((["RO04"], ("RO04", "tolm")), ("RO05", None))
    assert say(home, "RO01", "surrendered")["ok"]
    refused = say(second, "RO04")
    assert not refused["ok"] and "Recorded at this location" not in refused["correction"]
    assert smith()["location"] == place % "RO01" and [row["outcome"] for row in smith()["tally"]] == ["surrendered"]
    # A smith in good health does not die of a story.
    sheet = game.root / "characters/tolm_ash_smith.json"
    sheet.parent.mkdir(exist_ok=True)
    sheet.write_text(json.dumps({"name": name, "hitPoints": 9}))
    game.begin((["RO04"], ("RO04", "tolm")), ("RO05", None))
    game.go("RO04")
    refused = say(second, "RO04", "died")
    assert not refused["ok"] and "present at 9 HP" in refused["correction"] and smith()["count"] == 1


def test_which_places_a_step_still_waits_for():
    """One rule for the step's end and for the lead that points to its next place."""
    from utils import quest_record

    at = lambda seq, kind, room, tick: dict(seq=seq, kind=kind, place="loc:M/" + room, tick=tick)  # noqa: E731
    live = {"journal": {"entries": [
        at(3, "departure", "A", 20), at(1, "departure", "B", 5), at(2, "arrival", "A", 10), at(4, "arrival", "C", 25),
        at(5, "event", "D", 25), dict(at(6, "arrival", "D", 25), place="loc:Other/D")]}}
    ways = quest_record.party_ways(live, "M")
    assert {room: [e["seq"] for e in rows] for room, rows in ways.items()} == {"A": [2, 3], "B": [1], "C": [4]}
    owed = lambda since, here=("C",): quest_record.places_owed(["C", "D", "B", "A"], since, ways, set(here))  # noqa: E731
    assert owed(0) == ["D"] and owed(5) == ["D"] and owed(6) == ["D", "B"]
    assert owed(20) == ["D", "B"] and owed(21) == ["D", "B", "A"] and owed(30) == ["D", "B", "A"]
    assert owed(30, ()) == ["C", "D", "B", "A"] and owed(0, ("D",)) == []
    assert quest_record.party_ways(None, "M") == quest_record.party_ways({"journal": None}, "M") == {}


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_the_journal_keeps_the_account_on_arrival_before_pickup(smithies, salt_road):
    import json
    from utils import quest_parts, quest_record

    game = salt_road
    game.begin((["RO04"], None), parts={1: [
        dict(id="ore", label="Take the coke", locationId="RO04", done=dict(found=["coke"])),
        dict(id="repair", label="Mend the upper forge", done=dict(checks=[
            dict(locationId="RO04", stat="skill:athletics", dc=12, needs=["coke"])]))]})
    folder = game.root / "modules" / game.module
    for name in ("module_plot.json", "module_plot_BU.json"):
        path = folder / name
        plot = json.loads(path.read_text())
        plot["plotPoints"][0]["description"] = "The coke is behind the screen."
        path.write_text(json.dumps(plot))
    assert game.tell(1) == "applied"
    assert _journal_page()["PP001"] == ("in progress", "")  # no derived journal
    path = folder / ("player_quests_" + game.module + ".json")
    path.write_text(json.dumps(dict(quests=dict(PP001=dict(
        id="PP001", status="in progress", playerDescription="You heard about some coke.")))))
    saved = path.read_bytes()
    game.go("RO04")
    # A tracker move alone does not place the whole party there. No
    # direction in this view, so retain the ordinary account.
    assert _journal_page()["PP001"] == ("in progress", "You heard about some coke.")
    from core.nql import travel
    travel.realign()
    assert _journal_page()["PP001"] == ("in progress", "You heard about some coke.")
    assert _journal_data()["plotPoints"][0]["parts"] == quest_parts.journal(game.module)["PP001"]
    game.take("Mara", "coke")
    game.look()
    assert _journal_page()["PP001"] == ("in progress", "You heard about some coke.")
    assert quest_parts.journal(game.module)["PP001"] == [
        dict(label="Take the coke", state="done"), dict(label="Mend the upper forge", state="open")]
    assert path.read_bytes() == saved and quest_record.played_parts(".", game.module)["PP001"]


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
@pytest.mark.parametrize("pickup_first", [True, False])
def test_local_deeds_keep_the_phone_account_in_either_order(smithies, salt_road, pickup_first):
    import json
    from core.nql import travel

    game = salt_road
    parts = [dict(id="get", label="Collect the fuel", locationId="RO04", done=dict(found=["coke"])),
             dict(id="repair", label="Mend the broken winch", locationId="RO04")]
    if not pickup_first:
        parts.reverse()
    game.begin((None, None), ("RO001", None), parts={1: parts})
    assert game.tell(1) == "applied"
    account = "Mend the broken winch at the tower."
    path = game.root / "modules" / game.module / ("player_quests_" + game.module + ".json")
    path.write_text(json.dumps(dict(quests=dict(PP001=dict(
        id="PP001", status="in progress", playerDescription=account)))))
    game.go("RO04")
    travel.realign()
    page = _journal_data()
    point = page["plotPoints"][0]
    assert point["description"] == account and "lead" not in point
    assert point["parts"] == [dict(label=p["label"], state="open") for p in parts]
    assert page["leads"][0] == "Main quest: %s. You're at Scout's Watch at the East Tower." % parts[0]["label"]


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
@pytest.mark.parametrize("case", [
    "road", "disconnected", "hidden", "other", "missing", "renamed", "bogus", "never", "held", "partial", "corrupt",
    "old", "complete", "failed", "notice", "final", "flagged", "badid", "deadend", "alternate", "alternatefinal",
    "arrived", "missingnotice", "noentry", "badjournal", "apart", "three", "one", "distant", "error",
])
def test_journal_withholds_only_beside_a_direction(smithies, salt_road, monkeypatch, case):
    """The ordinary account is still the instruction if the signpost cannot take its place."""
    import json
    from utils import quest_leads, quest_parts

    game = salt_road
    folder = game.root / "modules" / game.module
    remote = case in ("other", "apart", "distant")
    goal = "NC01" if remote else "ZZ98" if case == "renamed" else "RO04"
    if case in ("disconnected", "hidden", "deadend", "apart", "distant"):
        marks = []
        for path in (folder / "areas").glob("*.json"):
            area = json.loads(path.read_text())
            for room in area["locations"]:
                here = room["locationId"]
                for key in ("connectivity", "areaConnectivityId"):
                    ends = room.get(key) or []
                    marks.extend({"from": here, "to": end, "quiet": True} for end in ends if goal in (here, end))
                    if case in ("disconnected", "apart"):
                        room[key] = [] if here == goal else [end for end in ends if end != goal]
            path.write_text(json.dumps(area))
        if case not in ("disconnected", "apart"):
            path = folder / "module_declaration.json"
            if remote:
                marks.extend({"from": a, "to": b, "quiet": True} for a, b in [("TW05", goal), (goal, "TW05")])
            path.write_text(json.dumps(dict(json.loads(path.read_text()), hiddenWays=marks)))

    first = dict(id="lift", label="Mend the winch", locationId=goal)
    parts = [first, dict(id="trail", label="Mark the trail", locationId="RO06" if case == "partial" else goal)]
    if case in ("missing", "missingnotice"):
        del first["locationId"]
        parts = [first]
    if case == "renamed":
        parts = [first]
    if case in ("bogus", "never", "held", "alternate", "alternatefinal"):
        keys = ["missing_key"] if case == "bogus" else ["tongs", "coke"] if case.startswith("alternate") else ["tongs"]
        parts = [dict(id="bring", label="Supply the forge", locationId="RO06", done=dict(found=keys))]
    index = 2 if case in ("notice", "deadend", "missingnotice") else 1
    key = "PP00%d" % index
    steps = [("RO001", None)] * (index - 1) + [(None, None)]
    if case not in ("final", "alternatefinal"):
        steps.append(("RO001", None))
    game.begin(*steps, parts={index: parts})
    ordinary = "You supplied the forge." if case.startswith("alternate") else "Ask the ferryman."
    sides = {"one": 1, "three": 3}.get(case, 0)
    for name in ("module_plot_BU.json", "module_plot.json"):
        path = folder / name
        plot = json.loads(path.read_text())
        entry = plot["plotPoints"][index - 1]
        entry.update(title="The Debt", description=ordinary)
        if remote:
            entry["location"] = "NCW001"
        if case == "flagged":
            entry["publicLead"] = None
        if sides:
            del entry["parts"]
            for i, room in enumerate(["RO04", "RO03", "RO05"][:sides], 1):
                entry["sideQuests"].append(dict(id="SQ00%d" % i, title="Job %d" % i, description=ordinary,
                    involvedLocations=[room], status="not started", plotImpact="", parts=[dict(p, locationId=room) for p in parts]))
        path.write_text(json.dumps(plot))
    quest_leads.forget_steps_done()
    if index == 2:
        game.record("start", "PP001")
        assert quest_leads.step_done(game.module) is None
        game.record("complete", "PP001")
    assert game.tell(index) == "applied"
    for i in range(1, sides + 1):
        game.record("start", "SQ00%d" % i)
    if case in ("complete", "final", "failed"):
        game.record("fail" if case == "failed" else "complete", key)
    if case in ("held", "alternate", "alternatefinal"):
        game.take("Mara", "tongs")
        game.look()
        assert game.step(1)["status"] == "completed"
        if case == "alternate":
            game.record("start", "PP002")
    if case == "arrived":
        game.go(goal)
    if case == "badid" or case.startswith("alternate"):
        from utils.quest_player_formatter import _capture_plot_source
        digest = _capture_plot_source(str(folder), str(folder / "module_plot.json"))["digest"]
        stored = dict(id=[] if case == "badid" else key, title="The Debt", playerDescription=ordinary,
                      status="in progress" if case == "badid" else "completed")
        (folder / ("player_quests_" + game.module + ".json")).write_text(json.dumps(dict(sourceDigest=digest, quests={key: stored})))
    if case == "badjournal":
        (folder / ("player_quests_" + game.module + ".json")).write_bytes(b'{"quests":')
    if case == "corrupt":
        path = game.root / "live_state.json"
        live = json.loads(path.read_text())
        live["map"]["visited"] = None
        path.write_text(json.dumps(live))
    if case == "old":
        path = folder / "module_plot.json"
        plot = json.loads(path.read_text())
        plot["plotPoints"][0]["status"] = "in progress"
        path.write_text(json.dumps(plot))
        (game.root / "live_state.json").unlink()
    if case == "error":
        monkeypatch.setattr(quest_parts, "unseen", Mock(side_effect=ValueError()))

    page = _journal_data()
    assert page is not None
    if case == "corrupt" and not page["plotPoints"]:
        assert not any("The Debt." in line for line in page.get("leads", []))
        return
    point = page["plotPoints"][index - 1]
    if sides:
        active = point["sideQuests"]
        assert sum("lead" in q for q in active) == min(sides, 2)
        if sides == 3:
            assert active[2]["description"] == ordinary and len(active[2]["parts"]) == 2
    elif case in ("road", "other", "apart", "notice", "noentry", "badjournal"):
        assert point["lead"] in page["leads"] and not point["description"]
        assert not point.get("parts")
    else:
        assert point["description"] == ordinary and "lead" not in point
    if index == 2:
        line = quest_leads.step_done(game.module)
        suffix = ', at Scout\'s Watch at the East Tower' if case == "notice" else ""
        assert line.endswith('Next: "The Debt"' + suffix + '.')


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
@pytest.mark.parametrize("here", ["RO06", "RO04", "RO05"])
def test_journal_keeps_the_other_two_of_three_parallel_objectives(smithies, salt_road, here):
    """Three pickups follow the same opening. Only the first direction fits."""
    import json
    from core.nql import travel
    from updates.save_game_manager import SaveGameManager

    game = salt_road
    game.begin(*([(None, None)] * 4))
    folder = game.root / "modules" / game.module
    for name in ("module_plot_BU.json", "module_plot.json"):
        path = folder / name
        plot = json.loads(path.read_text())
        first, *rest = plot["plotPoints"]
        first["nextPoints"] = [p["id"] for p in rest]
        for point, room, item in zip(rest, ["RO03", "RO04", "RO05"], ["tongs", "coke", "hide"]):
            point.update(nextPoints=[], location=room, description="Find the smith at " + room,
                         parts=[dict(id="get", label="Get " + item, locationId=room, done=dict(found=[item]))])
        path.write_text(json.dumps(plot))
    game.record("start", "PP001")
    game.record("complete", "PP001")
    for point in rest:
        game.record("start", point["id"])
    if here != "RO06":
        game.go(here)
        travel.realign()
    page = _journal_data()
    active = page["plotPoints"][1:]
    assert active[0]["lead"] in page["leads"]
    assert [p["description"] for p in active[1:]] == ["Find the smith at RO04", "Find the smith at RO05"]
    saves = SaveGameManager()
    assert saves.create_save_game("Three errands")[0]
    assert saves.restore_save_game(saves.list_save_games()[0]["save_folder"])[0]
    assert _journal_data() == page


def _journal_data():
    """Capture the server's journal response without opening a socket."""
    import ast
    import json
    import os
    from pathlib import Path

    source = Path(__file__).resolve().parents[1] / "web/web_interface.py"
    node = next(n for n in ast.parse(source.read_text(encoding="utf-8")).body
                if isinstance(n, ast.FunctionDef) and n.name == "handle_plot_data_request")
    node.decorator_list, sent = [], []
    env = dict(os=os, json=json, debug=lambda *a, **kw: None, _ui_response=lambda data, body: body,
               emit=lambda name, body: sent.append(body["data"]))
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), "exec"), env)
    env["handle_plot_data_request"]()
    return sent[0]


def _journal_page():
    rows = [row for point in _journal_data()["plotPoints"] for row in (point, *point.get("sideQuests", []))]
    return {row["id"]: (row["status"], row["description"]) for row in rows if row["status"] != "not started"}


@pytest.fixture
def written_road(salt_road, monkeypatch):
    """The Salt Road as its author wrote it, solutions and all, and a T090 whose calls are counted."""
    import json
    from utils import quest_player_formatter

    game = salt_road
    game.calls, game.meanwhile = [], lambda: None
    monkeypatch.undo()
    monkeypatch.chdir(game.root)
    begin = game.begin

    def write(quests):
        game.calls.append(sorted(quests))
        game.meanwhile()
        return {ident: "You walk on: %s, %d." % (ident, len(game.calls)) for ident in quests}

    def author(*steps):
        begin(*steps)
        folder = game.root / "modules" / game.module
        for name in ("module_plot_BU.json", "module_plot.json"):
            plot = json.loads((folder / name).read_text())
            for point in plot["plotPoints"]:
                point["description"] = "%s: they can fight it, bait it, or slip by with Stealth DC 13." % point["id"]
            plot["plotPoints"][0]["sideQuests"] = [dict(
                id="SQ001", title="The Lamp", description="The lamp is under the floor.", involvedLocations=["RO03"],
                status="not started", plotImpact="")]
            (folder / name).write_text(json.dumps(plot))
        stored = folder / ("player_quests_%s.json" % game.module)
        if stored.exists():
            stored.unlink()

    monkeypatch.setattr(quest_player_formatter, "format_quest_batch", write)
    game.begin = author
    return game


@pytest.mark.parametrize("group_game", ["The_Salt_Road", "The_Thornwood_Watch"], indirect=True)
def test_the_journal_keeps_the_players_words_wherever_the_party_stands(written_road):
    """Seat 39, screens 69 and 84: at the place of the next step the journal told the author's solutions."""
    import hashlib
    import json
    from utils import quest_record

    game = written_road
    game.begin(("RO06", None), ("RO02", None), ("RO03", None))
    assert _journal_page() == {}  # nothing is begun
    assert game.tell(1) == "applied"
    quest_record.journal_after_change(game.module)
    calls, page = len(game.calls), _journal_page()
    assert page == {"PP001": ("in progress", "You walk on: PP001, %d." % calls)}
    digest = lambda: quest_record.plot_digest(quest_record.module_plot(game.module))  # noqa: E731
    here, offers = digest(), []
    # Without an offer it is the digest that the versions before the offer stored.
    seen = quest_record.module_plot(game.module)
    assert [p["ready"] for p in seen["plotPoints"]] == [True, False, False]
    assert here == hashlib.sha256(json.dumps(seen, sort_keys=True, ensure_ascii=True).encode()).hexdigest()
    for room in ("RO05", "RO02", "RO05", "RO02", "RO06"):
        game.go(room)
        offers.append(game.ready())
        assert digest() == here and _journal_page() == page
        assert game.module != "The_Salt_Road" or game.look() == []  # the shipped one closes its first step on arrival
    assert offers == [[], ["2"], [], ["2"], []] and len(game.calls) == calls


@pytest.mark.parametrize("group_game", ["The_Salt_Road"], indirect=True)
def test_a_party_that_moves_does_not_cost_the_journal_its_text(written_road):
    """T090 is still writing when the party walks into the place of the next step: one call, and its text is kept."""
    from utils import quest_player_formatter, quest_record

    game = written_road
    game.begin(("RO06", None), ("RO02", None))
    game.tell(1)
    game.meanwhile, before = lambda: game.go("RO02"), len(game.calls)
    assert quest_player_formatter.format_quests_for_player(game.module) is True and len(game.calls) == before + 1
    assert game.ready() == ["2"] and _journal_page()["PP001"][1] == "You walk on: PP001, %d." % (before + 1)
    # What happened meanwhile is told: that text is out of date.
    again = iter([lambda: game.tell(1, "completed"), lambda: None, lambda: None])
    game.meanwhile, before = lambda: next(again)(), len(game.calls)
    assert quest_player_formatter.format_quests_for_player(game.module) is True and len(game.calls) > before + 1
    assert _journal_page()["PP001"][0] == "completed" and quest_record.quest_view(game.module)["PP001"]["status"] == "completed"


@pytest.mark.parametrize("group_game", ["The_Salt_Road"], indirect=True)
def test_an_older_journal_tells_its_own_words_and_the_state_of_now(written_road, monkeypatch):
    """The record went on and no new text was written. What the player has read of a quest stays; only one that was never
    written of shows the author's."""
    import json
    from contextlib import contextmanager
    from unittest.mock import Mock
    from utils import quest_player_formatter as formatter, quest_record

    game = written_road
    game.begin(("RO06", None), ("RO02", None), ("RO03", None))
    game.tell(1)
    assert formatter.format_quests_for_player(game.module) is True
    first, calls = _journal_page()["PP001"][1], len(game.calls)
    monkeypatch.setattr(formatter, "format_quests_for_player", lambda module: False)  # from here on nothing is written
    author = "PP002: they can fight it, bait it, or slip by with Stealth DC 13."
    game.tell(1, "completed"), game.tell(2)
    assert _journal_page() == {"PP001": ("completed", first), "PP002": ("in progress", author)}
    assert quest_record.apply_update(dict(plotPointId="SQ001", newStatus="in progress", plotImpact="They asked."),
                                     "lamp", game.module)["outcome"] == "applied"
    assert _journal_page()["SQ001"] == ("in progress", "The lamp is under the floor.")
    path = game.root / "modules" / game.module / ("player_quests_%s.json" % game.module)
    stored = json.loads(path.read_text())
    assert stored["quests"]["PP001"]["status"] == "in progress" and len(game.calls) == calls  # a reader writes nothing

    # The plot is busy, or cannot be read just now: the same page.
    page = _journal_page()

    @contextmanager
    def busy():
        yield False

    with monkeypatch.context() as patch:
        patch.setattr(formatter, "module_refresh_lock", busy)
        assert _journal_page() == page
    with monkeypatch.context() as patch:
        patch.setattr(formatter, "_capture_plot_source", Mock(side_effect=formatter._QuestSourceDriftError("changed")))
        assert _journal_page() == page
    # The engine cannot answer: as it was last written.
    with monkeypatch.context() as patch:
        patch.setattr(quest_record, "quest_view", lambda *a, **kw: None)
        assert _journal_page() == {"PP001": ("in progress", first)}
    # A side quest that was written of keeps its words as well.
    stored["quests"]["PP001"]["sideQuests"]["SQ001"] = {"id": "SQ001", "playerDescription": "Find the lamp."}
    path.write_text(json.dumps(stored))
    assert _journal_page()["SQ001"] == ("in progress", "Find the lamp.")
    # An empty text is none, and a file that holds no quests is no journal.
    stored["quests"]["PP001"]["playerDescription"] = " "
    path.write_text(json.dumps(stored))
    assert _journal_page()["PP001"] == ("completed", author.replace("PP002", "PP001"))
    for broken in ({"nql_refresh_owed": True}, [], {"quests": []}):
        path.write_text(json.dumps(broken))
        assert formatter.load_current_player_quests(game.module) is None
    # A new game has no journal yet, whatever an older one left behind.
    path.write_text(json.dumps(stored))
    (game.root / "live_state.json").unlink()
    quest_record._VIEW_CACHE.clear()
    assert formatter.load_current_player_quests(game.module) is None and _journal_page() == {}


@pytest.mark.parametrize("travelling", [False, True])
@pytest.mark.parametrize("group_game", ["The_Salt_Road"], indirect=True)
def test_a_journal_that_could_not_be_written_keeps_the_players_words(written_road, monkeypatch, travelling):
    """T090 fails: what the player has read stays, and the next turn's upkeep writes it, once more and not at every turn."""
    import json
    from utils import quest_player_formatter as formatter, quest_record

    game = written_road
    game.begin(("RO06", None), ("RO02", None), ("RO03", None))
    path = game.root / "modules" / game.module / ("player_quests_%s.json" % game.module)
    owed = lambda: quest_record._journal_file_owed(game.module)  # noqa: E731
    works, refresh = formatter.format_quest_batch, formatter.format_quests_for_player
    fails = lambda answer=None: lambda quests: game.calls.append("failed") or answer  # noqa: E731

    def write():
        if not travelling:
            return refresh(game.module)
        staged = formatter.prepare_player_quests(game.module)
        return formatter.apply_staged_player_quests(staged) == "committed"

    def change(*args):
        """A change of the record, with the journal still to be written."""
        with monkeypatch.context() as patch:
            patch.setattr(formatter, "format_quests_for_player", lambda module: True)
            assert game.tell(*args) == "applied"

    # The very first text cannot be written: there is only the author's, and the next turn writes it.
    change(1)
    monkeypatch.setattr(formatter, "format_quest_batch", fails())
    assert write() is True and owed() and _journal_page()["PP001"][1].startswith("PP001: they can fight it")
    monkeypatch.setattr(formatter, "format_quest_batch", works)
    game.look()
    first = _journal_page()["PP001"]
    assert first[0] == "in progress" and first[1].startswith("You walk on: PP001") and not owed()

    # A later one cannot: the old words, the state of now; only the quest that was never written of has the author's.
    change(1, "completed"), change(2)
    monkeypatch.setattr(formatter, "format_quest_batch", fails(formatter.BATCH_WALL_CUT))
    before = len(game.calls)
    assert write() is True and owed() and len(game.calls) == before + 1
    page = _journal_page()
    assert page["PP001"] == ("completed", first[1]) and page["PP002"][1].startswith("PP002: they can fight it")
    if travelling:  # on the road there is a single try: the turn's own is still to come
        assert write() is True and owed()
        before += 1
    # The next turn tries again, and fails: that was the last time until a quest changes.
    game.look()
    assert len(game.calls) == before + 2 and not owed() and _journal_page() == page
    game.look(), game.look()
    assert len(game.calls) == before + 2
    monkeypatch.setattr(formatter, "format_quest_batch", works)
    change(2, "completed")
    assert write() is True and not owed()
    assert [text.startswith("You walk on: ") for _, text in _journal_page().values()] == [True, True]

    # A stored file that is damaged hinders nothing.
    monkeypatch.setattr(formatter, "format_quest_batch", fails())
    for odd in ({"quests": []}, {"quests": {"PP001": "x", "PP002": {"sideQuests": [], "playerDescription": 7}}}, []):
        path.write_text(json.dumps(odd))
        assert write() is True and _journal_page()["PP001"][1].startswith("PP001: they can fight it")


@pytest.mark.parametrize("group_game", ["Three_Cold_Forges"], indirect=True)
def test_a_finished_quest_is_written_of_once(written_road, monkeypatch):
    """Its text stays until something of it changes, value by value; a quest under way is written of at every change."""
    import json
    from utils import quest_player_formatter as formatter, quest_record

    game = written_road
    path = game.root / "modules" / game.module / ("player_quests_%s.json" % game.module)
    players, works = ["Mara Vale"], formatter.format_quest_batch
    monkeypatch.setattr(formatter, "_player_characters", lambda: list(players))
    game.begin(("RO06", None), ("RO02", None), ("RO03", None))

    def write():
        """The quests that T090 was asked for, call by call."""
        before = len(game.calls)
        assert formatter.format_quests_for_player(game.module) is True
        return game.calls[before:]

    def tell(*args):
        with monkeypatch.context() as patch:
            patch.setattr(formatter, "format_quests_for_player", lambda module: True)
            assert game.tell(*args) == "applied"

    def stored(change=None):
        data = json.loads(path.read_text())
        if change:
            change(data)
            path.write_text(json.dumps(data))
        return data

    tell(1)
    assert write() == [["PP001"]] and "nql_written_from" not in stored()  # under way: nothing to keep
    tell(1, "completed"), tell(2)
    assert write() == [["PP001", "PP002"]]
    first = _journal_page()["PP001"]
    kept = stored()["nql_written_from"]
    assert list(kept) == ["PP001"] and kept["PP001"]["status"] == "completed" and kept["PP001"]["players"] == players
    assert [e["text"] for e in kept["PP001"]["log"]] == ["Told 1.", "Told 1."]  # the values themselves, never a digest
    # The next step goes on, and ends: the first smithy's text stays word for word.
    tell(2, "completed")
    assert write() == [["PP002"]] and _journal_page()["PP001"] == first
    second = _journal_page()["PP002"]
    tell(3)
    assert write() == [["PP003"]] and write() == [["PP003"]]
    tell(3, "failed")
    assert write() == [["PP003"]] and write() == []  # lost is over too, and with nothing to write there is no call
    page = _journal_page()
    assert (page["PP001"], page["PP002"], page["PP003"][0]) == (first, second, "failed")
    assert quest_record._journal_file_owed(game.module) is False
    # What the writer read has changed: its log, a hero of the party.
    tell(2, "reopened")
    assert write() == [["PP002"]] and list(stored()["nql_written_from"]) == ["PP001", "PP003"]
    tell(2, "completed")
    assert write() == [["PP002"]] and write() == []
    players.append("Joren")
    assert write() == [["PP001", "PP002", "PP003"]] and write() == []
    # A text from a call that failed is not kept as the good one; the others are not asked for again.
    tell(2, "reopened"), tell(2, "completed")
    monkeypatch.setattr(formatter, "format_quest_batch", lambda quests: game.calls.append("cut") or formatter.BATCH_WALL_CUT)
    words = _journal_page()["PP002"]
    assert write() == ["cut"] and _journal_page()["PP002"] == words and list(stored()["nql_written_from"]) == ["PP001", "PP003"]
    monkeypatch.setattr(formatter, "format_quest_batch", works)
    assert write() == [["PP002"]] and write() == [] and _journal_page()["PP002"] != words
    # An older journal, a damaged note and an empty text: written of once more, and then kept.
    for damage, asked in (
            (lambda data: data.pop("nql_written_from"), ["PP001", "PP002", "PP003"]),
            (lambda data: data.update(nql_written_from=["PP001"]), ["PP001", "PP002", "PP003"]),
            (lambda data: data["nql_written_from"].update(PP001="x"), ["PP001"]),
            (lambda data: data["quests"]["PP003"].update(playerDescription=" "), ["PP003"])):
        stored(damage)
        assert write() == [asked] and write() == []


@pytest.mark.parametrize("group_game", ["The_Salt_Road"], indirect=True)
def test_a_new_game_starts_without_the_journal_of_the_last_one(written_road, monkeypatch):
    from utils import quest_player_formatter as formatter, reset_campaign

    game = written_road
    game.begin(("RO06", None), ("RO02", None))
    game.tell(1)
    path = game.root / "modules" / game.module / ("player_quests_%s.json" % game.module)
    kept = game.root / "modules" / "backups" / "campaign_backup_1" / game.module / path.name
    kept.parent.mkdir(parents=True)
    assert formatter.format_quests_for_player(game.module) is formatter.format_quests_for_player(game.module) is True
    assert path.exists() and path.with_name(path.name + ".bak").exists()
    kept.write_bytes(path.read_bytes())
    real = reset_campaign.os.remove

    def busy(name):
        if str(name).endswith(path.name):
            raise PermissionError("a reader has it open")
        real(name)

    with monkeypatch.context() as patch:
        patch.setattr(reset_campaign.os, "remove", busy)
        reset_campaign._reset_global_state_locked(reset_prepared=True)  # the Reset goes on without it
    assert path.exists() and not (game.root / "live_state.json").exists()
    reset_campaign._reset_global_state_locked(reset_prepared=True)
    assert not path.exists() and not path.with_name(path.name + ".bak").exists() and kept.exists()


def test_open_points_of_an_area_count_its_rooms():
    from utils.plot_formatting import plot_points_here

    plot = {"plotPoints": [{"id": "PP001", "location": "B01", "status": "in progress", "ready": True},
                           {"id": "PP002", "location": "FD001", "status": "not started", "ready": True},
                           {"id": "PP003", "location": "C01", "status": "in progress", "ready": True}]}
    assert plot_points_here(plot, "FD001", ["B01", "B02"]) == ["PP001 (active)", "PP002 (next objective, not started)"]
    assert plot_points_here(plot, "FD001") == ["PP002 (next objective, not started)"]


@pytest.mark.parametrize("members, line", [
    (["Vesper"], ' Player character: Vesper (narrate to them as "you"; narrate everyone else in third person).'),
    (["Vesper", "Tolm Ash"], ' Player character: Vesper (narrate to them as "you"; narrate everyone else in third person).'),
    ([], ""), (None, ""),
])
def test_the_opening_says_who_is_you_in_the_words_of_every_later_turn(tmp_path, monkeypatch, members, line):
    import main
    from utils.narration_prompt import with_opening_scene

    monkeypatch.chdir(tmp_path)
    tracker = {"module": "The_Three_Forges", "partyMembers": members or [], "partyNPCs": [], "worldConditions": {
        "currentLocation": "The Cold Smithy", "currentLocationId": "TF01", "currentArea": "Forge Lane"}}
    if members is None:
        del tracker["partyMembers"]
    note = with_opening_scene([{"role": "system", "content": "The rules."}], tracker)[-1]["content"]
    assert note.endswith("end without a menu of options." + line)
    later, _ = main._party_note_fields(tracker, "none", record=False, orphans=False)
    assert later.startswith("Party members: %s.%s Party NPCs:" % (", ".join(members or []) or "None", line))


@pytest.fixture
def new_forges_game(tmp_path, monkeypatch):
    """A new game in an adventure nobody has written, its opening scene not told yet. The storyteller answers from
    `steps`: the envelope of a failed answer, or the words of an accepted one."""
    import json
    from types import SimpleNamespace as Box
    import main
    from utils import startup_handoff_state as handoff
    from utils.capture.live_provider_call import LiveProviderCompletedError
    from utils.narration_prompt import with_opening_scene

    game = Box(steps=[], asked=[], told=[], history=[{"role": "system", "content": "The rules."}])
    monkeypatch.chdir(tmp_path)
    tracker = {"module": "The_Three_Forges", "worldConditions": {
        "currentLocation": "The Cold Smithy", "currentLocationId": "TF01", "currentArea": "Forge Lane"}}
    (tmp_path / "party_tracker.json").write_text(json.dumps(tracker))
    handoff.save_state(dict(handoff.load_state(), status="wizard_complete"))

    def answer(history, **kw):
        game.asked.append(with_opening_scene(history, tracker)[-1]["content"])
        step = game.steps.pop(0)
        if isinstance(step, dict):
            raise LiveProviderCompletedError("T067", step)
        return step

    def apply(content, party, location, history, **kw):
        history.append({"role": "assistant", "content": content})
        return {"status": "done"}

    monkeypatch.setattr(main, "_get_ai_response_impl", answer)
    monkeypatch.setattr(main, "_review_fresh_membership_candidate", lambda content, *a, **kw: dict(
        status="accepted", candidate=content, approved_transition_plan=None))
    monkeypatch.setattr(main, "_dm_review_context", lambda *a, **kw: {})
    monkeypatch.setattr(main, "process_ai_response", apply)
    monkeypatch.setattr(main, "resolve_retryable_ai_result", lambda result, party, place, history, **kw: (
        result, party, place, history))
    monkeypatch.setattr(main, "get_location_data_from_party_tracker", lambda party: {"locationId": "TF01"})
    monkeypatch.setattr(main, "save_conversation_history", lambda *a, **kw: None)
    monkeypatch.setattr(main, "show_player_notice", lambda text, **kw: game.told.append(text))
    monkeypatch.setattr(main.sys, "stdin", Box(queue=None, player_queued=False))
    game.start = lambda: main._spawn_welcome_worker(game.history, None, tracker, {}, main_rulebook=None)
    game.line = lambda: main._opening_before_player_turn(game.history, None)
    game.idle = lambda: (main._welcome_lifecycle.provider_complete.wait(20), main.service_welcome_lifecycle())
    game.story = lambda: [m["content"] for m in game.history if m["role"] == "assistant"]
    yield game
    main.shutdown_welcome_lifecycle()


_SILENT = dict(disposition="reissue_limit", error_code="reissue_limit", provider="openai", connection_class="no_answer")


def test_a_failed_opening_scene_is_told_before_the_players_next_line(new_forges_game):
    game = new_forges_game
    game.steps = [_SILENT, "The forge is cold."]
    game.start()
    game.idle()
    assert len(game.told) == 1 and game.story() == []
    assert game.line() is True and game.story() == ["The forge is cold."]
    # The same request as at the start, with the place the hero stands at; told once, it is never asked for again.
    assert game.asked[0] == game.asked[1] and "The Cold Smithy (TF01) in Forge Lane" in game.asked[0]
    assert game.line() is True and not game.steps and len(game.asked) == 2


@pytest.mark.parametrize("waiting", [False, True])
def test_a_line_goes_back_while_the_opening_scene_cannot_be_reached(new_forges_game, waiting):
    game = new_forges_game
    game.steps = [_SILENT] * (1 if waiting else 2) + ["The forge is cold."]
    game.start()
    if not waiting:
        game.idle()
    assert game.line() is False and game.story() == [] and len(game.told) == (1 if waiting else 2)
    assert game.line() is True and game.story() == ["The forge is cold."] and not game.steps


def test_an_opening_scene_the_provider_declines_never_holds_the_player(new_forges_game):
    game = new_forges_game
    declined = dict(disposition="completed", http_status=400, error_code="content_filter", provider="openai")
    game.steps = [declined] * 9
    game.start()
    assert game.line() is True
    asked = len(game.asked)
    assert game.line() is True and len(game.asked) == asked + 1  # one more request with a line, and its turn goes on


@pytest.mark.parametrize("row, text", [
    ({"damageDice": "1d8", "damageBonus": 3}, "1d8+3"), ({"damageDice": "1d6", "damageBonus": -1}, "1d6-1"),
    ({"damageDice": "1d6", "damageBonus": 0}, "1d6"), ({"damageDice": "1d6+2"}, "1d6+2"), ({}, "1d4"),
    ({"damageDice": "flat", "damageBonus": 4}, "4"), ({"damageDice": "flat", "damageBonus": -1}, "0"),
])
def test_a_weapon_rows_damage_is_written_for_a_player(row, text):
    from core.combat.attacks import damage_text

    assert damage_text(row) == text


ABILITIES = ("strength", "dexterity", "constitution", "intelligence", "wisdom", "charisma")
HARD_PULL = {"characterName": "Oda", "stat": "check:strength", "dc": 12, "reason": "lifting the mill gate"}


@pytest.fixture
def mill(tmp_path, monkeypatch):
    """An invented adventure, the real rules engine and one level 1 hero whose own numbers are known. `cast` puts an
    effect on the sheet as T079 writes one, `end` takes it off, `ask` is the storyteller's check and its answer."""
    import json
    from types import SimpleNamespace
    from core.effects.lifecycle import apply_effect_ops
    from core.managers import checks_runtime, checks_state
    from core.nql import stats

    monkeypatch.chdir(tmp_path)
    (tmp_path / "modules" / "The_Silent_Mill").mkdir(parents=True)
    (tmp_path / "characters").mkdir()
    (tmp_path / "party_tracker.json").write_text(json.dumps({
        "module": "The_Silent_Mill", "partyMembers": ["Oda"], "partyNPCs": [], "worldConditions": {
            "year": 1492, "month": "Springmonth", "day": 1, "time": "09:44:00", "currentLocationId": "M01",
            "currentLocation": "Mill Race", "currentAreaId": "SM001"}}))
    path = tmp_path / "characters" / "oda.json"
    sheet = {"name": "Oda", "class": "Cleric", "level": 1, "experience_points": 0, "hitPoints": 10, "maxHitPoints": 10,
             "status": "alive", "abilities": dict(dict.fromkeys(ABILITIES, 10), dexterity=12), "temporaryEffects": [],
             "savingThrows": ["Wisdom", "Charisma"], "skills": {"Stealth": 0, "Athletics": 0, "Perception": 0}}
    assert stats.refresh(sheet) is None
    path.write_text(json.dumps(sheet))

    def write(operation):
        now = json.loads(path.read_text())
        path.write_text(json.dumps(apply_effect_ops(now, [operation])))

    def cast(name, *modifiers, number=1):
        write({"op": "add", "effect": {
            "effectId": "fx-%d" % number, "name": name, "description": "Help on a roll.", "source": "Oda",
            "authoredBy": "classifier", "modifiers": list(modifiers), "conditions": [], "incapacitates": False,
            "durationKind": "minutes", "durationValue": 1, "expiration": "1492-04-01T09:45:00"}})

    def ask(face=3, **change):
        entry = checks_runtime.stage_roll_check(dict(HARD_PULL, **change))["pending"]
        assert checks_runtime.settle_pending_rolls(str(face), [])["settled"]
        return entry, checks_state.load_checks_state()["results"][-1]

    return SimpleNamespace(cast=cast, ask=ask, sheet=lambda: json.loads(path.read_text()), start=sheet,
                           end=lambda number=1: write({"op": "remove", "effectId": "fx-%d" % number}))


@pytest.mark.parametrize("named, stat, counts", [
    ("abilityCheck.strength", "check:strength", True), ("abilityCheck.strength", "skill:athletics", True),
    ("abilityCheck.strength", "skill:stealth", False), ("abilityCheck.skill.athletics", "skill:athletics", True),
    ("abilityCheck.skill.athletics", "check:strength", False), ("abilityChecks", "check:strength", True),
    ("abilityChecks", "skill:stealth", True), ("abilityChecks", "save:wisdom", False)])
@pytest.mark.parametrize("name", ["Guidance", "Prayer of the Third Bell"])
def test_a_die_on_checks_is_asked_for_and_counted(mill, name, named, stat, counts):
    """Seat 44: Guidance on Strength checks, a Strength check, "Guidance applies", and no d4 anywhere."""
    mill.cast(name, {"stat": named, "die": "1d4"})
    entry, line = mill.ask(stat=stat)
    assert entry.get("dice", []) == ([{"name": name, "count": 1, "sides": 4}] if counts else [])
    assert ("(%s 1d4, the game rolled)" % name in line) is counts
    if stat == "check:strength" and counts:
        total = int(line.split(" = ")[1].split(" ")[0])
        assert 4 <= total <= 7 and line.startswith("Oda Strength check: the player rolled 3; 3 +0 +%d (" % (total - 3))


@pytest.fixture
def gate(mill, monkeypatch):
    """The mill, turn by turn: `begins` is the start of a turn (what is over ends, then the card is shown), `asks` the
    storyteller's check, `passes` the time of a reply, `answers` the player's line at the card."""
    import json
    from pathlib import Path
    from core.managers import checks_runtime, checks_state, effects_runtime, roll_prompt, status_manager

    monkeypatch.setattr(effects_runtime, "campaign_effects_migrated", lambda: True)
    monkeypatch.setattr(checks_runtime, "_TURN_FROM", None)
    monkeypatch.setattr(status_manager, "status_ready", lambda: None)
    shown = []
    monkeypatch.setattr(roll_prompt, "publish", shown.append)

    def tracker(**world):
        path = Path("party_tracker.json")
        now = json.loads(path.read_text())
        now["worldConditions"].update(world)
        path.write_text(json.dumps(now))

    def begins(rest=None):
        """What ended, and the card that the player sees."""
        note = effects_runtime.process_effect_lifecycle([], rest_kind=rest)
        del shown[:]
        checks_runtime.read_player_line(lambda _prompt: "", "")
        return (note or {}).get("content", ""), shown[0] if shown else None

    def answers(line="3"):
        assert checks_runtime.settle_pending_rolls(line, [])["settled"]
        return checks_state.load_checks_state()["results"][-1]

    mill.begins, mill.answers, mill.tracker = begins, answers, tracker
    mill.asks = lambda **change: checks_runtime.stage_roll_check(dict(HARD_PULL, **change))
    mill.passes = lambda time: tracker(time=time)
    mill.waiting = lambda: checks_state.pending_checks()
    mill.names = lambda: [effect["name"] for effect in mill.sheet()["temporaryEffects"]]
    begins()
    return mill


HELPS = [("Guidance", {"stat": "abilityCheck.strength", "die": "1d4"}, "Guidance 1d4"),
         ("Song of the Wheel", {"stat": "abilityCheck.strength", "value": 2}, "+2 Song of the Wheel")]


@pytest.mark.parametrize("first", ["time", "check"])
@pytest.mark.parametrize("name, modifier, said", HELPS)
def test_a_spell_cast_for_a_roll_lasts_until_the_roll(gate, name, modifier, said, first):
    """Pretag 1.2.57: the reply casts the spell for one minute, lets five pass and asks for the roll."""
    gate.cast(name, modifier)
    gate.cast("Smell of Flour", {"stat": "savingThrow.wisdom", "value": 1}, number=2)
    for step in ("time", "check") if first == "time" else ("check", "time"):
        gate.passes("09:49:00") if step == "time" else gate.asks()
    ended, card = gate.begins()
    assert "Smell of Flour" in ended and name not in ended and gate.names() == [name]  # the other one ends as ever
    assert bool(card.get("dice")) is ("die" in modifier) and card["faces"] == 1
    assert said in gate.answers()
    assert name in gate.begins()[0] and gate.names() == []


def test_a_question_before_the_roll_costs_nothing_but_time_does(gate):
    gate.cast(*HELPS[0][:2])
    gate.asks(), gate.passes("09:49:00")
    for _ in range(3):  # a question, and one more: no time passes in the game
        ended, card = gate.begins()
        assert ended == "" and [die["name"] for die in card["dice"]] == ["Guidance"]
        assert "already waiting" in gate.asks()["resolved"]
    gate.passes("09:50:00")
    ended, card = gate.begins()
    assert "Guidance" in ended and "dice" not in card
    assert "Guidance" not in gate.answers()


@pytest.mark.parametrize("instead", ["journey", "rest", "nothing"])
def test_a_journey_or_a_rest_instead_of_the_roll_ends_the_spell(gate, instead):
    gate.cast(*HELPS[0][:2])
    gate.asks(), gate.passes("09:49:00")
    assert gate.begins()[0] == ""
    if instead == "journey":  # also one that takes no time
        gate.tracker(currentLocationId="M02")
    ended = gate.begins(rest="short_rest" if instead == "rest" else None)[0]
    assert ("Guidance" in ended) is (instead != "nothing") and len(gate.waiting()) == 1


@pytest.mark.parametrize("moved", ["before", "after"])
def test_a_spell_does_not_outlast_the_journey_of_the_reply_that_asks(gate, moved):
    gate.cast(*HELPS[0][:2])
    if moved == "after":
        gate.asks()
    gate.tracker(currentLocationId="M02", time="12:49:00")
    if moved == "before":
        gate.asks()
    ended, card = gate.begins()
    assert "Guidance" in ended and "dice" not in card


def test_a_loaded_game_still_counts_the_spell(gate, monkeypatch):
    import json
    from pathlib import Path
    from core.managers import checks_runtime, checks_state

    gate.cast(*HELPS[0][:2])
    gate.asks(), gate.passes("09:49:00")
    gate.begins()
    saved = json.loads(Path(checks_state.CHECKS_STATE_PATH).read_text())
    checks_state.write_checks_state(json.loads(json.dumps(saved)))
    monkeypatch.setattr(checks_runtime, "_TURN_FROM", None)  # the program was started again
    ended, card = gate.begins()
    assert ended == "" and card["dice"] and "Guidance 1d4" in gate.answers()


def test_two_waiting_rolls_both_count_it_and_a_later_one_does_not(gate):
    gate.cast(*HELPS[0][:2])
    gate.asks(), gate.asks(stat="skill:athletics"), gate.passes("09:49:00")
    assert gate.begins()[0] == "" and "Guidance 1d4" in gate.answers()
    gate.asks(dc=15)  # asked for when the minute was long over
    assert gate.begins()[0] == "" and "Guidance 1d4" in gate.answers()
    ended, card = gate.begins()
    assert "Guidance" in ended and "dice" not in card and "Guidance" not in gate.answers()


def test_the_same_attempt_with_a_friends_help_keeps_the_spell(gate):
    gate.cast(*HELPS[0][:2])
    gate.asks(), gate.passes("09:49:00")
    gate.begins()
    gate.asks(mode="advantage")
    ended, card = gate.begins()
    assert ended == "" and (card["faces"], len(card["dice"])) == (2, 1) and "Guidance 1d4" in gate.answers("3 4")


def test_a_spell_that_does_not_help_this_roll_ends_with_its_time(gate):
    gate.cast(*HELPS[0][:2])
    gate.asks(stat="skill:stealth"), gate.passes("09:49:00")
    assert "Guidance" in gate.begins()[0]


WEARY = ("Millstone Weariness", {"stat": "abilityCheck.strength", "value": -2})


def in_order(gate, first):
    for step in ("time", "check") if first == "time" else ("check", "time"):
        gate.passes("09:49:00") if step == "time" else gate.asks()


@pytest.mark.parametrize("first", ["time", "check"])
def test_a_hindrance_that_the_player_waits_out_is_gone(gate, first):
    """"I wait until it wears off, then I lift the gate": the reply lets the time pass and asks for the roll."""
    gate.cast(*WEARY)
    in_order(gate, first)
    assert WEARY[0] in gate.begins()[0] and gate.names() == []
    line = gate.answers()
    assert WEARY[0] not in line and " 3 +0 = 3" in line


@pytest.mark.parametrize("first", ["time", "check"])
@pytest.mark.parametrize("name, modifier, said", HELPS)
def test_beside_a_hindrance_the_help_alone_stays(gate, name, modifier, said, first):
    """Also where the two outweigh each other: +2 and -2."""
    gate.cast(name, modifier)
    gate.cast(*WEARY, number=2)
    in_order(gate, first)
    ended = gate.begins()[0]
    assert WEARY[0] in ended and name not in ended and gate.names() == [name]
    line = gate.answers()
    assert said in line and WEARY[0] not in line


def test_two_of_a_kind_both_stay(gate):
    """A friend's song and the hero's own: neither makes the other needless."""
    gate.cast(*HELPS[0][:2])
    gate.cast("Bless", {"stat": "abilityCheck.strength", "die": "1d4"}, number=2)
    gate.asks(), gate.passes("09:49:00")
    assert gate.begins()[0] == "" and gate.names() == ["Guidance", "Bless"]


@pytest.mark.parametrize("hinders, stays", [(-4, True), (-5, False), (-6, False)])
def test_an_effect_that_helps_and_hinders_stays_only_where_it_helps_more(gate, hinders, stays):
    """2d4 bring 5 on average. (Of two flat numbers in one effect the engine counts one.)"""
    gate.cast("Miller's Bargain", {"stat": "abilityCheck.strength", "die": "2d4"},
              {"stat": "abilityCheck.strength", "value": hinders})
    gate.asks(), gate.passes("09:49:00")
    ended = gate.begins()[0]
    assert ("Miller's Bargain" in ended) is not stays and (gate.names() != []) is stays


@pytest.mark.parametrize("before, after, counts", [
    (("normal", 0), ("advantage", 0), True), (("disadvantage", 0), ("normal", 0), True),
    (("normal", 0), ("disadvantage", 0), False), (("fail", 0), ("normal", 0), True), (("fail", 0), ("fail", 9), False),
    (("normal", 0), ("disadvantage", 2), False), (("normal", 0), ("disadvantage", 4), True)])
def test_a_roll_mode_is_weighed_too(gate, monkeypatch, before, after, counts):
    from core.managers import checks_runtime
    from core.nql.checks import RollMode

    gate.cast(*HELPS[0][:2])
    monkeypatch.setattr(checks_runtime.checks, "net_mode", lambda sheet, *_: RollMode(
        *[(before, after)[bool(sheet["temporaryEffects"])][0], []], modifier=(before, after)[bool(sheet["temporaryEffects"])][1]))
    effect = gate.sheet()["temporaryEffects"][0]
    kept = checks_runtime._counting_on(gate.sheet(), {"stat": "check:strength"}, effect["expiresTick"] - 1, effect["expiresTick"])
    assert (kept == [effect]) is counts


@pytest.mark.parametrize("lasting", [True, False])
def test_an_advantage_that_another_effect_gives_anyway_ends_with_its_time(gate, monkeypatch, lasting):
    from core.managers import checks_runtime
    from core.nql.checks import RollMode

    gate.cast(*HELPS[0][:2])
    gate.cast(*HELPS[1][:2], number=2)
    monkeypatch.setattr(checks_runtime.checks, "net_mode", lambda sheet, *_: RollMode(
        "advantage" if sheet["temporaryEffects"] else "normal", []))
    sheet = gate.sheet()
    ends, other = sheet["temporaryEffects"]
    now = ends["expiresTick"]
    other["expiresTick"] = now + 600 * lasting
    kept = checks_runtime._counting_on(sheet, {"stat": "check:strength"}, now - 1, now)
    assert kept == ([] if lasting else [ends, other])


def test_a_level_gained_while_the_roll_waits_keeps_the_spell(gate):
    """What a level-up writes on the sheet, a higher Strength with it, between the question and the roll."""
    import json
    from pathlib import Path
    from core.nql import stats

    gate.cast(*HELPS[0][:2])
    gate.asks(), gate.passes("09:49:00")
    gate.begins()
    grown = dict(gate.sheet(), level=4, levelUpsPending=0, maxHitPoints=24, hitPoints=24)
    grown["abilities"] = dict(grown["abilities"], strength=12)
    assert stats.refresh(grown) is None
    Path("characters/oda.json").write_text(json.dumps(grown))
    ended, card = gate.begins()
    assert ended == "" and [die["name"] for die in card["dice"]] == ["Guidance"]
    line = gate.answers()
    assert " 3 +1 +" in line and "Guidance 1d4" in line and "Guidance" in gate.begins()[0]


@pytest.mark.parametrize("begins", [True, False])
def test_the_card_asks_for_the_dice_that_are_scored(gate, begins):
    """A condition that begins or ends while the roll waits: typed dice were refused, and the check was gone."""
    import json
    from pathlib import Path

    def poisoned(on):
        Path("characters/oda.json").write_text(json.dumps(dict(gate.sheet(), condition_affected=["poisoned"] if on else [])))

    poisoned(not begins)
    gate.asks()
    before = gate.begins()[1]["faces"]
    poisoned(begins)
    card = gate.begins()[1]
    assert (before, card["faces"], card["netMode"]) == ((1, 2, "disadvantage") if begins else (2, 1, "normal"))
    assert card["sources"] == (["poisoned"] if begins else [])
    assert "not resolved" not in gate.answers("3 4" if begins else "3")


@pytest.mark.parametrize("order", ["asks, rests", "rests, asks"])
def test_a_rest_in_the_reply_that_asks_ends_the_spell(gate, order):
    """The rest is taken before its hour is on the clock."""
    from core.managers import effects_runtime

    gate.cast(*HELPS[0][:2])
    for step in order.split(", "):
        gate.asks() if step == "asks" else effects_runtime.process_effect_lifecycle([], rest_kind="short_rest")
    gate.passes("10:44:00")
    ended, card = gate.begins()
    assert "Guidance" in ended and "dice" not in card


@pytest.mark.parametrize("asked", ["first", "after a plain roll", "a turn after a plain roll"])
def test_a_trap_counts_the_spell_too(gate, monkeypatch, asked):
    """A check with damage behind it keeps its own copy of the roll: both must go on together."""
    from core.managers import check_damage, checks_runtime, checks_state

    monkeypatch.setattr(check_damage, "_hazard", lambda _parameters, _place: {
        "id": "wheel", "failureDamage": {"count": 1, "sides": 4, "damageType": "bludgeoning"}})
    gate.cast(*HELPS[0][:2])
    if asked != "first":
        gate.asks()
    if asked.startswith("a turn"):
        gate.passes("09:49:00"), gate.begins()
    assert "pending" in checks_runtime.stage_roll_check(dict(HARD_PULL, mode="advantage", hazardId="wheel"), check_id="d1")
    gate.passes("09:49:00")
    ended, card = gate.begins()
    kept, waiting = checks_state.load_checks_state()["damageChecks"]["d1"], gate.waiting()
    assert ended == "" and [die["name"] for die in card["dice"]] == ["Guidance"]
    assert waiting == [kept["entry"]] and kept["entry"]["waitsAt"]
    assert "Guidance 1d4" in gate.answers("15 4") and "Guidance" in gate.begins()[0]


def test_a_spell_cast_while_the_roll_waits_stands_on_the_card(gate):
    gate.asks()
    assert "dice" not in gate.begins()[1]
    gate.cast(*HELPS[0][:2])
    assert [die["name"] for die in gate.begins()[1]["dice"]] == ["Guidance"] and "Guidance 1d4" in gate.answers()


@pytest.mark.parametrize("named, stat, said, total", [
    ("abilityCheck.skill.stealth", "skill:stealth", "3 +3 +10 Hush of Reeds", 16),
    ("abilityCheck.dexterity", "skill:stealth", "3 +3 +10 Hush of Reeds", 16),
    ("abilityCheck.dexterity", "check:dexterity", "3 +1 +10 Hush of Reeds", 14),
    ("abilityChecks", "skill:athletics", "3 +2 +10 Hush of Reeds", 15),
    ("abilityCheck.skill.stealth", "check:dexterity", "3 +1", 4)])
def test_a_number_on_checks_counts_once_and_never_stays_on_the_sheet(mill, named, stat, said, total):
    before = mill.sheet()
    assert before["skills"] == {"Stealth": 3, "Athletics": 2, "Perception": 2} and before["initiative"] == 1
    mill.cast("Hush of Reeds", {"stat": named, "value": 10})
    from core.nql import stats

    def own(sheet):
        return [sheet[key] for key in ("skills", "initiative", "senses", "expertise", "savingThrowBonuses")]

    during = mill.sheet()
    assert during["temporaryEffects"][0]["engineOwned"] is True and own(during) == own(before)
    assert stats.refresh(during) is None and own(during) == own(before)  # a later write by the engine
    for _ in range(2):
        assert "; %s = %d vs DC 12" % (said, total) in mill.ask(stat=stat)[1]
    mill.end()
    assert own(mill.sheet()) == own(before) and mill.sheet()["temporaryEffects"] == []
    assert "Hush" not in mill.ask(stat=stat)[1]


def test_one_effect_helps_one_roll_once(mill):
    mill.cast("Miller's Blessing", *({"stat": stat, "value": 2} for stat in (
        "abilityCheck.strength", "abilityCheck.skill.athletics", "abilityChecks")))
    assert "; 3 +2 +2 Miller's Blessing = 7 vs" in mill.ask(stat="skill:athletics")[1]
    mill.cast("Heavy Air", {"stat": "abilityCheck.strength", "value": -1}, number=2)
    assert "; 3 +0 -1 Heavy Air +2 Miller's Blessing = 4 vs" in mill.ask()[1]
    mill.cast("Miller's Blessing", {"stat": "abilityCheck.strength", "value": 3},
              {"stat": "abilityCheck.skill.athletics", "value": 1}, number=3)
    assert "; 3 +2 -1 Heavy Air +3 Miller's Blessing = 7 vs" in mill.ask(stat="skill:athletics")[1]


@pytest.mark.parametrize("wide, narrow, single, other", [
    ("abilityChecks", "abilityCheck.strength", "check:strength", "skill:stealth"),
    ("abilityChecks", "abilityCheck.skill.athletics", "skill:athletics", "check:strength"),
    ("abilityChecks", "initiative", "initiative", "check:dexterity"),
    ("savingThrows", "savingThrow.wisdom", "save:wisdom", "save:strength")])
def test_a_larger_help_on_one_roll_replaces_the_help_on_every_roll(mill, wide, narrow, single, other):
    """nql-557: +2 on every check and +3 on Strength checks gave +5, and of 1d4 and 1d6 only the 1d4 was rolled."""
    from core.nql import checks

    def scored(stat):
        return checks.resolve(mill.sheet(), stat, dc=12, faces=[3])

    own = {stat: scored(stat).total for stat in (single, other)}
    mill.cast("Mill Song", {"stat": wide, "die": "1d4"}, {"stat": narrow, "die": "1d6"})
    for stat, sides in ((single, 6), (other, 4)):
        # Two sizes of die over every check need more rows than one effect may have: the die on all of them stays.
        assert [die["sides"] for die in scored(stat).added] == [sides if wide == "savingThrows" else 4]
        assert scored(stat).uncounted == []
    if wide == "savingThrows":
        return  # a flat number on saves is counted as before
    mill.cast("Mill Song", {"stat": wide, "value": 2}, {"stat": narrow, "value": 3}, number=2)
    for stat, amount in ((single, 3), (other, 2)):
        result = scored(stat)
        assert (result.total - own[stat], result.uncounted) == (amount, [])
        assert result.numbers == [{"name": "Mill Song", "amount": amount}]
    assert mill.sheet()["skills"] == {"Stealth": 3, "Athletics": 2, "Perception": 2} and mill.sheet()["initiative"] == 1


@pytest.mark.parametrize("modifiers, stat, amount, lost", [
    ([{"stat": "abilityCheck." + a, "value": 1} for a in ABILITIES], "skill:athletics", 1, []),
    ([{"stat": "abilityCheck." + a, "value": 1} for a in ABILITIES[:5]], "check:charisma", 0, []),
    ([{"stat": "abilityCheck." + a, "value": 1} for a in ABILITIES[:5]], "check:strength", 1, []),
    ([{"stat": "abilityCheck." + a, "value": n} for n, a in enumerate(ABILITIES, 1)], "check:strength", 0, ["Mill Song"]),
    ([{"stat": "abilityCheck." + a, "die": "1d4"} for a in ABILITIES], "skill:athletics", None, []),
    ([{"stat": "abilityCheck." + a, "die": "1d4"} for a in ABILITIES[:5]], "check:strength", 0, ["Mill Song"])])
def test_a_help_on_many_abilities_never_costs_the_hero_every_check(mill, modifiers, stat, amount, lost):
    """The engine takes 16 modifiers of one effect and refuses the whole world of one with more."""
    from core.nql import checks

    alone = checks.resolve(mill.sheet(), stat, dc=12, faces=[3])
    mill.cast("Mill Song", *modifiers)
    scored = checks.resolve(mill.sheet(), stat, dc=12, faces=[3])
    assert scored.ok and scored.uncounted == lost and bool(scored.added) is (amount is None)
    assert 1 <= scored.total - alone.total <= 4 if amount is None else scored.total - alone.total == amount


def test_a_number_that_does_not_fit_beside_a_die_is_named_as_not_counted(mill):
    from core.nql import checks

    mill.cast("Mill Song", {"stat": "abilityChecks", "die": "1d4"},
              *({"stat": "abilityCheck." + a, "value": n} for n, a in enumerate(ABILITIES, 1)))
    scored = checks.resolve(mill.sheet(), "check:strength", dc=12, faces=[3])
    assert [die["sides"] for die in scored.added] == [4] and scored.numbers == [] and scored.uncounted == ["Mill Song"]


def test_one_spell_cast_twice_helps_once_and_a_help_on_every_check_is_no_loss(mill):
    """Two effects of one name do not combine (D-889b-neq-1), and the second is not called lost where the first helps."""
    from copy import deepcopy
    from core.nql import checks

    mill.cast("Miller's Blessing", {"stat": "abilityChecks", "value": 2}, {"stat": "abilityCheck.strength", "value": 1})
    sheet = mill.sheet()
    second = dict(deepcopy(sheet["temporaryEffects"][0]), effectId="fx-2", source="Bram")
    second["modifiers"].append({"stat": "savingThrow.wisdom", "die": "1d4"})
    sheet["temporaryEffects"].append(second)
    scored = checks.resolve(sheet, "check:strength", dc=12, faces=[3])
    assert (scored.total, scored.numbers, scored.uncounted) == (5, [{"name": "Miller's Blessing", "amount": 2}], [])
    assert checks.resolve(sheet, "save:wisdom", dc=12, faces=[3]).uncounted == ["Miller's Blessing"]


@pytest.mark.parametrize("change", [{"engineOwned": False}, {"authoredBy": "legacy"}, {"effectId": "a:b"}])
def test_a_help_the_engine_does_not_hold_is_named_as_not_counted(mill, change):
    from core.nql import checks

    mill.cast("Guidance", {"stat": "abilityCheck.strength", "die": "1d4"})
    sheet = mill.sheet()
    assert checks.net_mode(sheet, "check:strength").uncounted == []
    sheet["temporaryEffects"][0].update(change)
    net, scored = checks.net_mode(sheet, "check:strength"), checks.resolve(sheet, "check:strength", dc=12, faces=[3])
    assert net.uncounted == scored.uncounted == ["Guidance"] and net.dice == scored.added == []
    assert checks.describe(scored) == "Oda Strength check: the player rolled 3; 3 +0 = 3 vs DC 12: fails by 9"
    assert checks.resolve(sheet, "skill:stealth", dc=12, faces=[3]).uncounted == []


@pytest.mark.parametrize("modifier, least, most", [
    ({"stat": "initiative", "value": 5}, 5, 5), ({"stat": "initiative", "die": "1d4"}, 1, 4),
    ({"stat": "abilityCheck.dexterity", "value": 3}, 3, 3), ({"stat": "abilityChecks", "value": 2}, 2, 2),
    ({"stat": "abilityCheck.strength", "value": 5}, 0, 0)])
def test_a_help_on_initiative_counts_when_a_fight_starts(mill, monkeypatch, modifier, least, most):
    from core.generators.combat_builder import _roll_initiative
    from core.nql import checks

    monkeypatch.setattr(checks, "fresh_seed", lambda: (7, 11))  # the same d20 with and without the help
    alone = _roll_initiative(mill.sheet(), True)
    mill.cast("Quick Bell", modifier)
    assert least <= _roll_initiative(mill.sheet(), True) - alone <= most


def test_the_record_and_the_engine_share_one_table():
    from core.effects.model import engine_stats, normalize_modifier
    from core.nql import checks, srd_stats

    named = (["abilityChecks", "savingThrows", "initiative"] + ["abilityCheck." + a for a in ABILITIES]
             + ["savingThrow." + a for a in ABILITIES] + ["abilityCheck.skill." + s for s in srd_stats.SKILLS])
    reached = set()
    for stat in named:
        assert normalize_modifier({"stat": stat, "die": "1d4"}) == {"stat": stat, "die": "1d4"}
        assert set(engine_stats(stat)) <= set(checks.STATS) | {"bonus:checks", "bonus:saves"} and engine_stats(stat)
        reached.update(engine_stats(stat))
    assert reached == set(checks.STATS) | {"bonus:checks", "bonus:saves"}
    for stat in ("armorClass", "speed", "damageRolls", "spellSaveDC", "abilities.strength", "luck", None):
        assert engine_stats(stat) == ()


def test_the_reviewer_reads_the_die_of_an_effect():
    from core.validation.compact_evidence import modifier_amount

    assert [modifier_amount(m) for m in ({"stat": "abilityCheck.strength", "die": "1d4"}, {"stat": "speed", "value": 10},
                                         {"stat": "armorClass", "atLeast": 17})] == ["1d4", "+10", "at least 17"]


def test_an_update_holds_back_the_waiting_provider_child_while_pip_runs(monkeypatch):
    """Windows replaces no library that a waiting child has open; a failed update lets children start again."""
    from types import SimpleNamespace
    from utils.capture import waiting_child
    from web import web_interface as web

    started, seen = [], []

    def start(packages):
        ended = []
        process = SimpleNamespace(poll=lambda: 0 if ended else None, kill=lambda: ended.append(1),
                                  wait=lambda timeout: 0, stdin=None, stdout=None)
        started.append(process)
        return process, SimpleNamespace(finished=False, ready=True, is_alive=lambda: False)

    def run(command, **_kwargs):
        if "pip" in command:
            # A call that is still running asks for the next child just now.
            waiting_child.prepare("openai", start)
            seen.append(("pip", len(started), [process.poll() for process in started]))
            return SimpleNamespace(returncode=1, stdout="", stderr="stopped here")
        seen.append(("git", len(started), [process.poll() for process in started]))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(waiting_child, "_waiting", None)
    monkeypatch.setattr(waiting_child, "free_mb", lambda: waiting_child.START_FREE_MB)
    monkeypatch.setattr("subprocess.run", run)
    monkeypatch.setattr(web, "request", SimpleNamespace(sid="requester"))
    monkeypatch.setattr(web, "emit", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(web, "desktop_mode", lambda: False)
    monkeypatch.setattr(web, "_remember_ui_operation", lambda *_args, **_kwargs: None)
    try:
        waiting_child.prepare("openai", start)
        web.handle_trigger_update()
        assert seen == [("git", 1, [None]), ("pip", 1, [0])]
        waiting_child.prepare("openai", start)
        assert len(started) == 2, "No child was started after the failed update"
    finally:
        waiting_child.release()
        waiting_child.drop()


@pytest.mark.parametrize("group_game", ["The_Thornwood_Watch"], indirect=True)
def test_companion_spell_draw_replays_from_a_save_without_moving_shared_dice(group_game, tmp_path):
    import json
    from core.combat import resolver
    from core.combat.rolls import ensure_agentic_roll_reserve
    from core.managers.combat_orchestrator import _fresh_rolls
    from updates.save_game_manager import SaveGameManager

    encounter = {"encounterId": "E", "combatState": {"pipelineMode": "agentic"}, "creatures": [
        dict(name="Oda", combatantId="a", type="npc", faction="party", status="alive", currentHitPoints=10),
        dict(name="Hound", combatantId="b", type="enemy", faction="hostile", status="alive", currentHitPoints=20)]}
    sheets = {"Oda": {"name": "Oda", "level": 5, "spellcasting": {
        "spellSaveDC": 13, "spells": {"level1": ["Inflict Wounds"]},
        "spellSlots": {"level1": {"current": 2, "max": 2}}}}}
    cast = dict(actorId="a", action="cast", ability="Inflict Wounds",
                resources=[dict(owner="Oda", kind="spellSlot", name="level1", delta=-1)],
                targets=[dict(combatantId="b", hpDelta=-5)])
    encounter["preroll_cache"] = {"consumed": {"generic": {"d8": 2}}}
    ensure_agentic_roll_reserve(encounter, ["a"])
    fight = tmp_path / "modules" / "encounters" / "encounter_E.json"
    fight.parent.mkdir(exist_ok=True)
    fight.write_text(json.dumps(encounter))
    party = tmp_path / "party_tracker.json"
    tracker = json.loads(party.read_text())
    tracker["worldConditions"]["activeCombatEncounter"] = "E"
    party.write_text(json.dumps(tracker))

    def draw():
        local = json.loads(fight.read_text())
        source = _fresh_rolls(local)
        result = resolver.resolve_adjudicated(local, sheets, cast, source, "test")
        assert not result["violations"] and len(result["event"]["rolls"]) == 3
        consumed = local["preroll_cache"]["consumed"] = source.consumption()
        assert consumed["generic"]["d8"] == 2
        fight.write_text(json.dumps(local))
        return result["event"]["rolls"], result["creatureDeltas"], consumed["companionSpells"]

    assert draw()[2] == 1
    manager = SaveGameManager()
    assert manager.create_save_game("Fight.")[0]
    second = draw()
    assert second[2] == 2
    assert manager.restore_save_game(manager.list_save_games()[0]["save_folder"])[0]
    assert draw() == second


@pytest.fixture
def door_pair(gate):
    import json
    from pathlib import Path
    from core.managers import check_doors
    from utils import completed_scenes

    module = "The_Silent_Mill"
    folder = Path("modules") / module
    (folder / "areas").mkdir()
    master = folder / "areas/SM001_BU.json"
    declaration = folder / "module_declaration.json"
    door = dict(type="heavy", locked=True, trapped=False, breakDC=12, lockDC=15, keyname="")
    rooms = [
        dict(locationId="M01", connectivity=["M02"], doors=[
            dict(door, name="A"), dict(door, name="B", type="hidden", trapped=True)]),
        dict(locationId="M02", connectivity=["M01"], doors=[dict(door, name="C")])]
    master.write_text(json.dumps(dict(areaId="SM001", locations=rooms)))
    methods = [dict(id="force", stat="check:strength"), dict(id="pick", stat="skill:investigation")]
    faces = [dict(locationId=start, doorIndex=0, to=end, methods=methods)
             for start, end in (("M01", "M02"), ("M02", "M01"))]
    pair = dict(id="crossing", faces=faces)

    def install(*pairs):
        declaration.write_text(json.dumps(dict(format="neq-module-declaration", version=1, doorPairs=pairs)))

    install(pair)
    gate.pair, gate.install, gate.rooms, gate.module, gate.master = pair, install, rooms, module, master
    gate.force = dict(doorId="crossing", methodId="force")
    gate.pick = dict(doorId="crossing", methodId="pick", stat="skill:investigation", dc=15)
    gate.view = lambda: [d["locked"] for room in rooms for d in completed_scenes.project(module, room)["doors"]]
    gate.cross = lambda: check_doors.roads(module)
    assert gate.cross() == {("M01", "M02"): False, ("M02", "M01"): False}
    return gate


def test_door_pair_one_write_two_faces_no_unrelated_deed(door_pair, monkeypatch):
    from core.managers import check_doors, checks_runtime, checks_state
    from utils import quest_leads, quest_parts

    g = door_pair
    nodes = {r["locationId"]: dict(location_data=r, internal_connections=r["connectivity"],
                                   area_connectivity_ids=[]) for r in g.rooms}
    graph = dict(nodes=nodes, edges={k: n["internal_connections"] for k, n in nodes.items()})

    def ways():
        view = check_doors.passage_snapshot(g.module, graph)
        return quest_leads._roads(g.module, view, set(nodes), {})

    assert not ways()
    assert "pending" in g.asks(**g.force)
    assert "door" not in checks_runtime.public_check(g.waiting()[0])
    assert "pending" in g.asks(reason="lift a beam")
    assert len(g.waiting()) == 2
    writes, save = [], checks_state.safe_write_json

    def fail_once(path, state):
        writes.append(next(iter(state["doorChecks"].values()))["total"])
        return len(writes) > 1 and save(path, state)

    with monkeypatch.context() as patch:
        patch.setattr(checks_state, "safe_write_json", fail_once)
        assert checks_runtime.settle_pending_rolls("20", [])["settled"]
    assert writes == [20, 20] and len(g.waiting()) == 1
    assert len(checks_state.load_checks_state()["results"]) == 1
    assert g.view() == [False, True, False] and all(g.cross().values())
    # The lead uses its own map and walking history, never a door override.
    assert ways() == quest_leads._roads(g.module, graph, set(nodes), {})
    row = dict(locationId="M01", stat="check:strength", dc=12, missedToo=True)
    assert not quest_parts.Seen(g.module, ()).scored(row)
    g.answers("17")
    assert len(quest_parts.Seen(g.module, ()).scored(row)) == 1
    checks_state.consume_results("after")
    assert g.view() == [False, True, False]
    assert "error" in g.asks(**g.force)


def test_door_pair_save_and_load_before_and_after(door_pair):
    from updates.save_game_manager import SaveGameManager
    from core.managers import checks_state

    g, saves = door_pair, SaveGameManager()
    g.tracker(currentLocationId="M02")
    assert "pending" in g.asks(**g.pick)
    ok, said = saves.create_save_game("A lock")
    assert ok, said
    pending = saves.list_save_games()[0]["save_folder"]
    g.answers("1")
    assert not any(g.cross().values())
    assert saves.restore_save_game(pending)[0]
    g.answers("20")
    assert g.view() == [False, True, False]
    assert saves.create_save_game("Past the lock", save_folder="save_20260601_133715")[0]
    opened = next(s["save_folder"] for s in saves.list_save_games() if s["save_folder"] != pending)
    assert saves.restore_save_game(pending)[0]
    assert g.waiting() and not any(g.cross().values())
    assert saves.restore_save_game(opened)[0]
    assert not g.waiting() and all(g.cross().values())
    assert len(checks_state.load_checks_state()["doorChecks"]) == 1


@pytest.mark.parametrize("wrong", [dict(dc=11), dict(stat="skill:athletics"),
                                   dict(methodId="pick"), dict(hazardId="other"), dict(characterName="Nobody")])
def test_door_pair_must_match_the_local_method(door_pair, wrong):
    g = door_pair
    assert "error" in g.asks(**dict(g.force, **wrong))
    assert not g.waiting() and not any(g.cross().values())


@pytest.mark.parametrize("layout", ["local_and_remote", "remote_only", "none"])
def test_door_pair_only_an_offered_local_method_binds(door_pair, layout):
    import json
    from itertools import product
    from core.managers import checks_runtime, checks_state

    g = door_pair
    remote = dict(id="far", faces=[dict(face, locationId=start, to=end)
                  for face, (start, end) in zip(g.pair["faces"], [("M03", "M04"), ("M04", "M03")])])
    extra = [dict(locationId=start, connectivity=[end], doors=[g.rooms[0]["doors"][0]])
             for start, end in [("M03", "M04"), ("M04", "M03")]]
    g.master.write_text(json.dumps(dict(locations=g.rooms + extra)))
    pairs = {"local_and_remote": [g.pair, remote], "remote_only": [remote], "none": []}[layout]
    g.install(*pairs)
    assert len(g.cross()) == len(pairs) * 2

    def attempt(fields, bound):
        checks_state.write_checks_state(checks_state._empty())
        assert g.asks(**fields)["pending"]
        entry, = g.waiting()
        assert ("door" in entry) == bound
        prompt = checks_runtime._roll_prompt_line(entry)
        card = checks_runtime.public_check(entry)
        result = g.answers("20")
        state = checks_state.load_checks_state()
        assert bool(state.get("doorChecks")) == bound
        assert bool(state.get("placeWon")) != bound
        return prompt, card, result, state

    ordinary = attempt({}, False)
    missing = object()
    keys = [missing, None, [], "", "unknown", "far", "crossing"]
    methods = [missing, None, {}, "", "unknown", "force"]
    for key, method in product(keys, methods):
        fields = {k: v for k, v in (("doorId", key), ("methodId", method)) if v is not missing}
        bound = layout == "local_and_remote" and fields == g.force
        actual = attempt(fields, bound)
        assert actual[:3] == ordinary[:3], fields
        if not bound:
            assert actual == ordinary, fields


@pytest.mark.parametrize("stale", ["moved", "relocked", "old", "other_dc"])
def test_door_pair_rechecks_the_attempt(door_pair, stale):
    import json
    g = door_pair
    assert "pending" in g.asks(**g.force)
    if stale == "moved":
        g.tracker(currentLocationId="M02")
    elif stale == "relocked":
        g.install(dict(g.pair, generation=2))
    elif stale == "old":
        g.install()
    else:
        g.rooms[0]["doors"][0]["breakDC"] = 13
        g.master.write_text(json.dumps(dict(locations=g.rooms)))
    from core.managers import checks_runtime, checks_state
    outcome = checks_runtime.settle_pending_rolls("20", [])
    assert outcome["settled"] and not g.waiting()
    state = checks_state.load_checks_state()
    assert len(state["results"]) == 1 and not state.get("doorChecks")
    assert bool(state.get("placeWon")) == (stale == "old")
    assert not any(g.cross().values())
    assert g.view() == [True, True, True]


def test_door_pair_companion_opens_once_and_departure_cannot_move_the_lock(door_pair, monkeypatch):
    import json
    from pathlib import Path
    from core.ai import adv_summary
    from core.managers import checks_runtime, checks_state
    from core.nql import checks

    g = door_pair
    tracker = Path("party_tracker.json")
    party = dict(json.loads(tracker.read_text()), partyNPCs=[dict(name="Pip", occupantId="p1")])
    tracker.write_text(json.dumps(party))
    Path("characters/pip.json").write_text(json.dumps(dict(g.sheet(), name="Pip")))
    resolve, draws = checks.resolve, []

    def draw(*args, **kwargs):
        draws.append(1)
        return resolve(*args, **dict(kwargs, faces=[17]))

    monkeypatch.setattr(checks, "resolve", draw)
    params = dict(HARD_PULL, characterName="Pip", **g.force)
    assert "resolved" in checks_runtime.stage_roll_check(params, check_id="turn:a")
    assert checks_runtime.stage_roll_check(params, check_id="turn:a") == {}
    assert draws == [1] and g.view() == [False, True, False]
    assert checks_state.load_checks_state()["doorChecks"]["turn:a"]["actor"]["occupantId"] == "p1"
    monkeypatch.setattr(adv_summary, "generate_adventure_summary", lambda *a, **kw: "They left.")
    monkeypatch.setattr(adv_summary, "read_departure_area",
                        lambda *a: (adv_summary.OK, json.loads(g.master.read_text()), ""))
    monkeypatch.setattr(adv_summary, "update_location_json", lambda _, room, area: dict(room, doors=[]))
    monkeypatch.setattr(adv_summary, "build_journal_update", lambda *a: {"entries": [{}]})
    after = adv_summary.prepare_departure_summary([], party, "Mill Race", "SM001", "M01")
    first, second = after["area_after"]["locations"][0]["doors"]
    assert first == dict(g.rooms[0]["doors"][0], locked=False)
    assert second == g.rooms[0]["doors"][1]
    g.install(dict(g.pair, generation=2))
    assert g.view() == [False, True, False]
    g.master.with_name("SM001.json").write_bytes(g.master.read_bytes())
    assert g.view() == [True, True, True]


@pytest.mark.parametrize("bad", ["hatch", "one_way", "two_pairs", "no_dc", "no_pair", "invalid_method"])
def test_door_pair_absent_or_uncertain_keeps_ordinary_checks(door_pair, bad):
    import json
    from core.managers import checks_state
    g = door_pair
    if bad == "hatch":
        g.pair["faces"][0]["doorIndex"] = 1
    if bad == "one_way":
        g.rooms[1]["connectivity"] = []
    if bad == "no_dc":
        g.rooms[1]["doors"][0]["breakDC"] = 0
    if bad == "invalid_method":
        g.pair["faces"][0]["methods"][1]["stat"] = "save:dexterity"
    g.master.write_text(json.dumps(dict(locations=g.rooms)))
    g.install(*([] if bad == "no_pair" else [g.pair, g.pair] if bad == "two_pairs" else [g.pair]))
    assert not g.cross()
    assert "door" not in g.asks(**g.force)["pending"]
    g.answers("19")
    assert "doorChecks" not in checks_state.load_checks_state()
    assert g.view() == [True, True, True]


def test_door_pair_action_and_travel_use_one_crossing(door_pair, monkeypatch):
    import json
    from pathlib import Path
    from core.ai import action_handler, conversation_utils
    from core.nql import travel
    from utils import path_encounter_analyzer, quest_leads

    g = door_pair
    tracker = json.loads(Path("party_tracker.json").read_text())
    tracker["worldConditions"]["currentArea"] = "Mill"
    nodes = {r["locationId"]: dict(location_data=r, location_name=r["locationId"],
                                   area_name="Mill", area_id="SM001") for r in g.rooms}
    graph = dict(module_name=g.module, snapshot_hash="graph", nodes=nodes,
                 edges={k: n["location_data"]["connectivity"] for k, n in nodes.items()})
    monkeypatch.setattr(path_encounter_analyzer, "build_active_module_snapshot", lambda *a, **kw: graph)
    monkeypatch.setattr(path_encounter_analyzer, "analyze_path_for_encounters", lambda *a, **kw: {})
    monkeypatch.setattr(travel, "engine_route", lambda *a, **kw: dict(verdict="approved", minutes=5))
    monkeypatch.setattr(conversation_utils, "current_location_data", lambda *a, **kw: g.rooms[0])

    def trip():
        return action_handler.pre_validate_transition(
            {"newLocation": "M02"}, tracker, [], None, None, engine_only=True, return_plan=True)

    g.install()
    original = trip()
    assert original.approved and original.plan.path == ("M01", "M02")
    g.install(g.pair)
    assert trip().plan.path == original.plan.path
    assert action_handler.verify_approved_transition_plan(
        original.plan, party_tracker_data=tracker, destination_location_id="M02", location_graph=None)[0]
    assert action_handler.process_action(dict(action="rollCheck", parameters=dict(HARD_PULL, **g.force)),
                                         tracker, g.rooms[0], [])["status"] == "continue"
    assert trip().plan.path == original.plan.path
    g.answers("19")
    plan = trip().plan
    assert plan and plan.path == ("M01", "M02")
    message = conversation_utils._location_context_message(tracker, "SM001", "M01")
    assert [d["locked"] for d in json.loads(message["content"].split("\n", 1)[1])["doors"]] == [False, True]
    from core.managers.check_doors import passage_snapshot
    view = passage_snapshot(g.module, graph)
    assert view is graph
    assert quest_leads._secret(nodes, None, (), "M01", "M02", view)
    assert quest_leads._secret(nodes, None, (), "M01", "M02")

    def commit():
        return action_handler.verify_approved_transition_plan(
            plan, party_tracker_data=tracker, destination_location_id="M02", location_graph=None)[0]

    assert commit()
    from core.managers import check_doors

    def unreadable(path):
        raise PermissionError

    with monkeypatch.context() as patch:
        patch.setattr(check_doors, "_read", unreadable)
        assert trip().approved and commit()
    assert commit()
    g.install(dict(g.pair, generation=2))
    assert commit()
    assert all(g.cross().values())


@pytest.mark.parametrize("case", [
    "never", "roll_near", "roll_far", "key_held", "key_near", "key_far",
    "prior_near", "prior_far", "prior_both", "history_only", "bad_pair", "bad_face",
])
def test_door_pair_preserves_walkable_routes(door_pair, case):
    import json
    from pathlib import Path
    from core.managers import check_doors, checks_state
    from updates.save_game_manager import SaveGameManager
    from utils import quest_leads

    g = door_pair
    live = g.master.with_name("SM001.json")
    if case.startswith("key_"):
        for room in g.rooms:
            room["doors"][0]["keyname"] = "Wheel key"
        g.master.write_text(json.dumps(dict(areaId="SM001", locations=g.rooms)))
        equipment = [dict(item_name="Wheel key", catalog_id="gear:wheel_key", quantity=1)]
        Path("characters/oda.json").write_text(json.dumps(dict(g.sheet(), equipment=equipment)))
    if case in ("key_near", "prior_near", "prior_both"):
        g.rooms[0]["doors"][0]["locked"] = False
    if case in ("key_far", "prior_far", "prior_both"):
        g.rooms[1]["doors"][0]["locked"] = False
    if case == "bad_face":
        g.rooms[1]["doors"][0]["lockDC"] += 1
    if case == "bad_pair":
        del g.pair["faces"][1]["methods"]
    live.write_text(json.dumps(dict(areaId="SM001", locations=g.rooms)))
    if case.startswith("prior_") or case == "history_only":
        g.install()
        if case == "history_only":
            Path("conversation_history.json").write_text(json.dumps([dict(role="assistant", content="It opens.")]))
        saves = SaveGameManager()
        assert saves.create_save_game("Before the declaration")[0]
        g.install(g.pair)
        live.write_bytes(g.master.read_bytes())
        assert saves.restore_save_game(saves.list_save_games()[0]["save_folder"])[0]
        assert check_doors.pairs(g.module)
    if case.startswith("roll_"):
        if case == "roll_far":
            g.tracker(currentLocationId="M02")
        assert g.asks(**g.force)["pending"]
        g.answers("20")
    opened = case.startswith(("prior_", "roll_")) or case in ("key_near", "key_far")
    check_doors.remember_openings()
    rooms = json.loads(live.read_bytes())["locations"]
    assert [s["locked"] for r in rooms for s in r["doors"]] == [not opened, True, not opened]
    nodes = {r["locationId"]: dict(location_data=r, internal_connections=r["connectivity"],
                                   area_connectivity_ids=[]) for r in rooms}
    graph = dict(nodes=nodes, edges={k: n["internal_connections"] for k, n in nodes.items()})
    g.install()
    baseline = check_doors.passage_snapshot(g.module, graph)
    assert baseline is graph
    leads = quest_leads._roads(g.module, baseline, set(nodes), {})
    g.install(g.pair)
    current = check_doors.passage_snapshot(g.module, graph)
    assert current is baseline
    assert quest_leads._roads(g.module, current, set(nodes), {}) == leads
    assert g.view() == [not opened, True, not opened]
    assert bool(checks_state.load_checks_state().get("doorChecks")) == case.startswith("roll_")
    for here in ("M01", "M02"):
        g.tracker(currentLocationId=here)
        messages = check_doors.with_live_methods([])
        assert messages == check_doors.with_methods([], json.loads(Path("party_tracker.json").read_bytes()))
        assert bool(messages) == (case in ("never", "history_only"))
        if opened:
            assert check_doors.match(g.pick, (g.module, here)) is None


def test_door_pair_missing_invalid_and_unavailable_are_distinct(door_pair, monkeypatch):
    from core.managers import check_doors, checks_runtime, checks_state

    g, read = door_pair, check_doors._read
    declaration = g.master.parent.parent / "module_declaration.json"
    failures = []

    def intermittent(path):
        if path.name == declaration.name and failures:
            raise failures.pop()
        return read(path)

    monkeypatch.setattr(check_doors, "_read", intermittent)
    failures.append(PermissionError())
    assert "pending" in g.asks(**g.pick)
    assert "door" not in checks_state.pop_pending()
    assert "pending" in g.asks(**g.pick)
    pending = g.waiting()
    assert pending[0]["door"]["methodId"] == "pick"
    failures.append(OSError())
    result = checks_runtime.settle_pending_rolls("20", [])
    assert not result["settled"] and result["readerUnavailable"]
    assert g.waiting() == pending and not checks_state.load_checks_state()["results"]
    assert not any(g.cross().values())
    g.answers("20")
    assert all(g.cross().values()) and not checks_state.load_checks_state().get("placeWon")
    declaration.write_text("{")
    assert check_doors.pairs(g.module) is None
    declaration.unlink()
    assert "pending" in g.asks(**g.pick) and "door" not in g.waiting()[0]
    g.answers("20")
    assert checks_state.load_checks_state()["placeWon"]


@pytest.mark.parametrize("side,field", [(0, "lockDC"), (1, "breakDC")])
def test_door_pair_swapped_heavy_slots_are_not_remapped(door_pair, side, field):
    import copy
    import json
    from core.managers import check_doors
    from utils.completed_scenes import project

    g = door_pair
    played = g.master.with_name("SM001.json")
    rooms = copy.deepcopy(g.rooms)
    slots = rooms[side]["doors"]
    slots.append(dict(slots[0], **{field: 19}))
    g.master.write_text(json.dumps(dict(locations=rooms)))
    played.write_bytes(g.master.read_bytes())
    assert "pending" in g.asks(**g.pick)
    g.answers("20")
    assert all(g.cross().values())
    slots[0], slots[-1] = slots[-1], slots[0]
    # Check both the supplied view and the live file. A mismatch invalidates both faces.
    assert project(g.module, rooms[side]) == rooms[side]
    played.write_text(json.dumps(dict(locations=rooms)))
    assert check_doors.pairs(g.module) == {}
    assert all(project(g.module, room) == room for room in rooms)
    assert "pending" in g.asks(**g.pick) and "door" not in g.waiting()[0]
    g.answers("20")
    assert not g.cross() and all(d["locked"] for d in project(g.module, rooms[side])["doors"])


def test_door_pair_same_stat_as_finished_deed_is_not_a_search(door_pair, monkeypatch):
    import json
    from pathlib import Path
    import main
    from core.nql import event_xp
    from utils import completed_scenes

    g = door_pair
    party = json.loads(Path("party_tracker.json").read_text())
    monkeypatch.setattr(completed_scenes, "spent_checks", lambda *a: {("skill:investigation", 15): "A clue"})
    attempt = dict(action="rollCheck", parameters=dict(HARD_PULL, **g.pick))
    assert not event_xp.is_search(attempt)
    assert main._spent_check_refusal([attempt], party, set(), False) is None
    g.install()
    assert event_xp.is_search(attempt)
    assert main._spent_check_refusal([attempt], party, set(), False)


@pytest.mark.parametrize("persistent", [False, True])
@pytest.mark.parametrize("source", ["module_declaration.json", "party_tracker.json", "checks_state.json", "oda.json"])
def test_door_pair_read_loss_cannot_spend_a_bound_roll(door_pair, monkeypatch, source, persistent):
    from pathlib import Path
    from core.managers import check_doors, checks_runtime, checks_state
    from utils import encoding_utils

    g = door_pair
    assert "pending" in g.asks(**g.pick)
    before = checks_state.load_checks_state()
    hits = []

    def deny(reader):
        def read(path, *args, **kwargs):
            if Path(path).name == source and (persistent or not hits):
                hits.append(source)
                raise PermissionError
            return reader(path, *args, **kwargs)
        return read

    with monkeypatch.context() as patch:
        patch.setattr(check_doors, "_read", deny(check_doors._read))
        patch.setattr(encoding_utils, "safe_json_load", deny(encoding_utils.safe_json_load))
        store = checks_state.damage_coordinator()
        patch.setattr(store, "read_snapshot", deny(store.read_snapshot))
        patch.setattr(checks_state, "damage_coordinator", lambda: store)
        outcome = checks_runtime.settle_pending_rolls("20", [])
        assert hits and not outcome["settled"] and outcome["readerUnavailable"]
        assert checks_state.load_checks_state() == before
        if persistent and source in ("module_declaration.json", "checks_state.json"):
            assert not g.cross()
            assert g.view() == [True, True, True]
    g.answers("20")
    after = checks_state.load_checks_state()
    assert not after["pending"] and not after.get("placeWon")
    assert len(after["doorChecks"]) == len(after["results"]) == 1
    assert g.view() == [False, True, False]


@pytest.mark.parametrize("persistent", [False, True])
@pytest.mark.parametrize("declared", [False, True])
@pytest.mark.parametrize("source", ["module_declaration.json", "party_tracker.json", "checks_state.json"])
def test_door_pair_dispatch_read_failure(door_pair, monkeypatch, source, declared, persistent):
    import builtins
    import json
    from pathlib import Path
    from core.ai import action_handler
    from core.managers import check_doors, checks_state

    g = door_pair
    if not declared:
        g.install()
    tracker = json.loads(Path("party_tracker.json").read_text())
    attempt = dict(action="rollCheck", parameters=dict(HARD_PULL, **g.pick))
    hits = []

    def deny(reader):
        def read(path, *args, **kwargs):
            if isinstance(path, (str, Path)) and Path(path).name == source and (persistent or not hits):
                hits.append(source)
                raise PermissionError
            return reader(path, *args, **kwargs)
        return read

    with monkeypatch.context() as patch:
        patch.setattr(check_doors, "_read", deny(check_doors._read))
        patch.setattr(builtins, "open", deny(builtins.open))
        status = action_handler.process_action(attempt, tracker, g.rooms[0], [])["status"]
    assert hits
    if source == "module_declaration.json":
        assert status == "continue" and "door" not in g.waiting()[0]
        g.answers("20")
        assert checks_state.load_checks_state()["placeWon"]
    else:
        assert status == "error" and not g.waiting()
        assert not checks_state.load_checks_state()["results"]


@pytest.mark.parametrize("state", ["valid", "missing", "unreadable"])
def test_door_pair_replay_save_load_and_settlement(door_pair, monkeypatch, state):
    from core.managers import check_doors, checks_runtime, checks_state
    from updates.save_game_manager import SaveGameManager
    from utils import quest_parts

    g, saves = door_pair, SaveGameManager()
    params = dict(HARD_PULL, **g.pick)
    ask = lambda: checks_runtime.stage_roll_check(params, check_id="one")
    assert ask()["pending"]
    initial = checks_state.load_checks_state()
    reads = []
    read = check_doors._read

    def observe(path):
        if path.name == "module_declaration.json":
            reads.append(path)
            if state == "unreadable":
                raise PermissionError
        return read(path)

    if state == "missing":
        g.install()
    monkeypatch.setattr(check_doors, "_read", observe)
    assert ask() == {} and not reads
    assert checks_state.load_checks_state() == initial
    assert saves.create_save_game("Waiting", save_folder="save_20260601_133715")[0]
    checks_state.pop_pending()
    assert saves.restore_save_game("save_20260601_133715")[0]
    assert checks_state.load_checks_state() == initial
    assert bool(g.cross()) == (state == "valid")
    outcome = checks_runtime.settle_pending_rolls("20", [])
    if state == "unreadable":
        assert outcome["readerUnavailable"] and not outcome["settled"]
        assert checks_state.load_checks_state() == initial
        monkeypatch.setattr(check_doors, "_read", read)
        g.answers("20")
    else:
        assert outcome["settled"]
    after = checks_state.load_checks_state()
    assert not after["pending"] and len(after["results"]) == 1
    row = dict(locationId="M01", stat=params["stat"], dc=params["dc"], missedToo=True)
    assert len(quest_parts.Seen(g.module, ()).scored(row)) == int(state == "missing")
    assert len(after.get("doorChecks", {})) == int(state != "missing")
    assert g.view() == ([True, True, True] if state == "missing" else [False, True, False])


@pytest.mark.parametrize("first", ["valid", "missing", "denied"])
def test_door_pair_one_accepted_dispatch_across_changes(door_pair, monkeypatch, first):
    import json
    from pathlib import Path
    from core.ai import action_handler
    from core.combat.invocation import begin_invocation, complete_invocation
    from core.managers import check_doors, checks_state

    g = door_pair
    tracker = json.loads(Path("party_tracker.json").read_text())
    action = dict(action="rollCheck", parameters=dict(HARD_PULL, **g.pick))
    reads = []

    def deny(path):
        reads.append(path)
        raise PermissionError

    def dispatch():
        return action_handler.process_action(action, tracker, g.rooms[0], [], invocation_claim=claim,
                                             action_context={"current_index": 0})["status"]

    claim = begin_invocation("fixture")
    try:
        if first == "missing":
            g.install(dict(g.pair, id="another"))
        with monkeypatch.context() as patch:
            if first == "denied":
                patch.setattr(check_doors, "_read", deny)
            assert dispatch() == "continue"
        before = checks_state.load_checks_state()
        assert len(before["pending"]) == 1
        assert ("door" in before["pending"][0]) == (first == "valid")
        g.install(g.pair)
        reads.clear()
        with monkeypatch.context() as patch:
            patch.setattr(check_doors, "_read", deny)
            assert dispatch() == "continue" and not reads
        assert dispatch() == "continue" and checks_state.load_checks_state() == before
    finally:
        complete_invocation(claim)
    g.answers("20")
    assert not g.waiting()
    assert bool(checks_state.load_checks_state().get("placeWon")) == (first != "valid")


@pytest.mark.parametrize("remaining", ["another", "invalid"])
def test_door_pair_missing_binding_is_the_ordinary_result(door_pair, remaining):
    from core.managers import checks_state

    g = door_pair
    assert g.asks(**g.pick)["pending"]
    g.install(dict(g.pair, id="another") if remaining == "another" else {})
    g.answers("20")
    actual = checks_state.load_checks_state()
    checks_state.write_checks_state(checks_state._empty())
    assert g.asks(stat=g.pick["stat"], dc=g.pick["dc"])["pending"]
    g.answers("20")
    assert actual == checks_state.load_checks_state()
    assert actual["placeWon"] and len(actual["results"]) == 1


@pytest.mark.parametrize("state", [
    "absent", "empty", "missing_methods", "no_methods", "bad_dc", "bad_stat", "no_name",
    "other_room", "played_open", "bad_slot", "bad_ledger", "bad_result", "unreadable", "bad_json",
])
def test_door_methods_no_offer_keeps_both_requests(door_pair, monkeypatch, state):
    import json
    from pathlib import Path
    from core.managers import check_doors, checks_state

    g = door_pair
    declaration = g.master.parents[1] / "module_declaration.json"
    if state == "absent":
        declaration.unlink()
    elif state == "empty":
        g.install()
    elif state == "missing_methods":
        del g.pair["faces"][0]["methods"]
        g.install(g.pair)
    elif state == "no_methods":
        g.pair["faces"][0]["methods"] = []
        g.install(g.pair)
    elif state == "bad_stat":
        g.pair["faces"][0]["methods"][0]["stat"] = "wrong"
        g.install(g.pair)
    elif state == "other_room":
        g.tracker(currentLocationId="M03")
    elif state in ("bad_dc", "no_name", "played_open", "bad_slot"):
        slot = g.rooms[0]["doors"][0]
        path = g.master
        if state == "bad_dc":
            slot["breakDC"] = True
        elif state == "no_name":
            slot.pop("name")
        else:
            path = g.master.with_name("SM001.json")
            slot.update({"locked": False} if state == "played_open" else {"lockDC": 16})
        path.write_text(json.dumps(dict(locations=g.rooms)))
    elif state == "bad_ledger":
        checks_state.write_checks_state({"doorChecks": []})
    elif state == "bad_result":
        checks_state.write_checks_state({"doorChecks": {"prior": {"success": True}}})
    elif state == "bad_json":
        declaration.write_text("{")
    else:
        read = check_doors._read

        def deny(path):
            if path.name == declaration.name:
                raise PermissionError
            return read(path)

        monkeypatch.setattr(check_doors, "_read", deny)
    party = json.loads(Path("party_tracker.json").read_bytes())
    messages = [dict(role="system", content="Rules"), dict(role="user", content="Go on.")]
    assert check_doors.with_live_methods(messages) is messages
    assert check_doors.with_methods(messages, party) is messages
    assert len(messages) == 2


@pytest.fixture
def keyed_pair(door_pair):
    import json
    from pathlib import Path
    from core.managers import check_doors, item_acquisition

    g = door_pair
    keys = ["wheel_key", "old_key", "wrong_key"]
    folder = g.master.parents[1]
    items = [dict(itemKey=k, name=k, description="A key.", kind="miscellaneous",
                  magical=False, consumable=False, equipment=None) for k in keys]
    (folder / "module_items.json").write_text(json.dumps(dict(
        format="neq-module-items", version=1, namespace="the_silent_mill", items=items)))
    for room in g.rooms:
        room["doors"][0]["keyname"] = "Wheel key or old key"
        room["lootItems"] = [dict(itemKey=k, quantity=1) for k in keys]
    g.master.write_text(json.dumps(dict(areaId="SM001", locations=g.rooms)))
    g.live = g.master.with_name("SM001.json")
    g.live.write_bytes(g.master.read_bytes())
    g.keys = ["itemdef:module/the_silent_mill/" + k for k in keys]
    Path("characters/oda.json").write_text(json.dumps(dict(g.sheet(), equipment=[])))
    g.pair["keyCatalogIds"] = g.keys[:2]
    g.install(g.pair)
    g.party = lambda: json.loads(Path("party_tracker.json").read_bytes())

    def offers():
        messages = check_doors.with_live_methods([])
        assert messages == check_doors.with_methods([], g.party())
        return len(messages) // 2

    def acquire(i):
        result = item_acquisition.execute_acquisition("Oda", None, 1, request_id="key", party_tracker=g.party(),
                                                      catalog_id=g.keys[i])
        assert result["success"], result

    g.acquire, g.offers = acquire, offers
    g.bits = lambda: [r["doors"][0]["locked"] for r in json.loads(g.live.read_bytes())["locations"]]
    return g


@pytest.mark.parametrize("side", ["M01", "M02"])
@pytest.mark.parametrize("key", [0, 1, 2])
def test_declared_key_opens_both_faces_on_acquisition(keyed_pair, side, key):
    import json
    from pathlib import Path
    from core.managers import checks_state
    from updates.save_game_manager import SaveGameManager

    g = keyed_pair
    g.tracker(currentLocationId=side)
    assert g.offers() == 1
    g.acquire(key)
    closed = key == 2
    assert g.bits() == [closed, closed]
    assert g.offers() == int(closed)
    sheet = g.sheet()
    assert any(r["catalog_id"] == g.keys[key] and r["quantity"] == 1 for r in sheet["equipment"])
    assert not checks_state.load_checks_state().get("doorChecks") and not g.waiting()
    # Keep the take receipt, remove the actual possession.
    Path("characters/oda.json").write_text(json.dumps(dict(sheet, equipment=[])))
    saves = SaveGameManager()
    assert saves.create_save_game("After the gift")[0]
    g.live.write_bytes(g.master.read_bytes())
    assert saves.restore_save_game(saves.list_save_games()[0]["save_folder"])[0]
    assert g.bits() == [closed, closed]
    for here in ("M01", "M02"):
        g.tracker(currentLocationId=here)
        assert g.offers() == int(closed)
        assert g.view() == [closed, True, closed]


@pytest.mark.parametrize("kind", ["helper", "zero", "departed", "receipt", "held_before_load"])
def test_door_keys_use_current_sheets(keyed_pair, kind):
    import json
    from pathlib import Path
    from updates.save_game_manager import SaveGameManager

    g = keyed_pair
    g.tracker(currentLocationId="M02")
    party = g.party()
    gear = dict(catalog_id=g.keys[1], item_name="Key", quantity=0 if kind == "zero" else 1)
    if kind == "helper":
        party["partyNPCs"] = [dict(name="Pip", occupantId="p1")]
        Path("party_tracker.json").write_text(json.dumps(party))
    if kind in ("helper", "departed"):
        Path("characters/pip.json").write_text(json.dumps(dict(g.sheet(), name="Pip", equipment=[gear])))
    else:
        sheet = dict(g.sheet(), equipment=[] if kind == "receipt" else [gear],
                     acquisitions=[dict(catalogId=g.keys[1], quantity=1, source=dict(locationId="M01"))])
        Path("characters/oda.json").write_text(json.dumps(sheet))
    if kind == "held_before_load":
        g.install()
        saves = SaveGameManager()
        assert saves.create_save_game("With a key")[0]
        g.install(g.pair)
        assert saves.restore_save_game(saves.list_save_games()[0]["save_folder"])[0]
        assert g.bits() == [False, False]
    closed = kind not in ("helper", "held_before_load")
    assert g.offers() == int(closed)
    assert g.bits() == [closed, closed]


@pytest.mark.parametrize("source", ["oda.json", "party_tracker.json", "module_declaration.json",
                                    "SM001.json", "checks_state.json", "invalid_sheet", "empty_sheet", "unknown_key"])
def test_door_keys_uncertain_no_offer(keyed_pair, monkeypatch, source):
    from pathlib import Path
    from core.managers import check_doors, checks_state

    g = keyed_pair
    checks_state.write_checks_state(checks_state._empty())
    assert g.offers() == 1
    if source == "invalid_sheet":
        Path("characters/oda.json").write_text('{"equipment":null}')
    elif source == "empty_sheet":
        Path("characters/oda.json").write_text('{}')
    elif source == "unknown_key":
        g.pair["keyCatalogIds"] = ["itemdef:module/the_silent_mill/no_such_id"]
        g.install(g.pair)
    else:
        read = check_doors._read

        def deny(path):
            if path.name == source:
                raise PermissionError
            return read(path)

        monkeypatch.setattr(check_doors, "_read", deny)
    assert g.offers() == 0
    assert g.bits() == [True, True]


def test_door_keys_unreadable_bag_keeps_bound_answer(keyed_pair):
    from pathlib import Path
    from core.managers import checks_runtime, checks_state

    g = keyed_pair
    bag = Path("characters/oda.json")
    saved = bag.read_bytes()
    assert g.asks(**g.force)["pending"]
    before = g.waiting()
    bag.write_text('{}')
    assert checks_runtime.settle_pending_rolls("20", [])["readerUnavailable"]
    assert g.waiting() == before and g.bits() == [True, True]
    bag.write_bytes(saved)
    g.answers("20")
    assert g.bits() == [False, False]
    assert len(checks_state.load_checks_state()["doorChecks"]) == 1


@pytest.mark.parametrize("trip", ["near", "far", "detour", "another", "handoff", "planned"])
def test_door_direct_arrival_only(keyed_pair, trip):
    import json
    from pathlib import Path
    from core.ai import action_handler
    from core.managers import checks_state
    from updates.save_game_manager import SaveGameManager

    g = keyed_pair
    start, end = ("M02", "M01") if trip == "far" else ("M01", "M02")
    if trip == "another":
        end = "M03"
    path = [start, "M03", end] if trip == "detour" else [start, end]
    record = dict(kind="current_transition", version=2, operation_id="one", module_name=g.module,
                  movement_kind="within_module", origin_location_id=start, destination_location_id=end,
                  phase="planned" if trip == "planned" else "movement_committed", path=path,
                  module_handoff={} if trip == "handoff" else None)
    g.tracker(currentLocationId=start if trip == "planned" else end)
    marker = Path(action_handler.PENDING_LOCATION_TRANSITION_FILE)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps(record))
    for _ in range(2):
        action_handler.commit_current_transition_arrival("one")
    closed = trip not in ("near", "far")
    assert g.bits() == [closed, closed]
    assert not checks_state.load_checks_state().get("doorChecks") and not g.waiting()
    marker.unlink()
    saves = SaveGameManager()
    assert saves.create_save_game("After travel")[0]
    g.live.write_bytes(g.master.read_bytes())
    assert saves.restore_save_game(saves.list_save_games()[0]["save_folder"])[0]
    assert g.bits() == [closed, closed]
    for side in ("M01", "M02"):
        g.tracker(currentLocationId=side)
        assert g.offers() == int(closed)


@pytest.fixture
def door_mirror_fault(keyed_pair, monkeypatch, request):
    import builtins
    import os
    from pathlib import Path
    from utils.file_operations import atomic_lock_paths
    from utils.transient_filesystem import ReplaceContention

    g = keyed_pair
    lock = Path(atomic_lock_paths(g.live)[1] + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.touch()
    real_open, real_replace = builtins.open, os.replace
    events = []

    def opening(path, *args, **kwargs):
        if not isinstance(path, int) and Path(path).resolve() == lock.resolve():
            if request.param == "readonly" or (request.param == "both" and not events):
                events.append("readonly")
                raise PermissionError
        return real_open(path, *args, **kwargs)

    def replacing(src, dst):
        if Path(dst).resolve() == g.live.resolve() and request.param in ("sharing", "both"):
            events.append("sharing")
            err = PermissionError()
            err.winerror = 32
            raise err
        return real_replace(src, dst)

    def wait(*args):
        pytest.fail("optional door write waited on a sharing error")

    with monkeypatch.context() as patch:
        patch.setattr(builtins, "open", opening)
        patch.setattr(os, "replace", replacing)
        patch.setattr(ReplaceContention, "tick", wait)
        yield request.param, events, patch


@pytest.mark.parametrize("door_mirror_fault", ["readonly", "sharing", "both"], indirect=True)
def test_door_crossing_write_yields_and_return_remembers(keyed_pair, door_mirror_fault):
    import json
    from pathlib import Path
    from core.ai import action_handler

    g = keyed_pair
    mode, events, patch = door_mirror_fault
    marker = Path(action_handler.PENDING_LOCATION_TRANSITION_FILE)
    marker.parent.mkdir(parents=True, exist_ok=True)

    def arrive(start, end):
        g.tracker(currentLocationId=end)
        record = dict(kind="current_transition", version=2, operation_id="one", module_name=g.module,
                      movement_kind="within_module", origin_location_id=start, destination_location_id=end,
                      phase="movement_committed", path=[start, end], module_handoff=None)
        marker.write_text(json.dumps(record))
        action_handler.commit_current_transition_arrival("one")

    arrive("M01", "M02")
    assert g.bits() == [True, True]
    assert not action_handler.complete_location_transition_checkpoint("unrelated")
    assert action_handler.complete_location_transition_checkpoint("one")
    assert not marker.exists()
    assert events == ["sharing" if mode == "sharing" else "readonly"]
    assert g.offers() == 1
    patch.undo()
    arrive("M02", "M01")
    assert action_handler.complete_location_transition_checkpoint("one")
    assert g.bits() == [False, False] and not g.offers()


@pytest.mark.parametrize("door_mirror_fault", ["readonly", "sharing", "both"], indirect=True)
@pytest.mark.parametrize("die, locked", [("20", False), ("1", True)])
def test_door_turn_keeps_one_view_despite_mirror_errors(keyed_pair, door_mirror_fault, die, locked):
    import json
    from core.ai.conversation_utils import compress_json_data
    from core.managers import check_doors, checks_state
    from utils import completed_scenes

    g = keyed_pair
    mode, events, patch = door_mirror_fault
    party = g.party()
    history = [dict(role="system", content="Current Location:\n" + compress_json_data(g.rooms[0])),
               dict(role="user", content=die)]
    assert g.asks(**g.force)["pending"]
    g.answers(die)
    receipt, = checks_state.load_checks_state()["doorChecks"].values()
    assert receipt["success"] is not locked
    assert g.bits() == [True, True]

    turn = check_doors.for_turn(party)
    if locked:
        assert not events
    else:
        assert events == (["readonly", "sharing"] if mode == "both" else [mode, mode])
    patch.setattr(check_doors, "read_view", lambda *a, **kw: pytest.fail("turn read twice"))
    for attempt in (history, history + [dict(role="user", content="Try again.")]):
        sent = check_doors.with_live_methods(attempt, turn=turn)
        reviewed = completed_scenes.project(g.module, g.rooms[0], door_turn=turn)
        assert json.loads(sent[0]["content"].split("\n", 1)[1])["doors"][0]["locked"] is locked
        assert reviewed["doors"][0]["locked"] is locked
        assert sent[len(attempt):] == check_doors.with_methods([], party, turn=turn)
        assert len(sent) == len(attempt) + 2 * int(locked)
    patch.undo()
    assert g.offers() == int(locked)
    assert g.bits() == [locked, locked]


@pytest.mark.parametrize("case", ["denied", "denied_and_unwritten", "removed", "miss"])
def test_door_result_uses_committed_face_on_unreadable_snapshot(keyed_pair, monkeypatch, case):
    import json
    from core.ai.conversation_utils import compress_json_data
    from core.managers import check_doors
    from utils import completed_scenes
    from utils.capture import live_provider_call

    g = keyed_pair
    scope = live_provider_call.LiveTurnScope()
    monkeypatch.setattr(live_provider_call, "get_live_turn_scope", lambda: scope)
    party = g.party()
    cached = [dict(role="system", content="Current Location:\n" + compress_json_data(g.rooms[0]))]
    assert g.asks(**g.force)["pending"]
    if case == "denied_and_unwritten":
        monkeypatch.setattr(check_doors, "_publish", lambda *args: None)
    g.answers("1" if case == "miss" else "20")
    assert g.bits() == [case in ("miss", "denied_and_unwritten")] * 2
    current = json.loads(g.live.read_bytes())["locations"][0]
    if case == "removed":
        g.install()
    else:
        read = check_doors._read

        def deny(path):
            if path.name == "module_declaration.json":
                raise PermissionError
            return read(path)

        monkeypatch.setattr(check_doors, "_read", deny)
    turn = check_doors.for_turn(party, scope)
    if case == "removed":
        assert not turn.view[0]
        return
    for _ in range(2):
        assert check_doors.for_turn(party, scope) is turn
        message, = check_doors.with_live_methods(cached, turn=turn)
        story = json.loads(message["content"].split("\n", 1)[1])
        review = completed_scenes.project(g.module, current, door_turn=turn)
        assert story["doors"] == review["doors"]
        assert [slot["locked"] for slot in story["doors"]] == [case == "miss", True]
        assert not turn.notes
    assert not check_doors.for_turn(party, live_provider_call.LiveTurnScope()).view[0]
    g.tracker(currentLocationId="M02")
    assert not check_doors.for_turn(g.party(), scope).view[0]


def test_door_turn_unavailable_read_is_shared(keyed_pair, monkeypatch):
    from core.ai.conversation_utils import compress_json_data
    from core.managers import check_doors
    from utils import completed_scenes
    from utils.capture.live_provider_call import LiveTurnScope

    scope = LiveTurnScope()
    g = keyed_pair
    party = g.party()
    history = [dict(role="system", content="Current Location:\n" + compress_json_data(g.rooms[0]))]
    with monkeypatch.context() as patch:
        patch.setattr(check_doors, "read_view", lambda *a, **kw: None)
        turn = check_doors.for_turn(party, scope)
    assert g.offers() == 1
    assert check_doors.for_turn(party, scope) is turn
    assert check_doors.for_turn(party, LiveTurnScope()).notes
    assert g.asks(**g.force)["pending"]
    g.answers("20")
    for _ in range(2):
        assert check_doors.for_turn(party, scope) is turn
        assert check_doors.with_live_methods(history, turn=turn) is history
        assert check_doors.with_methods([], party, turn=turn) == []
        assert completed_scenes.project(g.module, g.rooms[0], door_turn=turn) == g.rooms[0]
    assert not completed_scenes.project(g.module, g.rooms[0])["doors"][0]["locked"]
    g.tracker(currentLocationId="M02")
    assert check_doors.for_turn(g.party(), scope).place == (g.module, "M02")


@pytest.mark.parametrize("stops", [1, 2, None])
def test_door_engine_arrival_uses_its_own_stop_count(keyed_pair, monkeypatch, stops):
    from core.ai import action_handler
    from core.managers import location_manager
    from core.nql import travel
    from utils import path_encounter_analyzer

    g = keyed_pair
    g.tracker(currentArea="Mill", currentAreaId="SM001", currentLocation="M01", currentLocationId="M01")
    nodes = {r["locationId"]: dict(location_data=r, location_name=r["locationId"],
                                   area_name="Mill", area_id="SM001") for r in g.rooms}
    graph = dict(module_name=g.module, snapshot_hash="graph", nodes=nodes,
                 edges={k: n["location_data"]["connectivity"] for k, n in nodes.items()})
    monkeypatch.setattr(path_encounter_analyzer, "build_active_module_snapshot", lambda *a, **kw: graph)
    monkeypatch.setattr(path_encounter_analyzer, "analyze_path_for_encounters", lambda *a, **kw: {})
    monkeypatch.setattr(travel, "engine_route", lambda *a, **kw: dict(verdict="approved", stops=stops, minutes=5))
    monkeypatch.setattr(travel, "realign", lambda *a: None)

    def arrive(*args, **kw):
        g.tracker(currentLocationId="M02", currentLocation="M02")
        return {}

    monkeypatch.setattr(location_manager, "handle_location_transition", arrive)
    params = {"newLocation": "M02"}
    plan = action_handler.pre_validate_transition(
        params, g.party(), [], None, None, engine_only=True, return_plan=True).plan
    assert plan.authority == "engine" and plan.path == ("M01", "M02")
    assert g.bits() == [True, True]
    result = action_handler.process_action(dict(action="transitionLocation", parameters=params),
                                           g.party(), g.rooms[0], [], approved_transition_plan=plan)
    assert result["status"] == "continue"
    assert action_handler.load_current_transition_checkpoint()["path"] == []
    assert g.bits() == [stops != 1] * 2
    assert g.offers() == int(stops != 1)


@pytest.mark.parametrize("source", ["master_key", "played_key", "missing", "invalid", "open"])
def test_door_methods_uncertain_face_withholds_both_sides(door_pair, source):
    import json
    from pathlib import Path
    from core.managers import check_doors

    g = door_pair
    played = g.master.with_name("SM001.json")
    played.write_bytes(g.master.read_bytes())
    far = g.rooms[1]["doors"][0]
    if source == "open":
        far["locked"] = False
    elif source == "missing":
        del far["keyname"]
    else:
        far["keyname"] = None if source == "invalid" else "Small key"
    path = g.master if source == "master_key" else played
    path.write_text(json.dumps(dict(areaId="SM001", locations=g.rooms)))
    for here in ("M01", "M02"):
        g.tracker(currentLocationId=here)
        messages = [dict(role="user", content="Look.")]
        party = json.loads(Path("party_tracker.json").read_bytes())
        assert check_doors.with_live_methods(messages) is messages
        assert check_doors.with_methods(messages, party) is messages


def test_door_methods_far_side_success_survives_load(door_pair):
    import json
    from pathlib import Path
    from core.managers import check_doors
    from updates.save_game_manager import SaveGameManager

    g, saves = door_pair, SaveGameManager()
    g.tracker(currentLocationId="M02")
    assert len(check_doors.with_live_methods([])) == 2
    assert g.asks(**g.pick)["pending"]
    g.answers("20")
    assert g.view() == [False, True, False]
    live = g.master.with_name("SM001.json")
    opened = live.read_bytes()
    assert [r["doors"][0]["locked"] for r in json.loads(opened)["locations"]] == [False, False]
    assert saves.create_save_game("From the far side")[0]
    live.write_bytes(g.master.read_bytes())
    assert saves.restore_save_game(saves.list_save_games()[0]["save_folder"])[0]
    assert live.read_bytes() == opened
    assert g.cross() == {("M01", "M02"): True, ("M02", "M01"): True}
    for here in ("M01", "M02"):
        g.tracker(currentLocationId=here)
        assert check_doors.with_live_methods([]) == []
        assert check_doors.with_methods([], json.loads(Path("party_tracker.json").read_bytes())) == []


def test_door_methods_old_save_without_pairs(door_pair):
    import json
    from pathlib import Path
    from core.managers import check_doors, checks_state
    from updates.save_game_manager import SaveGameManager

    g, saves = door_pair, SaveGameManager()
    declaration = g.master.parents[1] / "module_declaration.json"
    declaration.write_text(json.dumps(dict(format="neq-module-declaration", version=1)))
    assert g.asks()["pending"]
    before = checks_state.load_checks_state()
    assert "doorChecks" not in before
    assert saves.create_save_game("Before doors")[0]
    g.answers("20")
    assert saves.restore_save_game(saves.list_save_games()[0]["save_folder"])[0]
    assert checks_state.load_checks_state() == before
    assert check_doors.with_live_methods([]) == []
    assert check_doors.with_methods([], json.loads(Path("party_tracker.json").read_bytes())) == []
    g.answers("20")
    assert checks_state.load_checks_state()["placeWon"]


def test_door_methods_last_in_draft_and_review(door_pair, monkeypatch):
    import json
    from pathlib import Path
    import main

    class Sent(BaseException):
        pass

    def capture(task, *args, **kw):
        raise Sent(task, kw["messages"])

    g = door_pair
    monkeypatch.setattr(main, "capture_and_fanout", capture)
    monkeypatch.setattr(main, "_current_state_note", lambda: None)
    monkeypatch.setattr(main, "current_location_data", lambda *a, **kw: dict(g.rooms[0], description="A mill."))
    history = [dict(role="system", content="Rules"), dict(role="user", content="Go on.")]
    draft = json.dumps(dict(narration="Here.", actions=[]))
    normal = dict(candidate=draft, original_response=draft, fixed_response=draft, structure_message="")
    party = json.loads(Path("party_tracker.json").read_bytes())
    from core.managers import check_doors
    turn = check_doors.for_turn(party)
    with pytest.raises(Sent) as story:
        main._get_live_ai_response(history, lead_note="Lead", door_turn=turn)
    with pytest.raises(Sent) as review:
        main.validate_ai_response(draft, "Go on.", "Validate", [], party, normalization=normal,
                                  module_snapshot=dict(module_name=g.module, nodes={}),
                                  campaign_end=False, lead_note="Lead", door_turn=turn)
    expected = dict(role="system", content=(
        '{"doorId":"crossing","name":"A","locked":true,"methods":['
        '{"methodId":"force","stat":"check:strength","dc":12},'
        '{"methodId":"pick","stat":"skill:investigation","dc":15}]}\n'
        'Only when attempting to open this locked door by a listed method, put its doorId and that methodId '
        'on rollCheck with the listed stat and DC. Leave both IDs off all other checks. Describe only the '
        'attempt and let the engine decide after the roll whether the door opens.'))
    for sent, task in ((story, "T067"), (review, "T065")):
        called, messages = sent.value.args
        assert called == task
        assert messages[-2] == expected and messages.count(expected) == 1
    assert history == [dict(role="system", content="Rules"), dict(role="user", content="Go on.")]


@pytest.mark.parametrize("die, locked", [("20", False), ("14", True)])
def test_door_methods_result_and_retry_refresh_the_cached_room(door_pair, monkeypatch, die, locked):
    import copy
    import json
    from pathlib import Path
    from core.ai import conversation_utils
    from core.managers import check_doors, checks_state

    g = door_pair
    party = json.loads(Path("party_tracker.json").read_bytes())
    g.rooms[0]["doors"][0]["lockDC"] = 16
    g.master.write_text(json.dumps(dict(areaId="SM001", locations=g.rooms)))
    for face in g.pair["faces"]:
        face["methods"][1]["stat"] = "check:dexterity"
    g.install(g.pair)
    monkeypatch.setattr(conversation_utils, "current_location_data", lambda *a, **kw: g.rooms[0])

    def room():
        return conversation_utils._location_context_message(party, "SM001", "M01")

    cached = room()
    cached["content"] += "\n"
    history = [cached, dict(role="user", content=die)]
    before = copy.deepcopy(history)
    assert g.asks(doorId="crossing", methodId="pick", stat="check:dexterity", dc=16)["pending"]
    g.answers(die)
    receipt, = checks_state.load_checks_state()["doorChecks"].values()
    assert receipt["total"] == int(die) + 1 and receipt["success"] is not locked
    expected = cached["content"] if locked else cached["content"].replace('"locked":true', '"locked":false', 1)
    for attempt in (history, history + [dict(role="user", content="Try again.")]):
        sent = check_doors.with_live_methods(attempt)
        assert sent[0]["content"] == expected == room()["content"] + "\n"
        assert sent[1:len(attempt)] == attempt[1:]
        assert sent[len(attempt):] == check_doors.with_methods([], party)
        assert len(sent) == len(attempt) + 2 * int(locked)
        assert history == before


@pytest.mark.parametrize("case", ["other", "slot", "user", "broken", "noncanonical", "unchanged",
                                   "undeclared", "unreadable", "two"])
def test_door_methods_refresh_only_matching_host_slot(door_pair, monkeypatch, case):
    import copy
    from core.ai.conversation_utils import compress_json_data
    from core.managers import check_doors

    g = door_pair
    room = copy.deepcopy(g.rooms[0])
    assert g.asks(**g.force)["pending"]
    g.answers("20")
    if case == "other":
        room["locationId"] = "M02"
    elif case == "slot":
        room["doors"][0]["lockDC"] += 1
    elif case == "unchanged":
        room["doors"][0]["locked"] = False
    elif case == "undeclared":
        g.install()
    elif case == "unreadable":
        monkeypatch.setattr(check_doors, "read_view", lambda *a, **kw: None)
    payload = compress_json_data(room)
    if case == "noncanonical":
        payload = " " + payload
    if case == "broken":
        payload = "{"
    message = dict(role="user" if case == "user" else "system", content="Current Location:\n" + payload)
    messages = [message, message] if case == "two" else [message]
    before = copy.deepcopy(messages)
    sent = check_doors.with_live_methods(messages)
    if case == "two":
        assert sent[0] == before[0]
        assert sent[1]["content"] == before[1]["content"].replace('"locked":true', '"locked":false', 1)
    else:
        assert sent is messages
    assert messages == before


def test_door_methods_two_locks_and_return(door_pair):
    import json
    from core.managers import check_doors
    from updates.save_game_manager import SaveGameManager

    g = door_pair
    g.rooms[0]["connectivity"].append("M03")
    gate = dict(g.rooms[0]["doors"][0], name="West", lockDC=17)
    g.rooms[0]["doors"].append(gate)
    g.rooms.append(dict(locationId="M03", connectivity=["M01"], doors=[gate]))
    second = dict(id="west", faces=[dict(f, locationId=a, to=b, doorIndex=i) for f, (a, b, i) in
                  zip(g.pair["faces"], [("M01", "M03", 2), ("M03", "M01", 0)])])
    g.master.write_text(json.dumps(dict(areaId="SM001", locations=g.rooms)))
    g.install(g.pair, second)

    def offers():
        return [json.loads(m["content"].splitlines()[0]) for m in check_doors.with_live_methods([])[::2]]

    first, west = offers()
    assert first["name"] == "A" and west["name"] == "West"
    gate["keyname"] = "Small key"
    g.master.write_text(json.dumps(dict(areaId="SM001", locations=g.rooms)))
    assert offers() == [first]
    gate["keyname"] = ""
    g.master.write_text(json.dumps(dict(areaId="SM001", locations=g.rooms)))
    assert west["methods"][1] == dict(methodId="pick", stat="skill:investigation", dc=17)
    assert g.asks(**g.force)["pending"]
    g.answers("1")
    assert offers() == [first, west]
    assert g.asks(**g.force)["pending"]
    g.answers("20")
    assert offers() == [west]
    g.tracker(currentLocationId="M02")
    assert offers() == []
    assert g.cross() == {("M01", "M02"): True, ("M02", "M01"): True,
                         ("M01", "M03"): False, ("M03", "M01"): False}
    saves = SaveGameManager()
    assert saves.create_save_game("After the crossing")[0]
    assert saves.restore_save_game(saves.list_save_games()[0]["save_folder"])[0]
    assert offers() == []
    g.tracker(currentLocationId="M01")
    assert offers() == [west]


def test_door_methods_in_both_roll_check_signatures():
    from pathlib import Path

    prompts = Path(__file__).resolve().parents[1] / "prompts"
    for stem, hazard, suffix in (
        ("system_prompt", '"hazardId": string?', ', "doorId": string?, "methodId": string?'),
        ("validation/validation_prompt", '"hazardId":str?', ',"doorId":str?,"methodId":str?'),
    ):
        for ending, anchor in ((".txt", "Optional hazardId: string"), ("_compressed.txt", hazard)):
            text = (prompts / (stem + ending)).read_text(encoding="utf-8")
            assert text.count(anchor + suffix) == text.count(suffix) == 1


@pytest.mark.parametrize("case", [
    "key", "bare", "pick", "force", "pick_key", "force_key", "open", "hidden", "trapped", "read_error",
    "unpaired", "offsite", "unrelated", "load",
])
def test_door_ways_and_current_lead(door_pair, request, monkeypatch, case):
    import json
    from pathlib import Path
    from types import SimpleNamespace
    from core.managers import check_doors
    from updates.save_game_manager import SaveGameManager
    from utils import quest_leads as leads

    g = request.getfixturevalue("keyed_pair") if case.endswith("key") else door_pair
    if case in ("pick", "force", "pick_key", "force_key"):
        case = case.split("_")[0]
        face = g.pair["faces"][0]
        face["methods"] = [m for m in face["methods"] if m["id"] == case]
        g.install(g.pair)
    elif case in ("hidden", "trapped"):
        g.rooms[0]["doors"][0].update({"type": "hidden"} if case == "hidden" else {"trapped": True})
        g.master.write_text(json.dumps(dict(areaId="SM001", locations=g.rooms)))
    elif case == "unpaired":
        g.install()
    elif case == "open":
        assert g.asks(**g.force)["pending"]
        g.answers("20")
    elif case == "read_error":
        read = check_doors._read

        def denied(path):
            if path.name == "module_declaration.json":
                raise PermissionError
            return read(path)

        monkeypatch.setattr(check_doors, "_read", denied)

    party = json.loads(Path("party_tracker.json").read_bytes())
    turn = check_doors.for_turn(party)
    messages = [dict(role="user", content="Look around.")]
    story = check_doors.with_live_methods(messages, turn=turn)
    assert story == check_doors.with_methods(messages, party, turn=turn)
    active = case not in ("open", "hidden", "trapped", "read_error", "unpaired")
    if case in ("pick", "force"):
        active = False
        assert turn.destinations == () and len(story) == 2
        assert story[0] is messages[0]
        assert story[1] is turn.notes[0]
        assert check_doors._ways({case}, bool(g.pair.get("keyCatalogIds"))) is None
        method = ('{"methodId":"force","stat":"check:strength","dc":12}' if case == "force" else
                  '{"methodId":"pick","stat":"skill:investigation","dc":15}')
        assert story[1]["content"] == (
            '{"doorId":"crossing","name":"A","locked":true,"methods":[' + method + ']}\n'
            + check_doors._METHOD_RULE)
    elif not active:
        assert story is messages and turn.destinations == ()
    else:
        assert turn.destinations == ("M02",)
        fact = json.loads(story[1]["content"].splitlines()[0])
        assert fact["doorId"] == "crossing"
        ways = "forced or picked by someone skilled with locks"
        if case == "key":
            ways += ", or opened with a matching key"
        assert story[2:] == [dict(role="system", content=(
            "Engine note: This locked door can be " + ways + ". When the party examines this locked door "
            "or has just failed to open it, describe all these ways in the scene as clues from the door. "
            "These clues are public and need no check. Leave the attempt to the player. "
            + ("Do not identify the key, its whereabouts or its guards." if case == "key"
               else "Mention only these methods.")))]
        assert set(turn.view[0]["crossing"]) == {"doorId", "module", "faces", "generation"}
    if case == "load":
        saves = SaveGameManager()
        assert saves.create_save_game("Before the attempt")[0]
        assert g.asks(**g.force)["pending"]
        g.answers("20")
        assert not check_doors.for_turn(party).notes
        assert saves.restore_save_game(saves.list_save_games()[0]["save_folder"])[0]
        assert check_doors.with_live_methods(messages) == story

    goal = "M03" if case == "offsite" else "M01"
    way = dict(destinationLocationId=goal, label="Inspect the latch", recommendedLevel=4,
               until=dict(visited=["M04" if case == "unrelated" else "M02"]))
    atlas = SimpleNamespace(here="M01", waypoint=lambda w, **kw: ("Mill", ["Mill"], goal == "M01"))
    monkeypatch.setattr(leads, "_rows", lambda *a: ([(None, {}, way)], [], atlas, 1, None))
    monkeypatch.setattr(leads, "_untaken", lambda *a: "Other work")
    args = (g.module, {}, party, {}, None, {}, ".")
    before = leads._notes(*args)
    assert leads._HARD_GO in before[0] and leads._HARD_TOLD in before[1]
    expected = before
    if active and case not in ("offsite", "unrelated"):
        expected = before[0].replace(leads._HARD_GO, ""), before[1].replace(leads._HARD_TOLD, "")
    assert leads._notes(*args, door_turn=turn) == expected


@pytest.mark.parametrize("row", ["EXAMINE", "NOKEY"])
def test_door_ways_replay395_nd_bytes(door_pair, request, monkeypatch, row):
    """Digests from the two trailing messages of replay395 ND .body and .review,
    and the exact first lead between '(1) ' and ' (2)' in EXAMINE T and ND."""
    import hashlib
    import json
    from pathlib import Path
    from types import SimpleNamespace
    from core.managers import check_doors
    from utils import quest_leads as leads

    keep = row == "EXAMINE"
    g = request.getfixturevalue("keyed_pair") if keep else door_pair
    g.pair["id"] = "d01" if keep else "iron"
    g.pair["faces"][0]["methods"][1]["stat"] = "check:dexterity"
    g.rooms[0]["doors"][0].update(name="Study Door" if keep else "Riveted door",
                                 breakDC=20 if keep else 17, lockDC=16 if keep else 13)
    g.master.write_text(json.dumps(dict(areaId="SM001", locations=g.rooms)))
    if keep:
        g.live.write_bytes(g.master.read_bytes())
    g.install(g.pair)
    party = json.loads(Path("party_tracker.json").read_bytes())
    turn = check_doors.for_turn(party)
    expected = ("4cd4e429dedc54dead4f026a5a59d5551f9bdc97e86a02e6abd28f87af9d72eb" if keep else
                "696bd15e024f426aa671b74ec806f52cae90dccd21ddd90d9270ca2b3f6a574e")
    for tail in (check_doors.with_live_methods([], turn=turn), check_doors.with_methods([], party, turn=turn)):
        wire = json.dumps(tail, ensure_ascii=False, separators=(",", ":")).encode()
        assert hashlib.sha256(wire).hexdigest() == expected
        assert hashlib.sha256(tail[-1]["content"].encode()).hexdigest() == (
            "f4f8b0138f27fe8642450b20ecc444bd74984a519636ac67baf23620e4777fb5" if keep else
            "dc6fbd568d8b12eb33b44f2d8eb649e71bd3d73170b961bbe2edaadef3ec43ae")

    # The workshop fixture has no lead. The hall has an active lead and an unrelated side lead.
    way = dict(label="Examine the door with the family crest", destinationLocationId="M01",
               recommendedLevel=4, until=dict(visited=["M02"]))
    atlas = SimpleNamespace(here="M01", waypoint=lambda w, **kw: ("Great Hall", [], True))
    main = [(None, {}, way)] if keep else []
    side = [(None, {}, dict(way, label="Other", recommendedLevel=1))] if keep else []
    monkeypatch.setattr(leads, "_rows", lambda *a: (main, side, atlas, 2, None))
    monkeypatch.setattr(leads, "_untaken", lambda *a: "Other work" if keep else None)
    args = (g.module, {}, party, {}, None, {}, ".")
    for snapshot, hashes in (
        (None, ["8665a3576e07c65d28275d23f9c4382200f28acdef76056d93263ed493e0d802",
                "3dde430a5515f62b146da21120ca6f4e0a2ff01ea62614c5f061b2d6f0517e01"]),
        (turn, ["c07ad710c89269be0226a4fd22b908ef9605e3af30a044487205ca6521973477"] * 2),
    ):
        notes = leads._notes(*args, door_turn=snapshot)
        if keep:
            assert [hashlib.sha256(n.split("(1) ")[1].split(" (2)")[0].encode()).hexdigest()
                    for n in notes] == hashes
        else:
            assert notes is None


@pytest.mark.parametrize("case", ["roll", "end", "fight", "followup", "failed", "other_face", "two"])
def test_door_ways_operation_and_redraft(door_pair, request, monkeypatch, case):
    """Run the draft, refusal, correction and acceptance with one frozen door view."""
    import hashlib
    import json
    from pathlib import Path
    from types import SimpleNamespace
    import main
    from core.ai.rolling_turn_ids import accept_player_turn
    from core.managers import check_doors, checks_runtime
    from utils.capture import live_provider_call

    bound = case in ("failed", "other_face", "two")
    g = request.getfixturevalue("keyed_pair") if case == "failed" else door_pair
    if case == "failed":
        g.pair["id"] = "d01"
        g.pair["faces"][0]["methods"][1]["stat"] = "check:dexterity"
        g.rooms[0]["doors"][0].update(name="Study Door", breakDC=20, lockDC=16)
        g.master.write_text(json.dumps(dict(areaId="SM001", locations=g.rooms)))
        g.live.write_bytes(g.master.read_bytes())
        g.install(g.pair)
    if case == "two":
        gate = dict(g.rooms[0]["doors"][0], name="West")
        g.rooms[0]["doors"].append(gate)
        g.rooms[0]["connectivity"].append("M03")
        g.rooms.append(dict(locationId="M03", connectivity=["M01"], doors=[gate]))
        second = dict(id="west", faces=[dict(f, locationId=a, to=b, doorIndex=i) for f, (a, b, i) in
                      zip(g.pair["faces"], [("M01", "M03", 2), ("M03", "M01", 0)])])
        g.master.write_text(json.dumps(dict(areaId="SM001", locations=g.rooms)))
        g.install(g.pair, second)
    if case == "fight":
        g.tracker(activeCombatEncounter="battle")

    scope = live_provider_call.LiveTurnScope()
    monkeypatch.setattr(live_provider_call, "get_live_turn_scope", lambda: scope)
    history = [dict(role="system", content="Rules")]
    binding = None
    if case == "roll" or bound:
        params = dict(doorId=g.pair["id"], methodId="force", dc=g.rooms[0]["doors"][0]["breakDC"])
        assert "pending" in g.asks(**(params if bound else {}))
        settled = checks_runtime.settle_pending_rolls("3", history)["settlement"]
        note = checks_runtime.check_results_note("test", settlement=settled)
        history.append(dict(role="system", content=note))
        binding = main._answered_check(settled, scope, None)
        assert binding and not settled.score.success
        if case == "other_face":
            g.tracker(currentLocationId="M02")
    party = json.loads(Path("party_tracker.json").read_bytes())
    history.append(accept_player_turn("Look", "Look", scope))
    end = case == "end"
    scope.lead_notes = main._turn_lead_notes(party, settles_roll=bool(binding),
                                             check_failed=bool(binding), campaign_end=end)
    monkeypatch.setattr(main, "_current_state_note", lambda: None)
    monkeypatch.setattr(main, "current_location_data", lambda *a, **kw: dict(g.rooms[0], description="A mill."))
    monkeypatch.setattr(main, "status_retrying", lambda *a: None)
    monkeypatch.setattr(main.status_manager, "update_status", lambda *a, **kw: None)
    calls = []

    def capture(task, *args, **kwargs):
        calls.append((task, kwargs["messages"]))
        if len(calls) == 1:
            g.install()
        reply = (dict(narration="Here.", actions=[]) if task == "T067" else
                 dict(valid=len(calls) > 2, reason="Try again.", category="other"))
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(reply)))])

    monkeypatch.setattr(main, "capture_and_fanout", capture)
    result = main._review_dm_candidate(
        None, accepted_history=history, player_input="Look", party=party, validation_prompt="Validate",
        npc_voice_batch=None, invocation_claim=None, live_turn_scope=scope, path_manager=None,
        location_graph=None, module_snapshot=dict(module_name=g.module, nodes={}, edges={}, validation_errors=[],
                                                 source_records=[], read_errors=[]),
        campaign_end=end, turn_roster={}, player_turn=case != "followup", answered_check=binding)
    assert result["status"] == "accepted"
    assert [task for task, _ in calls] == ["T067", "T065"] * 2
    for _, messages in calls:
        if case == "failed":
            # The two final messages of replay395 FAILEDND.body and FAILEDND.review.
            tail = json.dumps(messages[-2:], ensure_ascii=False, separators=(",", ":")).encode()
            assert hashlib.sha256(tail).hexdigest() == "4cd4e429dedc54dead4f026a5a59d5551f9bdc97e86a02e6abd28f87af9d72eb"
        elif case == "two":
            assert json.loads(messages[-3]["content"].splitlines()[0])["doorId"] == "crossing"
            assert messages[-2]["content"] == check_doors._ways({"force", "pick"}, False)
            assert json.loads(messages[-1]["content"].splitlines()[0])["doorId"] == "west"
        else:
            expected = ('{"doorId":"crossing","name":"A","locked":true,"methods":['
                        '{"methodId":"force","stat":"check:strength","dc":12},'
                        '{"methodId":"pick","stat":"skill:investigation","dc":15}]}')
            if case == "other_face":
                expected = expected.replace('"A"', '"C"')
            assert messages[-1] == dict(role="system", content=expected + "\n" + check_doors._METHOD_RULE)
            assert all(not m["content"].startswith("Engine note: This locked door") for m in messages)


@pytest.mark.parametrize("worker,fault", [
    ("T084", "healthy"), ("T084", "expired"),
    *[(task, error) for task in ("T084", "T085") for error in ("400", "503", "timeout")],
])
def test_restart_once_uncacheable_summary(door_pair, monkeypatch, tmp_path, worker, fault):
    """Count payloads received by real pipes, including compression workers."""
    import json
    import subprocess
    import sys
    import threading
    from pathlib import Path
    from types import SimpleNamespace

    import main
    from core.ai.rolling_turn_ids import accept_player_turn
    from core.combat import invocation
    from core.npc import voice_context
    from utils.capture import live_provider_call as live, review_restart as rr, waiting_child
    from utils.compression.conversation_compressor_parallel import ParallelConversationCompressor

    # These mock pipe answers must never reach the suite's capture writer.
    monkeypatch.setenv("NEQ_MULTI_MODEL_CAPTURE", "0")
    monkeypatch.setenv("NEQ_MODEL_CAPTURE_DIR", str(tmp_path / "capture"))
    monkeypatch.setenv("NEQ_MODEL_CAPTURE_CONFIG", str(tmp_path / "capture.json"))
    # The unchanged short summary is never cached. Every ordinary pass
    # therefore dispatches T084 from the compressor's thread pool.
    child = r"""
import json, pickle, sys
from pathlib import Path
p = pickle.loads(sys.stdin.buffer.read())
w = p["request_kwargs"]
task = w["task_id"]
i = int(sys.argv[1])
Path(str(i)).write_text(json.dumps([task, p["messages"]]))
if task == "T067":
    answer = dict(narration="draft " + str(i), actions=[])
elif task == "T065":
    answer = dict(valid=i == 19, reason="why" + str(i), category="other")
else:
    answer = dict(text="The mill (R01) was quiet on our last visit.")
e = dict(correlation=p["correlation"], kind="success", content=json.dumps(answer),
    task_id=task, provider="openai", model="m", usage={}, response_id="abc",
    usage_invocation_id=w.get("_usage_invocation_id"), finish_reason="stop", sent_messages=None)
if i == int(sys.argv[3]) and sys.argv[2] in ("400", "503", "timeout"):
    disposition, name, status = {
        "400": ("deterministic", "BadRequestError", 400),
        "503": ("retryable_http", "ServiceUnavailableError", 503),
        "timeout": ("retryable_transport", "APITimeoutError", None),
    }[sys.argv[2]]
    e.update(kind="error", content=None, disposition=disposition, error_class=name, http_status=status)
b = pickle.dumps(e)
sys.stdout.buffer.write(("E %d\n" % len(b)).encode() + b)
"""
    scope = live.LiveTurnScope()
    monkeypatch.setattr(live, "get_live_provider_scope", lambda: scope)
    monkeypatch.setattr(live, "get_live_turn_scope", lambda: scope)
    monkeypatch.setattr(invocation, "require_current_invocation", lambda *a: None)
    monkeypatch.setattr(main, "_current_state_note", lambda: None)
    monkeypatch.setattr(main, "current_location_data",
                        lambda *a, **kw: dict(door_pair.rooms[0], description="A mill."))
    monkeypatch.setattr(main, "status_retrying", lambda *a: None)
    monkeypatch.setattr(main.status_manager, "update_status", lambda *a, **kw: None)
    monkeypatch.setattr(waiting_child, "take", lambda *a: None)
    monkeypatch.setattr(waiting_child, "prepare", lambda *a, **kw: None)
    cycle = [worker, "T067"] + ([worker] if worker == "T085" else []) + ["T065"]
    fail_at = 5 * len(cycle) - (2 if worker == "T084" else 1)
    children, threads, reentered = [], [], []

    def start(*args, **kwargs):
        children.append(rr.active())
        return subprocess.Popen([sys.executable, "-c", child, str(len(children)), fault, str(fail_at)],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    monkeypatch.setattr(live, "_start_child", start)
    launch = threading.Thread.start

    def trace(thread, *args, **kwargs):
        if rr.active():
            threads.append(thread.name)
        return launch(thread, *args, **kwargs)

    monkeypatch.setattr(threading.Thread, "start", trace)

    def watch(obj, name):
        original = getattr(obj, name)

        def observed(*args, **kwargs):
            if rr.active():
                reentered.append(name)
            return original(*args, **kwargs)
        monkeypatch.setattr(obj, name, observed)

    watch(ParallelConversationCompressor, "process_conversation_history")
    watch(voice_context, "inject_voice_context")
    watch(waiting_child, "prepare")
    begin = rr.ReviewRestart.begin

    def at_boundary(review, stock):
        started = begin(review, stock)
        assert len(children) == 5 * len(cycle)
        assert scope.provider_failed.is_set() == (fault in ("400", "503", "timeout"))
        assert started == (fault in ("healthy", "expired"))
        if fault == "expired":
            review.deadline = 0
        return started

    monkeypatch.setattr(rr.ReviewRestart, "begin", at_boundary)
    history = [dict(role="system", content="Rules\n=== LOCATION SUMMARY ===\n\n"
                    "The mill (R01) was quiet on our last visit."), accept_player_turn("Look", "Look", scope)]
    if worker == "T085":
        # Keep the fixture at one request per pass despite the deliberately
        # unusable location block. Dispatch through the real second pool path.
        from functools import partial
        from utils.compression import conversation_compressor_parallel as compression
        monkeypatch.setattr(compression, "compress_location", partial(compression.compress_location, max_retries=0))
        history[0] = dict(role="assistant", content='Current Location:\n{"locationId":"R01"}')
    result = main._review_dm_candidate(
        None, accepted_history=history, player_input="Look", party=json.loads(Path("party_tracker.json").read_bytes()),
        validation_prompt="Validate", npc_voice_batch=SimpleNamespace(results=()),
        invocation_claim=SimpleNamespace(logical_invocation_id="a"), live_turn_scope=scope,
        path_manager=None, location_graph=None, module_snapshot=dict(module_name=door_pair.module, nodes={}, edges={},
        validation_errors=[], source_records=[], read_errors=[]), campaign_end=False, turn_roster={},
        player_turn=True, restart_allowed=True)
    stopped = fault != "healthy"
    sent = [json.loads(Path(str(i + 1)).read_bytes()) for i in range(len(children))]
    assert [task for task, _ in sent] == cycle * 5 + ["T067", "T065"] * (0 if stopped else 2)
    assert not (tmp_path / "capture").exists() and not (tmp_path / "capture.json").exists()
    assert not reentered and not hasattr(scope, "restart_owner")
    assert threads == ["live-provider-request", "live-provider-reader"] * (0 if stopped else 4)
    assert result["status"] == ("review_exhausted" if stopped else "accepted")
    if not stopped:
        assert sent[15] == sent[1]
        candidate = next(m for m in reversed(sent[16][1]) if m["role"] == "assistant")
        assert json.loads(candidate["content"])["narration"] == "draft 16"
        assert "why17" in str(sent[17]) and "why15" not in str(sent[17])


@pytest.mark.parametrize("visited, expected", [
    ("abc", " Places you know nearby: Tannery, North Landing."),
    ("ab", " Places you know nearby: Tannery."),
    ("a", ""),
    ("", ""),
    ("bc", " Places you know nearby: Tannery, North Landing."),
    ("abcdef", " Places you know nearby: Tannery, North Landing, Old Kiln."),
    ("bcdef", " Places you know nearby: Tannery, North Landing, Old Kiln, Market."),
])
def test_destination_fallback_offers_only_visited_neighbours(monkeypatch, visited, expected):
    import json
    import main
    from core.nql import occupants

    party = {"module": "Reed Isles", "worldConditions": {"currentLocationId": "a"}}
    places = ["Fish Quay", "Tannery", "North Landing", "Old Kiln", "Market", "West Bank"]
    snapshot = {"nodes": {k: {"location_name": v} for k, v in zip("abcdef", places)},
                "edges": {"a": list("abbacdef")}}
    live = {"map": {"visited": ["loc:Reed_Isles/" + k for k in visited]}}
    monkeypatch.setattr(occupants, "_load", lambda _: live)
    assert main._clarify_destination_candidate(party, snapshot) == json.dumps({
        "narration": "Where exactly do you want to go?" + expected, "actions": []})


def test_destination_fallback_without_map(monkeypatch):
    import main
    from core.nql import occupants

    monkeypatch.setattr(occupants, "_load", Mock(side_effect=OSError))
    assert main._clarify_destination_candidate({}, {}) == (
        '{"narration": "Where exactly do you want to go?", "actions": []}')


@pytest.mark.parametrize("case", [
    "road", "side trimmed", "main trimmed", "side only", "here", "no road",
    "ambiguous first", "ambiguous later", "ambiguous goal", "old save", "combat",
    "changed stamp", "different module", "different origin", "missing current", "malformed",
    "hidden first", "hidden middle", "hidden goal", "both disclosed", "reverse only",
    "walked", "opened", "unreadable marks", "unreadable journal",
])
def test_destination_question_uses_only_the_frozen_public_road(case, monkeypatch):
    import json
    import main
    from utils import quest_leads as leads, quest_record, quest_parts
    from utils.capture import live_provider_call as live
    from core.managers import check_doors

    party = dict(module="Copper Hills", worldConditions=dict(currentLocationId="a"))
    scope = live.LiveTurnScope()
    scope.clarification_road = ("Copper_Hills", "a", "Stale", "Old")
    monkeypatch.setattr(live, "get_live_turn_scope", lambda: scope)
    monkeypatch.setattr(check_doors, "for_turn", lambda *a, **k: None)
    monkeypatch.setattr(quest_record, "module_plot", lambda *a, **k: {})
    monkeypatch.setattr(main, "_turn_ways", lambda *a, **k: None)
    monkeypatch.setattr(leads, "who", lambda *a: None)
    monkeypatch.setattr(quest_parts, "notes", lambda *a: None)
    atlas = object.__new__(leads._Atlas)
    atlas.here = "a"
    atlas.module = "Copper_Hills"
    atlas.nodes = {k: {"location_data": {}} for k in "abcd"}
    atlas.snapshot = {"openDoorEdges": [["a", "b"]] if case == "opened" else []}
    atlas.live = {}
    marks = {"hidden first": [("a", "b")], "hidden middle": [("b", "d")],
             "hidden goal": [("d", "c")], "reverse only": [("b", "a")],
             "walked": [("a", "b")], "opened": [("a", "b")]}
    if case == "walked":
        atlas.live["journal"] = {"entries": [
            dict(id="journal:Copper_Hills/1/" + kind, kind=kind, place="loc:Copper_Hills/" + room)
            for kind, room in (("departure", "b"), ("arrival", "a"))]}
    if case == "unreadable journal":
        atlas.live["journal"] = {"entries": [{}]}
    from utils import completed_scenes
    records = [{"from": a, "to": b, "quiet": True} for a, b in marks.get(case, [])]
    monkeypatch.setattr(completed_scenes, "authored_field",
                        Mock(side_effect=OSError) if case == "unreadable marks" else lambda *a: records)
    atlas.with_area = dict(a="Cooling Yard", b="Hammer Bridge", c="Upper Smithy", d="Market")
    if case.startswith("ambiguous"):
        del atlas.with_area[{"ambiguous first": "b", "ambiguous later": "d", "ambiguous goal": "c"}[case]]
    way = dict(label="Follow the ore", destinationLocationId="a" if case == "here" else "c",
               road=[] if case == "no road" else ["b", "d", "c"])
    side = dict(label="Trade", destinationLocationId="d", road=["d"])
    if case == "both disclosed":
        way["road"] = ["b", "c"]
    primary = [] if case == "side only" else [(None, {}, way)]
    rows = (primary, [(None, {}, side)], atlas, 2, [])
    monkeypatch.setattr(leads, "_rows", lambda *a: None if case == "old save" else rows)
    monkeypatch.setattr(leads, "_untaken", lambda *a: None)
    if case == "combat":
        party["worldConditions"]["activeCombatEncounter"] = "fight"
    if case == "main trimmed":
        monkeypatch.setattr(leads, "MAX_NOTE", 1)
    if case == "side trimmed":
        side["label"] = "x" * leads.MAX_NOTE

    def read(module, plot, root, build):
        notes = build(module, plot, party, {}, None, {}, root)
        return None if case == "changed stamp" else notes

    monkeypatch.setattr(leads, "_read", read)
    scope.lead_notes = main._turn_lead_notes(party, settles_roll=False, check_failed=False, campaign_end=False)
    if case in ("road", "side trimmed", "hidden first", "hidden middle", "hidden goal",
                "unreadable marks", "unreadable journal"):
        assert all("The road from here: Hammer Bridge, then Market." in text for text in scope.lead_notes)
    atlas.with_area.clear()
    if case == "different module":
        party["module"] = "Other"
    if case == "different origin":
        party["worldConditions"]["currentLocationId"] = "b"
    if case == "malformed":
        scope.clarification_road = ("Copper_Hills", "a", None, "Bad")
    facts = dict(playerInput="I go through that arch toward the other smith.",
                 currentPlace="" if case == "missing current" else "Cooling Yard", visitedNeighbours=["Kiln Steps"])
    messages = main._destination_question_messages(facts, party, scope.clarification_road)
    assert [m["role"] for m in messages] == ["system", "user", "system"]
    assert messages[0]["content"].endswith('Return exactly this JSON object: {"narration":"<your question>","actions":[]}.')
    assert messages[1]["content"] == json.dumps(facts)
    expected = ("When asking where to go, name only the supplied places. "
                "Say nothing about what lies beyond or between them.")
    if case in ("road", "side trimmed", "both disclosed", "reverse only", "walked", "opened"):
        expected = ("Engine note: The party knows the way toward Upper Smithy starts at Hammer Bridge. "
                    "Offer that first stop by name in your question, not the current place. "
                    "Do not assume the player has chosen it. If the player also asked a companion a question, "
                    "let the companion answer briefly before you ask, without claiming to know what lies ahead. " + expected)
    assert messages[2]["content"] == expected


@SMITHS
@pytest.mark.parametrize("case", ["accept", "ask", "wrong field", "action"])
def test_destination_question_one_helper_no_action(bargain, monkeypatch, case):
    import json
    import main
    from types import SimpleNamespace
    from utils.capture.live_provider_call import LiveTurnScope
    from utils.path_encounter_analyzer import build_active_module_snapshot

    game = bargain
    scope = LiveTurnScope()
    scope.lead_notes = ("First", "Second")
    scope.clarification_road = (game.party["module"].replace(" ", "_"),
                                game.party["worldConditions"]["currentLocationId"], "Pier", "Beacon")
    calls = []
    monkeypatch.setattr(main, "_known_clarification_places", lambda *a: ("Yard", []))
    monkeypatch.setattr(main, "_get_live_ai_response", lambda *a, **k: '{"narration":"Wait.","actions":[]}')
    monkeypatch.setattr(main, "status_retrying", lambda *a: None)
    monkeypatch.setattr(main.status_manager, "update_status", lambda *a, **k: None)

    def answer(task, *args, **kw):
        calls.append(task)
        if task == "T065":
            obj = dict(valid=case == "accept", category="none" if case == "accept" else "ungrounded_destination",
                       reason="Test")
        else:
            assert task == "T132" and "toward Beacon starts at Pier." in kw["messages"][-1]["content"]
            obj = dict(narration="Which way?", actions=[])
            if case == "wrong field":
                obj["question"] = obj.pop("narration")
            if case == "action":
                obj["actions"].append({"action": "transitionLocation"})
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(obj)))])

    monkeypatch.setattr(main, "capture_and_fanout", answer)
    result = main._review_dm_candidate(
        None, accepted_history=[], player_input="Onward.", party=game.party, validation_prompt="Validate",
        npc_voice_batch=None, invocation_claim=None, live_turn_scope=scope, path_manager=None, location_graph=None,
        campaign_end=False, player_turn=True, module_snapshot=build_active_module_snapshot(game.module, roster=False))
    assert calls == (["T065"] if case == "accept" else ["T065", "T132"])
    assert result["status"] == "accepted" and result["approved_transition_plan"] is None
    expected = {"accept": "Wait.", "ask": "Which way?"}.get(case, "Where exactly do you want to go?")
    assert json.loads(result["candidate"]) == {"narration": expected, "actions": []}
