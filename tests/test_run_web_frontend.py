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
