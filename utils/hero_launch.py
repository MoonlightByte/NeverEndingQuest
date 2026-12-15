# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""One managed server selects its working root before importing the game."""
from contextlib import ExitStack
from pathlib import Path

from utils.data_root import enter_data_root
from utils.hero_slots import HeroSlots, SlotConflict
from utils.path_transaction_lock import path_transaction_lock
from utils.provider_gateway import gateway


class HeroLaunch:
    def __init__(self, original, switching):
        if gateway():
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
            prepare_slot(self.path, create=False)
            enter_data_root(self.path)

    def ready(self):
        if Path.cwd() != self.path:
            raise SlotConflict
        if self.operation:
            result = self.slots.finish(self.operation, ready_root=self.path)
            if not result['applied']:
                raise SlotConflict
            self.operation = None
        return self.slots
