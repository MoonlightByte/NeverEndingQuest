# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""Launcher-owned selection of one game per hero.

The first game stays where it was. Only minted IDs name subdirectories.
No registry data travels with a campaign Save, Load, module or Reset.
The supervisor owns preparation and readiness; a pending target is never
the active game. A launcher recovering an interrupted switch aborts it.
"""

import json
import os
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

from utils.module_lifecycle import ModuleLifecycleStore
from utils.path_transaction_lock import path_transaction_lock


def local_selection_allowed():
    from utils.provider_gateway import gateway
    return not gateway() and os.environ.get("VITE_EDITION", "local") == "local"


class SlotConflict(Exception):
    """Busy, stale or contradictory selection."""


def _identifier(value):
    try:
        return isinstance(value, str) and UUID(value).hex == value
    except ValueError:
        return False


def _require(valid):
    if not valid:
        raise ValueError("invalid hero registry")


def _validate(state):
    _require(isinstance(state, dict) and type(state.get("version")) is int and state["version"] == 1)
    ids = state.get("slots")
    _require(isinstance(ids, list) and ids and all(map(_identifier, ids)))
    _require(len(set(ids)) == len(ids) and state.get("active") in ids)
    generation = state.get("generation")
    _require(type(generation) is int and generation >= 0)
    _require({"previous", "pending", "last"} <= state.keys())
    _require(generation >= len(ids) - 1)
    previous = state["previous"]
    _require(previous is None if generation == 0 else previous in ids and previous != state["active"])
    for key in ("pending", "last"):
        op = state[key]
        if op is None:
            continue
        _require(isinstance(op, dict) and _identifier(op.get("id")) and _identifier(op.get("target")))
        _require(op.get("source") in ids and op["target"] != op["source"])
        _require(op.get("kind") in ("create", "select"))
        _require(type(op.get("generation")) is int)
        if key == "pending":
            _require(op["generation"] == generation and op["source"] == state["active"])
            _require((op["target"] in ids) == (op["kind"] == "select"))
        else:
            _require(type(op.get("applied")) is bool)
            _require(op["generation"] + int(op["applied"]) == generation)
            _require(state["active"] == (op["target"] if op["applied"] else op["source"]))


class HeroSlots:
    def __init__(self, original):
        self.original = Path(original).resolve(strict=True)
        self.directory = self.original / ".hero-games"
        self.path = self.directory / "registry.json"

    @contextmanager
    def _locked(self):
        # Keep the lock outside the registry so a missing registry inside
        # an existing store can never be mistaken for first use.
        if not self.original.is_dir():
            raise FileNotFoundError(self.original)
        with path_transaction_lock(self.directory, timeout_seconds=0.25) as held:
            if held is None:
                raise SlotConflict
            if self.directory.resolve() != self.directory:
                raise OSError("redirected hero store")
            yield

    def _read(self):
        if self.path.is_symlink():
            raise OSError("redirected hero registry")
        with self.path.open(encoding="utf-8") as stream:
            state = json.load(stream)
        _validate(state)
        return state

    def _write(self, state):
        _validate(state)
        ModuleLifecycleStore._atomic_write_json(self.path, state)

    def register(self):
        """Explicit opt-in only. Never reconstruct an existing store."""
        with self._locked():
            try:
                self.directory.mkdir(mode=0o700)
            except FileExistsError:
                return self._read()
            game = uuid4().hex
            state = dict(version=1, slots=[game], active=game, previous=None,
                         generation=0, pending=None, last=None)
            try:
                self._write(state)
                ModuleLifecycleStore._sync_directory(self.original)
            except BaseException:
                # Only remove our own empty directory on pre-publication failure.
                try:
                    self.directory.rmdir()
                except OSError:
                    pass
                raise
            return state

    def read(self):
        with self._locked():
            return self._read()

    def root(self, state, game):
        """Resolve a registered game or the supervisor's pending target."""
        if game == state["slots"][0]:
            return self.original
        if not _identifier(game) or (game not in state["slots"]
                                    and game != (state["pending"] or {}).get("target")):
            raise SlotConflict
        path = self.directory / game
        if path.resolve() != path:
            raise OSError("redirected hero game")
        return path

    def begin(self, operation, source, generation, *, select=None):
        """Reserve a new slot or select a registered one. No live pointer change."""
        if not _identifier(operation) or type(generation) is not int:
            raise SlotConflict
        kind = "create" if select is None else "select"
        with self._locked():
            state = self._read()
            for op in (state["pending"], state["last"]):
                if op and op["id"] == operation:
                    if (op["source"] == source and op["generation"] == generation
                            and op["kind"] == kind and (select is None or select == op["target"])):
                        return op
                    raise SlotConflict
            if state["pending"] or (source, generation) != (state["active"], state["generation"]):
                raise SlotConflict
            if select is not None and (select not in state["slots"] or select == source):
                raise SlotConflict
            op = dict(id=operation, source=source, generation=generation,
                      kind=kind, target=uuid4().hex if select is None else select)
            state["pending"] = op
            self._write(state)
            return op

    def finish(self, operation, *, ready_root=None):
        """Only the supervisor supplies the booted root. None aborts."""
        with self._locked():
            state = self._read()
            op = state["pending"]
            if not op or op["id"] != operation:
                if state["last"] and state["last"]["id"] == operation:
                    return state["last"]
                raise SlotConflict
            if ready_root is not None:
                target = self.root(state, op["target"])
                if Path(ready_root).resolve(strict=True) != target or not target.is_dir():
                    raise SlotConflict
                if op["kind"] == "create":
                    state["slots"].append(op["target"])
                state["previous"] = state["active"]
                state["active"] = op["target"]
                state["generation"] += 1
            state["pending"] = None
            state["last"] = dict(op, applied=ready_root is not None)
            self._write(state)
            return state["last"]
