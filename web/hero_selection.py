# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""Local web admission for selecting a game. No paths come from the browser."""
import json
import threading
from functools import wraps
from pathlib import Path

from utils.hero_slots import SlotConflict, local_selection_allowed, log_hero_failure


class Park:
    """A private queue item. Only a reader at a real prompt can acknowledge it."""

    def __init__(self):
        self.parked = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()

    def wait(self):
        self.parked.set()
        self.release.wait()


class Gate:
    """Count concurrent handlers without holding a lock during any game operation."""

    def __init__(self):
        self.lock = threading.Lock()
        self.users = 0
        self._park = None
        self._slots = None

    @property
    def slots(self):
        return self._slots

    @slots.setter
    def slots(self, slots):
        if slots and slots.binding is None:
            slots.existing()
        self._slots = slots

    @property
    def grant_room(self):
        # The launch binding cannot change while this process serves.
        if self.slots and self.slots.binding[1]:
            return 'hero-bound-input'
        return None

    def grant_audience(self):
        room = self.grant_room
        return {'to': room} if room else {}

    def join(self, auth):
        room = self.grant_room
        if room and isinstance(auth, dict):
            from flask_socketio import join_room
            if 'active' in auth or 'generation' in auth:
                capable = self._matches(auth)
            else:
                capable = auth.get('hero_bindings') is True
            if capable:
                join_room(room)

    def can_prompt(self):
        room = self.grant_room
        if not room:
            return True
        from flask_socketio import rooms
        return room in rooms()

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

    @property
    def switching(self):
        return self._park is not None

    def _admit(self, data):
        # A current-game write wins over a handoff, including the delay
        # between the provisional restart notification and process exit.
        with self.lock:
            if not self._matches(data):
                return False
            if self._park:
                self._park.release.set()
            self.users += 1
            return True

    def participant(self, function, event=None):
        @wraps(function)
        def handle(*args, **kwargs):
            if not self.slots:
                return function(*args, **kwargs)
            if event:
                data = args[0] if args and isinstance(args[0], dict) else {}
                if not self._admit(data):
                    return self._refuse(event, data, 'stale')
            else:
                with self.lock:
                    self.users += 1
            try:
                if event and 'active' in data:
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
            proof = {}
            if 'X-NEQ-Hero' in request.headers or 'X-NEQ-Generation' in request.headers:
                generation = request.headers.get('X-NEQ-Generation', '')
                if not (generation.isascii() and generation.isdecimal() and len(generation) <= 20):
                    return {'status': 'stale'}, 409
                proof = dict(active=request.headers.get('X-NEQ-Hero'), generation=int(generation))
            if not self._admit(proof):
                return {'status': 'stale'}, 409
            request.environ['neq.hero.write'] = True

        @app.teardown_request
        def release(error):
            if request.environ.pop('neq.hero.write', False):
                with self.lock:
                    self.users -= 1

    def _snapshot(self, *, changing=False):
        state = self.slots.register()
        if self.slots.root(state, state['active']) != Path.cwd():
            raise SlotConflict
        # Only the process holding the lease may settle an interrupted
        # reservation. Never abort a live change from a concurrent list.
        if state['pending'] and (changing or not self.switching):
            if self.slots.abandon(state['pending']['id']):
                state = self.slots.read()
        return state

    def original_complete(self):
        # The idle menu must not register a game just to offer creation.
        try:
            return not game_summary(Path.cwd(), None)['draft']
        except (OSError, ValueError, TypeError, RecursionError, SlotConflict):
            return False

    def creation_in_progress(self):
        # Use the wizard's checkpoint without importing or initializing the wizard.
        from utils.startup_contract import parse_startup_checkpoint

        try:
            with open("modules/conversation_history/startup_conversation.json", encoding="utf-8") as src:
                progress = parse_startup_checkpoint(json.load(src))
            return bool(progress and progress["module"] and
                        progress["phase"] in ("interview", "approved", "character_saved"))
        except (OSError, ValueError, RecursionError):
            return False

    def games(self):
        if not local_selection_allowed() or not self.slots:
            return {'status': 'unavailable'}
        try:
            state = self._snapshot()
            rows = []
            for key in state['slots']:
                try:
                    from utils.module_title import module_display_title
                    root = self.slots.root(state, key)
                    row = game_summary(root, key, registered=True)
                    if row['module']:
                        row['module'] = module_display_title(row['module'], root / 'modules')
                    rows.append(row)
                except (OSError, ValueError, TypeError, RecursionError, SlotConflict):
                    rows.append(dict(id=key, unavailable=True))
            return dict(status='ok', active=state['active'], generation=state['generation'],
                        heroes=rows, last=state['last'], switching=self.switching or bool(state['pending']))
        except (OSError, ValueError, TypeError, RecursionError, SlotConflict):
            return {'status': 'unavailable'}

    def withdraw_for_shutdown(self):
        """The admitted launcher wins over a provisional restart."""
        with self.lock:
            if self._park:
                self._park.release.set()
                return self._park.finished

    def _release(self, operation, park):
        park.release.set()
        try:
            if operation:
                self.slots.abandon(operation)
        finally:
            with self.lock:
                self._park = None
                park.finished.set()

    def depart(self, operation, exit_process):
        with self.lock:
            park = self._park
            if not self.users and not park.release.is_set():
                return exit_process(75)
        self._release(operation, park)

    def change(self, data, *, create, quiet, reader, restart, startup=None):
        def failed(status, stage, error=None):
            log_hero_failure('create' if create else 'select', stage, status, error)
            return {'status': status}

        if not local_selection_allowed() or not self.slots:
            return failed('unavailable', 'admission')
        fields = {'operation_id', 'active', 'generation'}
        if not create:
            fields.add('target')
        if not isinstance(data, dict) or set(data) != fields or (
                not create and not isinstance(data['target'], str)):
            return failed('invalid', 'admission')
        with self.lock:
            if self.users or self.switching:
                return failed('busy', 'admission')
            park = self._park = Park()

        def park_reader():
            inbox = reader()
            if inbox is not None:
                if not inbox.empty():
                    raise SlotConflict
                inbox.put(park)
                if not park.parked.wait(1) or not quiet():
                    raise SlotConflict

        reserved = None
        leaving = False
        try:
            stage = 'registry'
            state = self._snapshot(changing=True)
            if state['pending'] or park.release.is_set():
                raise SlotConflict
            stage = 'admission'
            stop = None
            if quiet():
                park_reader()
            else:
                stop = startup() if startup and not create else None
                if not stop:
                    raise SlotConflict
            if park.release.is_set():
                raise SlotConflict
            if create:
                game_summary(Path.cwd(), state['active'])
            stage = 'reserve'
            op = self.slots.begin(data['operation_id'], data['active'], data['generation'],
                                  select=data.get('target'))
            if 'applied' in op:
                return dict(status='finished', operation=op)
            reserved = op['id']
            stage = 'target'
            target = self.slots.root(self.slots.read(), op['target'])
            if create:
                from utils.hero_seed import prepare_slot
                if any(game_summary(self.slots.root(state, key), key)['draft'] for key in state['slots']):
                    raise SlotConflict
                stage = 'seed'
                prepare_slot(target, create=True)
            else:
                game_summary(target, op['target'], registered=True)
            # Only a validated, fresh selection can interrupt startup. Leave
            # the reader free to pump the welcome discard before parking it.
            stage = 'handback'
            if stop:
                if park.release.is_set() or not stop(park.release):
                    raise SlotConflict
                park_reader()
            if park.release.is_set() or not quiet():
                raise SlotConflict
            stage = 'restart'
            restart(op)
            leaving = True
            return dict(status='restarting', operation=op)
        except SlotConflict:
            return failed('busy', stage)
        except Exception as exc:
            return failed('failed', stage, exc)
        finally:
            if not leaving:
                self._release(reserved, park)


def game_summary(root, key, *, registered=False):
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
        # Load can leave a registered game between clearing and restoring
        # its sheets. Its tracker still identifies it in the picker.
        if not registered:
            sheet = Path(character_sheet_path(name, root=root))
            record = json.loads(sheet.read_text(encoding='utf-8'))
            if not isinstance(record, dict) or record.get('name') != name:
                raise SlotConflict
    summary = dict(id=key, name=name, module=module, draft=not members)
    if registered and members:
        summary['modified'] = int(tracker.stat().st_mtime)
    return summary
