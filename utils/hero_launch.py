# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""One managed server selects its working root before importing the game."""
from contextlib import ExitStack
import os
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
        self.expected = None
        self.selecting = False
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
        state = self.slots.existing()
        if state is None:
            if switching:
                raise SlotConflict
            return
        pending = state["pending"]
        if switching:
            if not pending:
                raise SlotConflict
            self.operation = pending["id"]
            self.selecting = pending["kind"] == "select"
            game = pending["target"]
            self.expected = dict(active=game, generation=state["generation"] + 1,
                                 operation_id=self.operation)
        else:
            # Cold boot or one recovery launch after a child failed before ready.
            if pending:
                self.slots.abandon(pending["id"])
            game = state["active"]
        self.path = self.slots.root(state, game)
        if not self.path.is_dir():
            raise FileNotFoundError(self.path)
        if self.path != self.slots.original:
            from utils.hero_seed import prepare_slot
            from utils.shipped_modules import launch_reset, reset_unfinished
            from web.hero_selection import game_summary

            # Validate a candidate before publication. A committed game's
            # live files may be between Load steps. Its own recovery and
            # saved games must still be accessible inside the identified root.
            # Summary imports a logger which opens files relative to cwd.
            # Keep the target off the import path until it has passed validation.
            previous = Path.cwd()
            os.chdir(self.path)
            try:
                if switching and not reset_unfinished(self.path):
                    game_summary(self.path, game, registered=self.selecting)
                prepare_slot(self.path, create=False)
            except BaseException:
                os.chdir(previous)
                raise
            # Child processes inherit the same slot, never a copy of its credentials.
            os.environ["NEQ_HERO_SLOT"] = str(self.path)
            enter_data_root(self.path)
            from core.headless.bootstrap import ensure_runtime_dirs
            ensure_runtime_dirs()
            launch_reset()
            if switching and reset_unfinished():
                raise SlotConflict

    def identity(self):
        """Report the running folder independently of the requested selection."""
        state = self.slots.read()
        pending = state["pending"]
        target = pending["target"] if pending else state["active"]
        if Path.cwd() != self.slots.root(state, target):
            raise SlotConflict
        return dict(active=target, generation=state["generation"] + int(bool(pending)),
                    operation_id=(pending or state["last"])["id"])

    def ready(self, response=None):
        if Path.cwd() != self.path:
            raise SlotConflict
        if self.operation:
            if not response or response.get("ready") is not True or response.get("hero") != self.expected:
                raise SlotConflict
            from web.hero_selection import game_summary
            game_summary(self.path, self.expected["active"], registered=self.selecting)
            result = self.slots.finish(self.operation, ready_root=self.path)
            if not result['applied']:
                raise SlotConflict
            self.operation = None
        return self.slots
