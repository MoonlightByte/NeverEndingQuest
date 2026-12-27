"""Real WebInput/status-manager boundary; no network, model, or player files."""
import ast
import queue
import sys
import threading
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def runtime(monkeypatch):
    from core.managers import status_manager as sm

    provider = ModuleType('utils.capture.live_provider_call')
    provider.LiveProviderSuperseded = type('LiveProviderSuperseded', (Exception,), {})
    provider.superseded = False
    def boundary():
        if provider.superseded:
            raise provider.LiveProviderSuperseded('restore accepted')
        return False
    provider.service_live_input_boundary = boundary
    provider.get_live_turn_scope = lambda: None
    monkeypatch.setitem(sys.modules, provider.__name__, provider)
    manager = sm.StatusManager()
    events = []
    manager.set_callback(lambda text, busy: events.append(busy))
    monkeypatch.setattr(sm, 'status_manager', manager)
    monkeypatch.setattr(sm, '_input_poll_hook', None)
    paused = [False]
    source = ROOT / 'web/web_interface.py'
    # The reader checks every queued value against the real surrender button type.
    nodes = [n for n in ast.parse(source.read_text(encoding='utf-8')).body
             if isinstance(n, ast.ClassDef) and n.name in ('_HeroYieldClick', 'WebInput')]
    env = {'queue': queue, '_opening_action_notice': None, '_web_gameplay_paused': lambda: paused[0]}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), 'exec'), env)
    return SimpleNamespace(sm=sm, manager=manager, events=events, provider=provider,
                           paused=paused, Input=env['WebInput'])


def test_quest_handback_reopens_parked_input_and_accepts_next_command(runtime):
    r = runtime
    q = queue.Queue()
    entered, finish, ready = threading.Event(), threading.Event(), threading.Event()
    def hook():
        r.sm.status_updating_plot()  # actual status used by startup updatePlot
        entered.set()
        assert finish.wait(3)
        r.sm.set_input_poll_hook(None)
    r.sm.set_input_poll_hook(hook)
    r.manager.set_callback(lambda text, busy: (r.events.append(busy), ready.set() if entered.is_set() and not busy else None))
    result = []
    worker = threading.Thread(target=lambda: result.append(r.Input(q).readline()))
    worker.start()
    try:
        assert entered.wait(3)
        assert r.manager.is_processing()  # cannot unlock during quest application
        assert not ready.is_set()
        finish.set()
        assert ready.wait(3), 'completed welcome left command box locked'
        q.put('Look around')
        worker.join(3)
        assert not worker.is_alive() and result == ['Look around\n']
        assert r.events == [False, True, False]
        # A real subsequent turn still owns its busy state; no timer clears it.
        r.sm.status_processing_ai()
        assert r.manager.is_processing()
    finally:
        finish.set()
        q.put(None)
        worker.join(3)


@pytest.mark.parametrize('stop', ['paused', 'superseded'])
def test_lifecycle_control_during_handback_does_not_reopen_input(runtime, stop):
    r = runtime
    def hook():
        r.sm.status_updating_plot()
        if stop == 'paused':
            r.paused[0] = True
        else:
            r.provider.superseded = True
    r.sm.set_input_poll_hook(hook)
    with pytest.raises(r.provider.LiveProviderSuperseded):
        r.Input(queue.Queue()).readline()
    assert r.events == [False, True]


def test_idle_poll_does_not_flood_status_events(runtime):
    r = runtime
    q = queue.Queue()
    polls = []
    def hook():
        polls.append(1)
        if len(polls) == 2:
            q.put('Inventory')
    r.sm.set_input_poll_hook(hook)
    assert r.Input(q).readline() == 'Inventory\n'
    assert r.events == [False]


def test_startup_reclaims_callback_before_a_fast_worker_can_report_ready(monkeypatch):
    from contextlib import ExitStack
    from core.managers import status_manager as sm

    monkeypatch.setattr(sm, 'status_manager', sm.StatusManager())
    source = ROOT / 'web/web_interface.py'
    node = next(n for n in ast.parse(source.read_text(encoding='utf-8')).body
                if isinstance(n, ast.FunctionDef) and n.name == 'handle_start_game')
    node.decorator_list = []
    events = []
    callbacks = []
    details = []
    def start():
        # #1271: the web hears whole publications only, reclaimed before start.
        assert callbacks == [None]
        assert len(details) == 2 and details[-1] is emit_detail
        events.append('ready')
    emit_detail = lambda *args: None
    env = dict(game_thread=None, _web_gameplay_paused=lambda: False, ExitStack=ExitStack,
               startup_handoff_active=False, startup_ready_emitted=False, startup_phase='',
               _game_thread_running=lambda: False, _game_start_lock=threading.Lock(),
               _ui_operation_lock=threading.Lock(), _ui_operations={'restore': None},
               _restore_pauses_gameplay=lambda state: False,
               uninstall_debug_interceptor=lambda: None,
               sys=SimpleNamespace(stdout=None, stderr=None, stdin=None),
               WebOutputCapture=lambda *a, **kw: None,
               debug_output_queue=None, original_stdout=None, original_stderr=None,
               WebInput=lambda q: None, user_input_queue=None,
               get_player_output_sink=lambda: None, set_player_output_sink=lambda sink: None,
               _queue_safe_player_output=None,
               set_status_callback=callbacks.append, set_detail_callback=details.append,
               emit_status_detail=emit_detail,
               _recover_message_cache=lambda: ([], None),
               threading=SimpleNamespace(current_thread=threading.current_thread,
                                         Thread=lambda **kw: SimpleNamespace(start=start)),
               run_game_loop=lambda: None,
               emit=lambda event, payload: events.append(payload.get('phase', event)))
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), 'exec'), env)
    env['handle_start_game']()
    assert events == ['launching', 'ready']


def test_wait_after_the_turn_reply_is_marked_typed_not_answering(monkeypatch):
    """A wait published after the turn's narration is on screen carries the
    typed afterReply flag, so the page does not say the DM is still answering."""
    from core.managers.status_manager import wait_payload
    from utils.capture import live_provider_call as lpc

    record = {"purpose": "turn", "taskId": "T016", "startedAt": 10.0, "phase": None}
    assert "afterReply" not in wait_payload(record, now=11.0)
    assert wait_payload(dict(record, afterReply=True), now=11.0)["afterReply"] is True

    scope = lpc.LiveTurnScope()
    assert scope.reply_shown is False
    monkeypatch.setattr(lpc, "_active_scope", scope)
    lpc.mark_turn_reply_shown()
    assert scope.reply_shown is True
    # A new player turn opens a new scope: its answer is not marked.
    assert lpc.LiveTurnScope().reply_shown is False
    monkeypatch.setattr(lpc, "_active_scope", None)
    lpc.mark_turn_reply_shown()  # no turn: nothing to mark, no error


def test_after_reply_flag_only_for_finishing_work_never_for_narration_tasks():
    """Finishing work after the reply (T016, T015, T085) is marked; a wait whose
    result is narration (a follow-up reply, the post-combat wrap-up: T067 and
    its review, route and voices) keeps the answering line. Old scopes and
    old records without the field read as not marked."""
    from types import SimpleNamespace
    from utils.capture import live_provider_call as lpc

    shown = lpc.LiveTurnScope(reply_shown=True)
    for task in sorted(lpc._FINISHING_TASK_IDS):
        assert lpc._after_reply_wait(task, "turn", shown) is True
    assert lpc._FINISHING_TASK_IDS == {"T016", "T015", "T020", "T085", "T049", "T079", "T078", "T107"}
    for task in ("T067", "T065", "T114", "T082", "T112", "T013", "T063", "T064", "T132", "T133",
                 "T045", "T105", "T090", "T999", None):
        assert lpc._after_reply_wait(task, "turn", shown) is False  # incl. legacy T045 and unknown ids
    # An advisory child reads its parent turn.
    assert lpc._after_reply_wait("T085", "turn", SimpleNamespace(parent=shown)) is True
    assert lpc._after_reply_wait("T016", "combat", shown) is False
    assert lpc._after_reply_wait("T016", "turn", lpc.LiveTurnScope()) is False
    # A scope object without the field (older parent) and no scope at all.
    assert lpc._after_reply_wait("T016", "turn", SimpleNamespace(phase="PRE_MUTATION")) is False
    assert lpc._after_reply_wait("T016", "turn", None) is False
