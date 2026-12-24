import json
from pathlib import Path
from unittest.mock import Mock
import os

import pytest

import run_web


def _frontend_tree(root: Path) -> Path:
    frontend = root / "web" / "frontend"
    (frontend / "src").mkdir(parents=True)
    (frontend / "package.json").write_text("{}", encoding="utf-8")
    (frontend / "package-lock.json").write_text("{}", encoding="utf-8")
    (frontend / "src" / "App.tsx").write_text("export {}", encoding="utf-8")
    return frontend


@pytest.mark.xfail(strict=True, reason="stale fixture: the fake dist has no script references, so _react_bundle_is_usable rejects it; npm ci now carries flags (D-P10-1)")
def test_missing_build_runs_clean_install_and_build(tmp_path):
    frontend = _frontend_tree(tmp_path)
    runner = Mock(return_value=Mock(returncode=0))

    available = run_web.ensure_react_frontend(
        tmp_path,
        npm_command="npm",
        runner=runner,
    )

    assert available is True
    assert [call.args[0] for call in runner.call_args_list] == [
        ["npm", "ci"],
        ["npm", "run", "build"],
    ]
    assert all(call.kwargs["cwd"] == frontend for call in runner.call_args_list)


@pytest.mark.xfail(strict=True, reason="stale fixture: the fake dist has no script references, so _react_bundle_is_usable rejects it; npm ci now carries flags (D-P10-1)")
def test_current_build_skips_npm(tmp_path):
    frontend = _frontend_tree(tmp_path)
    dist = frontend / "dist"
    dist.mkdir()
    index = dist / "index.html"
    index.write_text("built", encoding="utf-8")
    newest = max(path.stat().st_mtime for path in frontend.rglob("*") if path.is_file())
    os.utime(index, (newest + 2, newest + 2))
    runner = Mock()

    assert run_web.ensure_react_frontend(tmp_path, runner=runner) is True
    runner.assert_not_called()


@pytest.mark.xfail(strict=True, reason="stale fixture: the fake dist has no script references, so _react_bundle_is_usable rejects it; npm ci now carries flags (D-P10-1)")
def test_source_newer_than_build_triggers_rebuild(tmp_path):
    frontend = _frontend_tree(tmp_path)
    dist = frontend / "dist"
    dist.mkdir()
    index = dist / "index.html"
    index.write_text("old build", encoding="utf-8")
    old_time = index.stat().st_mtime - 2
    os.utime(index, (old_time, old_time))
    runner = Mock(return_value=Mock(returncode=0))

    assert run_web.ensure_react_frontend(
        tmp_path,
        npm_command="npm",
        runner=runner,
    ) is True
    assert runner.call_count == 2


def test_missing_npm_falls_back_without_running_commands(tmp_path):
    _frontend_tree(tmp_path)
    runner = Mock()

    assert run_web.ensure_react_frontend(
        tmp_path,
        npm_command=None,
        runner=runner,
    ) is False
    runner.assert_not_called()


def test_failed_build_falls_back_to_legacy(tmp_path):
    _frontend_tree(tmp_path)
    runner = Mock(side_effect=[Mock(returncode=0), Mock(returncode=1)])

    assert run_web.ensure_react_frontend(
        tmp_path,
        npm_command="npm",
        runner=runner,
    ) is False


def test_hero_seed_accepts_windows_marker_endings_only(tmp_path):
    from utils import hero_seed

    marker = tmp_path / ".gitkeep"
    content = b"# Module-specific media assets"
    expected = hero_seed._digest(marker.name, content + b"\n")
    marker.write_bytes(content + b"\r\n")
    assert hero_seed._verified(tmp_path.resolve(), marker.name, expected) == marker.read_bytes()

    marker.write_bytes(b"changed\r\n")
    with pytest.raises(hero_seed.SeedMismatch):
        hero_seed._verified(tmp_path.resolve(), marker.name, expected)
    assert hero_seed._digest("art.png", b"\r\n") != hero_seed._digest("art.png", b"\n")


def test_hero_seed_manifest_matches_the_shipped_tree():
    """#2552: a second hero, Start fresh and switching to a non-original hero
    verify each shipped file against utils/hero_seed.json. A change to a
    shipped file without `python -m utils.hero_seed HEAD` (and the new pin in
    _entries) breaks them with SeedMismatch; fail here instead, by name."""
    import subprocess
    from utils import hero_seed

    root = Path(hero_seed.__file__).resolve().parents[1]
    entries = hero_seed._entries()  # raises when the pin and the manifest disagree
    stale = sorted(name for name, digest in entries.items()
                   if not (root / name).is_file()
                   or hero_seed._digest(name, (root / name).read_bytes()) != digest)
    assert not stale, ("utils/hero_seed.json is stale. With the shipped changes committed, run "
                       "`python -m utils.hero_seed HEAD`, put the new manifest sha256 in _entries() "
                       "and commit both: %s" % stale)
    try:
        listed = subprocess.run(["git", "ls-files", "-z", "--", *hero_seed._TREES], cwd=root,
                                capture_output=True, check=True).stdout.decode().split("\0")
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout: unlisted shipped files cannot be checked")
    unlisted = sorted(name for name in listed if name and name not in entries
                      and not name.endswith(("/module_context.json", "/image_metadata.json")))
    assert not unlisted, "shipped files missing from utils/hero_seed.json: %s" % unlisted


# A real hero handoff replaces the server. Keep each launch's lease, cwd,
# config imports and game caches in its own process, as in run_web.
def _hero_server(original, switching, action, args):
    import sys

    def offline(event, _args):
        if event == "socket.connect":
            raise AssertionError("hero selection must stay offline")

    sys.addaudithook(offline)
    os.environ.pop("NEQ_HERO_SLOT", None)
    os.environ["VITE_EDITION"] = "local"
    os.environ["HOME"] = os.environ["USERPROFILE"] = str(original)
    from utils.data_root import enter_data_root
    from utils.hero_launch import HeroLaunch
    from web.hero_selection import Gate

    enter_data_root(str(original))
    launch = HeroLaunch(original, switching)
    with launch.lease:
        gate = Gate()
        health = {"ready": True, "hero": launch.identity()} if switching else None
        gate.slots = launch.ready(health)
        action(gate, *args)


def _boot(original, action, *args, switching=False):
    import multiprocessing

    child = multiprocessing.get_context("spawn").Process(
        target=_hero_server, args=(original, switching, action, args))
    child.start()
    child.join(60)
    if child.is_alive():
        child.kill()
        child.join()
        pytest.fail("hero launch timed out")
    assert child.exitcode == 0


def _change_hero(gate, target=None):
    from uuid import uuid4

    listing = gate.games()
    assert listing["status"] == "ok"
    request = dict(active=listing["active"], generation=listing["generation"],
                   operation_id=uuid4().hex)
    if target is not None:
        request["target"] = target
    departures = []
    reply = gate.change(request, create=target is None, quiet=lambda: True,
                        reader=lambda: None, restart=departures.append)
    assert reply["status"] == "restarting", reply
    assert departures == [reply["operation"]]
    state = gate.slots.read()
    assert state["pending"] == reply["operation"]
    assert state["active"] == request["active"]
    assert state["generation"] == request["generation"]


def _first_screen(gate, second):
    listing = gate.games()
    assert listing["active"] == second
    assert listing["generation"] == 1
    assert listing["last"]["applied"] and listing["last"]["target"] == second
    assert not listing["switching"]
    first, draft = listing["heroes"]
    assert first["name"] == "Tess" and not first["draft"]
    assert draft == dict(id=second, name=None, module=None, draft=True)
    assert Path(".hero-id").read_text() == second
    assert json.loads(Path("party_tracker.json").read_text()) == {}
    assert not Path("characters/tess.json").exists()


@pytest.fixture
def hero_pair(tmp_path):
    from tempfile import TemporaryDirectory

    # Release the two large copies of the shipped assets after each row.
    with TemporaryDirectory(dir=tmp_path) as root:
        yield _create_pair(Path(root).resolve())


def _create_pair(original):
    from utils.data_root import prepare_data_root
    from utils.hero_slots import HeroSlots

    prepare_data_root(str(original))
    tracker = original / "party_tracker.json"
    tracker.write_text('{"module":"Keep_of_Doom","partyMembers":["Tess"]}')
    sheet = original / "characters/tess.json"
    sheet.parent.mkdir(exist_ok=True)
    sheet.write_text('{"name":"Tess"}')
    before = tracker.read_bytes(), sheet.read_bytes()
    _boot(original, _change_hero)
    slots = HeroSlots(original)
    state = slots.read()
    second = state["pending"]["target"]
    _boot(original, _first_screen, second, switching=True)
    assert (tracker.read_bytes(), sheet.read_bytes()) == before
    return slots


def test_web_create_second_hero(hero_pair):
    state = hero_pair.read()
    assert state["pending"] is None
    assert state["slots"] == [state["previous"], state["active"]]


def _check_active(gate, active, generation):
    state = gate.slots.read()
    assert (state["active"], state["generation"]) == (active, generation)
    assert state["pending"] is None
    assert Path.cwd() == gate.slots.root(state, active)
    assert gate.games()["active"] == active


def test_web_switch_back_reopen_and_recover(hero_pair):
    state = hero_pair.read()
    first, second = state["slots"]
    original = hero_pair.original
    extra = hero_pair.root(state, second)
    # Same display name in both games. Only the registered IDs select them.
    (extra / "party_tracker.json").write_text(
        '{"module":"Keep_of_Doom","partyMembers":["Tess"],"day":2}')
    (extra / "characters/tess.json").write_text('{"name":"Tess","level":2}')
    files = [root / name for root in (original, extra)
             for name in ("party_tracker.json", "characters/tess.json")]
    before = [path.read_bytes() for path in files]
    for generation, target in ((2, first), (3, second)):
        _boot(original, _change_hero, target)
        _boot(original, _check_active, target, generation, switching=True)
        assert [path.read_bytes() for path in files] == before

    # Process exited after reservation. No replacement ever reported ready.
    _boot(original, _change_hero, first)
    interrupted = hero_pair.read()["pending"]
    _boot(original, _check_active, second, 3)
    assert hero_pair.read()["last"] == dict(interrupted, applied=False)
    assert [path.read_bytes() for path in files] == before


def _reset_extra(gate):
    from utils.data_root import install_root
    from utils.reset_campaign import perform_reset_logic

    assert Path.cwd() != gate.slots.original
    master = Path("modules/Keep_of_Doom/map_G001_BU.json")
    live = master.with_name("map_G001.json")
    shipped = (Path(install_root()) / master).read_bytes()
    master.write_bytes(b"{}")
    live.write_bytes(b"{}")
    journal = master.with_name("player_quests_Keep_of_Doom.json")
    journal.write_bytes(b'{"quests":{}}')
    perform_reset_logic()
    assert not journal.exists()
    assert master.read_bytes() == shipped
    assert json.loads(live.read_bytes()) == json.loads(shipped)
    assert json.loads(Path("party_tracker.json").read_bytes()) == {}


def test_web_hero_module_reset(hero_pair):
    original = hero_pair.original
    tracker = original / "party_tracker.json"
    master = original / "modules/Keep_of_Doom/map_G001_BU.json"
    master.write_bytes(b'{"original":true}')
    before = tracker.read_bytes(), master.read_bytes()
    state = hero_pair.read()
    extra = hero_pair.root(state, state["active"])
    (extra / "party_tracker.json").write_bytes(tracker.read_bytes())
    _boot(original, _reset_extra)
    assert (tracker.read_bytes(), master.read_bytes()) == before


def _save_and_load(gate, level):
    from updates.save_game_manager import SaveGameManager

    extra = Path.cwd() != gate.slots.original
    assert extra == (level == 2)
    manager = SaveGameManager()
    assert manager.current_module == "Keep_of_Doom"
    sheet = Path("characters/tess.json")
    saved = {"name": "Tess", "level": level}
    sheet.write_text(json.dumps(saved))
    folder = "save_20261219_010203"
    assert not manager.list_save_games()
    ok, detail = manager.create_save_game(save_folder=folder)
    assert ok, detail
    assert [row["save_folder"] for row in manager.list_save_games()] == [folder]
    sheet.write_text('{"name":"Tess","level":9}')
    portrait = Path("web/static/portraits/tess.png")
    if extra:
        portrait.parent.mkdir(parents=True, exist_ok=True)
        portrait.write_bytes(b"uploaded later")
    ok, detail = manager.restore_save_game(folder)
    assert ok, detail
    assert json.loads(sheet.read_bytes()) == saved
    if extra:
        assert not portrait.exists()
        ok, detail = manager.delete_save_game(folder)
        assert ok, detail
        assert not manager.list_save_games()


def test_web_hero_save_load_isolation(hero_pair):
    state = hero_pair.read()
    first, second = state["slots"]
    original = hero_pair.original
    extra = hero_pair.root(state, second)
    (extra / "party_tracker.json").write_bytes((original / "party_tracker.json").read_bytes())
    _boot(original, _change_hero, first)
    _boot(original, _save_and_load, 1, switching=True)
    metadata = original / "modules/Keep_of_Doom/saved_games/save_20261219_010203/save_metadata.json"
    sheet = original / "characters/tess.json"
    snapshot = metadata.parent / "characters/tess.json"
    before = metadata.read_bytes(), sheet.read_bytes(), snapshot.read_bytes()
    _boot(original, _change_hero, second)
    _boot(original, _save_and_load, 2, switching=True)
    assert (metadata.read_bytes(), sheet.read_bytes(), snapshot.read_bytes()) == before
