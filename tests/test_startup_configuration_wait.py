"""Configuration wait and terminal controls without loading operator config."""
import ast
import io
import json
from pathlib import Path
import sys
import re
import threading
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from utils import startup_provider_recovery as recovery
from utils.capture import live_provider_call as live


@pytest.mark.parametrize('status,fragment', [(401, 'API key'), (403, 'permissions'), (402, 'credits')])
def test_actionable_status_without_provider_prose(status, fragment):
    exc = SimpleNamespace(http_status=status, envelope={'message': 'irrelevant prose'})
    text = recovery.configuration_required_message(exc)
    assert fragment in text and 'Settings' in text and 'retained' in text


@pytest.mark.parametrize('status', [None, 400, 429, 500])
def test_other_status_does_not_become_configuration_required(status):
    assert recovery.configuration_required_message(SimpleNamespace(http_status=status)) is None


def test_detached_wait_survives_presentation_failure_and_remains_cancellable():
    scope = live.LiveTurnScope()
    emitted = threading.Event()
    failures = []
    revision = recovery.configuration_revision('lmstudio')
    def emit(_message):
        emitted.set()
        raise OSError('Fixture client disconnected')
    def wait():
        try:
            recovery.wait_for_configuration('lmstudio', revision, scope, 'Retained setup', emit)
        except live.LiveProviderSuperseded as exc:
            failures.append(exc)
    worker = threading.Thread(target=wait)
    worker.start()
    try:
        assert emitted.wait(timeout=2)
        assert worker.is_alive() and scope.controls_open
        assert live.get_live_turn_scope() is None
        scope.request_supersession('restore')
    finally:
        scope.request_supersession('restore')
        worker.join(timeout=2)
    assert not worker.is_alive() and len(failures) == 1


def console_handback(inputs):
    source = ast.parse((ROOT / 'utils/startup_wizard.py').read_text(encoding='utf-8'))
    nodes = [node for node in source.body if getattr(node, 'name', None) in
             {'StartupCancelled', '_startup_configuration_handback'}]
    events = []
    answers = iter(inputs)
    namespace = {'web_mode': False, 'input': lambda _prompt: next(answers),
                 '_emit_startup_phase': events.append,
                 'status_manager': SimpleNamespace(update_status=lambda *a: None)}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), 'utils/startup_wizard.py', 'exec'), namespace)
    return namespace, events


def test_terminal_retry_is_explicit_and_does_not_rewrite_choices():
    namespace, events = console_handback(['invalid option', 'quit', 'exit', 'retry'])
    scope = live.LiveTurnScope()
    before = recovery.configuration_revision('lmstudio')
    assert namespace['_startup_configuration_handback'](
        live.LiveProviderCompletedError('T092', {'http_status': 401}), 'lmstudio', before, scope)
    assert recovery.configuration_revision('lmstudio') != before
    assert events == ['startup_configuration_required']
    assert scope.controls_open and not scope.is_superseded()


@pytest.mark.parametrize('answer', ['cancel'])
def test_terminal_cancellation_propagates_to_existing_startup_owner(answer):
    namespace, _ = console_handback([answer])
    before = recovery.configuration_revision('lmstudio')
    with pytest.raises(namespace['StartupCancelled']):
        namespace['_startup_configuration_handback'](
            live.LiveProviderCompletedError('T092', {'http_status': 403}),
            'lmstudio', before, live.LiveTurnScope())
    assert recovery.configuration_revision('lmstudio') == before


def test_actual_web_marker_keeps_startup_in_progress_without_game_started():
    source = ast.parse((ROOT / 'web/web_interface.py').read_text(encoding='utf-8'))
    node = next(node for node in source.body if isinstance(node, ast.ClassDef) and node.name == 'WebOutputCapture')
    events = []
    namespace = {'json': json, 're': re,
                 'startup_handoff_active': True, 'startup_ready_emitted': False,
                 'startup_phase': 'startup_review',
                 'socketio': SimpleNamespace(emit=lambda *a: events.append(a))}
    exec(compile(ast.Module(body=[node], type_ignores=[]), 'web/web_interface.py', 'exec'), namespace)
    output = namespace['WebOutputCapture'](None, io.StringIO())
    output.write('STARTUP_MARKER: {"phase":"startup_configuration_required"}\n')
    assert namespace['startup_handoff_active']
    assert not namespace['startup_ready_emitted']
    assert events == [('startup_status', {'status': 'in_progress', 'phase': 'startup_configuration_required'})]


@pytest.fixture
def notice_start(tmp_path, monkeypatch):
    import os
    from utils.file_operations import safe_read_json

    monkeypatch.chdir(tmp_path)
    tree = ast.parse((ROOT / "main.py").read_bytes())
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef)
                 and n.name in {"_show_module_refusals", "_module_not_joined_line", "_module_label",
                                "_module_display_title"}]
    notices = []

    def start(rows, accepting=True, playing=""):
        def show(line, **kwargs):
            if accepting:
                notices.append((line, kwargs))
            return accepting

        ns = dict(show_player_notice=show, safe_read_json=safe_read_json, os=os)
        exec(compile(ast.Module(functions, []), "main.py", "exec"), ns)
        ns["_show_module_refusals"](rows, playing)

    return start, notices


def test_unavailable_check_delivered_once_per_adventure_across_starts(notice_start):
    start, notices = notice_start
    row = dict(module="The_Thornwood_Watch", cause="check_unavailable")
    start([row], accepting=False)
    start([row, row, dict(row, module="Keep_of_Doom")])
    assert len(notices) == 2 and all(options.get("session_only") for _, options in notices)
    start([row])
    assert len(notices) == 2
    start([dict(row, cause="check_refused")])
    assert len(notices) == 3 and not notices[-1][1]


def test_an_unchecked_adventure_being_played_needs_no_line(notice_start):
    # #2577: the check only opens the way into an adventure from another one.
    start, notices = notice_start
    folder = Path("modules/The_Three_Forges")
    folder.mkdir(parents=True)
    (folder / "module_context.json").write_text(json.dumps({"module_name": "The Smith's Three Forges"}))
    rows = [dict(module=name, cause="check_unavailable") for name in ("The_Salt_Road", "The_Three_Forges")]
    start(rows, playing="The_Salt_Road")
    assert [line for line, _ in notices] == [
        "The way to The Smith's Three Forges isn\u2019t open yet. We\u2019ll try again next time you start."]
    # Nothing was told of the one being played, so it is told once the party plays another.
    start(rows, playing="The_Three_Forges")
    assert len(notices) == 2 and "The Salt Road" in notices[-1][0]
    start([dict(rows[0], cause="check_refused")], playing="The_Salt_Road")
    assert len(notices) == 3


@pytest.mark.parametrize("winerror", [5, 32])
def test_notice_replacement_refusal_does_not_retry(notice_start, monkeypatch, winerror):
    import os
    start, notices = notice_start
    path = Path(".module-check-notices.json")
    if winerror == 5:
        path.mkdir()
    attempts = []

    def refuse(source, dest):
        attempts.append(dest)
        if len(attempts) > 1:
            pytest.fail("optional notice retried replacement")
        exc = PermissionError()
        exc.winerror = winerror
        raise exc

    monkeypatch.setattr(os, "replace", refuse)
    row = dict(module="Demo", cause="check_unavailable")
    start([row, row])
    assert len(notices) == len(attempts) == 1
    assert not path.is_file()
    assert not list(path.parent.glob(path.name + "?*"))


def test_notice_skips_held_lock(notice_start):
    from utils.file_operations import atomic_writer
    start, notices = notice_start
    path = Path(".module-check-notices.json")
    ready, release = threading.Event(), threading.Event()

    def hold():
        atomic_writer.acquire_lock(path)
        try:
            ready.set()
            release.wait(3)
        finally:
            atomic_writer.release_lock(path)

    holder = threading.Thread(target=hold)
    holder.start()
    row = dict(module="Demo", cause="check_unavailable")
    try:
        assert ready.wait(3)
        start([row])
        assert holder.is_alive() and not path.exists()
    finally:
        release.set()
        holder.join()
    start([row])
    start([row])
    assert len(notices) == 2


def test_no_annotation_needs_a_python_newer_than_3_9():
    """Python 3.9 evaluates `int | None` when it imports the file, and stops there, unless the file defers annotations."""
    files = [*ROOT.glob("*.py"), *(path for folder in ("core", "utils", "updates", "web") for path in (ROOT / folder).rglob("*.py"))]
    assert len(files) > 200
    found = []
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        if any(isinstance(node, ast.ImportFrom) and node.module == "__future__"
               and any(name.name == "annotations" for name in node.names) for node in tree.body):
            continue
        written = [getattr(node, field, None) for node in ast.walk(tree) for field in ("annotation", "returns")]
        found += ["%s:%d" % (path.relative_to(ROOT), part.lineno) for note in written if isinstance(note, ast.AST)
                  for part in ast.walk(note) if isinstance(part, ast.BinOp) and isinstance(part.op, ast.BitOr)]
    assert found == []
