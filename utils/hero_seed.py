# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""An installation can itself be a played game. Never seed a slot by walking it.

Regenerate the release list from a clean checkout with
python -m utils.hero_seed <release-commit>. Digests check shipped bytes only.
"""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

from utils.data_root import install_root, prepare_data_root

_MANIFEST = Path(__file__).with_name("hero_seed.json")
_TREES = ("schemas", "prompts", "modules", "graphic_packs", "data", "config_template.py")


def _digest(name, data):
    if name.endswith((".txt", ".json", ".md", ".py", ".nql", ".gitignore", ".gitkeep")):
        data = data.replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def _entries():
    # Pin the complete release inventory, including both shipped adventures.
    # Update the pin after independently checking a regenerated clean release.
    raw = _MANIFEST.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(raw).hexdigest() != "abed343b1b9471402fc047961b85a55ef1acc4acaec10fa24aaeec4e87f8e43b":
        raise ValueError("incomplete release manifest")
    entries = json.loads(raw)
    for name in entries:
        if (name.split("/")[0] not in _TREES or ".." in name.split("/")
                or "\\" in name or ":" in name):
            raise ValueError("invalid release path")
    if "config_template.py" not in entries:
        raise ValueError("missing release template")
    return entries


def _directory_marker(name):
    # The frozen server crosses an artifact boundary that can omit dotfiles.
    # Keep their parent directories from the pinned inventory. Git metadata
    # is not a game resource, even if the packager happened to include it.
    return getattr(sys, "frozen", False) and Path(name).name in (".gitignore", ".gitkeep")


class SeedMismatch(OSError):
    """A shipped resource failed verification."""


def _verified(source, name, expected):
    path = source / name
    if path.resolve(strict=True) != path or not path.is_file():
        raise OSError("invalid release file")
    data = path.read_bytes()
    if _digest(name, data) != expected:
        raise SeedMismatch("release file differs from manifest: " + name)
    return data


def prepare_slot(root, *, create, source=None):
    """Publish a new folder only after a verified seed. Never recreate a lost slot."""
    root = Path(root)
    source = Path(source or install_root()).resolve(strict=True)
    if root.resolve() != root or (not create and not root.is_dir()):
        raise OSError("invalid game directory")
    if create and os.path.lexists(root):
        raise FileExistsError(root)
    from core.headless.bootstrap import _game_written
    if not create and (root / ".hero-id").read_text(encoding="ascii") != root.name:
        raise ValueError("wrong hero directory")
    with tempfile.TemporaryDirectory(dir=root.parent) as work:
        release = Path(work) / "release"
        for name, digest in _entries().items():
            # These originals can legitimately change during play. Never
            # refresh the game's own copy from its parent's mutable version.
            if not create and (root / name).is_file():
                if _game_written(name) or name.startswith(("graphic_packs/", "modules/")):
                    continue
            target = release / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if not _directory_marker(name):
                target.write_bytes(_verified(source, name, digest))
        destination = Path(work) / "game" if create else root
        prepare_data_root(str(destination), str(release))
        if create:
            if os.path.lexists(root):
                raise FileExistsError(root)
            from utils.module_lifecycle import ModuleLifecycleStore
            ModuleLifecycleStore._atomic_write_bytes(destination / ".hero-id", root.name.encode("ascii"))
            ModuleLifecycleStore._atomic_write_json(destination / "party_tracker.json", {})
            destination.rename(root)
            ModuleLifecycleStore._sync_directory(root.parent)


def verified_module_files():
    """Reset may refresh installed masters, never played files or extra media."""
    source = Path(install_root()).resolve(strict=True)
    name = _MANIFEST.name
    try:
        for name, digest in _entries().items():
            if name.startswith("modules/") and not _directory_marker(name):
                _, module, relative = name.split("/", 2)
                yield module, relative, _verified(source, name, digest)
    except (OSError, ValueError) as exc:
        # Same player notice as copy_file_verified on the original Reset.
        raise OSError("A module reset file could not be saved: %s" % Path(name).name) from exc


if __name__ == "__main__":
    import subprocess

    revision = sys.argv[1]
    names = subprocess.check_output(
        ["git", "ls-tree", "-rz", "--name-only", revision, "--", *_TREES]
    ).decode().split("\0")
    manifest = {}
    for name in names:
        if not name or name.endswith(("/module_context.json", "/image_metadata.json")):
            continue  # hydrated from the master, or created by play
        content = subprocess.check_output(["git", "show", revision + ":" + name])
        manifest[name] = _digest(name, content)
    _MANIFEST.write_bytes((json.dumps(manifest, indent=2) + "\n").encode("ascii"))
