# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""Local web admission for selecting a game. No paths come from the browser."""
import json
import threading
from functools import wraps
from pathlib import Path

from utils.hero_slots import SlotConflict, local_selection_allowed


class Park:
    """A private queue item. Only a reader at a real prompt can acknowledge it."""

    def __init__(self):
        self.parked = threading.Event()
        self.release = threading.Event()

    def wait(self):
        self.parked.set()
        self.release.wait()


class Gate:
    """Count concurrent handlers without holding a lock during any game operation."""

    def __init__(self):
        self.lock = threading.Lock()
        self.users = 0
        self.switching = False
        self.slots = None

    def participant(self, function):
        @wraps(function)
        def handle(*args, **kwargs):
            with self.lock:
                if self.switching:
                    if function.__name__ == 'handle_connect':
                        return False
                    if function.__name__ == 'handle_user_input':
                        return 'return_draft'
                    return {'status': 'busy'}
                self.users += 1
            try:
                return function(*args, **kwargs)
            finally:
                with self.lock:
                    self.users -= 1
        return handle

    def _snapshot(self):
        state = self.slots.register()
        if self.slots.root(state, state['active']) != Path.cwd():
            raise SlotConflict
        return state

    def games(self):
        if not local_selection_allowed() or not self.slots:
            return {'status': 'unavailable'}
        try:
            state = self._snapshot()
            rows = []
            for key in state['slots']:
                try:
                    rows.append(game_summary(self.slots.root(state, key), key))
                except (OSError, ValueError, TypeError, RecursionError, SlotConflict):
                    rows.append(dict(id=key, unavailable=True))
            return dict(status='ok', active=state['active'], generation=state['generation'],
                        heroes=rows, last=state['last'], switching=self.switching)
        except (OSError, ValueError, TypeError, RecursionError, SlotConflict):
            return {'status': 'unavailable'}

    def change(self, data, *, create, quiet, reader, restart):
        if not local_selection_allowed() or not self.slots:
            return {'status': 'unavailable'}
        fields = {'operation_id', 'active', 'generation'}
        if not create:
            fields.add('target')
        if not isinstance(data, dict) or set(data) != fields or (
                not create and not isinstance(data['target'], str)):
            return {'status': 'invalid'}
        with self.lock:
            if self.users or self.switching:
                return {'status': 'busy'}
            self.switching = True
        park = Park()
        reserved = None
        leaving = False
        try:
            state = self._snapshot()
            if state['pending']:
                raise SlotConflict
            if not quiet():
                raise SlotConflict
            inbox = reader()
            if inbox is not None:
                if not inbox.empty():
                    raise SlotConflict
                inbox.put(park)
                if not park.parked.wait(1) or not quiet():
                    raise SlotConflict
            game_summary(Path.cwd(), state['active'])
            op = self.slots.begin(data['operation_id'], data['active'], data['generation'],
                                  select=data.get('target'))
            if 'applied' in op:
                return dict(status='finished', operation=op)
            reserved = op['id']
            target = self.slots.root(self.slots.read(), op['target'])
            if create:
                from utils.hero_seed import prepare_slot
                if any(game_summary(self.slots.root(state, key), key)['draft'] for key in state['slots']):
                    raise SlotConflict
                prepare_slot(target, create=True)
            else:
                game_summary(target, op['target'])
            if not quiet():
                raise SlotConflict
            restart(op)
            leaving = True
            return dict(status='restarting', operation=op)
        except SlotConflict:
            return {'status': 'busy'}
        except Exception:
            return {'status': 'failed'}
        finally:
            if not leaving:
                try:
                    if reserved:
                        self.slots.finish(reserved)
                finally:
                    park.release.set()
                    with self.lock:
                        self.switching = False


def game_summary(root, key):
    from utils.module_path_manager import character_sheet_path

    if not root.is_dir():
        raise FileNotFoundError(root)
    tracker = root / 'party_tracker.json'
    try:
        party = json.loads(tracker.read_text(encoding='utf-8'))
    except FileNotFoundError:
        from utils.data_root import hero_game
        if hero_game(root) or (root / 'live_state.json').exists() or (root / 'modules/campaign.json').exists():
            raise
        party = {}
    if not isinstance(party, dict) or party.get('resetInProgress'):
        raise SlotConflict
    members = party.get('partyMembers', [])
    module = party.get('module')
    if not isinstance(members, list) or (module is not None and not isinstance(module, str)):
        raise SlotConflict
    name = members[0] if members else None
    if members:
        if not isinstance(name, str) or not name or not module:
            raise SlotConflict
        sheet = Path(character_sheet_path(name, root=root))
        record = json.loads(sheet.read_text(encoding='utf-8'))
        if not isinstance(record, dict) or record.get('name') != name:
            raise SlotConflict
    return dict(id=key, name=name, module=module, draft=not members)
