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
        self._slots = None

    @property
    def slots(self):
        return self._slots

    @slots.setter
    def slots(self, slots):
        if slots and slots.binding is None:
            slots.existing()
        self._slots = slots

    def _matches(self, data):
        current = self.slots.binding
        if 'active' not in data and 'generation' not in data:
            return current[1] == 0
        return (current[0] is not None and type(data.get('generation')) is int
                and (data.get('active'), data['generation']) == current)

    @staticmethod
    def _refuse(event, data, status):
        if event == 'user_input':
            # A submission ID opts into the setup-style draft ACK. Plain
            # lines may have no callback. Offer those privately once.
            if data.get('submission'):
                return 'return_draft'
            text = data.get('input')
            if isinstance(text, str) and text:
                from flask import request
                from flask_socketio import emit
                emit('game_output', dict(type='input_suggestion', channel='input_suggestion',
                                         content=text, reason='lost_words'), to=request.sid)
        return {'status': status}

    def participant(self, function, event=None):
        @wraps(function)
        def handle(*args, **kwargs):
            if not self.slots:
                return function(*args, **kwargs)
            with self.lock:
                busy = self.switching
                if not busy:
                    self.users += 1
            if busy:
                if function.__name__ == 'shutdown':
                    return {'status': 'busy'}, 409
                if function.__name__ == 'handle_connect':
                    return False
                data = args[0] if args and isinstance(args[0], dict) else {}
                return self._refuse(event, data, 'busy')
            try:
                if event:
                    data = args[0] if args and isinstance(args[0], dict) else {}
                    if not self._matches(data):
                        return self._refuse(event, data, 'stale')
                    if 'active' in data:
                        if len(args) != 1:
                            return self._refuse(event, data, 'invalid')
                        if event in ('start_game', 'user_exit', 'cancel_build', 'trigger_update'):
                            return function()
                        payload = dict(data)
                        del payload['active'], payload['generation']
                        return function(payload)
                return function(*args, **kwargs)
            finally:
                with self.lock:
                    self.users -= 1
        return handle

    def write(self, bind, event):
        # Only count external writes. Internal retries inherit the outer claim.
        def register(function):
            bind(self.participant(function, event))
            return function
        return register

    def protect_http(self, app):
        from flask import request

        @app.before_request
        def admit():
            if not self.slots or request.method in ('GET', 'HEAD', 'OPTIONS') or request.endpoint == 'shutdown':
                return
            with self.lock:
                if self.switching:
                    return {'status': 'busy'}, 409
                self.users += 1
                request.environ['neq.hero.write'] = True
            proof = {}
            if 'X-NEQ-Hero' in request.headers or 'X-NEQ-Generation' in request.headers:
                generation = request.headers.get('X-NEQ-Generation', '')
                if not (generation.isascii() and generation.isdecimal() and len(generation) <= 20):
                    return {'status': 'stale'}, 409
                proof = dict(active=request.headers.get('X-NEQ-Hero'), generation=int(generation))
            if not self._matches(proof):
                return {'status': 'stale'}, 409

        @app.teardown_request
        def release(error):
            if request.environ.pop('neq.hero.write', False):
                with self.lock:
                    self.users -= 1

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
