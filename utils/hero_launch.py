# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""One managed server selects its working root before importing the game."""
from contextlib import ExitStack
from pathlib import Path

from utils.data_root import enter_data_root
from utils.hero_slots import HeroSlots, SlotConflict, local_selection_allowed
from utils.path_transaction_lock import path_transaction_lock


class HeroLaunch:
    def __init__(self, original, switching):
        if not local_selection_allowed():
            raise SlotConflict
        self.slots = HeroSlots(original)
        self.path = self.slots.original
        self.operation = None
        # Only one server may decide the fate of a pending switch. The
        # process holds this lease until exit, including while serving.
        self.lease = ExitStack()
        try:
            held = self.lease.enter_context(path_transaction_lock(
                self.path / ".runtime_locks" / "hero-server", timeout_seconds=0.25))
            if not held:
                raise SlotConflict
            self._select(switching)
        except BaseException:
            self.lease.close()
            raise

    def _select(self, switching):
        try:
            self.slots.directory.lstat()
        except FileNotFoundError:
            if switching:
                raise SlotConflict
            return
        state = self.slots.read()
        pending = state["pending"]
        if switching:
            if not pending:
                raise SlotConflict
            self.operation = pending["id"]
            game = pending["target"]
        else:
            # Cold boot or one recovery launch after a child failed before ready.
            if pending:
                self.slots.finish(pending["id"])
            game = state["active"]
        self.path = self.slots.root(state, game)
        if not self.path.is_dir():
            raise FileNotFoundError(self.path)
        if self.path != self.slots.original:
            from utils.hero_seed import prepare_slot
            from utils.shipped_modules import launch_reset, reset_unfinished
            from web.hero_selection import game_summary

            # A missing tracker is a first launch only in the original game.
            # A stopped Reset owns its marker and must finish before validation.
            if not reset_unfinished(self.path):
                game_summary(self.path, game)
            prepare_slot(self.path, create=False)
            enter_data_root(self.path)
            from core.headless.bootstrap import ensure_runtime_dirs
            ensure_runtime_dirs()
            launch_reset()
            if reset_unfinished():
                raise SlotConflict

    def ready(self):
        if Path.cwd() != self.path:
            raise SlotConflict
        if self.operation:
            from web.hero_selection import game_summary
            game_summary(self.path, self.slots.read()["pending"]["target"])
            result = self.slots.finish(self.operation, ready_root=self.path)
            if not result['applied']:
                raise SlotConflict
            self.operation = None
        return self.slots
