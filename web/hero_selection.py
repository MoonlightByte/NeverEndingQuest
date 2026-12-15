# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""Local web admission for selecting a game. No paths come from the browser."""
import json
import threading
from contextvars import ContextVar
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
        self._no_ack = ContextVar('hero_no_ack', default=True)

    def participant(self, function):
        @wraps(function)
        def handle(*args, **kwargs):
            with self.lock:
                if self.switching:
                    if function.__name__ == 'shutdown':
                        return {'status': 'busy'}, 409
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

    def join(self):
        """The transport owns this binding, never a shared browser cookie."""
        from flask import request

        if self.slots:
            try:
                state = self.slots.selection()
            except (OSError, ValueError, RecursionError, SlotConflict):
                return False
            if state:
                request.environ['neq.hero.joined'] = (state['active'], state['generation'])
        return True

    def _matches(self, data):
        from flask import request

        if not self.slots:
            return True  # unmanaged or hosted
        try:
            state = self.slots.selection()
            untagged = 'active' not in data and 'generation' not in data
            if state is None:
                return Path.cwd() == self.slots.original and untagged
            if state['pending'] or self.slots.root(state, state['active']) != Path.cwd():
                return False
            current = (state['active'], state['generation'])
            if untagged:
                # Generation zero includes connections made before the first
                # listing. Stateless HTTP needs explicit proof after a switch.
                return state['generation'] == 0 or request.environ.get('neq.hero.joined') == current
            return type(data.get('generation')) is int and (data.get('active'), data['generation']) == current
        except (OSError, ValueError, RecursionError, SlotConflict):
            return False

    def track_callbacks(self, server):
        # Flask-SocketIO omits the packet id from request.event. Preserve just
        # the ACK bit in this packet's execution context, never on a shared SID.
        deliver = getattr(server, '_handle_event_internal', None)
        if deliver is None:
            return  # Preserve a legacy draft even on a transport with no ACK metadata.

        @wraps(deliver)
        def receive(server, sid, eio_sid, data, namespace, id):
            token = self._no_ack.set(id is None)
            try:
                return deliver(server, sid, eio_sid, data, namespace, id)
            finally:
                self._no_ack.reset(token)

        server._handle_event_internal = receive

    def write(self, bind, event):
        """Bind at packet dispatch only. Internal retries inherit the outer claim."""
        empty = event in ('start_game', 'user_exit', 'cancel_build', 'trigger_update')

        def register(function):
            @self.participant
            @wraps(function)
            def dispatch(*args):
                data = args[0] if args and isinstance(args[0], dict) else {}
                if not self._matches(data):
                    return 'return_draft' if event == 'user_input' else {'status': 'stale'}
                if self.slots and 'active' in data:
                    if len(args) != 1:
                        return 'return_draft' if event == 'user_input' else {'status': 'invalid'}
                    payload = dict(data)
                    del payload['active'], payload['generation']
                    return function() if empty else function(payload)
                return function(*args)

            @wraps(function)
            def line(*args):
                result = dispatch(*args)
                if result == 'return_draft' and self._no_ack.get() and args and isinstance(args[0], dict):
                    from flask_socketio import emit
                    text = args[0].get('input')
                    if isinstance(text, str) and text:
                        emit('game_output', dict(type='input_suggestion', channel='input_suggestion',
                                                 content=text, reason='lost_words'))
                return result

            bind(line if event == 'user_input' else dispatch)
            return function
        return register

    def protect_http(self, app):
        from flask import request

        @app.before_request
        def admit():
            if request.method in ('GET', 'HEAD', 'OPTIONS') or request.endpoint == 'shutdown':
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
