# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
# This software is subject to the terms of the Fair Source License.

"""
NeverEndingQuest Core Engine - Web Interface
Copyright (c) 2024 MoonlightByte
Licensed under Fair Source License 1.0

This software is free for non-commercial and educational use.
Commercial competing use is prohibited for 2 years from release.
See LICENSE file for full terms.
"""

# ============================================================================
# WEB_INTERFACE.PY - REAL-TIME WEB FRONTEND
# ============================================================================
#
# ARCHITECTURE ROLE: User Interface Layer - Real-Time Web Frontend
#
# This module provides a modern Flask-based web interface with SocketIO integration
# for real-time bidirectional communication between the browser and game engine,
# enabling responsive tabbed character data display and live game state updates.
#
# KEY RESPONSIBILITIES:
# - Flask + SocketIO real-time web server management
# - Tabbed interface design with dynamic character data presentation
# - Queue-based threaded output processing for responsive user experience
# - Real-time game state synchronization across multiple browser sessions
# - Cross-platform browser-based interface compatibility
# - Status broadcasting integration with console and web interfaces
# - Session state management linking web sessions to game state
#

"""
Web Interface for NeverEndingQuest

This module provides a Flask-based web interface for the dungeon master game,
with separate panels for game output and debug information.
"""
# Suppress httpx debug messages on startup
import logging
logging.getLogger("httpx").setLevel(logging.WARNING)

import os
import sys
import hmac
import secrets

# Add parent directory to path FIRST so we can import from utils, core, etc.
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# #1920: run as a program, an engine that cannot run on this machine stops the start here, before
# the imports below (they print and open logs) and before any game or model call.
if __name__ == "__main__":
    from core.nql.apply import require_engine
    require_engine()

_hero_launch = None
if __name__ == "__main__" and os.environ.pop("NEQ_MANAGED_GAME", None) == "1":
    from utils.provider_gateway import take_from_argv
    if not take_from_argv(sys.argv):
        from utils.hero_launch import HeroLaunch
        _hero_launch = HeroLaunch(os.getcwd(), os.environ.pop("NEQ_SWITCH_HERO", None) == "1")

# #1681/#1682: a data root (NEQ_DATA_DIR) goes first, so its config.py is the one imported.
from utils.data_root import apply_data_root_path
apply_data_root_path()
from utils import activity
from utils import player_labels
from utils.player_labels import combat_recovery_notice, web_pause_notice

from flask import Flask, render_template, request, jsonify, Response, abort, session, redirect
from flask_socketio import SocketIO, emit
import json
import threading
import queue
import time
import webbrowser
from datetime import datetime
from collections import deque
import io
import zipfile
from uuid import uuid4
from contextlib import ExitStack, redirect_stdout, redirect_stderr, nullcontext
from utils.capture.live_provider_call import LiveProviderSuperseded
from core.ai import api_client
from core.combat.attacks import damage_text
from utils.capture.multi_model_capture import capture_and_fanout, register_callsite
register_callsite("T094", "web/web_interface.py", 1816)
register_callsite("T095", "web/web_interface.py", 4277)
from utils.compendium_store import (
    MONSTER_COMPENDIUM_PATH,
    NPC_COMPENDIUM_PATH,
    compendium_entry_exists,
    merge_compendium_entries,
    merge_npc_description_pair,
    validate_generated_prose,
)
from utils.encoding_utils import sanitize_text
from PIL import Image

# Token tracking import
try:
    from utils.openai_usage_tracker import track_response
    USAGE_TRACKING_AVAILABLE = True
except ImportError:
    USAGE_TRACKING_AVAILABLE = False

# Install debug interceptor before importing main
from utils.redirect_debug_output import install_debug_interceptor, uninstall_debug_interceptor
install_debug_interceptor()

# Import the main game module and reset logic
import main as dm_main
import utils.reset_campaign as reset_campaign
from core.managers.status_manager import set_status_callback, set_detail_callback, set_compression_callback, wait_payload
from utils.enhanced_logger import debug, info, warning, error, file_only, set_script_name


def OpenAI(*args, **kwargs):
    """The SDK client, imported when the local-endpoint probe first builds one (#1682)."""
    from openai import OpenAI as sdk_client
    return sdk_client(*args, **kwargs)


# Toolkit components are imported by the toolkit routes that use them (#1682), so a
# play session never loads them; the flag only checks that they are installed.
from importlib.util import find_spec
TOOLKIT_AVAILABLE = all(find_spec(name) for name in (
    "core.toolkit.pack_manager", "core.toolkit.monster_generator", "core.toolkit.video_processor"))
if not TOOLKIT_AVAILABLE:
    print("Module Toolkit not available - toolkit endpoints disabled")

# Set script name for logging
set_script_name("web_interface")

# Apply a web-set OpenAI key from user_settings.json at startup (no-op if none).
# Import config FIRST so apply_persisted_openai_key() has the canonical `config`
# module in sys.modules to write into (it no-ops if 'config' isn't loaded). Doing
# the import here means this does NOT depend on the transitive `import main`
# side-effect above -- it stays correct even if these import lines are reordered.
# config.py itself runs after `from model_config import *`, so its default
# OPENAI_API_KEY is already set by the time we overwrite it with the persisted one.
try:
    import config as _cfg_boot  # noqa: F401  (ensure config is loaded before applying)
    import model_config as _mc
    _mc.apply_persisted_openai_key()
    _mc.apply_persisted_gemini_key()
    _mc.apply_persisted_claude_key()
except Exception:
    pass

# Set up Flask with correct template and static paths
# Templates are in both web/templates (for game) and root templates (for toolkit)
# Get the directory where this file is located
current_dir = os.path.dirname(os.path.abspath(__file__))
template_dir = os.path.join(current_dir, 'templates')
static_dir = os.path.join(current_dir, 'static')

# Debug: Print paths for troubleshooting
print(f"Web Interface starting from: {current_dir}")
print(f"Looking for templates in: {template_dir}")
print(f"Looking for static files in: {static_dir}")

# Ensure template directory exists
if not os.path.exists(template_dir):
    print(f"WARNING: Template directory not found at {template_dir}")
    # Try alternate location
    alt_template_dir = os.path.join(os.path.dirname(current_dir), 'templates')
    if os.path.exists(alt_template_dir):
        template_dir = alt_template_dir
        print(f"Using alternate template directory: {template_dir}")
    else:
        print(f"ERROR: No template directory found! Checked:")
        print(f"  - {template_dir}")
        print(f"  - {alt_template_dir}")

# Check if game_interface.html exists
game_interface_path = os.path.join(template_dir, 'game_interface.html')
if os.path.exists(game_interface_path):
    print(f"Found game_interface.html at: {game_interface_path}")
else:
    print(f"WARNING: game_interface.html not found at: {game_interface_path}")

WEB_HOST = os.environ.get("NEQ_WEB_HOST", "127.0.0.1").strip() or "127.0.0.1"
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}
_OPERATOR_TOKEN = os.environ.get("NEQ_OPERATOR_TOKEN", "").strip()
# #1681/#1682: a launch token (NEQ_LOCAL_TOKEN, from the desktop shell or a
# world supervisor) guards every request and keeps the server on this computer.
from utils.local_server import (EmptyLocalToken, LocalGuard, UPDATES_THROUGH_APP,
                                desktop_mode, local_token)
try:
    _LOCAL_TOKEN = local_token()
except EmptyLocalToken as _exc:
    print(f"[SECURITY] {_exc}")
    sys.exit(2)
if _LOCAL_TOKEN:
    WEB_HOST = "127.0.0.1"

if WEB_HOST not in _LOOPBACK_HOSTS and not _OPERATOR_TOKEN:
    raise RuntimeError(
        "Refusing to expose NeverEndingQuest beyond this computer without an "
        "operator token. Set NEQ_OPERATOR_TOKEN to a long random value."
    )

app = Flask(__name__,
            template_folder=template_dir,
            static_folder=static_dir)
# A random per-process secret is safe for local play and avoids a known signing
# key. Operators who need stable sessions can supply NEQ_FLASK_SECRET_KEY.
app.config['SECRET_KEY'] = os.environ.get("NEQ_FLASK_SECRET_KEY") or secrets.token_urlsafe(32)
app.config.update(PLAYER_UI='react', TOOLKIT_ONLY=False)
# Same-origin is the safe default. Explicit cross-origin support is not needed
# for the bundled UI, which is served by this Flask application.
# Long-polling batches every packet the client queued between polls into ONE
# POST (always the case before a WebSocket upgrade). The React client's
# connect burst (location, party, initiative, ui snapshot, player data, plot,
# storage, map) sits near Engine.IO's default decode cap of 16 packets per
# payload; when a tab poller or reconnect adds a few more, the server rejects
# the WHOLE batch ("Too many packets in payload") and every request in it is
# lost. Raise the cap well above any burst the client produces.
import engineio.payload
engineio.payload.Payload.max_decode_packets = SOCKET_MAX_DECODE_PACKETS = 96

from web.hero_selection import Gate
_hero_gate = Gate()


class GameSocketIO(SocketIO):
    """Keep internal redispatch separate from admission of a client packet."""

    def on(self, message, namespace=None):
        register = super().on(message, namespace)
        if message in {
            'connect', 'disconnect', 'list_heroes', 'create_hero', 'select_hero',
            'request_ui_snapshot', 'request_player_data', 'request_location_data',
            'request_map_data', 'request_npc_saves', 'request_npc_skills',
            'request_npc_spells', 'request_npc_inventory', 'request_party_data',
            'request_initiative_data', 'request_plot_data', 'request_storage_data',
            'request_module_list', 'get_model_provider', 'get_companion_voices',
            'get_local_endpoint', 'get_openai_key', 'get_gemini_key', 'get_claude_key',
        }:
            return register
        return _hero_gate.write(register, message)


socketio = GameSocketIO(app, cors_allowed_origins=None)
_served_port = None   # the bound port when this process binds its own socket (#1681/#1682)
from web.shared_state import launcher_shutdown_requested as _shutdown_requested
# #2072: the play allowance (gateway worlds only): its page event, sent to every
# page or to one client, and the exit flag its shown-time timer checks.
from utils import play_allowance


def _publish_play_allowance(payload, to=None):
    if to is None:
        socketio.emit('play_allowance', payload)
    else:
        socketio.emit('play_allowance', payload, to=to)


play_allowance.set_publisher(_publish_play_allowance, _shutdown_requested.is_set)
if _LOCAL_TOKEN:
    app.wsgi_app = LocalGuard(app.wsgi_app, _LOCAL_TOKEN, lambda: _served_port)


@app.before_request
def require_operator_token_for_network_mode():
    """Protect every HTTP route whenever the operator explicitly enables LAN use."""
    from utils.provider_gateway import hosted_toolkit_path
    if hosted_toolkit_path(request.path):
        return jsonify({'error': 'hosted', 'reason': 'hosted'}), 403
    if not _OPERATOR_TOKEN or session.get("operator_authenticated"):
        return None
    supplied = request.args.get("operator_token", "") or request.headers.get(
        "X-NEQ-Operator-Token", ""
    )
    if supplied and hmac.compare_digest(supplied, _OPERATOR_TOKEN):
        session["operator_authenticated"] = True
        return None
    abort(401)


@app.after_request
def add_security_headers(response):
    """Keep the optional LAN bootstrap token out of referrers and caches."""
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    if _OPERATOR_TOKEN:
        response.headers.setdefault("Cache-Control", "no-store")
    return response

# Add static route for graphic_packs to improve thumbnail loading performance
@app.route('/graphic_packs/<path:filename>')
def serve_graphic_packs(filename):
    """Serve files from graphic_packs directory as static files for better performance"""
    from flask import send_from_directory
    import os
    graphic_packs_dir = os.path.abspath('graphic_packs')
    return send_from_directory(graphic_packs_dir, filename)

# Suppress werkzeug HTTP request logs (they clutter the console)
import logging
log = logging.getLogger('werkzeug')
log.setLevel(logging.ERROR)  # Only show errors, not every HTTP request

# Import shared state
from web.shared_state import (
    message_cache_lock,
    module_progress_queue,
    set_message_log_reset_listener,
    get_player_output_sink,
    set_player_output_sink,
)

# Global variables for managing output
game_output_queue = queue.Queue()
debug_output_queue = queue.Queue()
# #2067 (owner words D-UX-3): no party tracker yet is a first launch, not an error.
PLAYER_DATA_NO_HERO_NOTICE = 'No hero yet. Start a game to make one.'
_hero_gate.protect_http(app)
user_input_queue = queue.Queue()
# module_progress_queue imported from shared_state
game_thread = None
_game_start_lock = threading.Lock()
_web_update_admission_lock = threading.Lock()
_web_update_active = False
_ui_revision = 0
_ui_revision_lock = threading.Lock()
_server_instance_id = uuid4().hex
_ui_protocol_capabilities = {
    "protocol_version": 1,
    "request_metadata": True,
    "roll_generations_and_receipts": True,
    "input_permission": True,
}
_ui_operation_lock = threading.Lock()
# The launch owns this record under _ui_operation_lock. Replace it on each transition.
_game_input_permission = {'launch_revision': 0, 'revision': 0, 'state': 'ended'}
_input_permission_retry = None
_last_setup_answer = None
_compression_sequence = 0
_ui_operations = {"compression": None, "module": None, "update": None, "restore": None}
# Preserve the original managed-save root while an in-process Load needs recovery.
# This is not a persisted recovery record and does not claim crash reconstruction.
_restore_manager = None
original_stdout = sys.stdout
original_stderr = sys.stderr
original_stdin = sys.stdin
STARTUP_RECOVERY_ACTION_COOLDOWN_SECONDS = 10
startup_recovery_attempts = {}
startup_recovery_attempts_lock = threading.Lock()
startup_handoff_active = False
startup_ready_emitted = False
startup_phase = ""
_startup_recovery_id = ""

# Message cache for persistence across restarts
MESSAGE_CACHE_FILE = "modules/conversation_history/game_interface_cache.json"
MESSAGE_CACHE_SIZE = 15  # Keep last 15 messages
message_cache = deque(maxlen=MESSAGE_CACHE_SIZE)
# #2086: True once the deque holds the cache file's lines (a load, or the
# per-line path that reads the file as its base) or a deliberate clear of them.
# In memory only; a Load/Reset restore sets it False. The shutdown save writes
# the deque only when it is True. Guarded by message_cache_lock.
_message_cache_loaded = False
# #1373: lines shown live whose cache write failed, oldest first. Guarded by
# message_cache_lock; merged into every read of the file, so a reconnect
# serves what the player saw, until a write succeeds or a Load/Reset.
_unpersisted_messages = []

# #1640: the late image answers sent to every connection (#1396), newest last. A tab
# that connects later is sent those whose narration is in the cached messages it gets.
# Guarded by message_cache_lock; process-local, so a restart drops them.
_late_image_answers = deque(maxlen=MESSAGE_CACHE_SIZE)

def _emit_late_image_answer(event, payload):
    """Send a late image answer to every connection and keep it for a later connect (#1640)."""
    with message_cache_lock:
        _late_image_answers.append((event, dict(payload)))
    socketio.emit(event, payload)

def _ui_response(request_data, payload):
    """Add optional correlation and a monotonic response revision.

    Legacy callers send no payload and ignore the extra response fields. React
    uses them to reject delayed responses from an earlier request/connection.
    """
    global _ui_revision
    with _ui_revision_lock:
        _ui_revision += 1
        revision = _ui_revision
    result = dict(payload)
    result['revision'] = revision
    result['server_instance_id'] = _server_instance_id
    if isinstance(request_data, dict) and request_data.get('request_id'):
        result['request_id'] = request_data['request_id']
    return result


def _remember_ui_operation(kind, payload):
    """Keep the latest operation state so reconnect snapshots can self-heal."""
    with _ui_operation_lock:
        _ui_operations[kind] = dict(payload) if isinstance(payload, dict) else None


def _remember_module_progress(progress):
    from web.map_art import with_art_choice
    with _ui_operation_lock:
        state, job = with_art_choice(_ui_operations.get('module'), progress)
        _ui_operations['module'] = state
    if job:
        # The adventure is already playable. Optional art never blocks the DM or a turn.
        try:
            socketio.start_background_task(_paint_published_module, *job)
        except Exception:
            with _ui_operation_lock:
                if _ui_operations.get('module') is state:
                    state = dict(state, map_art=None, art_status='The map will use built-in artwork.')
                    _ui_operations['module'] = state
    return state


def _paint_published_module(build_id, module_name, mode):
    from web.map_art import generate_module_art

    def active():
        current = _ui_operations.get('module') or {}
        return current.get('build_id') == build_id and current.get('map_art') == mode

    def cancelled():
        with _ui_operation_lock:
            return not active()

    def status(message, done=False):
        with _ui_operation_lock:
            if not active():
                return
            state = dict(_ui_operations['module'], art_status=message, map_art=None if done else mode)
            _ui_operations['module'] = state
        socketio.emit('module_creation_progress', state)

    result = generate_module_art(module_name, mode, cancelled, lambda item: status(item['message']))
    status(result.strip(), done=True)


def _web_restore_state():
    with _ui_operation_lock:
        return dict(_ui_operations.get('restore') or {})


def _restore_pauses_gameplay(state):
    return bool(state and (state.get('pending') or state.get('restart_required')
                           or state.get('can_resume') is False))


def _web_gameplay_paused():
    return _restore_pauses_gameplay(_web_restore_state())


def _game_thread_running():
    thread = game_thread
    return thread is not None and thread.is_alive()


def _web_save_manager():
    from updates.save_game_manager import SaveGameManager
    with _ui_operation_lock:
        retained = _restore_manager
    return retained if retained is not None else SaveGameManager()


def _begin_web_restore(manager, message, previous_clean=True):
    global _restore_manager
    # A Load or a Reset starts the session cost line over (#1388).
    from utils.session_spend import reset_session
    reset_session()
    # #1373: a failed line from the replaced timeline must not come back.
    # Taken before _ui_operation_lock: writers hold message_cache_lock first.
    with message_cache_lock:
        _unpersisted_messages.clear()
        # #2086: the restore replaces the file; the deque no longer describes
        # it, so a shutdown before the process exits must not write it back.
        _set_message_cache_loaded(False)
    with _ui_operation_lock:
        _restore_manager = manager
        _ui_operations['restore'] = {
            'pending': True, 'message': message, 'can_resume': previous_clean,
        }


def _apply_web_restore(manager, save_folder, previous_clean):
    from updates.save_game_manager import RestoreOutcome
    try:
        _begin_web_restore(manager, 'Restoring the selected save.', previous_clean)
        return manager.restore_save_game_outcome(save_folder, previous_clean=previous_clean)
    except Exception as exc:
        # An exception outside the manager's verified outcome cannot prove a
        # clean directory. Keep the same control surface and original root.
        return RestoreOutcome('recovery_required', f'Load could not verify a clean state: {exc}')


def _pause_web_gameplay(message):
    """Hold the page on Load / Reset / Exit when the game cannot go on (#806).

    The state a failed Load leaves: input, Start, the status line and a
    reconnecting tab all show the pause, and Load and Reset work with no game
    thread. Nothing is restored and the process keeps running.
    """
    payload = {
        'message': message + ' ' + web_pause_notice(),
        'restore_outcome': 'recovery_required',
        'can_resume': False,
        'restart_required': False,
    }
    with _ui_operation_lock:
        _ui_operations['restore'] = payload
    emit_status_update(payload['message'], False)


def _finish_web_restore(manager, outcome, owner_id=None):
    global _restore_manager
    from utils.capture.live_provider_call import release_lifecycle_owner

    payload = {
        'message': outcome.message,
        'restore_outcome': outcome.disposition,
        'can_resume': outcome.can_resume,
        'restart_required': outcome.can_resume,
    }
    if not outcome.can_resume:
        payload['message'] += ' ' + web_pause_notice()
    with _ui_operation_lock:
        _restore_manager = None if outcome.can_resume else manager
        _ui_operations['restore'] = payload
    # All attached clients must see the same admission/result, not only the
    # requesting tab. The welcome callback may run on the game thread: no join.
    try:
        socketio.emit('restore_complete', payload)
    finally:
        try:
            emit_status_update(payload['message'], False)
        finally:
            # #270 C3: a restart answers the followers before os._exit;
            # recovery lets them run again against the recovered state.
            release_lifecycle_owner(owner_id, restarting=outcome.can_resume)
            # A disconnected browser cannot veto the verified disk terminal.
            # Reconnect can obtain the stored operation if no restart is safe.
            if outcome.can_resume:
                try:
                    socketio.sleep(1)
                finally:
                    _flush_learned_record()
                    os._exit(0)


def _flush_learned_record():
    """#1981 S3 (d), the auditor's R1: the game's own exits end the process
    with os._exit, which skips atexit; write the learned record's last tries
    first, waiting at most response_times.EXIT_FLUSH_SECONDS (1 s). Never
    raises, so the exit always follows. A provider child that waits for the
    next call ends here too."""
    try:
        from utils.secret_store import drop_waiting_child

        drop_waiting_child()
    except BaseException:
        pass
    try:
        from utils import response_times

        response_times.flush_before_exit()
    except BaseException:
        pass


def _answer_web_quit_first(kind, operation_id):
    from utils.capture.live_provider_call import lifecycle_follower_text

    emit('error', {
        'message': lifecycle_follower_text(kind, 'quit'),
        'operation_id': operation_id,
    })


def _follow_web_lifecycle_owner(owner, kind, data, operation_id):
    """Follow an earlier Load or Reset to its terminal, never preempting it (#270).

    A restart answers this request from the owner's terminal, because this
    thread may not run again before os._exit; otherwise it runs again once.
    """
    from utils.capture.live_provider_call import (
        follow_lifecycle_owner,
        lifecycle_follower_text,
    )

    session_id = getattr(request, 'sid', None)

    def answer(cause, owner_kind):
        socketio.emit('error', {
            'message': lifecycle_follower_text(kind, cause, owner_kind),
            'operation_id': operation_id,
        }, to=session_id)

    follower = follow_lifecycle_owner(owner, kind, operation_id, answer)
    if follower is None:
        return handle_action(data, operation_id)
    emit('system_message', {
        'content': '%s is waiting for the earlier %s to finish.' % (
            player_labels.restart_button_label() if kind == 'reset' else 'Load',
            player_labels.restart_button_label() if owner.kind == 'reset' else 'Load',
        ),
        'operation_id': operation_id,
        'waiting_for_operation_id': owner.operation_id,
    })
    while not follower['answered'] and not owner.terminal.wait(1.0):
        pass
    if not follower['answered']:
        return handle_action(data, operation_id)


def _stop_web_game_reader():
    """Unwind stale in-memory gameplay before an idle controller replaces disk."""
    thread = game_thread
    if thread and thread.is_alive():
        if thread is threading.current_thread():
            raise RuntimeError('A welcome restore must use its game-thread terminal')
        user_input_queue.put(None)
        started = time.monotonic()
        while thread.is_alive():
            thread.join(0.5)
            if thread.is_alive():
                try:
                    emit_status_update(
                        'Waiting for the previous game to stop safely (%d seconds)...'
                        % int(time.monotonic() - started), True,
                    )
                except Exception:
                    # Presentation failure is not permission to leave the
                    # reader running while Load replaces its state.
                    pass


@app.get('/api/server-instance')
def get_server_instance():
    return jsonify({'server_instance_id': _server_instance_id})

# Message cache functions
def _saved_narration_messages():
    """Project explicit saved narration, never raw model context or actions."""
    from updates.save_game_manager import SaveGameManager
    from utils.startup_contract import parse_startup_checkpoint
    from utils.transient_filesystem import read_bytes_preserving_errors

    def read_history(path):
        try:
            return json.loads(SaveGameManager._restore_io(
                read_bytes_preserving_errors, path, wait_label='History recovery',
            ).decode('utf-8'))
        except FileNotFoundError:
            return []

    history_path = 'modules/conversation_history/conversation_history.json'
    checkpoint = None
    try:
        startup = read_history('modules/conversation_history/startup_conversation.json')
        checkpoint = parse_startup_checkpoint(startup)
    except (ValueError, OSError) as exc:
        warning(f'History recovery ignored unreadable startup residue: {exc}',
                category='web_interface')
    try:
        if checkpoint and checkpoint['phase'] != 'ready':
            history = startup
        else:
            history = read_history(history_path)
    except (ValueError, OSError) as exc:
        warning(f'History recovery could not read saved narration: {exc}', category='web_interface')
        history = []
    messages = []
    for entry in history if isinstance(history, list) else []:
        if not isinstance(entry, dict) or entry.get('role') != 'assistant':
            continue
        content = entry.get('content')
        if not isinstance(content, str):
            warning('History recovery skipped non-text assistant content',
                    category='web_interface')
            continue
        content = content.strip()
        # Only a complete optional JSON fence, never a substring/prose guess.
        lines = content.splitlines()
        if len(lines) >= 3 and lines[0] in ('```json', '```') and lines[-1] == '```':
            content = '\n'.join(lines[1:-1])
        try:
            record = json.loads(content)
        except (ValueError, TypeError):
            warning('History recovery skipped invalid assistant JSON',
                    category='web_interface')
            continue
        if isinstance(record, dict) and isinstance(record.get('narration'), str):
            messages.append({
                'type': 'narration', 'content': record['narration'],
                'message_id': f'msg-{uuid4().hex}',
            })
    return messages


def _publish_recovered_cache(path, candidate):
    """Publish derived history under the caller's existing cache ownership."""
    from tempfile import NamedTemporaryFile

    temporary_path = None
    try:
        directory = os.path.dirname(os.path.abspath(path))
        os.makedirs(directory, exist_ok=True)
        with NamedTemporaryFile(mode='w', encoding='utf-8',
                                dir=directory,
                                prefix='.display-history-', delete=False) as staged:
            temporary_path = staged.name
            json.dump(candidate, staged, ensure_ascii=False, indent=2)
            staged.write('\n')
            staged.flush()
            os.fsync(staged.fileno())
        # Unlike safe_write_json, preserve the native error for typed reissue.
        try:
            os.replace(temporary_path, path)
        except OSError as exc:
            if os.name == 'nt' and getattr(exc, 'winerror', None) == 5:
                # Rename can report access denied for a reader denying delete
                # sharing. Ask Windows for the exact class; do not infer that
                # all access failures are transient or change any permissions.
                import _winapi
                try:
                    handle = _winapi.CreateFile(
                        os.fsdecode(path), 0x10000, 7, 0, 3, 0x80, 0,
                    )  # DELETE access, share all, OPEN_EXISTING
                except OSError as sharing_error:
                    if getattr(sharing_error, 'winerror', None) in (32, 33):
                        raise sharing_error from exc
                else:
                    _winapi.CloseHandle(handle)
            raise
        temporary_path = None
    finally:
        if temporary_path is not None:
            try:
                os.unlink(temporary_path)
            except OSError as exc:
                warning(f'History recovery temporary-file cleanup failed: {exc}',
                        category='web_interface')


def load_message_cache(on_recovery=None):
    """Load the display cache and deliver any recovery notice to the caller."""
    cached_messages, notice = _recover_message_cache()
    if notice is not None and on_recovery is not None:
        on_recovery(notice)
    return cached_messages


def _recover_message_cache():
    """Load/preserve delivery records, or initialize a labeled saved projection."""
    global message_cache
    from utils.file_operations import atomic_writer
    from utils.transient_filesystem import read_bytes_preserving_errors
    from updates.save_game_manager import SaveGameManager

    notice = None
    cached_messages = []
    try:
        with message_cache_lock:
            if _web_gameplay_paused():
                return [], None
            atomic_writer.acquire_lock(MESSAGE_CACHE_FILE)
            try:
                try:
                    cached_messages = json.loads(SaveGameManager._restore_io(
                        read_bytes_preserving_errors, MESSAGE_CACHE_FILE,
                        wait_label='History recovery',
                    ).decode('utf-8'))
                    if not isinstance(cached_messages, list):
                        raise ValueError('Display history must be a list')
                except FileNotFoundError:
                    # Selected absence is authoritative even if rebuilding
                    # its display later fails; never replay the abandoned deque.
                    message_cache.clear()
                    cached_messages = _saved_narration_messages()
                    if cached_messages:
                        notice = {
                            'type': 'system', 'message_id': f'msg-{uuid4().hex}',
                            'content': 'Recovered narration from this save. The original on-screen transcript was not included.',
                        }
                        cached_messages.append(notice)
                migrated = False
                for message in cached_messages:
                    if isinstance(message, dict) and not message.get("message_id"):
                        message["message_id"] = f"msg-{uuid4().hex}"
                        migrated = True
                if migrated or notice is not None:
                    candidate = cached_messages[-MESSAGE_CACHE_SIZE:]
                    SaveGameManager._restore_io(
                        _publish_recovered_cache, MESSAGE_CACHE_FILE, candidate,
                        wait_label='History recovery',
                    )
                    cached_messages = candidate
                cached_messages = _with_unpersisted(cached_messages)[-MESSAGE_CACHE_SIZE:]
                message_cache = deque(cached_messages, maxlen=MESSAGE_CACHE_SIZE)
                _set_message_cache_loaded(True)  # #2086
            finally:
                atomic_writer.release_lock(MESSAGE_CACHE_FILE)
    except Exception as e:
        warning(f"[MESSAGE_CACHE] Failed to load cache: {e}", category='web_interface')
        return [], None
    return cached_messages, notice

def _set_message_cache_loaded(value):
    """#2086: record whether the deque describes the cache file."""
    global _message_cache_loaded
    with message_cache_lock:
        _message_cache_loaded = value is True


def message_cache_loaded():
    """#2086: True once the on-screen story was loaded from its file (or written
    through the per-line path, or deliberately cleared) in this process. A host's
    stop hook asks this before saving; the shutdown save does the same."""
    with message_cache_lock:
        return _message_cache_loaded is True


def save_message_cache():
    """Save message cache to file"""
    with message_cache_lock:
        _unpersisted_messages.clear()
    try:
        from utils.file_operations import safe_write_json

        return safe_write_json(
            MESSAGE_CACHE_FILE,
            list(message_cache),
            create_backup=False,
        )
    except Exception as e:
        print(f"[MESSAGE_CACHE] Failed to save cache: {e}")
        return False


def _with_unpersisted(durable):
    """#1373: the durable lines, then each failed-write line not among them."""
    stored = {m.get("message_id") for m in durable if isinstance(m, dict)}
    return list(durable) + [
        dict(m) for m in _unpersisted_messages if m.get("message_id") not in stored]


def _keep_unpersisted(message, base, commit_guard):
    """#1373: a line already shown live whose write failed stays in the ring
    (authoritative for a reconnect) and is retried by the next write."""
    message_id = message.get("message_id")
    # Inside the guard: a superseded invocation never showed the line, so
    # neither the ring nor the pending list may keep it.
    with commit_guard() if commit_guard is not None else nullcontext():
        _unpersisted_messages[:] = ([m for m in _unpersisted_messages
                                     if m.get("message_id") != message_id]
                                    + [dict(message)])[-MESSAGE_CACHE_SIZE:]
        message_cache.clear()
        message_cache.extend((list(base) + [dict(message)])[-MESSAGE_CACHE_SIZE:])
    warning(f"MESSAGE_CACHE: write failed; {message_id} kept in memory for "
            "reconnect, not yet on disk", category='web_interface')


def _message_cache_matches(message):
    """Accept replay only when durable stable identity and content match."""
    if not isinstance(message, dict):
        return False
    message_id = message.get("message_id")
    if not isinstance(message_id, str) or not message_id:
        return False
    with message_cache_lock:
        from utils.file_operations import atomic_writer

        if _web_gameplay_paused():
            return False

        acquired = False
        try:
            atomic_writer.acquire_lock(MESSAGE_CACHE_FILE)
            acquired = True
            if os.path.exists(MESSAGE_CACHE_FILE):
                with open(MESSAGE_CACHE_FILE, 'r', encoding='utf-8') as handle:
                    durable = json.load(handle)
                if not isinstance(durable, list):
                    return False
                durable = _with_unpersisted(durable)
                message_cache.clear()
                message_cache.extend(durable[-MESSAGE_CACHE_SIZE:])
                _set_message_cache_loaded(True)  # #2086
            else:
                durable = _with_unpersisted([])
            for cached in durable:
                if not isinstance(cached, dict):
                    continue
                if cached.get("message_id") == message_id:
                    return cached == message
        except Exception:
            return False
        finally:
            if acquired:
                atomic_writer.release_lock(MESSAGE_CACHE_FILE)
    return False

def _cache_message(message, *, commit_guard=None):
    """Cache a message once: "added", "duplicate", "paused", "rejected" or "failed" (#710)."""
    if not isinstance(message, dict):
        return "rejected"
    message_id = message.get("message_id")
    if message_id is not None and (
        not isinstance(message_id, str) or not message_id.strip()
    ):
        return "rejected"
    cacheable = message.get('type') in ['narration', 'user-input']
    cacheable = cacheable or message_id is not None
    if not cacheable:
        return "rejected"
    if message_id is None:
        # Cache/live/reconnect delivery must carry one identity. Mutating the
        # payload is intentional: the same ID is persisted and emitted live.
        message_id = f"msg-{uuid4().hex}"
        message["message_id"] = message_id
    with message_cache_lock:
        from utils.file_operations import atomic_writer, safe_write_json

        if _web_gameplay_paused():
            return "paused"

        acquired = False
        base = None
        try:
            # The file lock makes read/merge/write one cross-process operation.
            # Atomic replacement alone prevents torn JSON but cannot prevent
            # two server processes from overwriting each other's stable IDs.
            atomic_writer.acquire_lock(MESSAGE_CACHE_FILE, commit_guard=commit_guard)
            acquired = True
            try:
                if os.path.exists(MESSAGE_CACHE_FILE):
                    with open(MESSAGE_CACHE_FILE, 'r', encoding='utf-8') as handle:
                        durable = json.load(handle)
                    if not isinstance(durable, list):
                        raise ValueError("Display history must be a list")
                    base = durable[-MESSAGE_CACHE_SIZE:]
                else:
                    base = []
            except (OSError, ValueError):
                # #1373: an unreadable file must not rewind the ring; the line
                # is kept in memory and the file is left for the next write.
                _keep_unpersisted(message, _with_unpersisted(list(message_cache)), commit_guard)
                return "failed"
            base = _with_unpersisted(base)[-MESSAGE_CACHE_SIZE:]
            if message_id is not None and any(
                cached.get("message_id") == message_id
                for cached in base
                if isinstance(cached, dict)
            ):
                with commit_guard() if commit_guard is not None else nullcontext():
                    message_cache.clear()
                    message_cache.extend(base)
                    _set_message_cache_loaded(True)  # #2086: the deque is the file
                return "duplicate"
            candidate = (base + [dict(message)])[-MESSAGE_CACHE_SIZE:]
            # The cache is not game state: a read-only cache fails this write
            # instead of stopping the game, and it still runs after a save
            # stop, so the stop line reaches the browser (issue #654).
            if not safe_write_json(
                MESSAGE_CACHE_FILE,
                candidate,
                create_backup=False,
                acquire_lock=False,
                commit_guard=commit_guard,
                on_read_only="fail",
            ):
                _keep_unpersisted(message, base, commit_guard)
                _set_message_cache_loaded(True)  # #2086: the file's base, plus the line
                return "failed"
            _unpersisted_messages.clear()
            with commit_guard() if commit_guard is not None else nullcontext():
                message_cache.clear()
                message_cache.extend(candidate)
                _set_message_cache_loaded(True)  # #2086: the deque is the file
        except LiveProviderSuperseded:
            raise
        except Exception:
            _keep_unpersisted(
                message,
                base if base is not None else _with_unpersisted(list(message_cache)),
                commit_guard)
            if base is not None:
                # #2086: the file's base, plus the line (as the write-failed
                # branch above). base is None only if the raise came before or
                # during the read: then the deque is old memory, so no change.
                _set_message_cache_loaded(True)
            return "failed"
        finally:
            if acquired:
                atomic_writer.release_lock(MESSAGE_CACHE_FILE)
    return "added"


def add_to_message_cache(message, *, commit_guard=None):
    """Add a message once; stable IDs deduplicate replayable safe output."""
    return _cache_message(message, commit_guard=commit_guard) == "added"


def _web_status(message):
    # Preserve the busy edge, sequence, wait and input grant even for a hidden step.
    return "" if getattr(message, "internal_progress", False) else message


# #882: offer the notice to a reconnect only while its input is open.
# Never write a one-use instruction into the saved story.
_opening_action_notice = None


def _close_opening_action(notice):
    global _opening_action_notice
    with message_cache_lock:
        if _opening_action_notice is not notice:
            return
        _opening_action_notice = None
        try:
            socketio.emit('opening_action_closed', {'message_id': notice['message_id']})
        except Exception:
            # A disconnected page gets fresh history. Never lose the answer.
            pass


def _web_notice_hidden(payload):
    return isinstance(payload, dict) and (
        payload.get("library_import_success") is True or payload.get("internal_progress") is True
    )


def _queue_safe_player_output(message, *, commit_guard=None):
    """Route normalized player output through the existing web game queue."""
    global _opening_action_notice
    try:
        payload = dict(message)
        if _web_notice_hidden(payload):
            # Consume before cache and queue. False would trigger a console fallback.
            return True
        if payload.get("opening_action") is True:
            with message_cache_lock:
                if _web_gameplay_paused():
                    return False
                if payload.get("type") == "system":
                    _opening_action_notice = payload
                elif _opening_action_notice is not None:
                    payload["message_id"] = _opening_action_notice["message_id"]
                game_output_queue.put_nowait(payload)
                return True
        if payload.get("type") == "input_suggestion" or payload.get("session_only") is True:
            # #882: offered live once; never cached, so the server never replays it.
            # Words given back are kept by the page's own tab (#2577, stores/returnedWords.ts).
            status = "paused" if _web_gameplay_paused() else "live"
        else:
            status = _cache_message(payload, commit_guard=commit_guard)
        if status == "duplicate":
            # Stable-ID replay is successful when the exact message already
            # exists in the durable cache; do not enqueue a duplicate.
            matches = _message_cache_matches(payload)
            with commit_guard() if commit_guard is not None else nullcontext():
                return matches
        if status in ("paused", "rejected"):
            return False
        if status == "failed":
            # The cache only replays output after a reload; a failed write must
            # not hide the card. Show it once, live, as delivered (#710).
            warning(f"MESSAGE_CACHE: cache write failed; {payload.get('message_id')} "
                    "delivered live only, not replayable after reload",
                    category='web_interface')
        with commit_guard() if commit_guard is not None else nullcontext():
            game_output_queue.put_nowait(payload)
        return True
    except LiveProviderSuperseded:
        raise
    except Exception:
        return False


# NOTE: the sink is installed in handle_start_game(), NOT here at import
# time. This module is imported by action_handler even in terminal and
# headless modes; claiming the sink at import would silently swallow
# player output into game_output_queue where nothing drains it.


def _emit_pending_game_output(emit_function):
    """Drain current player output through a supplied Socket.IO emitter."""
    emitted = 0
    with message_cache_lock:
        if _web_gameplay_paused():
            return 0
        while True:
            try:
                message = game_output_queue.get_nowait()
            except queue.Empty:
                break
            try:
                # The read may have closed before the queue drained.
                if (isinstance(message, dict) and message.get("opening_action") is True
                        and (_opening_action_notice is None
                             or message.get("message_id") != _opening_action_notice["message_id"])):
                    continue
                emit_function("game_output", message)
                emitted += 1
            except Exception:
                break
    return emitted

def log_web_audit(event_name, **fields):
    """Emit a compact audit/debug log line for web actions."""
    details = ", ".join(f"{key}={value}" for key, value in fields.items())
    message = f"AUDIT: {event_name}"
    if details:
        message = f"{message} | {details}"
    debug(message, category="web_interface")

_queue_safe_player_output.live_turn_status = True


# Status callback function
def emit_status_update(status_message, is_processing, wait=None, sequence=None):
    """Emit status updates to the frontend. ``wait`` is the typed record of
    the model call that owns a processing status (#1271)."""
    global _input_permission_retry
    with _ui_operation_lock:
        restore = dict(_ui_operations['restore'] or {})
        retry = _input_permission_retry
        if retry is not _game_input_permission or _restore_pauses_gameplay(restore):
            retry = None
    recovery_required = restore.get('can_resume') is False
    if restore.get('pending') and not is_processing:
        status_message = restore.get('message', 'The lifecycle operation is finishing safely.')
        is_processing = True
    if recovery_required and not is_processing:
        status_message = restore.get('message', web_pause_notice())
    payload = {
        'message': _web_status(status_message),
        'is_processing': is_processing,
        'recovery_required': recovery_required,
    }
    if wait is not None and is_processing:
        payload['wait'] = wait_payload(wait)
    if sequence is not None:
        payload['status_sequence'] = sequence
    if retry is not None and sequence is not None and not is_processing:
        payload['input_permission'] = retry
    audience = _hero_gate.grant_audience() if 'input_permission' in payload else {}
    socketio.emit('status_update', payload, **audience)
    if 'input_permission' in payload:
        with _ui_operation_lock:
            if _input_permission_retry is retry:
                _input_permission_retry = None

def emit_status_detail(detail):
    """#1271: one status publication (message, is_processing, wait, seq), sent
    whole so a message never travels with another publication's wait. It runs
    inside the status lock, which is not reentrant: never call back into the
    status manager from here."""
    message, is_processing, wait, sequence = detail
    emit_status_update(message, is_processing, wait, sequence)

# Set the status callback: the web hears whole publications only.
set_status_callback(None)
set_detail_callback(emit_status_detail)

def clear_message_log():
    """#1285: setup reset another adventure's save (Reset removed the cache
    file); its lines must not stay above the new game, here or in a browser."""
    with message_cache_lock:
        message_cache.clear()
        _set_message_cache_loaded(True)  # #2086: a deliberate clear
        save_message_cache()
    socketio.emit('message_log_cleared', {})

set_message_log_reset_listener(clear_message_log)

# Set the compression callback
def emit_compression_event(event_type, data):
    """Emit compression progress events to the web interface"""
    if event_type in ("compression_start", "compression_progress", "compression_complete"):
        try:
            file_only(f"{event_type}: {data}", category="progress")
        except Exception:
            pass
    operation = dict(data)
    operation['event'] = event_type
    operation['status'] = 'failed' if event_type == 'compression_error' else ('complete' if event_type == 'compression_complete' else 'running')
    # Stamp the operation when published, before any snapshot can sample it.
    # The snapshot's own revision is assigned later, outside this lock.
    global _compression_sequence
    with _ui_operation_lock:
        _compression_sequence += 1
        stamp = dict(compression_sequence=_compression_sequence, server_instance_id=_server_instance_id)
        operation.update(stamp)
        _ui_operations['compression'] = operation
    socketio.emit(event_type, {**data, **stamp})

set_compression_callback(emit_compression_event)

def emit_welcome_progress(message, kind=None):
    """#214 D-214-4=A: background startup-welcome liveness. A SEPARATE
    presentational channel - never status_update{is_processing}, so it can
    never lock the command input. ``kind`` (#1422 F4) is additive."""
    if getattr(message, 'internal_progress', False):
        return  # Keep the current welcome visible.
    payload = {'message': message}
    if kind is not None:
        payload['kind'] = kind
    socketio.emit('welcome_progress', payload)

try:
    from core.managers.status_manager import status_manager as _status_manager_instance
    _status_manager_instance.set_welcome_callback(emit_welcome_progress)
except Exception:
    pass

def _is_operational_diagnostic(clean_line):
    """E2E gate 2a: operational diagnostics that must reach the Debug tab, not be
    swallowed as DM narration. The DM-section terminators only recognize UPPERCASE
    'DEBUG:/ERROR:/WARNING:'; recovery/quarantine/module lines carry an UNAMBIGUOUS
    bracket tag and were being appended to the narration buffer. We match ONLY those
    reserved bracket tags (by line prefix) -- deliberately NOT bare 'Error:'/'Warning:'
    words, which in-fiction DM prose could legitimately start a wrapped line with
    (a read-aloud sign/note), which would truncate narration. Engine diagnostics
    that must surface use one of these tags."""
    if not isinstance(clean_line, str):
        return False
    return clean_line.lstrip().startswith(('[LIFECYCLE]', '[MODULES]', '[STARTUP]'))


class WebOutputCapture:
    """Captures output and routes it to appropriate queues"""
    def __init__(self, queue, original_stream, is_error=False):
        self.queue = queue
        self.original_stream = original_stream
        self.is_error = is_error
        self.buffer = ""
        self.in_dm_section = False
        self.dm_buffer = []
        self.dm_section_is_startup = False

    def _publish_dm_content(self, content, *, commit_guard=None):
        message = {"type": "narration", "content": content, "message_id": f"msg-{uuid4().hex}"}
        with commit_guard() if commit_guard is not None else nullcontext():
            game_output_queue.put_nowait(message)
        add_to_message_cache(message, commit_guard=commit_guard)

    def write_player_narration(self, content, *, commit_guard):
        """Deliver guarded structured fallback without delayed parser buffers."""
        self._publish_dm_content(content, commit_guard=commit_guard)

    def _flush_dm_buffer(self):
        global startup_ready_emitted
        if not self.dm_buffer:
            return
        try:
            combined_content = '\n'.join(self.dm_buffer)
            combined_content = combined_content.replace('Dungeon Master:', '', 1).strip()
            if combined_content.strip():
                # DM narration is always type 'narration' so the client renders it
                # with the full DM message styling (avatar, header, Generate Image).
                # The old 'startup' type rendered as plain text with no formatting.
                self._publish_dm_content(combined_content)
                debug_output_queue.put({
                    'type': 'debug',
                    'content': f"[OUTPUT_TRACE] Sent DM content to game_output: {len(combined_content)} chars",
                    'timestamp': datetime.now().isoformat()
                })
        except Exception as e:
            try:
                debug_output_queue.put({
                    'type': 'debug',
                    'content': f"[OUTPUT_ERROR] DM content processing failed: {str(e)} - Buffer: {str(self.dm_buffer)}",
                    'timestamp': datetime.now().isoformat()
                })
            except Exception:
                pass
        finally:
            self.in_dm_section = False
            self.dm_buffer = []
            self.dm_section_is_startup = False
    
    def _mark_ready_from_player_prompt(self, clean_line):
        """Publish web readiness when the engine reaches its input prompt.

        ``input(prompt)`` writes the prompt without a trailing newline.  The
        legacy page waits for ``game_started``, so checking only completed
        lines can leave it stuck on ``Starting...`` even though the engine is
        already blocked for the player's command.
        """
        global startup_handoff_active, startup_ready_emitted, startup_phase
        if not (
            clean_line.startswith('[')
            and ('HP:' in clean_line or 'XP:' in clean_line)
        ):
            return False
        if not startup_ready_emitted:
            startup_handoff_active = False
            startup_ready_emitted = True
            startup_phase = "prompt_detected"
            debug_output_queue.put({
                'type': 'debug',
                'content': '[STARTUP_FALLBACK] game_started emitted via prompt detection - primary marker path may have failed',
                'timestamp': datetime.now().isoformat()
            })
            socketio.emit(
                "startup_status", {"status": "ready", "phase": "prompt_detected"}
            )
            socketio.emit(
                'game_started', {'message': 'Game started successfully'}, **_hero_gate.grant_audience()
            )
        return True

    def write(self, text):
        global startup_handoff_active, startup_ready_emitted, startup_phase, _startup_recovery_id
        # Write to original stream for console visibility (with error handling)
        try:
            # Ensure text is a string and handle encoding issues
            if isinstance(text, bytes):
                text = text.decode('utf-8', errors='replace')
            elif not isinstance(text, str):
                text = str(text)
            
            self.original_stream.write(text)
            self.original_stream.flush()
        except (BrokenPipeError, OSError, UnicodeEncodeError, AttributeError):
            # Ignore broken pipe errors, encoding errors, and attribute errors during output capture
            pass
        except Exception:
            # Catch any other unexpected errors and continue
            pass
        
        # Buffer text until we have a complete line
        self.buffer += text
        if '\n' in self.buffer:
            lines = self.buffer.split('\n')
            # Process all complete lines
            for line in lines[:-1]:
                # Clean the line of ANSI codes for checking content
                clean_line = self.strip_ansi_codes(line)

                # Startup marker stream: drive web readiness state.
                marker_line = False
                if "STARTUP_MARKER:" in clean_line:
                    try:
                        marker_line = True
                        marker_payload = clean_line.split("STARTUP_MARKER:", 1)[1].strip()
                        marker_data = json.loads(marker_payload)
                        phase = marker_data.get("phase", "")
                        if phase in {
                            "startup_handoff_begin",
                            "startup_wizard_sync",
                            "startup_wizard_complete",
                            "startup_context_built",
                            "startup_kickoff_attempted",
                            "startup_module_selection",
                            "startup_interview",
                            "startup_review",
                            "startup_configuration_required",
                            "startup_location",
                            "startup_character_commit",
                            "startup_party_commit",
                            "startup_checkpoint_commit",
                        }:
                            if (
                                phase == "startup_kickoff_attempted"
                                and marker_data.get("source") == "welcome_worker"
                                and startup_ready_emitted
                            ):
                                # A detached welcome can retry while this launch is playable.
                                continue
                            startup_handoff_active = True
                            startup_phase = phase
                            socketio.emit("startup_status", {"status": "in_progress", "phase": phase})
                        if phase in {"startup_kickoff_done", "startup_loop_ready"}:
                            # #214: startup_loop_ready fires when the game
                            # loop reaches its input read - input unlocks
                            # IMMEDIATELY while a background welcome may still
                            # be generating (D-214-1=B).
                            startup_handoff_active = False
                            startup_phase = phase
                            socketio.emit("startup_status", {"status": "ready", "phase": phase})
                            # Marker is authoritative - emit immediately when detected
                            if not startup_ready_emitted:
                                startup_ready_emitted = True
                                socketio.emit('game_started', {'message': 'Game started successfully'}, **_hero_gate.grant_audience())
                        elif phase == "startup_kickoff_skipped":
                            if marker_data.get("result") == "already_done":
                                startup_handoff_active = False
                                startup_phase = phase
                                socketio.emit("startup_status", {"status": "ready", "phase": phase})
                                if not startup_ready_emitted:
                                    startup_ready_emitted = True
                                    socketio.emit('game_started', {'message': 'Game started successfully'}, **_hero_gate.grant_audience())
                        elif phase in {"startup_kickoff_failed", "startup_kickoff_stale_discarded"}:
                            startup_handoff_active = False
                            startup_phase = phase
                            import config
                            _startup_recovery_id = ""
                            if getattr(config, "STARTUP_RECOVERY_TOKEN", None):
                                _startup_recovery_id = (dm_main.load_startup_state() or {}).get("startup_attempt_id") or ""
                            socketio.emit("startup_status", {
                                "status": "failed",
                                "phase": phase,
                                # Only a configured server offers manual recovery.
                                "startupAttemptId": _startup_recovery_id,
                            })
                    except Exception:
                        pass
                    if marker_line:
                        continue
                
                # Check if this is a player status/prompt line
                if self._mark_ready_from_player_prompt(clean_line):
                    # This is a player prompt - send to debug
                    debug_output_queue.put({
                        'type': 'debug',
                        'content': clean_line,
                        'timestamp': datetime.now().isoformat()
                    })
                # Check if this starts a Dungeon Master section
                elif "Dungeon Master:" in clean_line:
                    try:
                        # #1167: a DM line already open is published, never replaced
                        self._flush_dm_buffer()
                        # Start capturing DM content
                        self.in_dm_section = True
                        self.dm_buffer = [clean_line]
                        self.dm_section_is_startup = startup_handoff_active
                        # Debug trace for combat output
                        debug_output_queue.put({
                            'type': 'debug',
                            'content': f"[OUTPUT_TRACE] Started DM section: {clean_line[:100]}...",
                            'timestamp': datetime.now().isoformat()
                        })
                    except Exception:
                        # If DM section initialization fails, send to debug instead
                        debug_output_queue.put({
                            'type': 'debug',
                            'content': f"[OUTPUT_ERROR] DM section init failed: {clean_line}",
                            'timestamp': datetime.now().isoformat()
                        })
                elif self.in_dm_section:
                    # Check if we're still in DM section
                    if line.strip() == "":
                        try:
                            # Empty line - still part of DM section, add to buffer
                            self.dm_buffer.append("")
                        except Exception:
                            # If buffer append fails, reset DM section
                            self.in_dm_section = False
                            self.dm_buffer = []
                    elif any(marker in clean_line for marker in ['DEBUG:', 'ERROR:', 'WARNING:']) or \
                         _is_operational_diagnostic(clean_line) or \
                         clean_line.startswith('[') and ('HP:' in clean_line or 'XP:' in clean_line) or \
                         clean_line.startswith('>'):
                        # This ends the DM section - send accumulated DM content as single message
                        # (issue #167 / E2E 2a: operational diagnostics now terminate the DM
                        # section and route to debug instead of being swallowed as narration.)
                        self._flush_dm_buffer()
                        # Send this line to debug
                        try:
                            debug_output_queue.put({
                                'type': 'debug',
                                'content': clean_line,
                                'timestamp': datetime.now().isoformat(),
                                'is_error': self.is_error or 'ERROR:' in clean_line
                            })
                        except Exception:
                            # If debug queue fails, just continue
                            pass
                    else:
                        # Still in DM section - check if it's a debug message
                        if any(marker in clean_line for marker in [
                            'Lightweight chat history updated',
                            'System messages removed:',
                            'User messages:',
                            'Assistant messages:',
                            'not found. Skipping',
                            'not found. Returning None',
                            'has an invalid JSON format',
                            'Current Time:',
                            'Time Advanced:',
                            'New Time:',
                            'Days Passed:',
                            'Loading module areas',
                            'Graph built:',
                            '[OK] Loaded'
                        ]):
                            # This is a debug message - send to debug output instead
                            debug_output_queue.put({
                                'type': 'debug',
                                'content': clean_line,
                                'timestamp': datetime.now().isoformat()
                            })
                            # End the DM section and send what we have so far
                            if self.dm_buffer:
                                try:
                                    combined_content = '\n'.join(self.dm_buffer)
                                    combined_content = combined_content.replace('Dungeon Master:', '', 1).strip()
                                    if combined_content.strip():
                                        self._publish_dm_content(combined_content)
                                except Exception:
                                    # If DM content processing fails, just continue
                                    pass
                            self.in_dm_section = False
                            self.dm_buffer = []
                        else:
                            try:
                                # Not a debug message - add to buffer
                                self.dm_buffer.append(clean_line)
                            except Exception:
                                # If buffer append fails, reset DM section
                                self.in_dm_section = False
                                self.dm_buffer = []
                else:
                    # Not in DM section - check if it's a debug message that should be filtered
                    if any(marker in clean_line for marker in [
                        'Lightweight chat history updated',
                        'System messages removed:',
                        'User messages:',
                        'Assistant messages:',
                        'not found. Skipping',
                        'not found. Returning None',
                        'has an invalid JSON format',
                        'Current Time:',
                        'Time Advanced:',
                        'New Time:',
                        'Days Passed:',
                        'Loading module areas',
                        'Graph built:',
                        '[OK] Loaded'
                    ]):
                        # These are debug messages - send to debug output
                        debug_output_queue.put({
                            'type': 'debug',
                            'content': clean_line,
                            'timestamp': datetime.now().isoformat()
                        })
                    elif line.strip():  # Only send non-empty lines
                        debug_output_queue.put({
                            'type': 'debug',
                            'content': clean_line,
                            'timestamp': datetime.now().isoformat(),
                            'is_error': self.is_error or 'ERROR:' in clean_line
                        })
            # Keep the incomplete line in buffer
            self.buffer = lines[-1]
    
        # ``input(prompt)`` does not append a newline. Inspect the buffered
        # fragment as well so both web clients become playable at the exact
        # point where the engine begins accepting input.
        self._mark_ready_from_player_prompt(self.strip_ansi_codes(self.buffer))

    def strip_ansi_codes(self, text):
        """Remove ANSI escape codes from text"""
        import re
        ansi_escape = re.compile(r'\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])')
        return ansi_escape.sub('', text)
    
    def flush(self):
        # If we're in a DM section, flush it as single message
        if self.in_dm_section and self.dm_buffer:
            combined_content = '\n'.join(self.dm_buffer)
            # Remove "Dungeon Master:" prefix from the beginning if present
            combined_content = combined_content.replace('Dungeon Master:', '', 1).strip()
            if combined_content.strip():  # Only send if there's actual content
                self._publish_dm_content(combined_content)
            self.in_dm_section = False
            self.dm_buffer = []
        
        if self.buffer:
            # Don't recursively call write() - just add newline to buffer
            self.buffer += '\n'
        try:
            self.original_stream.flush()
        except (BrokenPipeError, OSError, UnicodeEncodeError, AttributeError):
            # Ignore broken pipe errors, encoding errors, and attribute errors during flush
            pass
        except Exception:
            # Catch any other unexpected errors and continue
            pass

def _input_permission_after(permission, state):
    return {'launch_revision': permission['launch_revision'], 'revision': permission['revision'] + 1, 'state': state}


def _emit_input_permission(permission):
    global _input_permission_retry
    try:
        socketio.emit('input_permission_changed', permission, **_hero_gate.grant_audience())
    except Exception:
        # The reader's next ready status can carry a missed open grant.
        with _ui_operation_lock:
            if permission is _game_input_permission and permission['state'] in ('prompt', 'play'):
                _input_permission_retry = permission


def _park_web_input():
    global _game_input_permission
    from core.managers.roll_prompt import free_read

    worker = threading.current_thread()
    ordinary = free_read()
    with _ui_operation_lock:
        if (worker is not game_thread or _restore_pauses_gameplay(_ui_operations['restore'])
                or _game_input_permission['state'] == 'play'):
            return None

    # Connect shares the drain, so a joining page cannot consume the pending
    # question for itself. The grant becomes readable only after delivery.
    with message_cache_lock:
        _emit_pending_game_output(socketio.emit)
        with _ui_operation_lock:
            if worker is not game_thread or _restore_pauses_gameplay(_ui_operations['restore']):
                return None
            permission = _input_permission_after(_game_input_permission, 'play' if ordinary else 'prompt')
            if not ordinary and startup_handoff_active:
                permission['setup_prompt'] = uuid4().hex
            _game_input_permission = permission
        _emit_input_permission(permission)

    if ordinary:
        return None

    def close():
        global _game_input_permission
        with _ui_operation_lock:
            if worker is not game_thread or _game_input_permission is not permission:
                return
            closed = _input_permission_after(permission, 'closed')
            _game_input_permission = closed
        _emit_input_permission(closed)

    return close


class _HeroYieldClick:
    """A button can answer its own in-memory read only. Never a line."""
    def __init__(self, notice):
        self.notice = notice


class WebInput:
    """Handles input from the web interface"""
    from contextlib import contextmanager as _contextmanager

    def __init__(self, queue):
        self.queue = queue
        self.park_input = None
        self.read_started = False
        self.setup_scope = None
        self.player_queued = False

    @_contextmanager
    def setup_request(self, scope):
        from utils.capture.live_provider_call import LiveProviderSuperseded

        with scope.lock:
            self.setup_scope = scope
        try:
            yield
        finally:
            with scope.lock:
                self.setup_scope = None
                # A late stop must unwind even if the response just returned.
                if (scope.supersession or {}).get("kind") == "hero_switch":
                    raise LiveProviderSuperseded("setup superseded")
    
    def readline(self):
        # Only this game thread opens the offer and reads its answer.
        notice = _opening_action_notice
        try:
            return self._readline()
        finally:
            if notice is not None:
                _close_opening_action(notice)

    def read_hero_yield(self, prompt):
        notice = {"type": "system", "channel": "system", "opening_action": True,
                  "message_id": "msg-" + uuid4().hex, "content": prompt,
                  "yield_button": "Surrender"}
        with message_cache_lock:
            if not _queue_safe_player_output(notice):
                raise EOFError
            notice = _opening_action_notice
        try:
            answer = self._readline(yield_notice=notice)
            if not answer:
                raise EOFError
            return answer
        finally:
            _close_opening_action(notice)

    def _readline(self, yield_notice=None):
        from utils.capture.live_provider_call import (
            LiveProviderSuperseded, service_live_input_boundary,
        )

        service_live_input_boundary()
        if _web_gameplay_paused():
            raise LiveProviderSuperseded('An accepted lifecycle control stopped gameplay')
        close = self.park_input() if self.park_input is not None else None
        self.read_started = True
        try:
            from core.managers import roll_prompt
            with roll_prompt.web_combat_card():
                return self._read_queued_line(close, yield_notice)
        finally:
            if close is not None:
                close()

    def _read_queued_line(self, close, yield_notice):
        from utils.capture.live_provider_call import (
            LiveProviderSuperseded, service_live_input_boundary,
        )

        # Signal that we're ready for input (with error handling)
        try:
            from core.managers.status_manager import status_ready
            # Game thread parking for input = authoritative open-input
            # boundary, even mid-scope (combat sub-loop turns).
            status_ready(at_input_boundary=True)
        except Exception:
            # If status_ready fails, continue without it
            pass
        
        # Wait patiently for input from the web interface. A turn-based game
        # should block at the prompt indefinitely, exactly like a terminal would.
        # (Previously this capped at 1000 * 0.1s = 100s and then returned '\n',
        # which made the combat loop busy-spin on empty input -- see issue #122.)
        while True:
            drained = service_live_input_boundary()
            if _web_gameplay_paused():
                raise LiveProviderSuperseded('An accepted lifecycle control stopped gameplay')
            if drained:
                # Re-open only the game thread's existing parked input boundary.
                try:
                    from core.managers.status_manager import status_ready
                    status_ready(at_input_boundary=True)
                except Exception:
                    pass
            try:
                user_input = self.queue.get(timeout=0.5)
                if isinstance(user_input, _HeroYieldClick) and user_input.notice is not yield_notice:
                    continue
                from web.hero_selection import Park
                # A click racing an already queued command cannot answer the next read.
                token = getattr(user_input, 'combat_roll_id', None)
                if token is not None:
                    from core.managers import roll_prompt
                    if (roll_prompt.current() or {}).get('id') != token:
                        continue
                if isinstance(user_input, Park):
                    user_input.wait()
                    continue
            except queue.Empty:
                # #214: the game thread parks here between turns; this pump
                # services the off-thread startup-welcome lifecycle (lease
                # renewal, handback apply/discard) without fake player input.
                try:
                    from core.managers.status_manager import run_input_poll_hook
                    run_input_poll_hook()
                except Exception:
                    pass
                # A welcome handback may publish busy while this read is parked.
                # Reopen only after its synchronous game-thread work has finished,
                # and only if lifecycle controls have not stopped gameplay.
                service_live_input_boundary()
                if _web_gameplay_paused():
                    raise LiveProviderSuperseded('An accepted lifecycle control stopped gameplay')
                try:
                    from core.managers.status_manager import status_manager, status_ready
                    if status_manager.is_processing():
                        status_ready(at_input_boundary=True)
                except Exception:
                    pass
                continue
            except (BrokenPipeError, OSError, IOError, EOFError):
                # Genuine end-of-input: return '' so input() raises EOFError and
                # the caller's loop exits cleanly instead of spinning on empty lines.
                return ''
            except Exception:
                # Unexpected failure: signal EOF for a clean exit rather than
                # looping forever on empty input.
                return ''
            if close is not None:
                close()
            service_live_input_boundary()
            if _web_gameplay_paused():
                raise LiveProviderSuperseded('An accepted lifecycle control stopped gameplay')
            if user_input is None:
                return ''
            if isinstance(user_input, _HeroYieldClick):
                return True
            # #2072 a1: tell the game loop whether this line was checked and
            # accepted by the web handler (input() drops the str subclass).
            from utils import play_allowance as _allowance

            _allowance.note_read(isinstance(user_input, _allowance.AcceptedLine))
            if isinstance(user_input, str):
                return user_input + '\n'
            return str(user_input) + '\n'

@app.route('/')
def index():
    """Serve the main game interface"""
    if app.config['PLAYER_UI'] != 'legacy':
        return redirect('/play/')
    # Read version from VERSION file
    try:
        with open('VERSION', 'r') as f:
            version = f.read().strip()
    except:
        version = "0.3.2"

    return render_template('game_interface.html', version=version, restart_button_label=player_labels.restart_button_label,
                           web_pause_notice=web_pause_notice, combat_recovery_notice=combat_recovery_notice)

@app.route('/static/media/videos/<path:filename>')
def serve_video(filename):
    """Serve video files from the media directory"""
    import os
    from flask import send_file
    from web.media_paths import resolve_file_within
    video_path = resolve_file_within(os.path.join(os.path.dirname(__file__), 'static', 'media', 'videos'), filename)
    if video_path is not None:
        return send_file(video_path, mimetype='video/mp4')
    return "Video not found", 404

@app.route('/static/dm_logo.png')
def serve_dm_logo():
    """Serve the DM logo image"""
    import mimetypes
    from flask import send_file
    # Go up one directory to find dm_logo.png at the root
    logo_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'dm_logo.png')
    return send_file(logo_path, mimetype='image/png')

@app.route('/static/icons/<path:filename>')
def serve_icon(filename):
    """Serve icon images from the icons directory"""
    import mimetypes
    from flask import send_file
    # Ensure the filename ends with .png for security
    if not filename.endswith('.png'):
        return "Not found", 404
    from web.media_paths import resolve_file_within
    icon_path = resolve_file_within(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'icons'), filename)
    if icon_path is not None:
        return send_file(icon_path, mimetype='image/png')
    return "Not found", 404

@app.route('/static/portraits/<path:filename>')
def serve_portrait(filename):
    """Serve character portrait images."""
    import mimetypes
    from flask import send_file
    # Ensure the filename ends with .png for security
    if not filename.endswith('.png'):
        return "Not found", 404
    from web.media_paths import resolve_file_within
    from utils.data_root import portrait_directory
    portrait_path = resolve_file_within(portrait_directory('.', static_dir), filename)
    if portrait_path is not None:
        response = send_file(portrait_path, mimetype='image/png', conditional=False)
        response.headers['Cache-Control'] = 'private, no-store'
        return response
    return "Not found", 404

@app.route('/media/<media_type>/<path:filename>')
def serve_module_media(media_type, filename):
    """
    Smart media endpoint that checks module-specific media first, then falls back to static.
    Priority order:
    1. modules/[current_module]/media/[type]/[filename]
    2. web/static/media/[type]/[filename]
    
    media_type: 'monsters', 'npcs', or 'environment'
    filename: the requested file (e.g., 'goblin_thumb.jpg', 'grimjaw_video.mp4')
    """
    import mimetypes
    from flask import send_file
    from utils.file_operations import safe_read_json
    from web.media_paths import resolve_media_path

    # #1755: a saved scene image, served only from the module the URL names.
    if media_type == 'images':
        from web.media_paths import resolve_generated_image
        parts = filename.split('/')
        resolved = resolve_generated_image(parts[0], parts[1], 'modules') if len(parts) == 2 else None
        if resolved is None:
            warning(f"Generated image not found or refused: {filename}")
            return "Media not found", 404
        return send_file(resolved, mimetype='image/png')

    # Determine current module from party tracker
    current_module = None
    party_data = safe_read_json('party_tracker.json')
    if party_data:
        # Check both 'module' and 'module_name' fields for compatibility
        current_module = party_data.get('module') or party_data.get('module_name')

    if media_type == 'atlas':
        from web.map_art import resolve_art
        resolved = resolve_art(party_data or {}, filename)
        if resolved is None:
            return "Media not found", 404
        response = send_file(resolved, mimetype='image/webp')
        response.cache_control.private = True
        return response

    # The filename is URL-controlled. resolve_media_path refuses anything
    # that could leave the media directory (../, absolute, backslash, NUL)
    # and only returns an existing file inside one of the allowed roots.
    static_media_dir = os.path.join(os.path.dirname(__file__), 'static', 'media')
    resolved = resolve_media_path(media_type, filename, current_module,
                                  'modules', static_media_dir)
    if resolved is None:
        warning(f"Media file not found or refused: {media_type}/{filename}")
        return "Media not found", 404
    mimetype, _ = mimetypes.guess_type(resolved)
    return send_file(resolved, mimetype=mimetype)

@app.route('/get_character_data')
def get_character_data():
    """Get character data including class for NPC portraits."""
    try:
        from utils.file_operations import safe_read_json
        
        character_name = request.args.get('character_name')
        if not character_name:
            return jsonify({'error': 'No character name provided'}), 400
        
        # Look for character file in characters folder. #1998: the name must
        # stay inside it.
        from web.media_paths import refused_name, resolve_file_within
        refused = refused_name(character_name=character_name)
        if refused:
            return jsonify({'error': refused['error'], 'reason': refused['reason']}), 400
        character_path = resolve_file_within('characters', f'{character_name}.json')
        character_data = safe_read_json(character_path) if character_path else None
        
        if character_data:
            # Return relevant character data
            return jsonify({
                'name': character_data.get('name'),
                'class': character_data.get('class'),
                'race': character_data.get('race'),
                'level': character_data.get('level')
            })
        else:
            return jsonify({'error': 'Character not found'}), 404
            
    except Exception as e:
        error(f"Error getting character data: {e}", exception=e, category="web_interface")
        return jsonify({'error': str(e)}), 500


def _effective_character_for_ui(character_data):
    """Project declarative modifiers without changing the saved sheet."""
    if not isinstance(character_data, dict):
        return character_data
    from core.effects.model import without_stat_block_grant_proof

    try:
        from core.effects.effective import effective_sheet
        character_data = effective_sheet(character_data)
    except Exception:
        pass
    character_data = without_stat_block_grant_proof(character_data)
    # spent-item1: a row the engine spent to 0 is no longer carried; the
    # panels leave it out (the saved sheet keeps it until the next
    # equipment change clears it, #1197).
    from core.nql.item_use import held
    if isinstance(character_data, dict) and isinstance(character_data.get("equipment"), list):
        character_data = dict(character_data, equipment=[row for row in character_data["equipment"] if held(row)])
    return character_data

from web.portrait_security import bounded_portrait_upload, decode_portrait
from werkzeug.exceptions import HTTPException

@app.route('/upload-portrait', methods=['POST'])
@bounded_portrait_upload
def upload_portrait():
    """Handle character portrait upload, cropping, and saving."""
    try:
        if 'portrait' not in request.files:
            return jsonify({'success': False, 'message': 'No file part'})
        
        file = request.files['portrait']
        character_name = request.form.get('characterName')

        if file.filename == '' or not character_name:
            return jsonify({'success': False, 'message': 'No selected file or character name'})

        import re
        if not re.fullmatch(r"[a-z0-9_'-]{1,100}", character_name):
            return jsonify({'success': False, 'message': 'Invalid character name'}), 400
        if request.content_length and request.content_length > 10 * 1024 * 1024:
            return jsonify({'success': False, 'message': 'Portrait must be smaller than 10 MB'}), 413

        if file:
            # Create the portraits directory if it doesn't exist
            from utils.data_root import portrait_directory
            portraits_dir = portrait_directory('.', static_dir)
            os.makedirs(portraits_dir, exist_ok=True)

            # Open the image with Pillow
            img = decode_portrait(file.stream)

            # --- Cropping Logic ---
            width, height = img.size
            if width != height:
                # Find the smaller dimension
                min_dim = min(width, height)
                # Calculate coordinates for a center crop
                left = (width - min_dim) / 2
                top = (height - min_dim) / 2
                right = (width + min_dim) / 2
                bottom = (height + min_dim) / 2
                img = img.crop((left, top, right, bottom))
            
            # Resize to a standard size (e.g., 256x256) for consistency
            img = img.resize((256, 256), Image.Resampling.LANCZOS)

            # Save the processed image as PNG in web static folder
            save_filename = f"{character_name}.png"
            save_path = os.path.join(portraits_dir, save_filename)
            img.save(save_path, 'PNG')
            
            # Also save to the character's module folder for persistence
            try:
                # Get current module from party tracker
                party_tracker_path = 'party_tracker.json'
                if os.path.exists(party_tracker_path):
                    with open(party_tracker_path, 'r', encoding='utf-8') as f:
                        party_tracker = json.load(f)
                        current_module = party_tracker.get('module', '').replace(' ', '_')
                        
                        if current_module:
                            from utils.module_path_manager import ModulePathManager
                            manager = ModulePathManager(current_module)
                            module_portraits_dir = os.path.join(manager.module_dir, 'portraits')
                            os.makedirs(module_portraits_dir, exist_ok=True)
                            module_save_path = os.path.join(module_portraits_dir, save_filename)
                            img.save(module_save_path, 'PNG')
                            info(f"PORTRAIT: Also saved to module folder at {module_save_path}")
            except Exception as e:
                warning(f"PORTRAIT: Could not save to module folder: {e}")
            
            info(f"PORTRAIT: Saved new portrait for {character_name} to {save_path}")
            return jsonify({'success': True, 'message': 'Portrait uploaded successfully'})

    except HTTPException:
        raise
    except Exception as e:
        error(f"PORTRAIT: Upload failed", exception=e, category="web_interface")
        return jsonify({'success': False, 'message': 'Unable to process this portrait. Use a PNG, JPEG or WebP image up to 16 megapixels.'}), 400

@app.route('/spell-data')
def get_spell_data():
    """Serve spell repository data for tooltips"""
    try:
        from core.ai.srd_reference import load_srd_reference_index

        spell_data = load_srd_reference_index().compatibility_spell_map()
        return jsonify(spell_data)
    except (FileNotFoundError, OSError, ValueError):
        return jsonify({})

# ============================================================================
# MODULE TOOLKIT API ENDPOINTS
# ============================================================================

@app.route('/toolkit')
def toolkit_interface():
    """Serve the module toolkit interface"""
    if not TOOLKIT_AVAILABLE:
        return "Module Toolkit not available", 503
    return render_template('module_toolkit.html')

@app.route('/api/toolkit/build-level')
def get_build_level():
    """The sentence beside the wish: for which level the adventure will be made."""
    from utils.build_inputs import build_levels_line
    return jsonify({'text': build_levels_line()})

@app.route('/api/toolkit/packs')
def get_packs():
    """Get list of available graphic packs"""
    if not TOOLKIT_AVAILABLE:
        # Return an error if the toolkit isn't available, so the frontend knows why it's empty.
        return jsonify({'error': 'Module Toolkit components are not available on the server.'}), 503

    try:
        from core.toolkit.pack_manager import PackManager
        manager = PackManager()
        # First, get the complete list of packs, including the unwanted ones.
        all_packs = manager.list_available_packs()
        
        # Now, filter the list to exclude any pack whose 'name' starts with a '.'
        # This is a standard way to handle hidden/system folders.
        filtered_packs = [pack for pack in all_packs if not pack.get('name', '').startswith('.')]
        
        # Return only the clean, filtered list to the frontend.
        return jsonify(filtered_packs)
    except Exception as e:
        # This is the most important change.
        # Instead of failing silently, we now send the actual error back to the browser.
        error_message = f"TOOLKIT: Failed to list packs: {e}"
        error(error_message) # Log the error to the server console
        # Return a JSON object with the error and a 500 Internal Server Error status.
        return jsonify({'error': str(e)}), 500

@app.route('/api/toolkit/packs/create', methods=['POST'])
def create_pack():
    """Create a new graphic pack"""
    if not TOOLKIT_AVAILABLE:
        return jsonify({'success': False, 'error': 'Toolkit not available'})
    
    try:
        data = request.json
        from web.media_paths import refused_name  # #1998
        refused = refused_name(pack_name=(data or {}).get('name'))
        if refused:
            return jsonify(refused), 400
        from core.toolkit.pack_manager import PackManager
        manager = PackManager()
        # Pass all the new fields to the manager
        result = manager.create_pack(
            name=data.get('name'),
            display_name=data.get('display_name'),
            style_template=data.get('style', 'custom'),  # Default to custom style
            author=data.get('author', 'Module Toolkit User'),
            description=data.get('description', '')
        )
        return jsonify(result)
    except Exception as e:
        error(f"TOOLKIT: Failed to create pack: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/toolkit/packs/<pack_name>/activate', methods=['POST'])
def activate_pack(pack_name):
    """Activate a graphic pack with optional backup"""
    from web.media_paths import refused_name  # #1998
    refused = refused_name(pack_name=pack_name)
    if refused:
        return jsonify(refused), 400
    if not TOOLKIT_AVAILABLE:
        return jsonify({'success': False, 'error': 'Toolkit not available'})
    
    try:
        # Check if backup should be created
        create_backup = request.json.get('create_backup', False) if request.json else False
        
        # If backup requested, create a backup pack from current live game assets FIRST
        if create_backup:
            backup_result = create_live_assets_backup_pack()
            if not backup_result.get('success'):
                warning(f"TOOLKIT: Failed to create live assets backup: {backup_result.get('error')}")
        
        from core.toolkit.pack_manager import PackManager
        manager = PackManager()
        result = manager.activate_pack(pack_name, create_backup=False)  # Don't need pack backup since we did live backup
        
        # If activation successful, copy all assets to the live game folders
        if result.get('success'):
            # First, copy the monster assets (NO individual backup needed)
            copy_pack_monsters_to_game(pack_name)
            # Then, copy the NPC assets (NO individual backup needed)
            copy_pack_npcs_to_game(pack_name)
        
        return jsonify(result)
    except Exception as e:
        error(f"TOOLKIT: Failed to activate pack: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/toolkit/packs/<pack_name>/export')
def export_pack(pack_name):
    """Export a pack as ZIP file"""
    from web.media_paths import refused_name  # #1998
    refused = refused_name(pack_name=pack_name)
    if refused:
        return jsonify(refused), 400
    if not TOOLKIT_AVAILABLE:
        return jsonify({'success': False, 'error': 'Toolkit not available'})
    
    try:
        import tempfile
        from core.toolkit.pack_manager import PackManager
        manager = PackManager()
        
        # Export to temp directory
        with tempfile.TemporaryDirectory() as temp_dir:
            result = manager.export_pack(pack_name, temp_dir)
            if result['success']:
                # Send the ZIP file
                zip_path = result['zip_path']
                with open(zip_path, 'rb') as f:
                    zip_data = f.read()
                
                response = Response(
                    zip_data,
                    mimetype='application/zip',
                    headers={
                        'Content-Disposition': f'attachment; filename={os.path.basename(zip_path)}'
                    }
                )
                return response
            else:
                return jsonify(result), 400
    except Exception as e:
        error(f"TOOLKIT: Failed to export pack: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/toolkit/packs/<pack_name>', methods=['DELETE'])
def delete_pack(pack_name):
    """Delete a graphic pack"""
    from web.media_paths import refused_name  # #1998
    refused = refused_name(pack_name=pack_name)
    if refused:
        return jsonify(refused), 400
    if not TOOLKIT_AVAILABLE:
        return jsonify({'success': False, 'error': 'Toolkit not available'})
    
    try:
        from core.toolkit.pack_manager import PackManager
        manager = PackManager()
        result = manager.delete_pack(pack_name)
        return jsonify(result)
    except Exception as e:
        error(f"TOOLKIT: Failed to delete pack: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/toolkit/packs/<pack_name>/merge', methods=['POST'])
def merge_pack(pack_name):
    """Merges a specified pack into the currently active pack."""
    if not TOOLKIT_AVAILABLE:
        return jsonify({'success': False, 'error': 'Toolkit not available'}), 503

    try:
        # --- BACKEND LOGIC TO BE IMPLEMENTED ---
        # 1. Create an instance of PackManager.
        #    manager = PackManager()
        #
        # 2. Get the currently active pack. This will be the DESTINATION.
        #    active_pack = manager.get_active_pack()
        #    if not active_pack:
        #        return jsonify({'success': False, 'error': 'No active pack found to merge into.'})
        #
        # 3. The `pack_name` from the URL is the SOURCE pack.
        #
        # 4. Call a new method on the manager, e.g., `manager.merge_pack(source_pack_name=pack_name, dest_pack_name=active_pack['name'])`
        #    This method will need to:
        #      a. Get the file paths for both packs.
        #      b. Iterate through all files (monsters, videos) in the source pack.
        #      c. For each file, copy it to the destination pack, overwriting if it exists.
        #      d. After copying, re-scan the destination pack's manifest to update monster/video counts.
        #
        # 5. Return the result from the manager.
        # --- END OF LOGIC TO BE IMPLEMENTED ---

        # For now, return a placeholder success message.
        info(f"TOOLKIT: Placeholder merge request for pack '{pack_name}'")
        return jsonify({'success': True, 'message': f"Placeholder: Successfully merged '{pack_name}' into the active pack."})

    except Exception as e:
        error(f"TOOLKIT: Failed to merge pack '{pack_name}': {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/toolkit/export-monsters-to-pack', methods=['POST'])
def export_monsters_to_pack():
    """Export selected monsters from a source pack to a new custom pack"""
    if not TOOLKIT_AVAILABLE:
        return jsonify({'success': False, 'error': 'Toolkit not available'}), 503
    
    try:
        data = request.json
        pack_name = data.get('pack_name')
        display_name = data.get('display_name')
        author = data.get('author')
        description = data.get('description', '')
        style = data.get('style', 'custom')
        source_pack = data.get('source_pack')
        monster_ids = data.get('monster_ids', [])
        from web.media_paths import refused_name  # #1998
        refused = refused_name(pack_name=[pack_name, source_pack], monster_id=monster_ids)
        if refused:
            return jsonify(refused), 400
        
        if not all([pack_name, display_name, author, source_pack, monster_ids]):
            return jsonify({'success': False, 'error': 'Missing required fields'})
        
        info(f"TOOLKIT: Creating new pack '{pack_name}' with {len(monster_ids)} monsters from '{source_pack}'")
        
        import os
        import shutil
        import json
        from datetime import datetime
        
        # Create pack directory
        pack_dir = os.path.join('graphic_packs', pack_name)
        if os.path.exists(pack_dir):
            return jsonify({'success': False, 'error': f'Pack "{pack_name}" already exists'})
        
        os.makedirs(pack_dir)
        monsters_dir = os.path.join(pack_dir, 'monsters')
        os.makedirs(monsters_dir)
        
        # Source pack directory
        source_dir = os.path.join('graphic_packs', source_pack, 'monsters')
        if not os.path.exists(source_dir):
            shutil.rmtree(pack_dir)  # Clean up
            return jsonify({'success': False, 'error': f'Source pack "{source_pack}" not found'})
        
        # Copy monster files
        exported_count = 0
        skipped = []
        
        for monster_id in monster_ids:
            copied = False
            
            # Try to copy image file (jpg or png)
            for ext in ['.jpg', '.png']:
                source_image = os.path.join(source_dir, f'{monster_id}{ext}')
                if os.path.exists(source_image):
                    dest_image = os.path.join(monsters_dir, f'{monster_id}{ext}')
                    shutil.copy2(source_image, dest_image)
                    copied = True
                    
                    # Copy thumbnail if exists
                    source_thumb = os.path.join(source_dir, f'{monster_id}_thumb{ext}')
                    if os.path.exists(source_thumb):
                        dest_thumb = os.path.join(monsters_dir, f'{monster_id}_thumb{ext}')
                        shutil.copy2(source_thumb, dest_thumb)
                    break
            
            # Copy video if exists
            source_video = os.path.join(source_dir, f'{monster_id}_video.mp4')
            if os.path.exists(source_video):
                dest_video = os.path.join(monsters_dir, f'{monster_id}_video.mp4')
                shutil.copy2(source_video, dest_video)
                copied = True
            
            if copied:
                exported_count += 1
            else:
                skipped.append(monster_id)
                warning(f"TOOLKIT: Monster '{monster_id}' not found in source pack")
        
        # Create manifest.json
        manifest = {
            "name": pack_name,
            "display_name": display_name,
            "author": author,
            "description": description,
            "version": "1.0.0",
            "created": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "style_template": style,
            "total_monsters": exported_count,
            "total_videos": len([f for f in os.listdir(monsters_dir) if f.endswith('_video.mp4')]),
            "monsters": monster_ids,
            "source": f"Exported from {source_pack}"
        }
        
        manifest_path = os.path.join(pack_dir, 'manifest.json')
        with open(manifest_path, 'w', encoding='utf-8') as f:
            json.dump(manifest, f, indent=2)
        
        info(f"TOOLKIT: Successfully created pack '{pack_name}' with {exported_count} monsters")
        
        return jsonify({
            'success': True,
            'exported_count': exported_count,
            'skipped': skipped,
            'pack_name': pack_name
        })
        
    except Exception as e:
        error(f"TOOLKIT: Failed to export monsters to pack: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/toolkit/packs/preview', methods=['POST'])
def preview_pack():
    """Reads the manifest from a ZIP file without saving it."""
    if not TOOLKIT_AVAILABLE:
        return jsonify({'success': False, 'error': 'Toolkit not available'})
    
    if 'pack' not in request.files:
        return jsonify({'success': False, 'error': 'No file provided for preview'})
    
    file = request.files['pack']
    if file.filename == '':
        return jsonify({'success': False, 'error': 'No file selected'})

    try:
        # Read the file into memory
        zip_in_memory = io.BytesIO(file.read())
        
        with zipfile.ZipFile(zip_in_memory, 'r') as zip_ref:
            # Check for manifest file
            if 'manifest.json' not in zip_ref.namelist():
                return jsonify({'success': False, 'error': 'manifest.json not found in archive.'})
            
            # Read and parse the manifest
            with zip_ref.open('manifest.json') as manifest_file:
                manifest_data = json.load(manifest_file)
                
                # Count assets in the ZIP
                monster_count = 0
                npc_count = 0
                video_count = 0
                
                for filename in zip_ref.namelist():
                    if filename.startswith('monsters/'):
                        if filename.endswith('.mp4'):
                            video_count += 1
                        elif filename.endswith(('.png', '.jpg', '.jpeg')) and '_thumb' not in filename:
                            monster_count += 1
                    elif filename.startswith('npcs/'):
                        if filename.endswith(('.png', '.jpg', '.jpeg')) and '_thumb' not in filename:
                            npc_count += 1
                
                # Add counts to manifest data
                manifest_data['total_monsters'] = monster_count
                manifest_data['total_npcs'] = npc_count
                manifest_data['total_videos'] = video_count
                
                return jsonify({'success': True, 'data': manifest_data})

    except zipfile.BadZipFile:
        return jsonify({'success': False, 'error': 'Invalid .zip file.'})
    except Exception as e:
        error(f"TOOLKIT: Failed to preview pack: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/toolkit/packs/import', methods=['POST'])
def import_pack():
    """Import a pack from ZIP file"""
    if not TOOLKIT_AVAILABLE:
        return jsonify({'success': False, 'error': 'Toolkit not available'})
    
    try:
        if 'pack' not in request.files:
            return jsonify({'success': False, 'error': 'No file provided'})
        
        file = request.files['pack']
        # Get the target folder name and import options from the form data
        target_folder_name = request.form.get('target_folder_name')
        import_monsters = request.form.get('import_monsters', 'true').lower() == 'true'
        import_npcs = request.form.get('import_npcs', 'true').lower() == 'true'

        if file.filename == '':
            return jsonify({'success': False, 'error': 'No file selected'})
        
        # Save to temp file
        import tempfile
        tmp_file = None
        try:
            with tempfile.NamedTemporaryFile(suffix='.zip', delete=False) as tmp:
                tmp_file = tmp.name
                file.save(tmp.name)
            
            # File is now closed, safe to process
            from core.toolkit.pack_manager import PackManager
            manager = PackManager()
            # Pass the target folder name and import options to the manager
            result = manager.import_pack(
                tmp_file, 
                target_folder_name=target_folder_name,
                import_monsters=import_monsters,
                import_npcs=import_npcs
            )
            
            return jsonify(result)
        finally:
            # Clean up temp file in finally block to ensure it happens
            if tmp_file and os.path.exists(tmp_file):
                try:
                    os.unlink(tmp_file)
                except Exception as cleanup_error:
                    # Log but don't fail if we can't delete temp file
                    error(f"TOOLKIT: Could not delete temp file {tmp_file}: {cleanup_error}")
    except Exception as e:
        error(f"TOOLKIT: Failed to import pack: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/toolkit/monsters')
def get_monsters():
    """Get list of available monsters"""
    if not TOOLKIT_AVAILABLE:
        return jsonify([])
    
    try:
        # Get pack parameter from query string
        pack_name = request.args.get('pack', 'photorealistic')
        from web.media_paths import refused_name  # #1998
        refused = refused_name(pack_name=pack_name)
        if refused:
            return jsonify(refused), 400
        
        # Use a temporary generator instance to get monster list
        from config import OPENAI_API_KEY
        from core.toolkit.monster_generator import MonsterGenerator
        generator = MonsterGenerator(api_key=OPENAI_API_KEY)
        monsters = generator.get_monster_list(pack_name=pack_name)
        return jsonify(monsters)
    except Exception as e:
        error(f"TOOLKIT: Failed to get monster list: {e}")
        return jsonify([])

@app.route('/toolkit/pack_image/<pack_name>/<filename>')
def serve_pack_image(pack_name, filename):
    """Serve an image from a graphic pack"""
    from web.media_paths import refused_name  # #1998
    refused = refused_name(pack_name=pack_name, filename=filename)
    if refused:
        return jsonify(refused), 400
    from flask import send_from_directory
    import os
    
    # Construct the absolute path to the image - all files in monsters folder now
    pack_dir = os.path.abspath(os.path.join('graphic_packs', pack_name, 'monsters'))
    
    # Check if file exists - NO FALLBACK
    file_path = os.path.join(pack_dir, filename)
    if os.path.exists(file_path):
        return send_from_directory(pack_dir, filename)
    
    # Return 404 if not found - no fallback to other directories
    return '', 404

@app.route('/toolkit/pack_video/<pack_name>/<filename>')
def serve_pack_video(pack_name, filename):
    """Serve a video from a graphic pack"""
    from web.media_paths import refused_name  # #1998
    refused = refused_name(pack_name=pack_name, filename=filename)
    if refused:
        return jsonify(refused), 400
    from flask import send_from_directory
    import os
    
    # Construct the absolute path to the video - all files in monsters folder now
    pack_dir = os.path.abspath(os.path.join('graphic_packs', pack_name, 'monsters'))
    
    # Check if file exists - NO FALLBACK
    file_path = os.path.join(pack_dir, filename)
    if os.path.exists(file_path):
        return send_from_directory(pack_dir, filename)
    
    # Return 404 if not found - no fallback to other directories
    return '', 404

@app.route('/api/toolkit/check_existing_images', methods=['POST'])
def check_existing_images():
    """Check if images already exist for the given monsters in a pack"""
    if not TOOLKIT_AVAILABLE:
        return jsonify({'success': False, 'error': 'Toolkit not available'})
    
    try:
        data = request.json
        pack_name = data.get('pack_name')
        monster_ids = data.get('monster_ids', [])
        from web.media_paths import refused_name  # #1998
        refused = refused_name(pack_name=pack_name, monster_id=monster_ids)
        if refused:
            return jsonify(refused), 400
        
        if not pack_name or not monster_ids:
            return jsonify({'success': False, 'error': 'Missing pack_name or monster_ids'})
        
        # Check which files exist (issue #289: Path was never imported here)
        from pathlib import Path
        pack_dir = Path(f"graphic_packs/{pack_name}/monsters")
        existing = []
        
        if pack_dir.exists():
            for monster_id in monster_ids:
                # Check for .jpg files only (the correct format)
                jpg_path = pack_dir / f"{monster_id}.jpg"
                
                if jpg_path.exists():
                    existing.append(monster_id)
        
        return jsonify({
            'success': True,
            'existing': existing,
            'total_checked': len(monster_ids)
        })
    
    except Exception as e:
        error(f"TOOLKIT: Error checking existing images: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/toolkit/generate', methods=['POST'])
def generate_monsters():
    """Start monster generation task"""
    if not TOOLKIT_AVAILABLE:
        return jsonify({'success': False, 'error': 'Toolkit not available'})
    
    try:
        data = request.json
        pack_name = data.get('pack_name')
        style = data.get('style', 'photorealistic')
        model = data.get('model', 'auto')
        monsters = data.get('monsters', [])
        from web.media_paths import refused_name  # #1998
        refused = refused_name(pack_name=pack_name or None, monster_id=monsters, style=style if not pack_name else None)
        if refused:
            return jsonify(refused), 400
        
        # Start generation in background thread
        import uuid
        import asyncio
        task_id = str(uuid.uuid4())
        
        def run_generation():
            try:
                from config import OPENAI_API_KEY
                from core.toolkit.monster_generator import MonsterGenerator
                generator = MonsterGenerator(api_key=OPENAI_API_KEY)
                
                # Create progress callback
                def progress_callback(progress_data):
                    socketio.emit('generation_progress', progress_data)
                
                # Run the async function
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                result = loop.run_until_complete(
                    generator.batch_generate_pack(
                        pack_name=pack_name,
                        style=style,
                        monsters=monsters,
                        model=model,
                        progress_callback=progress_callback
                    )
                )
                
                socketio.emit('generation_complete', result)
            except Exception as e:
                error(f"TOOLKIT: Generation failed: {e}")
                socketio.emit('generation_error', {'error': str(e)})
        
        # Start in background thread
        thread = threading.Thread(target=run_generation)
        thread.daemon = True
        thread.start()
        
        return jsonify({'success': True, 'task_id': task_id})
    except Exception as e:
        error(f"TOOLKIT: Failed to start generation: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/toolkit/process-video', methods=['POST'])
def process_video():
    """Process a monster video"""
    if not TOOLKIT_AVAILABLE:
        return jsonify({'success': False, 'error': 'Toolkit not available'})
    
    try:
        if 'video' not in request.files:
            return jsonify({'success': False, 'error': 'No video file provided'})
        
        file = request.files['video']
        monster_id = request.form.get('monster_id')
        pack_name = request.form.get('pack_name')
        copy_to_monsters = request.form.get('copy_to_monsters', 'false').lower() == 'true'
        copy_to_npcs = request.form.get('copy_to_npcs', 'false').lower() == 'true'
        from web.media_paths import refused_name  # #1998
        refused = refused_name(monster_id=monster_id, pack_name=pack_name)
        if refused:
            return jsonify(refused), 400
        
        if not monster_id or not pack_name:
            return jsonify({'success': False, 'error': 'Missing monster_id or pack_name'})
        
        # Save to temp file
        import tempfile
        import time
        
        tmp_file = None
        result = {'success': False, 'error': 'Unknown error'}  # Initialize result
        
        try:
            with tempfile.NamedTemporaryFile(suffix='.mp4', delete=False) as tmp:
                tmp_file = tmp.name
                file.save(tmp_file)
            
            print(f"[INFO] Processing video for {monster_id}")
            print(f"[INFO] Temp file: {tmp_file}")
            print(f"[INFO] File size: {os.path.getsize(tmp_file)} bytes")
            
            from core.toolkit.video_processor import VideoProcessor
            processor = VideoProcessor()
            result = processor.process_monster_video(
                input_path=tmp_file,
                monster_id=monster_id,
                pack_name=pack_name,
                skip_compression=False,  # Enable compression
                copy_to_monsters=copy_to_monsters,
                copy_to_npcs=copy_to_npcs
            )
            
            # Try to clean up temp file with retries for Windows
            for attempt in range(5):
                try:
                    if tmp_file and os.path.exists(tmp_file):
                        os.unlink(tmp_file)
                    break
                except PermissionError:
                    if attempt < 4:  # Don't sleep on last attempt
                        time.sleep(0.5)  # Wait half a second and retry
                    else:
                        # Log warning but don't fail the request
                        print(f"Warning: Could not delete temp file {tmp_file}")
                        
        except Exception as process_error:
            # Capture the actual error in result
            error(f"TOOLKIT: Video processing error: {process_error}")
            result = {'success': False, 'error': str(process_error)}
            
        return jsonify(result)
    except Exception as e:
        error(f"TOOLKIT: Failed to process video: {e}")
        return jsonify({'success': False, 'error': str(e)})

def _job_identity(data, prefix):
    """Return a client-known job ID and its optional Socket.IO target room."""
    supplied = data.get('job_id')
    if isinstance(supplied, str) and supplied.strip() and len(supplied) <= 128:
        job_id = supplied.strip()
    else:
        job_id = f"{prefix}-{uuid4().hex}"
    target_room = (
        data.get('socket_sid') or data.get('socket_id') or data.get('room')
    )
    if not isinstance(target_room, str) or not target_room.strip():
        target_room = None
    else:
        target_room = target_room.strip()
    return job_id, target_room


def _emit_job_event(event_name, payload, *, job_id, target_room=None):
    """Attach correlation data to every event and target its initiating client."""
    correlated = dict(payload)
    correlated['job_id'] = job_id
    if target_room:
        socketio.emit(event_name, correlated, to=target_room)
    else:
        socketio.emit(event_name, correlated)
    return correlated


def _run_bestiary_update_job(
    module_name,
    monster_ids,
    job_id,
    *,
    target_room=None,
    updater_factory=None,
):
    """Run T083 and emit a single result whose counts come from the updater."""
    requested = len(monster_ids)
    try:
        if updater_factory is None:
            from utils.bestiary_updater import BestiaryUpdater
            updater_factory = BestiaryUpdater
        updater = updater_factory()
        monster_names = [
            monster_id.replace('_', ' ').title()
            for monster_id in monster_ids
        ]
        _emit_job_event(
            'bestiary_update_progress',
            {
                'status': 'started',
                'requested': requested,
                'message': f'Starting to process {requested} monsters...',
            },
            job_id=job_id,
            target_room=target_room,
        )
        import asyncio
        result = asyncio.run(
            updater.process_missing_monsters(
                module_name=module_name,
                monster_names=monster_names,
                test_mode=False,
            )
        )
        required = {
            'requested', 'added', 'skipped', 'failed', 'error', 'success'
        }
        if not isinstance(result, dict) or set(result) != required:
            raise RuntimeError('Bestiary updater returned an invalid result')
        count_fields = ('requested', 'added', 'skipped', 'failed')
        if any(
            type(result[field]) is not int or result[field] < 0
            for field in count_fields
        ):
            raise RuntimeError('Bestiary updater returned invalid counts')
        if result['requested'] != (
            result['added'] + result['skipped'] + result['failed']
        ):
            raise RuntimeError('Bestiary updater counts do not balance')
        expected_success = result['failed'] == 0 and result['error'] is None
        if (
            not isinstance(result['success'], bool)
            or result['success'] != expected_success
        ):
            raise RuntimeError('Bestiary updater returned inconsistent success status')

        if result['success']:
            message = (
                f"Added {result['added']} of {result['requested']} requested "
                f"monsters; {result['skipped']} skipped."
            )
        else:
            message = (
                f"Added {result['added']} of {result['requested']} requested "
                f"monsters; {result['failed']} failed."
            )
        _emit_job_event(
            'bestiary_update_complete',
            {
                **result,
                'status': 'complete' if result['success'] else 'failed',
                'message': message,
            },
            job_id=job_id,
            target_room=target_room,
        )
        return result
    except Exception as exc:
        error(f"TOOLKIT: Bestiary update failed: {exc}")
        failure = {
            'requested': requested,
            'added': 0,
            'skipped': 0,
            'failed': requested,
            'error': str(exc),
            'success': False,
        }
        _emit_job_event(
            'bestiary_update_error',
            {**failure, 'status': 'failed'},
            job_id=job_id,
            target_room=target_room,
        )
        return failure


@app.route('/api/toolkit/add-to-bestiary', methods=['POST'])
def add_to_bestiary():
    """Adds monsters to the bestiary using a correlated background job."""
    try:
        data = request.json or {}
        module_name = data.get('module_name')
        monster_ids = data.get('monster_ids', [])

        if not module_name or not isinstance(monster_ids, list) or not monster_ids:
            return jsonify({'success': False, 'error': 'Missing module_name or monster_ids'})
        if any(
            not isinstance(monster_id, str) or not monster_id.strip()
            for monster_id in monster_ids
        ):
            return jsonify({'success': False, 'error': 'Monster IDs must be non-empty strings'})

        job_id, target_room = _job_identity(data, 'bestiary')
        monster_snapshot = [monster_id.strip() for monster_id in monster_ids]
        info(
            f"TOOLKIT: Request to add {len(monster_snapshot)} monsters "
            f"to bestiary from module: {module_name}"
        )
        thread = threading.Thread(
            target=_run_bestiary_update_job,
            kwargs={
                'module_name': module_name,
                'monster_ids': monster_snapshot,
                'job_id': job_id,
                'target_room': target_room,
            },
            daemon=True,
        )
        thread.start()
        return jsonify({
            'success': True,
            'job_id': job_id,
            'message': f'Started processing {len(monster_snapshot)} monsters.',
        })
    except Exception as exc:
        error(f"TOOLKIT: Failed to start bestiary update: {exc}")
        return jsonify({'success': False, 'error': str(exc)})

@app.route('/toolkit/get_style_prompt/<style_id>')
def get_style_prompt(style_id):
    """Get the prompt for a specific style"""
    if not TOOLKIT_AVAILABLE:
        return jsonify({'prompt': ''})
    
    try:
        from core.toolkit.style_manager import StyleManager
        manager = StyleManager()
        prompt = manager.get_style_prompt(style_id)
        return jsonify({'prompt': prompt or ''})
    except Exception as e:
        error(f"TOOLKIT: Failed to get style prompt: {e}")
        return jsonify({'prompt': ''})

@app.route('/toolkit/get_styles')
def get_all_styles():
    """Get all available style templates"""
    if not TOOLKIT_AVAILABLE:
        return jsonify({'builtin': {}, 'custom': {}})
    
    try:
        from core.toolkit.style_manager import StyleManager
        manager = StyleManager()
        styles = manager.get_all_styles()
        
        # Organize by type
        builtin = {k: v for k, v in styles.items() if v['type'] == 'builtin'}
        custom = {k: v for k, v in styles.items() if v['type'] == 'custom'}
        
        return jsonify({'builtin': builtin, 'custom': custom})
    except Exception as e:
        error(f"TOOLKIT: Failed to get styles: {e}")
        return jsonify({'builtin': {}, 'custom': {}})

@app.route('/toolkit/save_style_template', methods=['POST'])
def save_style_template():
    """Save a custom style template"""
    if not TOOLKIT_AVAILABLE:
        return jsonify({'success': False, 'error': 'Toolkit not available'})
    
    try:
        data = request.json
        name = data.get('name')
        prompt = data.get('prompt')
        
        if not name or not prompt:
            return jsonify({'success': False, 'error': 'Name and prompt are required'})
        
        from core.toolkit.style_manager import StyleManager
        manager = StyleManager()
        result = manager.save_custom_style(name, prompt)
        return jsonify(result)
    except Exception as e:
        error(f"TOOLKIT: Failed to save style: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/toolkit/update_style_prompt', methods=['POST'])
def update_style_prompt():
    """Update an existing style's prompt"""
    if not TOOLKIT_AVAILABLE:
        return jsonify({'success': False, 'error': 'Toolkit not available'})
    
    try:
        data = request.json
        style_id = data.get('style_id')
        prompt = data.get('prompt')
        
        if not style_id or not prompt:
            return jsonify({'success': False, 'error': 'Style ID and prompt are required'})
        
        from core.toolkit.style_manager import StyleManager
        manager = StyleManager()
        # Use overwrite_style which handles both builtin and custom styles
        result = manager.overwrite_style(style_id, prompt)
        return jsonify(result)
    except Exception as e:
        error(f"TOOLKIT: Failed to update style: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/toolkit/get_monster_description/<monster_id>')
def get_monster_description(monster_id):
    """Get the description for a specific monster"""
    if not TOOLKIT_AVAILABLE:
        return jsonify({'description': '', 'name': monster_id})
    
    try:
        # Load monster compendium with explicit UTF-8 encoding
        import json
        compendium_path = 'data/bestiary/monster_compendium.json'
        with open(compendium_path, 'r', encoding='utf-8') as f:
            compendium = json.load(f)
        
        # Look for monster in compendium
        monsters = compendium.get('monsters', {})
        if monster_id in monsters:
            monster_data = monsters[monster_id]
            description = monster_data.get('description', '')
            name = monster_data.get('name', monster_id)
            info(f"TOOLKIT: Found {monster_id} - desc length: {len(description)}")
            return jsonify({
                'description': description,
                'name': name
            })
        else:
            # Try with underscores replaced by spaces
            monster_id_alt = monster_id.replace('_', ' ').lower()
            for mid, mdata in monsters.items():
                if mid.lower() == monster_id_alt or mdata.get('name', '').lower() == monster_id_alt:
                    return jsonify({
                        'description': mdata.get('description', ''),
                        'name': mdata.get('name', monster_id)
                    })
        
        return jsonify({'description': '', 'name': monster_id})
    except Exception as e:
        error(f"TOOLKIT: Failed to get monster description: {e}")
        return jsonify({'description': '', 'name': monster_id})

@app.route('/toolkit/update_monster_description', methods=['POST'])
def update_monster_description():
    """Update a monster's description"""
    if not TOOLKIT_AVAILABLE:
        return jsonify({'success': False, 'error': 'Toolkit not available'})
    
    try:
        data = request.json
        monster_id = data.get('monster_id')
        description = data.get('description')
        
        if not monster_id or not description:
            return jsonify({'success': False, 'error': 'Monster ID and description are required'})
        
        compendium_path = MONSTER_COMPENDIUM_PATH
        compendium = {}
        if os.path.exists(compendium_path):
            from utils.file_operations import safe_read_json
            compendium = safe_read_json(compendium_path) or {}
        monsters = compendium.get('monsters', {})
        resolved_id = monster_id
        existing_entry = monsters.get(monster_id)
        if existing_entry is None:
            monster_id_alt = monster_id.replace('_', ' ').lower()
            for candidate_id, candidate in monsters.items():
                if (
                    candidate_id.lower() == monster_id_alt
                    or (
                        isinstance(candidate, dict)
                        and candidate.get('name', '').lower() == monster_id_alt
                    )
                ):
                    resolved_id = candidate_id
                    existing_entry = candidate
                    break

        entry = dict(existing_entry) if isinstance(existing_entry, dict) else {}
        entry.update({
            'name': entry.get('name') or monster_id.replace('_', ' ').title(),
            'description': sanitize_text(description),
        })
        entry.setdefault('type', 'unknown')
        entry.setdefault('tags', [])
        merge_compendium_entries(
            compendium_path,
            'monsters',
            {resolved_id: entry},
            overwrite=True,
        )
        
        return jsonify({'success': True, 'message': 'Monster description updated'})
    except Exception as e:
        error(f"TOOLKIT: Failed to update monster description: {e}")
        return jsonify({'success': False, 'error': str(e)})


def _session_spend_snapshot():
    """The typed session cost object for token_update (#1388): numbers only.
    None on a hosted world (#2042, D-SPEND-LINE-2): the host's gateway is the
    same signal as the #1995 guards, so no page build shows a cost line there."""
    import model_config
    from utils.provider_gateway import gateway
    from utils.session_spend import snapshot

    if gateway() is not None:
        return None
    provider = model_config.get_provider()
    kind = ("openai" if provider in ("openai", "legacy") else "gemini" if provider == "gemini"
            else "claude" if provider == "claude" else "local")
    return snapshot(kind)


def _provider_credentials_available(provider):
    """Check only credentials required by the selected provider."""
    import config

    if provider == "lmstudio":
        return True
    if provider in ("legacy", "openai"):
        key = getattr(config, "OPENAI_API_KEY", "")
        placeholder = "your_openai_api_key_here"
    elif provider == "gemini":
        key = getattr(config, "GEMINI_API_KEY", "")
        placeholder = "your_gemini_api_key_here"
    elif provider == "claude":
        key = getattr(config, "CLAUDE_API_KEY", "")
        placeholder = "your_claude_api_key_here"
    else:
        return False
    return isinstance(key, str) and bool(key.strip()) and key.strip() != placeholder


def _persist_promoted_monster(monster_id, entry, compendium_path):
    return merge_compendium_entries(
        compendium_path,
        "monsters",
        {monster_id: entry},
        overwrite=False,
    )

@app.route('/api/toolkit/promote-to-bestiary', methods=['POST'])
def promote_to_bestiary():
    """Creates a new bestiary entry for a pack-exclusive monster."""
    if not TOOLKIT_AVAILABLE:
        return jsonify({'success': False, 'error': 'Toolkit not available'})
    
    try:
        data = request.json
        monster_id = data.get('monster_id')
        
        if not monster_id:
            return jsonify({'success': False, 'error': 'Monster ID is required'})

        compendium_path = MONSTER_COMPENDIUM_PATH
        if compendium_entry_exists(compendium_path, "monsters", monster_id):
            return jsonify({'success': False, 'error': f'Monster "{monster_id}" already exists in the bestiary.'})

        monster_name = monster_id.replace('_', ' ').title()
        prompt = f"""Generate a compelling 5th edition of the world's most popular roleplaying game style bestiary description for a monster named "{monster_name}".
        The description should focus on its appearance, typical behavior, and combat tactics.
        Make it sound like an entry from an official monster manual. Do not include stat blocks.
        Use only standard ASCII characters -- no smart quotes, no em-dashes, no Unicode symbols."""
        
        from model_config import get_provider
        provider_snapshot = get_provider()
        import config
        if provider_snapshot in ("openai", "claude"):
            mini_cfg = config.MINI_UTIL_GPT54MINI_NONE
        elif provider_snapshot == "gemini":
            mini_cfg = config.MINI_UTIL_GEMINI_FLASH_LOW
        elif provider_snapshot == "lmstudio":
            mini_cfg = config.MINI_UTIL_LMSTUDIO
        elif provider_snapshot == "legacy":
            mini_cfg = config.MINI_UTIL_LEGACY
        else:
            raise ValueError(f"Unsupported model provider: {provider_snapshot}")

        response = capture_and_fanout("T094", api_client.create_completion,
            _request_provider=provider_snapshot,
            messages=[
                {"role": "system", "content": "You are a creative writer for a fantasy role-playing game, specializing in monster lore."},
                {"role": "user", "content": prompt}
            ],
            model=mini_cfg["model"],
            temperature=0.7,
            response_format=None,
            **{k: v for k, v in mini_cfg.items() if k != "model"})

        # Track token usage with context for telemetry
        if USAGE_TRACKING_AVAILABLE:
            try:
                from utils.openai_usage_tracker import get_global_tracker
                tracker = get_global_tracker()
                tracker.track(response, context={'endpoint': 'web_dm', 'purpose': 'web_interface_response', 'interface': 'web'})
            except:
                pass
        
        description = validate_generated_prose(
            sanitize_text(response.choices[0].message.content),
        )

        new_entry = {
            "name": monster_name,
            "description": description,
            "type": "unknown",
            "tags": ["custom", "pack-promoted"]
        }
        merge_result = _persist_promoted_monster(
            monster_id,
            new_entry,
            compendium_path,
        )
        if monster_id in merge_result.skipped:
            return jsonify({
                'success': False,
                'error': f'Monster "{monster_id}" already exists in the bestiary.'
            })
        
        info(f"TOOLKIT: Promoted pack monster '{monster_id}' to the bestiary.")
        return jsonify({'success': True, 'message': f'Successfully added {monster_name} to the bestiary.'})

    except api_client.ProviderCallError:
        return jsonify({'success': False, 'error': 'Request Failed'})
    except Exception as e:
        error(f"TOOLKIT: Failed to promote monster to bestiary: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/toolkit/create_pack', methods=['POST'])
def create_pack_toolkit():
    """Create a new graphic pack from toolkit"""
    if not TOOLKIT_AVAILABLE:
        return jsonify({'success': False, 'error': 'Toolkit not available'})
    
    try:
        data = request.json
        from web.media_paths import refused_name  # #1998
        refused = refused_name(pack_name=(data or {}).get('name'))
        if refused:
            return jsonify(refused), 400
        from core.toolkit.pack_manager import PackManager
        manager = PackManager()
        result = manager.create_pack(
            name=data.get('name'),
            style_template=data.get('style_template', 'photorealistic'),
            author=data.get('author', 'Module Toolkit'),
            description=data.get('description', '')
        )
        return jsonify(result)
    except Exception as e:
        error(f"TOOLKIT: Failed to create pack: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/toolkit/settings', methods=['POST'])
def save_toolkit_settings():
    """Save toolkit settings"""
    if not TOOLKIT_AVAILABLE:
        return jsonify({'success': False, 'error': 'Toolkit not available'})
    
    try:
        data = request.json
        active_pack = data.get('active_pack')
        from web.media_paths import refused_name  # #1998
        refused = refused_name(pack_name=active_pack)
        if refused:
            return jsonify(refused), 400
        api_key = data.get('api_key')
        
        # Save active pack
        if active_pack:
            from core.toolkit.pack_manager import PackManager
            manager = PackManager()
            manager.activate_pack(active_pack)
        
        # API key would be saved to config if provided
        # For now, just acknowledge
        
        return jsonify({'success': True})
    except Exception as e:
        error(f"TOOLKIT: Failed to save settings: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/toolkit/modules')
def get_available_modules_api():
    """Get list of available adventure modules."""
    if not TOOLKIT_AVAILABLE:
        return jsonify([]), 503
    
    try:
        # This function already exists and gives us what we need.
        from core.generators.module_stitcher import list_available_modules
        modules = list_available_modules()
        return jsonify(modules)
    except Exception as e:
        error(f"TOOLKIT: Failed to get module list: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/toolkit/modules/<module_name>/monsters')
def get_module_monsters_api(module_name):
    """Get list of monster IDs found in a specific module."""
    from web.media_paths import refused_name  # #1998
    refused = refused_name(module_name=module_name)
    if refused:
        return jsonify(refused), 400
    if not TOOLKIT_AVAILABLE:
        return jsonify([]), 503
    
    try:
        from utils.module_path_manager import ModulePathManager
        from utils.file_operations import safe_read_json
        import os

        path_manager = ModulePathManager(module_name)
        monster_ids = set()

        # Build areas directory path
        areas_dir = os.path.join('modules', module_name, 'areas')
        
        # Scan area backup files (_BU.json) for monsters in locations
        if os.path.exists(areas_dir):
            for filename in os.listdir(areas_dir):
                # Only check backup files which contain original unmodified data
                if filename.endswith('_BU.json'):
                    area_path = os.path.join(areas_dir, filename)
                    area_data = safe_read_json(area_path)
                    if area_data and 'locations' in area_data:
                        for location in area_data.get('locations', []):
                            if 'monsters' in location and location['monsters']:
                                for monster in location['monsters']:
                                    if isinstance(monster, dict) and 'name' in monster:
                                        # Normalize the name to match our monster IDs:
                                        # "Bandit Captain Gorvek" -> "bandit_captain_gorvek"
                                        monster_id = monster['name'].lower().replace(' ', '_')
                                        monster_ids.add(monster_id)
                                    # Location monsters are objects with a whole name (the location
                                    # schemas); a name is never cut out of a string (#855).
        
        # Also scan the monsters folder for this module
        monsters_dir = os.path.join('modules', module_name, 'monsters')
        if os.path.exists(monsters_dir):
            for filename in os.listdir(monsters_dir):
                if filename.endswith('.json'):
                    # Extract monster ID from filename
                    # e.g., "bandit_captain_gorvek.json" -> "bandit_captain_gorvek"
                    monster_id = filename[:-5]  # Remove .json extension
                    monster_ids.add(monster_id)

        info(f"TOOLKIT: Found {len(monster_ids)} unique monsters in module {module_name}: {list(monster_ids)[:5]}...")
        return jsonify(list(monster_ids))
        
    except Exception as e:
        error(f"TOOLKIT: Failed to get monsters for module {module_name}: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/toolkit/modules/<module_name>/unified-assets')
def get_module_unified_assets(module_name):
    """
    Get unified list of all NPCs and monsters in a module with their asset status.
    Returns detailed information about description existence and media availability.
    """
    from web.media_paths import refused_name  # #1998
    refused = refused_name(module_name=module_name)
    if refused:
        return jsonify(refused), 400
    if not TOOLKIT_AVAILABLE:
        return jsonify({'success': False, 'error': 'Toolkit not available'}), 503
    
    try:
        from utils.file_operations import safe_read_json
        from utils.bestiary_updater import BestiaryUpdater
        import os
        
        info(f"TOOLKIT: Scanning unified assets for module {module_name}")
        
        # Initialize collections
        npcs = {}
        monsters = {}
        
        # Build areas directory path
        areas_dir = os.path.join('modules', module_name, 'areas')
        
        # Scan area backup files for both NPCs and monsters
        if os.path.exists(areas_dir):
            for filename in os.listdir(areas_dir):
                if filename.endswith('_BU.json'):
                    area_path = os.path.join(areas_dir, filename)
                    area_data = safe_read_json(area_path)
                    if area_data and 'locations' in area_data:
                        for location in area_data.get('locations', []):
                            # Extract NPCs
                            if 'npcs' in location and location['npcs']:
                                for npc in location['npcs']:
                                    if isinstance(npc, dict) and 'name' in npc:
                                        npc_id = npc['name'].lower().replace(' ', '_').replace("'", "")
                                        if npc_id not in npcs:
                                            npcs[npc_id] = {'name': npc['name'], 'type': 'npc'}
                            
                            # Extract monsters
                            if 'monsters' in location and location['monsters']:
                                for monster in location['monsters']:
                                    if isinstance(monster, dict) and 'name' in monster:
                                        monster_id = monster['name'].lower().replace(' ', '_')
                                        if monster_id not in monsters:
                                            monsters[monster_id] = {'name': monster['name'], 'type': 'monster'}
                                    # Location monsters are objects with a whole name (the location
                                    # schemas); a name is never cut out of a string (#855).
        
        # Check for descriptions and media status
        def check_asset_status(asset_id, asset_type, asset_name):
            """Check the status of descriptions and media for an asset."""
            status = {
                'id': asset_id,
                'name': asset_name,
                'type': asset_type,
                'has_description': False,
                'has_image': False,
                'has_thumbnail': False,
                'has_video': False,
                'image_location': 'none',  # 'module', 'static', or 'none'
            }
            
            # Check for description
            if asset_type == 'monster':
                # Check bestiary first
                bestiary_path = 'data/bestiary/monster_compendium.json'
                if os.path.exists(bestiary_path):
                    bestiary_data = safe_read_json(bestiary_path) or {}
                    monsters_dict = bestiary_data.get('monsters', {})
                    if asset_id in monsters_dict:
                        monster_entry = monsters_dict[asset_id]
                        if monster_entry.get('description'):
                            status['has_description'] = True
                
                # If not in bestiary, check module's monster file
                if not status['has_description']:
                    monster_file_path = os.path.join('modules', module_name, 'monsters', f'{asset_id}.json')
                    if os.path.exists(monster_file_path):
                        monster_data = safe_read_json(monster_file_path) or {}
                        if monster_data.get('description'):
                            status['has_description'] = True
            else:  # NPC
                # Check NPC compendium first
                npc_compendium_path = 'data/bestiary/npc_compendium.json'
                if os.path.exists(npc_compendium_path):
                    npc_compendium = safe_read_json(npc_compendium_path) or {}
                    npcs_dict = npc_compendium.get('npcs', {})
                    if asset_id in npcs_dict:
                        npc_entry = npcs_dict[asset_id]
                        if npc_entry.get('description'):
                            status['has_description'] = True
                
                # Fall back to temp descriptions file for backward compatibility
                if not status['has_description']:
                    desc_file = f'temp/npc_descriptions_{module_name}.json'
                    if os.path.exists(desc_file):
                        descriptions = safe_read_json(desc_file) or {}
                        if asset_id in descriptions:
                            status['has_description'] = True
            
            # Check for media files
            media_type_folder = 'monsters' if asset_type == 'monster' else 'npcs'
            
            # Check module-specific media first
            module_media_dir = os.path.join('modules', module_name, 'media', media_type_folder)
            if os.path.exists(module_media_dir):
                # Check for main image
                for ext in ['.jpg', '.png']:
                    if os.path.exists(os.path.join(module_media_dir, f"{asset_id}{ext}")):
                        status['has_image'] = True
                        status['image_location'] = 'module'
                        break
                
                # Check for thumbnail
                for ext in ['_thumb.jpg', '_thumb.png']:
                    if os.path.exists(os.path.join(module_media_dir, f"{asset_id}{ext}")):
                        status['has_thumbnail'] = True
                        break
                
                # Check for video
                if os.path.exists(os.path.join(module_media_dir, f"{asset_id}_video.mp4")):
                    status['has_video'] = True
            
            # If not in module, check static folder
            if not status['has_image']:
                static_media_dir = os.path.join('web', 'static', 'media', media_type_folder)
                if os.path.exists(static_media_dir):
                    for ext in ['.jpg', '.png']:
                        if os.path.exists(os.path.join(static_media_dir, f"{asset_id}{ext}")):
                            status['has_image'] = True
                            status['image_location'] = 'static'
                            break
                    
                    # Check thumbnail in static
                    if not status['has_thumbnail']:
                        for ext in ['_thumb.jpg', '_thumb.png']:
                            if os.path.exists(os.path.join(static_media_dir, f"{asset_id}{ext}")):
                                status['has_thumbnail'] = True
                                break
                    
                    # Check video in static
                    if not status['has_video']:
                        if os.path.exists(os.path.join(static_media_dir, f"{asset_id}_video.mp4")):
                            status['has_video'] = True
            
            return status
        
        # Build unified asset list with status
        unified_assets = []
        
        # Process NPCs
        for npc_id, npc_data in npcs.items():
            asset_status = check_asset_status(npc_id, 'npc', npc_data['name'])
            unified_assets.append(asset_status)
        
        # Process monsters
        for monster_id, monster_data in monsters.items():
            asset_status = check_asset_status(monster_id, 'monster', monster_data['name'])
            unified_assets.append(asset_status)
        
        # Sort by type then name
        unified_assets.sort(key=lambda x: (x['type'], x['name']))
        
        info(f"TOOLKIT: Found {len(npcs)} NPCs and {len(monsters)} monsters in module {module_name}")
        
        return jsonify({
            'success': True,
            'module': module_name,
            'assets': unified_assets,
            'summary': {
                'total_npcs': len(npcs),
                'total_monsters': len(monsters),
                'total_assets': len(unified_assets),
                'with_descriptions': sum(1 for a in unified_assets if a['has_description']),
                'with_images': sum(1 for a in unified_assets if a['has_image']),
                'complete': sum(1 for a in unified_assets if a['has_description'] and a['has_image'] and a['has_thumbnail'])
            }
        })
        
    except Exception as e:
        error(f"TOOLKIT: Failed to get unified assets for module {module_name}: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

def _startup_ui_projection(running):
    """Project the observed engine handoff, never infer readiness from a thread."""
    if startup_ready_emitted:
        status = 'ready'
    elif startup_phase in {'startup_kickoff_failed', 'startup_kickoff_stale_discarded'}:
        status = 'failed'
    else:
        status = 'in_progress' if startup_handoff_active or running else 'idle'
    result = {'status': status, 'phase': startup_phase}
    if status == 'failed':
        result['startupAttemptId'] = _startup_recovery_id
    return result


def _input_permission_projection():
    # Caller owns _ui_operation_lock. Copy-on-write records stay valid after sampling.
    permission = _game_input_permission
    if permission['state'] != 'ended' and not _game_thread_running():
        return _input_permission_after(permission, 'ended')
    return permission


def _client_input_permission():
    permission = _input_permission_projection()
    if _hero_gate.can_prompt():
        return permission
    return {'launch_revision': permission['launch_revision'],
            'revision': permission['revision'], 'state': 'closed'}


def _emit_game_resumed():
    from core.managers.status_manager import status_manager

    try:
        status_message, is_processing, wait, sequence = status_manager.get_status_detail()
    except Exception:
        status_message, is_processing, wait, sequence = '', False, None, None
    with _ui_operation_lock:
        if not _game_thread_running() or _restore_pauses_gameplay(_ui_operations['restore']):
            return
        startup = _startup_ui_projection(True)
        permission = _client_input_permission()
    processing = {
        'is_processing': bool(is_processing),
        'status_sequence': sequence,
        'wait': wait_payload(wait) if wait is not None and is_processing else None,
    }
    emit('startup_status', {**startup, 'input_permission': permission})
    emit('game_resumed', {
        **processing, 'status_message': _web_status(status_message) or '', 'input_permission': permission,
        'message': ('Reconnected to your character setup.'
                    if startup['status'] == 'in_progress'
                    else 'Reconnected to your game in progress.')
    })
    emit('status_update', {**processing, 'message': _web_status(status_message) or ''})


@socketio.on('request_ui_snapshot')
def handle_ui_snapshot_request(data=None):
    """Return one authoritative lifecycle/processing snapshot on reconnect."""
    from core.managers.status_manager import status_manager
    try:
        status_message, is_processing, wait, sequence = status_manager.get_status_detail()
    except Exception:
        status_message, is_processing, wait, sequence = '', False, None, None
    with _ui_operation_lock:
        running = _game_thread_running() and not _restore_pauses_gameplay(_ui_operations['restore'])
        startup = _startup_ui_projection(running)
        permission = _client_input_permission()
        operations = {
            key: dict(value) if isinstance(value, dict) else None
            for key, value in _ui_operations.items()
        }
    update = operations.get('update')
    if update is not None and update.pop('_requesterSid', None) != request.sid:
        operations['update'] = None
    restore = operations.get('restore') or {}
    if restore.get('pending') or restore.get('can_resume') is False:
        status_message = restore.get('message', status_message)
        is_processing = bool(restore.get('pending'))
        wait = None  # a lifecycle status, not a model call (#1271)
    prompt, roll_revision = rules_roll_prompt.current_with_revision()
    from utils.hero_slots import local_selection_allowed
    idle_local = not running and not restore.get('pending') and local_selection_allowed()
    returning = idle_local and _hero_gate.original_complete()
    emit('ui_state_snapshot', _ui_response(data, {
        'resume_game': returning or (idle_local and _hero_gate.creation_in_progress()),
        'missing_transcript': returning and not message_cache,
        'game_running': running,
        'is_processing': bool(is_processing),
        'status_message': _web_status(status_message) or '',
        'status_sequence': sequence,
        'wait': wait_payload(wait) if wait is not None and is_processing else None,
        'input_permission': permission,
        'startup': startup,
        'operations': operations,
        **_roll_fields(prompt if running and _hero_gate.can_prompt() else None, 'roll_prompt'),
        'roll_revision': roll_revision,
    }))


@socketio.on('connect')
@_hero_gate.participant
def handle_connect(auth=None):
    """Handle client connection"""
    # This is the sole connect handler. Flask-SocketIO keeps one handler per
    # event, so putting the LAN check here avoids it being silently replaced by
    # the normal game-reconnect handler below.
    if _OPERATOR_TOKEN and not session.get("operator_authenticated"):
        return False
    _hero_gate.join(auth)
    from utils.hero_slots import local_selection_allowed
    advertise = (_hero_gate.slots and isinstance(auth, dict)
                 and auth.get('hero_bindings') is True and local_selection_allowed())
    # This process owns the launch binding. Connecting never enrolls a game
    # or takes the optional picker lock. Only the original can have no ID.
    selection = {}
    if advertise:
        active, generation = _hero_gate.slots.binding
        selection = dict(hero_bindings=True, hero_binding=dict(
            active=active, generation=generation, original=_hero_gate.slots.original_id,
            can_create=generation == 0 and _hero_gate.original_complete()))
    with message_cache_lock:
        emit('connected', {
            'data': 'Connected to NeverEndingQuest',
            'capabilities': dict(_ui_protocol_capabilities),
            'server_instance_id': _server_instance_id,
            'queued_submissions': _recent_submissions(),
            'restart_button_label': player_labels.restart_button_label(),
            **selection,
        })

    # Load the durable player ledger before any stable-ID recovery writes.
    # Otherwise a first recovered message could overwrite an older on-disk
    # cache from an empty process-local deque.
    cached_messages = load_message_cache(
        on_recovery=lambda notice: emit('game_output', notice),
    )

    # Claim the player-output sink before any reconnect replay below (e.g. combat
    # output recovery) so replayed prose reaches web clients rather than falling
    # back to a console print. (P2b: the module-publication receipt recovery that
    # used to run here is gone -- module creation now publishes atomically and
    # narrates in the same turn, so there is nothing to replay on reconnect.)
    set_player_output_sink(_queue_safe_player_output)

    # Combat uses the same stable-ID player-output boundary. This recovery is
    # provider-free and mechanics-free; it only replays prose already stored
    # in the active encounter receipt.
    try:
        from core.managers.combat_manager import recover_pending_combat_output

        if not _web_gameplay_paused():
            recover_pending_combat_output()
    except Exception as combat_receipt_error:
        error(
            f"Pending combat delivery recovery deferred: {combat_receipt_error}",
            category="combat_events",
        )

    # Check for updates and notify client
    try:
        from utils.version_checker import check_for_updates, get_local_version
        if desktop_mode():
            status, local_ver, remote_ver, message = (
                'desktop', get_local_version(), None, UPDATES_THROUGH_APP)
        else:
            status, local_ver, remote_ver, message = check_for_updates(silent=True)

        emit('version_status', {
            'update_available': status == 'update_available',
            'local_version': local_ver,
            'remote_version': remote_ver,
            'message': message
        })
    except Exception as e:
        print(f"[VERSION_CHECK] Error checking for updates: {e}")

    # Load and send cached messages from previous session
    with message_cache_lock:
        cached_messages = [] if _web_gameplay_paused() else list(message_cache)
        cached_messages = [m for m in cached_messages if not _web_notice_hidden(m)]
        if _opening_action_notice is not None and not _web_gameplay_paused():
            cached_messages.append(_opening_action_notice)
        emit('cached_messages', cached_messages)
        # #1640: late image answers whose narration is in this cache, to this client only.
        cached_ids = {m.get('message_id') for m in cached_messages
                      if isinstance(m, dict) and m.get('message_id')}
        for event, payload in list(_late_image_answers):
            if payload.get('source_message_id') in cached_ids:
                emit(event, payload)

        # A reconnect must not take shared queued output from another page.
        # Flush before offering either the live or the sampled prompt grant.
        _emit_pending_game_output(socketio.emit)

    # If a game is already running, tell THIS client to reattach (issue #122).
    if _game_thread_running() and not _web_gameplay_paused():
        _emit_game_resumed()

    # #2072: the play allowance for this page (gateway only; never waits).
    play_allowance.read_and_publish_async(to=request.sid)
    # Scene images on or off for this session (greys the button on every page).
    from web import scene_images
    emit('scene_images_state', scene_images.availability())
    from utils.provider_gateway import browser_debug_allowed
    while not debug_output_queue.empty():
        msg = debug_output_queue.get()
        if browser_debug_allowed():  # #2070: a hosted world sends none
            emit('debug_output', msg)
    
    # Check for module progress updates
    while not module_progress_queue.empty():
        progress_data = module_progress_queue.get()
        progress_data = _remember_module_progress(progress_data)
        emit('module_creation_progress', progress_data)

from core.managers import roll_prompt as rules_roll_prompt


def _roll_fields(prompt, field='prompt'):
    # Older pages assume every check takes individual d20s.
    if prompt and prompt.get('kind') == 'combat':
        return {field: None, 'combat_roll': prompt}
    return {field: prompt}


def _roll_update():
    prompt, revision = rules_roll_prompt.current_with_revision()
    return {**_roll_fields(prompt), 'roll_revision': revision, 'server_instance_id': _server_instance_id}


# Sample again under the roll lock. A delayed callback must not pair an
# earlier value with the generation of a later submission or clear.
def _broadcast_roll_prompt(_):
    update = _roll_update()
    # Keep receipts and clears visible. Only an open roll invites a write.
    prompt = update['prompt'] or update.get('combat_roll')
    audience = _hero_gate.grant_audience() if prompt and not prompt['submitted'] else {}
    socketio.emit('roll_prompt', update, **audience)


rules_roll_prompt.set_listener(_broadcast_roll_prompt)


_queued_submissions = deque(maxlen=64)
_submission_lock = threading.Lock()


def _recent_submissions():
    with _submission_lock:
        return list(_queued_submissions)


def _queue_player_line(line, submission):
    notice = _opening_action_notice
    if notice and notice.get('yield_button'):
        # A replacement action also retires the button before queueing.
        _close_opening_action(notice)
    # Display order is independent of acceptance. Record a receipt only
    # after put succeeds, including when a roll token owns the enqueue.
    with _submission_lock:
        user_input_queue.put(play_allowance.AcceptedLine(line))
        if not isinstance(submission, str) or not 0 < len(submission) <= 64:
            return
        _queued_submissions.append(submission)
    try:
        emit('input_queued', {'submission': submission})
    except Exception:
        # A broken socket cannot undo an enqueue or release a spent roll.
        pass


def _post_player_line(content):
    """The player's line in the web log, cached for replay and shown (#1118 item 4)."""
    message = {
        'type': 'user-input',
        'content': content
    }
    add_to_message_cache(message)
    emit('game_output', message)


def _play_refusal_text(exc, what):
    """#2072: the host's play-allowance refusal on a direct SDK call (scene image,
    speech): its code only, never the body's message; the pages get a fresh read."""
    from utils.provider_errors import gateway_play_refusal

    code = gateway_play_refusal(exc)
    if code is None:
        return None
    play_allowance.after_backstop()
    info("PLAY_ALLOWANCE_BACKSTOP %s code=%s" % (what, code), category="play_allowance")
    return "%s." % what


def _play_allowance_refuses(refused_input=None, submission=None):
    """#2072: True when a new submission must not start a turn (a good read
    says the player cannot play and no fight is live, D-TURN-1). The state goes
    to this client only; a refused line goes back to its composer."""
    if not play_allowance.refuses_turn():
        return False
    play_allowance.publish(to=request.sid, refused_input=refused_input, refused_submission=submission)
    return True


@socketio.on('confirm_hero_yield')
def handle_hero_yield(data):
    activity.touch()
    if (_shutdown_requested.is_set() or _web_gameplay_paused()
            or not _game_thread_running() or not isinstance(data, dict)):
        return
    with message_cache_lock:
        notice = _opening_action_notice
        if (not notice or not notice.get('yield_button')
                or data.get('id') != notice['message_id'] or _play_allowance_refuses()):
            return
        # Retire before enqueue, even when two tabs race the same read.
        _close_opening_action(notice)
        user_input_queue.put(_HeroYieldClick(notice))


@socketio.on('submit_check_roll')
def handle_check_roll(data):
    activity.touch()
    if _web_gameplay_paused() or not _game_thread_running():
        emit('error', {'message': 'Your game is not waiting for a roll.'})
        return

    def reoffer():
        update = _roll_update()
        if isinstance(data, dict) and data.get('submission'):
            update['refused_submission'] = data['submission']
        emit('roll_prompt', update)

    try:
        if not isinstance(data, dict) or 'faces' not in data:
            raise ValueError('Choose Roll for me or enter individual dice results.')
        faces = data['faces']
        if _play_allowance_refuses():
            # #2072: the check stays pending until play resumes.
            reoffer()
            return

        def enqueue(line):
            # #1118 item 4 (#1116): the panel's dice are the player's reply,
            # shown once the submission is accepted and before the receipt.
            # "Roll for me" posts nothing: the receipt shows the game's dice.
            if faces:
                _post_player_line('I rolled ' + ' and '.join(f'{face} on a d20' for face in faces) + '.')
            answer = play_allowance.AcceptedLine(line)
            if rules_roll_prompt.current().get('kind') == 'combat':
                answer.combat_roll_id = data['id']
            user_input_queue.put(answer)

        rules_roll_prompt.submit(data.get('id'), faces, enqueue)
    except ValueError as exc:
        emit('error', {'message': str(exc)})
        reoffer()


@socketio.on('user_input')
def handle_user_input(data):
    """Handle input from the user"""
    activity.touch()
    submission = data.get('submission') if isinstance(data, dict) else None
    if _shutdown_requested.is_set():
        emit('error', {'message': 'The game is closing; your last turn is being finished and saved.'})
        return
    if _web_gameplay_paused():
        emit('error', {'message': web_pause_notice()})
        return
    user_input = data.get('input', '') if isinstance(data, dict) else ''
    if not isinstance(user_input, str):
        return
    from utils.player_notice import is_yield_control
    if is_yield_control(user_input.strip()):
        return 'return_draft'
    # Claim the setup question before echo, tray changes or queue insertion.
    # The same packet is harmless. A different answer to a closed question
    # goes back to its sender for review, never into the next input().
    global _last_setup_answer
    prompt = data.get('setup_prompt') if isinstance(data, dict) else None
    # Cached pages send no question ID and cannot recover a returned draft.
    if prompt is not None:
        if not user_input.strip():
            return
        if _play_allowance_refuses(user_input, submission):
            return 'allowance_refused'
        with _ui_operation_lock:
            if prompt and _last_setup_answer == (prompt, submission):
                return 'queued' if submission in _recent_submissions() else 'return_draft'
            if (not prompt or not submission or prompt != _game_input_permission.get('setup_prompt')
                    or (_last_setup_answer and prompt == _last_setup_answer[0])):
                return 'return_draft'
            _last_setup_answer = (prompt, submission)
        _post_player_line(user_input)
        _queue_player_line(user_input, submission)
        return 'queued'
    # #1750: the dice tray's faces, sent as typed data beside its unchanged
    # sentence, are held for this line; any other line clears the slot.
    from core.managers import tray_roll
    tray_roll.put(user_input, data.get('dice') if isinstance(data, dict) else None)
    pending_roll = rules_roll_prompt.current()
    if pending_roll and pending_roll.get('kind') == 'combat':
        if not user_input.strip():
            return
        if _play_allowance_refuses(user_input, submission):
            return 'allowance_refused'

        def manual(_):
            _post_player_line(user_input)
            _queue_player_line(user_input, submission)

        try:
            rules_roll_prompt.submit(pending_roll['id'], None, manual)
        except ValueError:
            return 'spent_roll'
        except Exception as exc:
            file_only(f'Combat roll submission failed: {type(exc).__name__}', category='web_interface', warning=True)
            return 'return_draft'
        return 'queued'
    if pending_roll is not None:
        # #1118 item 4: while a check panel is published, a line of bare
        # numbers that fits it, or a blank line ("Roll for me"), answers the
        # panel. Every other line is the player's own input, queued as usual:
        # the game thread decides whether it answers the roll.
        from core.managers.checks_runtime import parse_faces
        faces = parse_faces(user_input, pending_roll['faces'])
        if faces is not None:
            if _play_allowance_refuses(user_input or None, submission):
                return 'allowance_refused'
            if faces:
                _post_player_line(user_input)
            try:
                rules_roll_prompt.submit(pending_roll['id'], faces or None,
                                         lambda line: _queue_player_line(line, submission))
            except ValueError:
                # Never pass a losing tab's dice to the next command.
                return 'spent_roll'
            except Exception as exc:
                warning(f'Check roll submission failed: {type(exc).__name__}: {exc}', category='web_interface')
                return 'return_draft'
            return 'queued'
    if not user_input.strip():
        return
    # #2072: before the line is posted or supersedes anything.
    if _play_allowance_refuses(user_input, submission):
        return 'allowance_refused'
    # #214 CR-1: supersede a pending background welcome AT THE ENQUEUE
    # BOUNDARY, before the game thread can pop this text - the game thread
    # then completes the discard handback before processing the input.
    # #1422 F4: a new game's opening scene is never discarded; the text waits
    # for it (the game thread holds it until the scene is settled).
    opening_scene = False
    try:
        opening_scene = bool(dm_main.opening_scene_pending())
    except Exception:
        opening_scene = False
    try:
        from utils.capture.live_provider_call import get_active_welcome_scope
        welcome_scope = get_active_welcome_scope()
        if welcome_scope is not None and not opening_scene:
            welcome_scope.request_supersession("player_acted")
    except Exception:
        pass
    # Commit the player-visible ledger entry before releasing the command to
    # the game thread, so a fast local response cannot appear above its input.
    # The opening can still be pending after this line leaves the queue
    # and before its own player scope exists. Protect it even on early input.
    if opening_scene and isinstance(sys.stdin, WebInput):
        sys.stdin.player_queued = True
    _post_player_line(user_input)
    _queue_player_line(user_input, submission)
    if opening_scene:
        emit('system_message', {'content': 'Your action is queued for after the opening scene.'})
    else:
        # #2021 J1b-2: the DM's announcement of a new place is never
        # discarded by input; the text waits for it on the game thread.
        try:
            if dm_main.announcement_pending():
                emit('system_message', {'content': dm_main.ANNOUNCEMENT_WAIT_LINE})
        except Exception:
            pass
    from utils.capture.live_provider_call import get_live_turn_scope
    scope = get_live_turn_scope()
    if scope is not None and scope.purpose == "travel_recovery":
        emit('system_message', {'content': 'Your action is queued for after travel recovery.'})
    return 'queued'


SAVE_FAILURE = "Could not save. Check the game folder and free space, then try again."
ENDPOINT_FAILURE = "Check the server address, model and key, then test again."


def _save_failure(detail):
    file_only(f"Save failed: {detail}", warning=True)
    return SAVE_FAILURE


@socketio.on('action')
def handle_action(data, _operation_id=None):
    """Handle direct action requests from the UI (save, load, reset)."""
    activity.touch()
    action_type = data.get('action')
    if action_type in {'restoreGame', 'nuclearReset'} and _operation_id is None:
        _operation_id = str(uuid4())
    parameters = data.get('parameters', {})
    from utils.capture.live_provider_call import (
        claim_lifecycle_owner,
        get_lifecycle_turn_scopes,
        get_active_welcome_scope,
        release_lifecycle_owner,
        request_lifecycle_turn_supersession,
    )

    turn_scopes = get_lifecycle_turn_scopes()
    live_scope = turn_scopes[0] if turn_scopes else None
    # #214: a background startup welcome must never make the gate refuse
    # Save/Load/Reset (effective scope = player-turn scope OR welcome scope).
    welcome_scope = get_active_welcome_scope()
    debug(f"WEB_REQUEST: Received direct action from client: {action_type}", category="web_interface")

    if _web_gameplay_paused() and action_type in {'saveGame', 'deleteSave', 'recover_startup_handoff'}:
        emit('error', {'message': web_pause_notice()})
        return

    if action_type in {'saveGame', 'nuclearReset'}:
        try:
            from core.managers.status_manager import status_manager

            if (
                status_manager.is_processing()
                and live_scope is None
                and welcome_scope is None
                and not _web_gameplay_paused()
            ):
                emit('error', {
                    'message': (
                        'The game is finishing the current action. '
                        'Please retry when it is ready for input.'
                    )
                })
                return
        except Exception:
            # The persistence layer also takes the active combat lease, so a
            # status-service problem cannot bypass the consistency boundary.
            pass

    if action_type == 'listSaves':
        try:
            manager = _web_save_manager()
            saves = manager.list_save_games()
            emit('save_list_response', saves)
        except Exception as e:
            print(f"Error listing saves: {e}")
            emit('save_list_response', [])

    elif action_type == 'saveGame':
        try:
            from updates.save_game_manager import SaveGameManager
            manager = SaveGameManager()
            description = parameters.get("description", "")
            save_mode = parameters.get("saveMode", "essential")
            session_id = getattr(request, 'sid', None) or 'unknown-session'

            save_cancelled = False
            def cancel_save(save_id, cause):
                nonlocal save_cancelled
                save_cancelled = True
                socketio.emit('system_message', {
                    'content': 'Waiting Save cancelled by %s.' % cause['kind'],
                    'status': 'cancelled', 'operation_id': save_id,
                    'superseding_operation_id': cause['operation_id'],
                }, to=session_id)

            if live_scope is not None:
                from utils.capture.live_provider_call import queue_live_save

                session_id = getattr(request, 'sid', None) or 'unknown-session'
                operation_id = "save:%s:%s:%s" % (
                    session_id,
                    description,
                    save_mode,
                )
                emit('system_message', {
                    'content': 'Save accepted and queued until the current turn reaches a safe boundary.'
                })

                def execute_save():
                    return manager.create_save_game(description, save_mode)

                def complete_save(outcome):
                    success, message = outcome
                    if success:
                        activity.save_completed()
                        socketio.emit('system_message', {'content': message}, to=session_id)
                    else:
                        socketio.emit('error', {'message': _save_failure(message)}, to=session_id)

                queued_id = queue_live_save(
                    execute_save, complete_save, operation_id,
                    scope=live_scope, cancel=cancel_save,
                )
                if queued_id is None:
                    live_scope.quiescent.wait()
                    complete_save(execute_save())
                return
            if welcome_scope is not None:
                # #214 F8: Save never cancels a healthy background welcome -
                # it QUEUES against the welcome scope and executes on the
                # game thread inside the welcome terminal, before quiescence
                # releases the loop back to player input (never concurrent).
                from utils.capture.live_provider_call import queue_live_save

                session_id = getattr(request, 'sid', None) or 'unknown-session'

                def execute_welcome_save():
                    return manager.create_save_game(description, save_mode)

                def complete_welcome_save(outcome):
                    success, message = outcome
                    if success:
                        activity.save_completed()
                        socketio.emit('system_message', {'content': message}, to=session_id)
                    else:
                        socketio.emit('error', {'message': _save_failure(message)}, to=session_id)

                queued_id = queue_live_save(
                    execute_welcome_save, complete_welcome_save,
                    "save:%s:%s:%s" % (session_id, description, save_mode),
                    scope=welcome_scope, cancel=cancel_save,
                )
                if queued_id is None:
                    # The welcome sealed before the enqueue: no welcome
                    # remains. Re-resolve authoritative state - queue against
                    # a now-live player turn, else honest retry (the retry
                    # lands on the plain no-welcome path).
                    from utils.capture.live_provider_call import get_live_turn_scope
                    replacement_scope = get_live_turn_scope()
                    if replacement_scope is not None:
                        queued_id = queue_live_save(
                            execute_welcome_save, complete_welcome_save,
                            "save:%s:%s:%s" % (session_id, description, save_mode),
                            scope=replacement_scope, cancel=cancel_save,
                        )
                if queued_id is None:
                    # Sealed scope: wait for ITS quiescent (set only AFTER
                    # the registry is cleared), then re-dispatch the SAME
                    # request against freshly read scopes - the next capture
                    # can only be a genuinely different scope, so this
                    # terminates structurally (no tight recursion).
                    welcome_scope.quiescent.wait()
                    return handle_action(data)
                # Acceptance is emitted only once a queue holds the record -
                # never an accepted-then-retry contradiction.
                if save_cancelled:
                    return
                emit('system_message', {
                    'content': (
                        'Save accepted and queued until the welcome-back '
                        'narration reaches a safe boundary.'
                    )
                })
                return
            success, message = manager.create_save_game(description, save_mode)
            if success:
                activity.save_completed()
                emit('system_message', {'content': message})
            else:
                emit('error', {'message': _save_failure(message)})
        except Exception as e:
            emit('error', {'message': _save_failure(e)})
        finally:
            # An idle Save can have published a filesystem-wait status. Its
            # terminal must release that status, but a queued Save does not
            # own its still-running turn/welcome's input boundary.
            if (not get_lifecycle_turn_scopes()
                    and get_active_welcome_scope() is None
                    and not _web_gameplay_paused()):
                from core.managers.status_manager import status_ready

                status_ready()

    elif action_type == 'restoreGame':
        try:
            manager = _web_save_manager()
            save_folder = parameters.get("saveFolder")
            # #1715: the list's typed save_module names the save's folder.
            if manager.select_save_module(parameters.get("saveModule")):
                valid, validation_message = manager.validate_restore_target(save_folder)
            else:
                valid, validation_message = False, "Choose an existing save from the save list"
            if not valid:
                clean = _web_restore_state().get('can_resume') is not False
                emit('restore_complete', {
                    'message': validation_message,
                    'restore_outcome': 'unchanged' if clean else 'recovery_required',
                    'can_resume': clean,
                    'restart_required': False,
                })
                return
            previous_clean = _web_restore_state().get('can_resume') is not False
            if live_scope is not None:
                operation_id = _operation_id
                turn_scopes, operations = request_lifecycle_turn_supersession(
                    "restore", operation_id, owner=True
                )
                if not turn_scopes:
                    # The captured scope left the registry before the claim.
                    # Follow its exact terminal and redispatch this control,
                    # not an unowned replacement operation or player retry.
                    live_scope.quiescent.wait()
                    return handle_action(data, _operation_id)
                conflict = next(
                    (
                        operation for operation in operations
                        if operation is not None
                        and operation.get('kind') != 'turn_complete'
                        and not operation.get('accepted')
                    ),
                    None,
                )
                if conflict is not None:
                    if conflict.get('owner') is not None:
                        return _follow_web_lifecycle_owner(conflict['owner'], 'restore', data, operation_id)
                    if conflict['kind'] in ('quit', 'web_exit'):
                        _answer_web_quit_first('restore', operation_id)
                        return
                    # #270: the slot's owner has already ended; run again
                    # once these turns have stopped.
                    for turn_scope in turn_scopes:
                        turn_scope.quiescent.wait()
                    return handle_action(data, _operation_id)
                emit('system_message', {
                    'content': 'Load accepted. The current turn is stopping safely before the save is restored.',
                    'operation_id': operation_id,
                })
                for turn_scope in turn_scopes:
                    turn_scope.quiescent.wait()
            # #2021 J1b-2: an announcement of a new place stops first (a due
            # one is dropped); the game thread discards it, then the Load runs.
            announcement_scope = dm_main.supersede_announcement('restore', _operation_id)
            if announcement_scope is not None:
                emit('system_message', {
                    'content': 'Load accepted. The announcement of the new place is stopping safely first.',
                    'operation_id': _operation_id,
                })
                announcement_scope.quiescent.wait(_ANNOUNCEMENT_STOP_SECONDS)
            if welcome_scope is not None:
                # #214 F9: Load supersedes the background welcome and QUEUES
                # the restore to execute ON THE GAME THREAD inside the
                # welcome terminal (after discard handback, before quiescence
                # releases player input) - the destructive op stays
                # authoritative; no post-quiescence scheduling gap.
                from utils.capture.live_provider_call import (
                    claim_destructive_operation,
                )

                def execute_welcome_restore():
                    return _apply_web_restore(manager, save_folder, previous_clean)

                def complete_welcome_restore(outcome):
                    _finish_web_restore(manager, outcome, _operation_id)

                # Claim/promotion AND record insertion are ONE scope-lock
                # transaction: an accepted destructive claim always has its
                # executable record queued (seal can never split them).
                claim = claim_destructive_operation(
                    welcome_scope, "restore",
                    execute_welcome_restore, complete_welcome_restore,
                    operation_id=_operation_id, owner=True,
                )
                if claim['status'] == 'closed':
                    # Closed before the claim: Load is NEVER refused (#193).
                    # Wait for the CAPTURED scope's quiescent (set only
                    # AFTER the registry is cleared), then re-dispatch the
                    # SAME request against freshly read scopes - never the
                    # stale scope, never a player resubmit, and never tight
                    # recursion on the seal-before-clear window.
                    welcome_scope.quiescent.wait()
                    return handle_action(data, _operation_id)
                if claim['status'] == 'conflict':
                    if claim.get('owner') is not None:
                        return _follow_web_lifecycle_owner(claim['owner'], 'restore', data, _operation_id)
                    if claim['kind'] in ('quit', 'web_exit'):
                        _answer_web_quit_first('restore', _operation_id)
                        return
                    # #270: the slot's owner has already ended; the same
                    # rule as "closed" above.
                    welcome_scope.quiescent.wait()
                    return handle_action(data, _operation_id)
                emit('system_message', {
                    'content': 'Load accepted. The welcome-back narration is stopping safely first.',
                    'operation_id': claim['operation_id'],
                })
                return
            holder = claim_lifecycle_owner('restore', _operation_id)
            if holder is not None:
                return _follow_web_lifecycle_owner(holder, 'restore', data, _operation_id)
            _begin_web_restore(manager, 'Load is stopping the previous game safely.', previous_clean)
            _stop_web_game_reader()
            _finish_web_restore(
                manager, _apply_web_restore(manager, save_folder, previous_clean), _operation_id
            )
        except Exception as e:
            emit('error', {'message': f"Restore failed: {str(e)}"})
        finally:
            # #270 C4: an owner that leaves before its terminal lets its
            # followers run again; a queued record releases on complete.
            release_lifecycle_owner(_operation_id, keep_queued=True)
    
    elif action_type == 'deleteSave':
        try:
            from updates.save_game_manager import SaveGameManager
            manager = SaveGameManager()
            save_folder = parameters.get("saveFolder")
            if manager.select_save_module(parameters.get("saveModule")):  # #1715
                success, message = manager.delete_save_game(save_folder)
            else:
                success, message = False, "Choose an existing save from the save list"
            if success:
                emit('system_message', {'content': message})
            else:
                emit('error', {'message': f"Delete failed: {message}"})
        except Exception as e:
            emit('error', {'message': f"Delete failed: {str(e)}"})

    elif action_type == 'nuclearReset':
        manager = None
        try:
            manager = _web_save_manager()
            if live_scope is not None:
                operation_id = _operation_id
                turn_scopes, operations = request_lifecycle_turn_supersession(
                    "reset", operation_id, owner=True
                )
                if not turn_scopes:
                    live_scope.quiescent.wait()
                    return handle_action(data, _operation_id)
                conflict = next(
                    (
                        operation for operation in operations
                        if operation is not None
                        and operation.get('kind') != 'turn_complete'
                        and not operation.get('accepted')
                    ),
                    None,
                )
                if conflict is not None:
                    if conflict.get('owner') is not None:
                        return _follow_web_lifecycle_owner(conflict['owner'], 'reset', data, operation_id)
                    if conflict['kind'] in ('quit', 'web_exit'):
                        _answer_web_quit_first('reset', operation_id)
                        return
                    # #270: the slot's owner has already ended; run again
                    # once these turns have stopped.
                    for turn_scope in turn_scopes:
                        turn_scope.quiescent.wait()
                    return handle_action(data, _operation_id)
                emit('system_message', {
                    'content': f'{player_labels.restart_button_label()} accepted. The current turn is stopping safely before reset.',
                    'operation_id': operation_id,
                })
                for turn_scope in turn_scopes:
                    turn_scope.quiescent.wait()
            # #2021 J1b-2: as Load.
            announcement_scope = dm_main.supersede_announcement('reset', _operation_id)
            if announcement_scope is not None:
                emit('system_message', {
                    'content': f'{player_labels.restart_button_label()} accepted. The announcement of the new place is stopping safely first.',
                    'operation_id': _operation_id,
                })
                announcement_scope.quiescent.wait(_ANNOUNCEMENT_STOP_SECONDS)
            if welcome_scope is not None:
                # #214 F9: same discipline as Load - supersede and QUEUE the
                # reset to execute on the game thread inside the welcome
                # terminal, before player input is released.
                from utils.capture.live_provider_call import (
                    claim_destructive_operation,
                )

                session_id = getattr(request, 'sid', None) or 'unknown-session'

                def execute_welcome_reset():
                    try:
                        _begin_web_restore(manager, 'Resetting the campaign.')
                        reset_campaign.perform_reset_logic()
                        message_cache.clear()
                        _set_message_cache_loaded(True)  # #2086: a deliberate clear
                        save_message_cache()
                        return (True, 'reset')
                    except Exception as exc:
                        return (False, str(exc))

                def complete_welcome_reset(outcome):
                    success, message = outcome
                    if success:
                        socketio.emit('reset_complete', {'message': 'Campaign has been reset. Reloading...'}, to=session_id)
                        release_lifecycle_owner(_operation_id, restarting=True)
                        socketio.sleep(1)
                        print("INFO: Campaign reset complete. Server is shutting down for restart.")
                        _flush_learned_record()
                        os._exit(0)
                    else:
                        from updates.save_game_manager import RestoreOutcome
                        _finish_web_restore(manager, RestoreOutcome('recovery_required', f'Campaign reset failed: {message}'), _operation_id)

                # One atomic claim+record transaction (same as Load).
                claim = claim_destructive_operation(
                    welcome_scope, "reset",
                    execute_welcome_reset, complete_welcome_reset,
                    operation_id=_operation_id, owner=True,
                )
                if claim['status'] == 'closed':
                    # Same rule as Load: wait for the captured scope's
                    # quiescent, then re-dispatch.
                    welcome_scope.quiescent.wait()
                    return handle_action(data, _operation_id)
                if claim['status'] == 'conflict':
                    if claim.get('owner') is not None:
                        return _follow_web_lifecycle_owner(claim['owner'], 'reset', data, _operation_id)
                    if claim['kind'] in ('quit', 'web_exit'):
                        _answer_web_quit_first('reset', _operation_id)
                        return
                    # #270: the slot's owner has already ended; the same
                    # rule as "closed" above.
                    welcome_scope.quiescent.wait()
                    return handle_action(data, _operation_id)
                emit('system_message', {
                    'content': f'{player_labels.restart_button_label()} accepted. The welcome-back narration is stopping safely first.',
                    'operation_id': claim['operation_id'],
                })
                return
            holder = claim_lifecycle_owner('reset', _operation_id)
            if holder is not None:
                return _follow_web_lifecycle_owner(holder, 'reset', data, _operation_id)
            _begin_web_restore(manager, 'Resetting the campaign.')
            _stop_web_game_reader()
            reset_campaign.perform_reset_logic()
            # Clear the message cache on campaign reset
            global message_cache
            message_cache.clear()
            _set_message_cache_loaded(True)  # #2086: a deliberate clear
            save_message_cache()
            emit('reset_complete', {'message': 'Campaign has been reset. Reloading...'})
            release_lifecycle_owner(_operation_id, restarting=True)
            socketio.sleep(1)
            print("INFO: Campaign reset complete. Server is shutting down for restart.")
            _flush_learned_record()
            os._exit(0)
        except Exception as e:
            if manager is None:
                emit('error', {'message': f'Campaign reset could not start: {e}'})
                return
            from updates.save_game_manager import RestoreOutcome
            _finish_web_restore(manager, RestoreOutcome('recovery_required', f'Campaign reset failed: {e}'), _operation_id)
        finally:
            release_lifecycle_owner(_operation_id, keep_queued=True)

    elif action_type == 'recover_startup_handoff':
        session_id = getattr(request, 'sid', None) or 'unknown-session'
        recovery_token = parameters.get('recoveryToken')
        startup_attempt_id = parameters.get('startupAttemptId')
        source = 'socketio.action'

        try:
            import config

            expected_token = getattr(config, 'STARTUP_RECOVERY_TOKEN', None)
            if not expected_token:
                log_web_audit(
                    'recover_startup_handoff',
                    source=source,
                    session=session_id,
                    result='failed',
                    reason='missing_server_token',
                )
                payload = {'status': 'failed', 'error': 'server_token_not_configured'}
                emit('startup_recovery_response', payload)
                return payload

            if not recovery_token or recovery_token != expected_token:
                log_web_audit(
                    'recover_startup_handoff',
                    source=source,
                    session=session_id,
                    result='failed',
                    reason='invalid_token',
                )
                payload = {'status': 'failed', 'error': 'invalid_recovery_token'}
                emit('startup_recovery_response', payload)
                return payload

            current_state = dm_main.load_startup_state()
            expected_attempt_id = current_state.get('startup_attempt_id')
            if not startup_attempt_id:
                payload = {'status': 'failed', 'error': 'missing_startup_attempt_id'}
                emit('startup_recovery_response', payload)
                return payload
            if expected_attempt_id and startup_attempt_id != expected_attempt_id:
                payload = {
                    'status': 'failed',
                    'error': 'stale_startup_attempt_id',
                    'expectedStartupAttemptId': expected_attempt_id,
                }
                emit('startup_recovery_response', payload)
                return payload

            now = time.monotonic()
            with startup_recovery_attempts_lock:
                last_attempt = startup_recovery_attempts.get(session_id)
                if last_attempt is not None:
                    elapsed = now - last_attempt
                    if elapsed < STARTUP_RECOVERY_ACTION_COOLDOWN_SECONDS:
                        retry_after = max(
                            1,
                            int(
                                STARTUP_RECOVERY_ACTION_COOLDOWN_SECONDS - elapsed + 0.999
                            ),
                        )
                        log_web_audit(
                            'recover_startup_handoff',
                            source=source,
                            session=session_id,
                            result='failed',
                            reason='cooldown_active',
                            retry_after_seconds=retry_after,
                        )
                        payload = {
                            'status': 'failed',
                            'error': 'cooldown_active',
                            'retryAfterSeconds': retry_after,
                        }
                        emit('startup_recovery_response', payload)
                        return payload
                startup_recovery_attempts[session_id] = now

            log_web_audit(
                'recover_startup_handoff',
                source=source,
                session=session_id,
                result='attempting',
            )
            recovery_result = dm_main.recover_startup_handoff() or {}
            from updates.save_game_manager import RestoreRequest
            if isinstance(recovery_result, RestoreRequest):
                return handle_action({
                    'action': 'restoreGame',
                    'parameters': {'saveFolder': recovery_result.save_folder,
                                   'saveModule': getattr(recovery_result.manager, 'current_module', None)},
                })
            status = recovery_result.get('status', 'failed')
            if status not in {'recovered', 'already_ready', 'failed', 'in_progress', 'not_recoverable'}:
                status = 'failed'

            payload = {'status': status}
            if status == 'failed':
                payload['error'] = (
                    recovery_result.get('error')
                    or recovery_result.get('reason')
                    or 'unknown'
                )
                # #1233: the account line from a refused opening, when there is one.
                player_message = recovery_result.get('player_message')
                if isinstance(player_message, str) and player_message.strip():
                    payload['playerMessage'] = player_message

            log_web_audit(
                'recover_startup_handoff',
                source=source,
                session=session_id,
                result=status,
            )
            emit('startup_recovery_response', payload)
            return payload
        except Exception as e:
            log_web_audit(
                'recover_startup_handoff',
                source=source,
                session=session_id,
                result='failed',
                reason='exception',
                error=str(e),
            )
            payload = {'status': 'failed', 'error': str(e)}
            emit('startup_recovery_response', payload)
            return payload

def _hero_quiet(*, startup=False):
    from utils import build_job
    from utils.capture import live_provider_call as live
    from utils.transient_filesystem import raise_if_save_stopped

    raise_if_save_stopped()
    if (_shutdown_requested.is_set() or _web_gameplay_paused() or _web_update_active
            or build_job.active_job() or build_job.has_due()
            or (build_process_thread and build_process_thread.is_alive())
            or (_ui_operations.get('module') or {}).get('map_art')
            or live.get_active_announcement_scope() or live.active_build_fence()
            or live.lifecycle_owner_ahead(None)
            or not user_input_queue.empty() or rules_roll_prompt.current()
            or dm_main._allowance_fight_live()):
        return False
    if not startup and (live.get_lifecycle_turn_scopes() or live.get_active_welcome_scope()
                        or activity.sends_in_flight()):
        return False
    if not startup and _game_thread_running():
        with _ui_operation_lock:
            permission = _input_permission_projection()
        if permission['state'] != 'play' and not permission.get('setup_prompt'):
            return False
    from core.npc import episode_capture
    if not episode_capture._ROLLING_LOCK.acquire(blocking=False):
        return False
    try:
        if episode_capture._ROLLING_CHILDREN:
            return False
    finally:
        episode_capture._ROLLING_LOCK.release()
    beside = [sys.modules.get(name) for name in ('core.npc.companion_diary', 'core.generators.finished_places')]
    return not any(getattr(work, '_RUNNING', None) for work in beside)


def _hero_startup_stop():
    from utils.capture import live_provider_call as live

    worker, reader = game_thread, sys.stdin
    if not _game_thread_running() or not isinstance(reader, WebInput) or not _hero_quiet(startup=True):
        return None
    # Do not reserve a switch in anticipation of a future stop point.
    # Maintenance also uses the welcome registry before the first read.
    setup = reader.setup_scope
    scope = setup or live.get_active_welcome_scope()
    if scope is None or (not setup and (not reader.read_started or reader.player_queued)):
        return None

    def stop(released):
        # Registry validation may have outlasted this exact operation.
        if released.is_set() or not _hero_quiet(startup=True):
            return False
        if live.get_lifecycle_turn_scopes() != ((setup,) if setup else ()):
            return False
        if not setup and live.get_active_welcome_scope() is not scope:
            return False
        with scope.lock:
            if released.is_set() or reader.setup_scope is not setup:
                return False
            if not setup and (reader.player_queued or scope.phase == "APPLYING"):
                return False
            if not scope.request_supersession("hero_switch")["accepted"]:
                return False
        scope.quiescent.wait()
        if setup:
            worker.join()
        return _hero_quiet()

    return stop


def _restart_for_hero(op):
    # The supervisor keeps the old pointer until the bound replacement is ready.
    with message_cache_lock:
        if _unpersisted_messages:
            raise OSError
    _flush_learned_record()
    socketio.emit('hero_selection_changed', {'operation_id': op['id']})

    def restart():
        socketio.sleep(0.5)  # deliver the acknowledgement before the managed restart
        _hero_gate.depart(op['id'], os._exit)

    socketio.start_background_task(restart)


@socketio.on('list_heroes')
def handle_list_heroes(data=None):
    return _hero_gate.games()


@socketio.on('create_hero')
def handle_create_hero(data=None):
    return _hero_gate.change(data, create=True, quiet=_hero_quiet,
                             reader=lambda: user_input_queue if _game_thread_running() else None,
                             restart=_restart_for_hero)


@socketio.on('select_hero')
def handle_select_hero(data=None):
    return _hero_gate.change(data, create=False, quiet=_hero_quiet, startup=_hero_startup_stop,
                             reader=lambda: user_input_queue if _game_thread_running() else None,
                             restart=_restart_for_hero)


@socketio.on('start_game')
def handle_start_game():
    """Start the game in a separate thread"""
    global game_thread, startup_handoff_active, startup_ready_emitted, startup_phase, _game_input_permission
    with _game_start_lock:
        if _web_gameplay_paused():
            emit('error', {'message': web_pause_notice()})
            return

        if _game_thread_running():
            # Browser reopened on a live game: reconnect this client instead of
            # erroring out (issue #122 -- this error was the literal report title).
            _emit_game_resumed()
            return
        # Allocate before any fallible launch work and never roll this counter back.
        launch_revision = getattr(handle_start_game, 'launch_revision', 0) + 1
        handle_start_game.launch_revision = launch_revision
        permission = {'launch_revision': launch_revision, 'revision': 0, 'state': 'closed'}
        # #2072 (auditor 2c): starting a game is gated like a submission; a game
        # already running was rejoined above. A game saved or loaded mid-fight
        # starts by resuming that fight (D-TURN-1), so a live fight on disk starts.
        try:
            from utils import play_allowance as _allowance
            from core.managers.status_manager import status_manager

            if _allowance.refuses_turn():
                _allowance.publish(to=request.sid, refused_start=True)
                return

            with ExitStack() as rollback:
                streams = sys.stdout, sys.stderr, sys.stdin
                status_callback, detail_callback = status_manager.get_callbacks()

                def restore_streams():
                    sys.stdout, sys.stderr, sys.stdin = streams

                rollback.callback(restore_streams)
                rollback.callback(set_player_output_sink, get_player_output_sink())
                rollback.callback(set_status_callback, status_callback)
                rollback.callback(set_detail_callback, detail_callback)

                # Uninstall debug interceptor to prevent competing stdout redirections
                uninstall_debug_interceptor()

                # Set up output capture - both go to debug by default, filtering happens in write()
                sys.stdout = WebOutputCapture(debug_output_queue, original_stdout)
                sys.stderr = WebOutputCapture(debug_output_queue, original_stderr, is_error=True)
                sys.stdin = WebInput(user_input_queue)
                # Claim the player-output sink only now that a web game session owns
                # the frontend (see the note at the old import-time install site).
                set_player_output_sink(_queue_safe_player_output)
                # Startup imports can install the terminal callback before capture exists.
                # Reclaim status delivery when this browser owns the game.
                set_status_callback(None)

                starting_thread = threading.current_thread()
                previous_status = status_manager.get_status_detail()
                cache_status_sequence = None

                def cache_status(detail):
                    nonlocal cache_status_sequence
                    if threading.current_thread() is starting_thread:
                        cache_status_sequence = detail[3]
                    emit_status_detail(detail)

                def restore_cache_status(exc_type, *_):
                    # Other threads may have published since the cache wait.
                    if exc_type is not None and cache_status_sequence is not None:
                        message, processing, wait, _seq = previous_status
                        status_manager.update_status(message, processing, wait=wait,
                                                     expected_sequence=cache_status_sequence)

                rollback.push(restore_cache_status)
                set_detail_callback(cache_status)
                _, notice = _recover_message_cache()
                set_detail_callback(emit_status_detail)
                if notice is not None:
                    socketio.emit('game_output', notice)

                # Order the launch against Load/Reset publishing their pending state.
                # The cache read and the lifecycle join both run outside this lock.
                with _ui_operation_lock:
                    if _restore_pauses_gameplay(_ui_operations['restore']):
                        emit('error', {'message': web_pause_notice()})
                        return

                    previous_launch = (game_thread, startup_handoff_active, startup_ready_emitted, startup_phase)
                    thread = threading.Thread(target=run_game_loop, daemon=True)
                    _game_input_permission = permission
                    game_thread = thread
                    startup_handoff_active = True
                    startup_ready_emitted = False
                    startup_phase = "launching"
                    try:
                        # Publish launching before a fast worker can emit its first ready prompt.
                        emit('startup_status', {
                            'status': 'in_progress', 'phase': 'launching', 'input_permission': permission,
                        })
                        thread.start()
                    except Exception:
                        game_thread, startup_handoff_active, startup_ready_emitted, startup_phase = previous_launch
                        raise
                rollback.pop_all()
        except Exception:
            ended = _input_permission_after(permission, 'ended')
            with _ui_operation_lock:
                _game_input_permission = ended
            emit('game_loop_ended', {'input_permission': ended})
            raise

@socketio.on('request_player_data')
def handle_player_data_request(data=None):
    """Handle requests for player data (inventory, stats, NPCs)"""
    data = data if isinstance(data, dict) else {}
    dataType = data.get('dataType', 'stats')
    try:
        response_data = None
        
        # Load party tracker to get player name and NPCs
        party_tracker_path = 'party_tracker.json'
        if os.path.exists(party_tracker_path):
            with open(party_tracker_path, 'r', encoding='utf-8') as f:
                party_tracker = json.load(f)
        else:
            emit('player_data_response', _ui_response(data, {'dataType': dataType, 'data': None, 'notice': PLAYER_DATA_NO_HERO_NOTICE}))
            return
        
        if dataType == 'stats' or dataType == 'inventory' or dataType == 'spells':
            # Get player name from party tracker
            if party_tracker.get('partyMembers') and len(party_tracker['partyMembers']) > 0:
                from updates.update_character_info import normalize_character_name
                player_name = normalize_character_name(party_tracker['partyMembers'][0])
                
                # Try module-specific path first
                from utils.module_path_manager import ModulePathManager
                current_module = party_tracker.get("module", "").replace(" ", "_")
                path_manager = ModulePathManager(current_module)
                
                try:
                    player_file = path_manager.get_character_path(player_name)
                    if os.path.exists(player_file):
                        with open(player_file, 'r', encoding='utf-8') as f:
                            response_data = json.load(f)
                            response_data = _effective_character_for_ui(response_data)
                except:
                    # Fallback to characters directory
                    player_file = path_manager.get_character_path(player_name)
                    if os.path.exists(player_file):
                        with open(player_file, 'r', encoding='utf-8') as f:
                            response_data = json.load(f)
                            response_data = _effective_character_for_ui(response_data)
        
        elif dataType == 'npcs':
            # Get NPC data from party tracker
            npcs = []
            from utils.module_path_manager import ModulePathManager
            current_module = party_tracker.get("module", "").replace(" ", "_")
            path_manager = ModulePathManager(current_module)
            
            from web.npc_projection import visible_npc_names, npc_sheet_projection
            # The current location through #448's one reader (#850)
            from core.managers.current_location import current_location_data
            location = current_location_data(party_tracker, consumer="player panel")
            area = {'locations': [location]} if location else {}
            for npc_name in visible_npc_names(party_tracker, area):
                
                try:
                    # Use fuzzy matching to find the correct NPC file
                    from updates.update_character_info import find_character_file_fuzzy
                    matched_name = find_character_file_fuzzy(npc_name)
                    
                    if matched_name:
                        npc_file = path_manager.get_character_path(matched_name)
                        if os.path.exists(npc_file):
                            with open(npc_file, 'r', encoding='utf-8') as f:
                                npc_data = json.load(f)
                                npc_data = _effective_character_for_ui(npc_data)
                                npcs.append(npc_sheet_projection(npc_data))
                except:
                    pass
            
            response_data = npcs
        
        payload = {'dataType': dataType, 'data': response_data}
        if dataType in ('stats', 'inventory', 'spells') and response_data is None:
            if not party_tracker.get('partyMembers'):
                # Expected state, not a defect: fresh install, post-reset, or
                # character creation still in progress. The sheet fills in
                # once the first party member is written.
                payload['notice'] = 'No character yet. Your hero appears here once character creation finishes.'
            else:
                payload['error'] = 'Player data not found'
        emit('player_data_response', _ui_response(data, payload))
    
    except Exception as e:
        emit('player_data_response', _ui_response(data, {'dataType': dataType, 'data': None, 'error': str(e)}))

@socketio.on('request_location_data')
def handle_location_data_request(data=None):
    """Handle requests for current location information"""
    try:
        # Load party tracker to get current location
        party_tracker_path = 'party_tracker.json'
        if os.path.exists(party_tracker_path):
            with open(party_tracker_path, 'r', encoding='utf-8') as f:
                party_tracker = json.load(f)
            
            world_conditions = party_tracker.get('worldConditions', {})
            location_info = {
                # A game without a hero stands nowhere yet; the page has its own words for that.
                'currentLocation': world_conditions.get('currentLocation', ''),
                'currentArea': world_conditions.get('currentArea', ''),
                'currentLocationId': world_conditions.get('currentLocationId', ''),
                'currentAreaId': world_conditions.get('currentAreaId', ''),
                'time': world_conditions.get('time', ''),
                'day': world_conditions.get('day', ''),
                'month': world_conditions.get('month', ''),
                'year': world_conditions.get('year', '')
            }
            
            emit('location_data_response', _ui_response(data, {'data': location_info}))
        else:
            emit('location_data_response', _ui_response(data, {'data': None, 'error': 'Party tracker not found'}))
    
    except Exception as e:
        emit('location_data_response', _ui_response(data, {'data': None, 'error': str(e)}))

@socketio.on('request_map_data')
def handle_map_data_request(data=None):
    """Handle requests for the spoiler-safe fog-of-war map of the current area.

    SECURITY BOUNDARY: fog-of-war on the client is cosmetic only -- anything
    emitted here is readable in devtools, so the projection performed by
    project_map_payload() must never leak unrevealed room names/types or any
    narrative/DM-only fields. See web/map_projection.py.
    """
    try:
        from utils.file_operations import safe_read_json
        from web.map_projection import project_map_payload, derive_revealed, resolve_area_path

        party_tracker = safe_read_json('party_tracker.json')
        if not party_tracker:
            emit('map_data_response', _ui_response(data, {'data': None, 'error': 'Game not started'}))
            return

        module = (party_tracker.get('module') or '').replace(' ', '_')
        world_conditions = party_tracker.get('worldConditions', {}) or {}
        area_id = world_conditions.get('currentAreaId')
        current_loc = world_conditions.get('currentLocationId')

        try:
            area_path = resolve_area_path(module, area_id)
        except ValueError:
            emit('map_data_response', _ui_response(data, {'data': None, 'error': 'Invalid area'}))
            return

        area = safe_read_json(area_path)
        if not area:
            emit('map_data_response', _ui_response(data, {'data': None, 'error': 'Area data unavailable'}))
            return

        revealed = derive_revealed(area, current_loc)
        from web.map_art import attach_art
        if area.get("map") is None:
            from web.map_projection import fallback_visibility
            map_payload = project_map_payload(area, revealed, current_loc, visibility=fallback_visibility(module))
        else:
            map_payload = project_map_payload(area, revealed, current_loc)
        attach_art(map_payload, module)
        emit('map_data_response', _ui_response(data, {'data': map_payload}))

    except Exception as e:
        emit('map_data_response', _ui_response(data, {'data': None, 'error': str(e)}))

def _handle_npc_sheet_request(data, kind):
    """All named-NPC detail responses share visibility and field boundaries."""
    from web.npc_access import load_inspectable_npc
    from web.npc_projection import npc_sheet_projection
    requested = data.get('npcName') if isinstance(data, dict) else None
    name = requested if isinstance(requested, str) and len(requested) <= 512 else ''
    event = 'npc_inventory_response' if kind == 'inventory' else 'npc_details_response'
    payload = {'npcName': name, 'data': None}
    if kind != 'inventory':
        payload['modalType'] = kind
    try:
        character = load_inspectable_npc(name)
        if character is not None:
            sheet = npc_sheet_projection(_effective_character_for_ui(character))
            payload['data'] = sheet.get('equipment', []) if kind == 'inventory' else sheet
        else:
            payload['error'] = 'NPC is not available.'
    except Exception:
        # Invalid/private names and malformed records must not reveal paths or
        # the contents of a saved NPC through exception text.
        payload['error'] = 'NPC is not available.'
    emit(event, payload)


@socketio.on('request_npc_saves')
def handle_npc_saves_request(data):
    _handle_npc_sheet_request(data, 'saves')


@socketio.on('request_npc_skills')
def handle_npc_skills_request(data):
    _handle_npc_sheet_request(data, 'skills')


@socketio.on('request_npc_spells')
def handle_npc_spells_request(data):
    _handle_npc_sheet_request(data, 'spells')


@socketio.on('request_npc_inventory')
def handle_npc_inventory_request(data):
    _handle_npc_sheet_request(data, 'inventory')


def _nearby_sheet_keys(party, present):
    """Count each person's display and sheet keys once, including travellers."""
    from collections import Counter
    from core.nql.occupants import id_stem
    from utils.encoding_utils import normalize_character_name

    keys = Counter()

    def count(name, oid):
        values = (name, id_stem({"id": oid}))
        keys.update({normalize_character_name(v) for v in values if isinstance(v, str) and v.strip()})

    for name in party.get("partyMembers") or []:
        count(name, None)
    for member in party.get("partyNPCs") or []:
        count(member.get("name"), member.get("occupantId"))
    for person in present:
        if isinstance(person, dict) and person.get("kind") == "person":
            count(person.get("name"), person.get("id"))
    return keys


@socketio.on('request_party_data')
def handle_party_data_request(data=None):
    """Handle requests for party member display and current location NPCs (non-combat)."""
    try:
        from utils.file_operations import safe_read_json
        from utils.module_path_manager import ModulePathManager
        from updates.update_character_info import normalize_character_name, find_character_file_fuzzy
        
        # Load party tracker
        party_tracker = safe_read_json("party_tracker.json")
        if not party_tracker:
            emit('party_data_response', _ui_response(data, {
                'members': [],
                'location_npcs': [],
                'error': 'Party tracker not found',
            }))
            return
        
        # Get module info for path resolution
        current_module = party_tracker.get("module", "").replace(" ", "_")
        path_manager = ModulePathManager(current_module)
        
        party_members = []
        
        # Add player first
        if party_tracker.get('partyMembers') and len(party_tracker['partyMembers']) > 0:
            player_name = normalize_character_name(party_tracker['partyMembers'][0])
            
            # Try to load player data for HP info
            try:
                player_file = path_manager.get_character_path(player_name)
                if os.path.exists(player_file):
                    player_data = safe_read_json(player_file)
                    if player_data:
                        player_data = _effective_character_for_ui(player_data)
                        # Extract spell data organized by level
                        spells_by_level = {}
                        spellcasting = player_data.get('spellcasting', {})
                        if spellcasting.get('spells'):
                            spells_data = spellcasting['spells']
                            # Handle cantrips
                            if spells_data.get('cantrips') and len(spells_data['cantrips']) > 0:
                                spells_by_level[0] = spells_data['cantrips']
                            # Handle leveled spells (level1, level2, etc.)
                            for i in range(1, 10):
                                key = f'level{i}'
                                if spells_data.get(key) and len(spells_data[key]) > 0:
                                    spells_by_level[i] = spells_data[key]
                        
                        # Extract class features for tooltip
                        class_features = []
                        for feature in player_data.get('classFeatures', []):
                            # Include feature name and brief info about usage if available
                            feature_info = {'name': feature.get('name', '')}
                            if isinstance(feature.get('usage'), dict):
                                usage = feature['usage']
                                if usage.get('current') is not None and usage.get('max'):
                                    feature_info['usage'] = f"{usage['current']}/{usage['max']}"
                            class_features.append(feature_info)
                        
                        # Get primary attack from attacksAndSpellcasting
                        primary_attack = {'bonus': 0, 'damage': '1d4'}  # Default unarmed
                        attacks = player_data.get('attacksAndSpellcasting', [])
                        if attacks and isinstance(attacks, list) and len(attacks) > 0:
                            # Use the first attack as primary
                            first_attack = attacks[0]
                            primary_attack = {
                                'bonus': first_attack.get('attackBonus', 0),
                                'damage': damage_text(first_attack),
                                'name': first_attack.get('name', 'Attack')
                            }

                        party_members.append({
                            'name': player_data.get('name', player_name),
                            'type': 'player',
                            'currentHp': player_data.get('hitPoints', player_data.get('currentHp', 0)),
                            'maxHp': player_data.get('maxHitPoints', player_data.get('maxHp', 0)),
                            'level': player_data.get('level', 1),
                            'class': player_data.get('class', 'Unknown'),
                            'ac': player_data.get('armorClass', 10),
                            'speed': player_data.get('speed', 30),
                            'initiative': player_data.get('initiative', 0),
                            'primaryAttack': primary_attack,
                            'spellSlots': spellcasting.get('spellSlots', player_data.get('spellSlots', {})),
                            'spells': spells_by_level,
                            'conditions': player_data.get('conditions', []),
                            'classFeatures': class_features
                        })
            except:
                # Fallback if can't load player data
                party_members.append({
                    'name': player_name,
                    'type': 'player'
                })
        
        # Add NPCs in order
        for npc_info in party_tracker.get('partyNPCs', []):
            npc_name = npc_info['name']
            
            try:
                # Use fuzzy matching to find NPC file
                matched_name = find_character_file_fuzzy(npc_name)
                if matched_name:
                    npc_file = path_manager.get_character_path(matched_name)
                    if os.path.exists(npc_file):
                        npc_data = safe_read_json(npc_file)
                        if npc_data:
                            npc_data = _effective_character_for_ui(npc_data)
                            # Extract spell data organized by level
                            spells_by_level = {}
                            spellcasting = npc_data.get('spellcasting', {})
                            if spellcasting.get('spells'):
                                spells_data = spellcasting['spells']
                                # Handle cantrips
                                if spells_data.get('cantrips') and len(spells_data['cantrips']) > 0:
                                    spells_by_level[0] = spells_data['cantrips']
                                # Handle leveled spells (level1, level2, etc.)
                                for i in range(1, 10):
                                    key = f'level{i}'
                                    if spells_data.get(key) and len(spells_data[key]) > 0:
                                        spells_by_level[i] = spells_data[key]
                            
                            # Extract class features for tooltip
                            class_features = []
                            for feature in npc_data.get('classFeatures', []):
                                # Include feature name and brief info about usage if available
                                feature_info = {'name': feature.get('name', '')}
                                if isinstance(feature.get('usage'), dict):
                                    usage = feature['usage']
                                    if usage.get('current') is not None and usage.get('max'):
                                        feature_info['usage'] = f"{usage['current']}/{usage['max']}"
                                class_features.append(feature_info)
                            
                            # Get primary attack from attacksAndSpellcasting
                            primary_attack = {'bonus': 0, 'damage': '1d4'}  # Default unarmed
                            attacks = npc_data.get('attacksAndSpellcasting', [])
                            if attacks and isinstance(attacks, list) and len(attacks) > 0:
                                # Use the first attack as primary
                                first_attack = attacks[0]
                                primary_attack = {
                                    'bonus': first_attack.get('attackBonus', 0),
                                    'damage': damage_text(first_attack),
                                    'name': first_attack.get('name', 'Attack')
                                }

                            # Get ammunition data
                            ammunition_info = []
                            ammunition = npc_data.get('ammunition', [])
                            if ammunition:
                                for ammo in ammunition:
                                    if isinstance(ammo, dict):
                                        ammo_name = ammo.get('name', 'Unknown')
                                        ammo_qty = ammo.get('quantity', 0)
                                        ammunition_info.append({'name': ammo_name, 'quantity': ammo_qty})

                            party_members.append({
                                'name': npc_data.get('name', npc_name),
                                'type': 'npc',
                                'currentHp': npc_data.get('hitPoints', npc_data.get('currentHp', 0)),
                                'maxHp': npc_data.get('maxHitPoints', npc_data.get('maxHp', 0)),
                                'level': npc_data.get('level', 1),
                                'class': npc_data.get('class', 'Unknown'),
                                'ac': npc_data.get('armorClass', 10),
                                'speed': npc_data.get('speed', 30),
                                'initiative': npc_data.get('initiative', 0),
                                'primaryAttack': primary_attack,
                                'ammunition': ammunition_info,
                                'spellSlots': spellcasting.get('spellSlots', npc_data.get('spellSlots', {})),
                                'spells': spells_by_level,
                                'conditions': npc_data.get('conditions', []),
                                'classFeatures': class_features
                            })
                            continue
            except:
                pass
            
            # Fallback if can't load NPC data
            party_members.append({
                'name': npc_name,
                'type': 'npc'
            })
        
        # Find NPCs in current location
        location_npcs = []
        world_conditions = party_tracker.get("worldConditions", {})
        current_area_id = world_conditions.get("currentAreaId")
        current_location_id = world_conditions.get("currentLocationId")

        if current_module and current_location_id:
            from core.nql.occupants import id_stem
            from updates.update_character_info import character_sheet_matches_name
            try:
                nearby, present = dm_main.nearby_roster(party_tracker, include_hostile=True)
            except Exception:
                nearby, present = None, []
            if nearby is None:
                # Authored fallback names have no engine ID and cannot claim a sheet.
                from core.managers.current_location import current_location_data
                here = current_location_data(party_tracker, consumer="party panel") if current_area_id else None
                members = list(party_tracker.get('partyMembers') or [])
                members.extend(row.get('name') for row in party_tracker.get('partyNPCs') or [])
                party_keys = {normalize_character_name(name) for name in members if name}
                nearby = []
                for npc in (here or {}).get('npcs') or []:
                    name = npc.get('name') if isinstance(npc, dict) else npc
                    if name and normalize_character_name(name) not in party_keys:
                        nearby.append({"name": name})
            keys = _nearby_sheet_keys(party_tracker, present)
            for person in nearby:
                name = person["name"]
                row = {"name": name, "type": "location_npc"}
                location_npcs.append(row)
                oid = person.get("id")
                if not isinstance(oid, str) or not oid.strip():
                    continue
                row["occupantId"] = oid
                stem = id_stem(person)
                if not stem or keys[normalize_character_name(name)] != 1 or keys[normalize_character_name(stem)] != 1:
                    continue
                try:
                    # #1450: only the occupant ID's own sheet can supply HP.
                    path = path_manager.get_character_path(stem)
                    sheet = safe_read_json(path) if os.path.exists(path) else None
                    if character_sheet_matches_name(sheet, name):
                        sheet = _effective_character_for_ui(sheet)
                        row["currentHp"] = sheet.get("hitPoints", sheet.get("currentHp", 0))
                        row["maxHp"] = sheet.get("maxHitPoints", sheet.get("maxHp", 0))
                except Exception:
                    pass

        # Send both lists to the frontend
        emit('party_data_response', _ui_response(data, {'members': party_members, 'location_npcs': location_npcs}))
        
    except Exception as e:
        error(f"Failed to get party data: {str(e)}", exception=e, category="web_interface")
        emit('party_data_response', _ui_response(data, {
            'members': [],
            'location_npcs': [],
            'error': str(e),
        }))

def _overlay_authoritative_character_state(combatant_data, character_data):
    """Overlay character-file state onto an encounter UI projection."""
    projected = dict(combatant_data or {})
    if not isinstance(character_data, dict):
        return projected
    character_data = _effective_character_for_ui(character_data)

    if character_data.get("hitPoints") is not None:
        projected["currentHp"] = character_data["hitPoints"]
    if character_data.get("maxHitPoints") is not None:
        projected["maxHp"] = character_data["maxHitPoints"]
    return projected


@socketio.on('request_initiative_data')
def handle_initiative_data_request(data=None):
    """Handles requests for the current combat initiative order."""
    try:
        from utils.file_operations import safe_read_json
        
        # Check if combat is active via party_tracker.json
        party_tracker = safe_read_json("party_tracker.json")
        if not party_tracker:
            emit('initiative_data_response', _ui_response(data, {
                'active': False,
                'combatants': [],
                'error': 'Party tracker not found',
            }))
            return

        # Get the active combat encounter ID
        active_encounter_id = party_tracker.get("worldConditions", {}).get("activeCombatEncounter")
        if not active_encounter_id:
            # No combat is active
            emit('initiative_data_response', _ui_response(data, {'active': False, 'combatants': []}))
            return

        # Load the specific encounter file
        encounter_file = f"modules/encounters/encounter_{active_encounter_id}.json"
        encounter_data = safe_read_json(encounter_file)
        if not encounter_data or "creatures" not in encounter_data:
            emit('initiative_data_response', _ui_response(data, {'active': False, 'combatants': []}))
            return

        from core.managers.combat_state import initiative_ui_projection

        # Typed encounters project membership/order/current input ownership from
        # the committed combat ledger. Legacy encounters preserve the existing
        # living-roster/raw-initiative response behavior.
        # Downed party members stay in the bar, marked ``downed`` (#282).
        sorted_combatants = initiative_ui_projection(encounter_data, include_downed_party=True)
        combat_state = encounter_data.get("combatState") or {}
        # Same persisted stop as main._active_combat_recovery, even when
        # the initiative bar is empty. A downed hero alone is not proof.
        defeat = {}
        if (combat_state.get("pipelineMode") == "agentic"
                and combat_state.get("phase") == "recovery_required"
                and combat_state.get("pauseReason") == "party_defeated"):
            defeat["party_defeated"] = True
        recovery_conflict = combat_state.get("recoveryConflict")
        recovery = None
        if (
            isinstance(recovery_conflict, dict)
            and recovery_conflict.get("status") == "pending"
        ):
            recovery = {
                "required": True,
                "message": str(
                    recovery_conflict.get("playerMessage")
                    or combat_recovery_notice()
                ),
                "actions": ["load", "reset"],
            }

        if not any(not c.get("downed") for c in sorted_combatants):
            # Combat is over if no one is alive
            emit('initiative_data_response', _ui_response(data, {'active': False, 'combatants': [], **defeat}))
            return

        # Prepare clean data for frontend with full character data for tooltips
        from utils.module_path_manager import ModulePathManager
        from updates.update_character_info import normalize_character_name, resolve_npc_sheet_id

        party_tracker = safe_read_json("party_tracker.json")
        current_module = party_tracker.get("module", "").replace(" ", "_") if party_tracker else ""
        path_manager = ModulePathManager(current_module) if current_module else None

        combatant_list = []
        for c in sorted_combatants:
            combatant_data = {
                "name": c.get("name"),
                "type": c.get("type"),  # 'player', 'npc', or 'enemy'
                "initiative": c.get("initiative"),
                "currentHp": c.get("currentHitPoints"),
                "maxHp": c.get("maxHitPoints"),
                "monsterType": c.get("monsterType"),  # For enemy type lookup
                "class": c.get("class")  # For NPC class lookup
            }
            for projected_field in ("combatantId", "controller", "isCurrent", "downed"):
                if projected_field in c:
                    combatant_data[projected_field] = c[projected_field]

            # Load full character data for players and NPCs to enable tooltips
            if path_manager and c.get("type") in ['player', 'npc']:
                try:
                    character_name = normalize_character_name(c.get("name", ""))

                    # Try to load character data
                    if c.get("type") == 'npc':
                        # The sheet the encounter recorded for this combatant, else the exact name (#938)
                        matched_name = resolve_npc_sheet_id(character_name, encounter_data, c)
                        if matched_name:
                            char_file = path_manager.get_character_path(matched_name)
                        else:
                            char_file = None
                    else:
                        # Direct path for players
                        char_file = path_manager.get_character_path(character_name)

                    if char_file and os.path.exists(char_file):
                        char_data = safe_read_json(char_file)
                        if char_data:
                            # Player HP is persisted in the character file;
                            # NPC/enemy combat HP remains encounter-owned.
                            if c.get("type") == "player":
                                combatant_data = _overlay_authoritative_character_state(
                                    combatant_data, char_data
                                )
                            # Extract spell data organized by level
                            spells_by_level = {}
                            spellcasting = char_data.get('spellcasting', {})
                            if spellcasting.get('spells'):
                                spells_data = spellcasting['spells']
                                # Handle cantrips
                                if spells_data.get('cantrips') and len(spells_data['cantrips']) > 0:
                                    spells_by_level[0] = spells_data['cantrips']
                                # Handle leveled spells (level1, level2, etc.)
                                for i in range(1, 10):
                                    key = f'level{i}'
                                    if spells_data.get(key) and len(spells_data[key]) > 0:
                                        spells_by_level[i] = spells_data[key]

                            # Extract class features for tooltip
                            class_features = []
                            for feature in char_data.get('classFeatures', []):
                                feature_info = {'name': feature.get('name', '')}
                                if isinstance(feature.get('usage'), dict):
                                    usage = feature['usage']
                                    if usage.get('current') is not None and usage.get('max'):
                                        feature_info['usage'] = f"{usage['current']}/{usage['max']}"
                                class_features.append(feature_info)

                            # Get primary attack from attacksAndSpellcasting
                            primary_attack = {'bonus': 0, 'damage': '1d4'}  # Default unarmed
                            attacks = char_data.get('attacksAndSpellcasting', [])
                            if attacks and isinstance(attacks, list) and len(attacks) > 0:
                                # Use the first attack as primary
                                first_attack = attacks[0]
                                primary_attack = {
                                    'bonus': first_attack.get('attackBonus', 0),
                                    'damage': damage_text(first_attack),
                                    'name': first_attack.get('name', 'Attack')
                                }

                            # Get ammunition data for combat tooltips
                            ammunition_info = []
                            ammunition = char_data.get('ammunition', [])
                            if ammunition:
                                for ammo in ammunition:
                                    if isinstance(ammo, dict):
                                        ammo_name = ammo.get('name', 'Unknown')
                                        ammo_qty = ammo.get('quantity', 0)
                                        ammunition_info.append({'name': ammo_name, 'quantity': ammo_qty})

                            # Add full character data for tooltips
                            combatant_data.update({
                                'level': char_data.get('level', 1),
                                'ac': char_data.get('armorClass', 10),
                                'speed': _effective_character_for_ui(char_data).get('speed', 30),
                                'primaryAttack': primary_attack,
                                'ammunition': ammunition_info,
                                'spellSlots': spellcasting.get('spellSlots', char_data.get('spellSlots', {})),
                                'spells': spells_by_level,
                                'conditions': char_data.get('conditions', []),
                                'classFeatures': class_features,
                                'abilities': char_data.get('abilities', {})
                            })
                except Exception as e:
                    # Log error but continue with minimal data
                    error(f"Error loading character data for {c.get('name', 'unknown')}: {e}", category="web_interface")

            combatant_list.append(combatant_data)

        # Send the data to the browser
        emit('initiative_data_response', _ui_response(data, {
            'active': True,
            'combatants': combatant_list,
            'round': encounter_data.get('combat_round', 1),
            'recovery': recovery,
            **defeat,
        }))

    except Exception as e:
        error(f"Error handling initiative data request: {e}", exception=e, category="web_interface")
        emit('initiative_data_response', _ui_response(data, {
            'active': False,
            'combatants': [],
            'error': str(e),
        }))

# Add this entire function to web_interface.py

@socketio.on('request_plot_data')
def handle_plot_data_request(data=None):
    """Handle requests for the current module's plot data."""
    try:
        # Step 1: Find out which module is currently active by checking the party tracker.
        party_tracker_path = 'party_tracker.json'
        if not os.path.exists(party_tracker_path):
            emit('plot_data_response', _ui_response(data, {'data': None, 'error': 'Party tracker not found'}))
            return

        with open(party_tracker_path, 'r', encoding='utf-8') as f:
            party_tracker = json.load(f)
        
        current_module = party_tracker.get("module", "").replace(" ", "_")
        if not current_module:
            emit('plot_data_response', _ui_response(data, {'data': None, 'error': 'Current module not set in party tracker'}))
            return

        # Step 2: Use the ModulePathManager to get the correct path to the plot file for that module.
        # This makes sure we always load the plot for the adventure the player is actually on.
        from utils.module_path_manager import ModulePathManager
        path_manager = ModulePathManager(current_module)
        
        # Step 2.5: The player's own journal texts, with the statuses of now;
        # the author's texts below only when no journal is written yet.
        from utils.quest_player_formatter import load_current_player_quests

        player_quests_data = load_current_player_quests(current_module)

        if player_quests_data is not None:
            # Use current player-friendly quest descriptions.
            
            # Convert player quest format back to module_plot format for compatibility
            plot_data = {
                "plotPoints": []
            }
            
            for quest_id, quest_data in player_quests_data.get("quests", {}).items():
                plot_point = {
                    "id": quest_data.get("id"),
                    "title": quest_data.get("title"),
                    "description": quest_data.get("playerDescription", quest_data.get("originalDescription", "")),
                    "status": quest_data.get("status"),
                    "sideQuests": []
                }
                
                # Add side quests
                for sq_id, sq_data in quest_data.get("sideQuests", {}).items():
                    plot_point["sideQuests"].append({
                        "id": sq_data.get("id"),
                        "title": sq_data.get("title"),
                        "description": sq_data.get("playerDescription", ""),
                        "status": sq_data.get("status")
                    })
                
                plot_data["plotPoints"].append(plot_point)
            
            debug(f"WEB_INTERFACE: Using player-friendly quests for {current_module}", category="web_interface")
        else:
            # Fallback to original module_plot.json
            plot_file_path = path_manager.get_plot_path()

            if not os.path.exists(plot_file_path):
                emit('plot_data_response', _ui_response(data, {'data': None, 'error': f'Plot file not found for module: {current_module}'}))
                return
                
            # Step 3: Read the plot (statuses from the engine's quest record)
            # and send its data back to the browser.
            from utils import quest_record
            plot_data = quest_record.module_plot(current_module)
            
            debug(f"WEB_INTERFACE: Using original plot data for {current_module} (player quests unavailable or stale)", category="web_interface")
        
        # #2127: the journal says when the module is complete: every main plot point closed, by the
        # engine's record and main.py's rule (quest_record.module_complete); fail forward to not shown.
        # No plot data (None): sent exactly as before, with nothing added.
        if isinstance(plot_data, dict):
            try:
                from utils import quest_record as _quest_record
                _engine_plot = _quest_record.module_plot(current_module)
                plot_data["moduleComplete"] = bool(
                    isinstance(_engine_plot, dict) and "plotPoints" in _engine_plot
                    and _quest_record.module_complete(_engine_plot)[2])
            except Exception:
                plot_data["moduleComplete"] = False
            plot_data["moduleTitle"] = current_module.replace("_", " ")
            # #2577: the Leads note, computed on request and never stored; left out when unavailable.
            inferred = {}
            try:
                from utils.quest_leads import leads as _leads
                lead_lines = _leads(current_module, _engine_plot, by_quest=inferred, displayed=plot_data)
                if lead_lines:
                    plot_data["leads"] = lead_lines
            except Exception:
                debug("WEB_INTERFACE: Leads note unavailable", category="web_interface")
            # #2577: what each part of a quest stands at, by the engine's record; left out where there are none.
            try:
                from utils.quest_parts import journal as _journal_parts
                withheld = {part for _, hidden in inferred.values() for part in hidden}
                entries = _quest_record.entries(plot_data)
                part_rows = _journal_parts(current_module, withheld=withheld)
            except Exception:
                entries = ()
                part_rows = {}
                debug("WEB_INTERFACE: Quest parts unavailable", category="web_interface")
            for key, _, entry in entries:
                if not isinstance(key, str):
                    continue
                try:
                    extra = {"parts": part_rows[key]} if part_rows.get(key) else {}
                    if key in inferred and entry.get("status") == _quest_record.IN_PROGRESS:
                        line, hidden = inferred[key]
                        extra["lead"] = line
                        if hidden:
                            extra["description"] = ""
                            if "parts" in extra:
                                extra["partial"] = True
                    entry.update(extra)
                except Exception:
                    continue  # Bad optional data in one entry leaves its ordinary text alone.
        # The 'emit' function sends the data over the web socket connection to the player's browser.
        emit('plot_data_response', _ui_response(data, {'data': plot_data}))

    except Exception as e:
        # If anything goes wrong, send an error message so we can debug it.
        emit('plot_data_response', _ui_response(data, {'data': None, 'error': str(e)}))

# CORRECTLY PLACED STORAGE HANDLER
@socketio.on('request_storage_data')
def handle_request_storage_data(data=None):
    """Handles a request from the client to view all player storage."""
    debug("WEB_REQUEST: Received request for storage data from client", category="web_interface")
    if not os.path.exists("party_tracker.json"):
        # A fresh start before the first party_tracker.json write: there is
        # no active module and so no storage yet (issue #448). A tracker that
        # exists but cannot be read still reports the error below.
        debug("WEB_REQUEST: No storage yet (no party_tracker.json)", category="web_interface")
        emit('storage_data_response', _ui_response(data, {'data': {'success': True, 'storage': [], 'count': 0}}))
        return
    from utils.module_path_manager import ActiveModuleUnavailable
    try:
        from core.managers.storage_manager import get_storage_manager
        manager = get_storage_manager()
        # Calling view_storage() with no location_id gets ALL storage containers.
        storage_data = manager.view_storage()
        
        if storage_data.get("success"):
            emit('storage_data_response', _ui_response(data, {'data': storage_data}))
        else:
            emit('storage_data_response', _ui_response(data, {'data': {}, 'error': 'Failed to retrieve storage data.'}))
            
    except ActiveModuleUnavailable as e:
        if e.reason not in ('missing', 'no_module'):
            print(f"ERROR handling storage request: {e}")
            emit('storage_data_response', _ui_response(data, {'data': {}, 'error': 'An internal error occurred while fetching storage data.'}))
            return
        # The installer's empty tracker names no module yet: no storage yet (#1689).
        debug("WEB_REQUEST: No storage yet (no active module)", category="web_interface")
        emit('storage_data_response', _ui_response(data, {'data': {'success': True, 'storage': [], 'count': 0}}))
    except Exception as e:
        print(f"ERROR handling storage request: {e}")
        emit('storage_data_response', _ui_response(data, {'data': {}, 'error': 'An internal error occurred while fetching storage data.'}))

def _quit_stop(notify):
    """Raise the Quit stop (D-214): answer waiting Load/Reset followers, stop the
    live turn and the welcome-back work at their next stop point, and wait until
    both are quiescent. notify(event, payload) tells the player what is happening.
    """
    from utils.capture.live_provider_call import (
        answer_lifecycle_followers,
        get_active_welcome_scope,
        get_live_turn_scope,
        reap_episode_captures,
        request_build_stop,
        request_live_turn_supersession,
    )

    # #270 C3: Exit is the web's Quit (D-214). A Load or Reset waiting
    # behind another one is answered now, before this Exit's own waits.
    answer_lifecycle_followers("quit")
    # #2018: a running in-game build stops at its next check.
    request_build_stop("web_exit")
    live_scope = get_live_turn_scope()
    if live_scope is not None:
        operation = request_live_turn_supersession("web_exit")
        notify('system_message', {
            'content': 'Exit accepted. The current turn is stopping safely.',
            'operation_id': operation['operation_id'],
        })
    reap_episode_captures(stop=True)
    if live_scope is not None:
        live_scope.quiescent.wait()
    # #2021 J1b-2: a due announcement is dropped; a running one stops and is
    # discarded by the game thread (no line: the Exit's own line follows).
    try:
        announcement_scope = dm_main.supersede_announcement("web_exit")
    except Exception:
        announcement_scope = None
    if announcement_scope is not None:
        announcement_scope.quiescent.wait(_ANNOUNCEMENT_STOP_SECONDS)
    welcome_scope = get_active_welcome_scope()
    if welcome_scope is not None:
        # #214: player exit must not leave welcome work attached to the
        # exited player - supersede, then wait for the game-thread
        # discard handback (readline pump) to reach quiescence.
        welcome_scope.request_supersession("web_exit")
        notify('system_message', {
            'content': 'Exit accepted. The welcome-back narration is stopping safely.',
        })
        welcome_scope.quiescent.wait()


@socketio.on('user_exit')
def handle_user_exit():
    """Handle intentional user exit - log and clean up"""
    try:
        print("INFO: User has initiated exit from the game")
        _quit_stop(emit)
        emit('exit_acknowledged', {'message': 'Exit acknowledged'})
        # Note: We do NOT shut down the server here
        # Multiple users might be connected, and server shutdown is an admin function
        # The disconnect event will handle any necessary cleanup when the socket closes
    except Exception as e:
        print(f"ERROR handling user exit: {e}")

@socketio.on('get_model_provider')
def handle_get_provider():
    """Return current provider setting for UI sync on page load."""
    try:
        import model_config
        provider = model_config.get_provider()
        emit('provider_changed', {'provider': provider})
    except Exception as e:
        error(f"Error getting provider: {e}", exception=e, category="web_interface")
        # #1422 F3: never report a provider the server is not using.
        emit('error', {'message': 'Could not read the AI provider setting. Reload the page to try again.'})


_provider_selection_lock = threading.Lock()
_companion_voices_selection_lock = threading.Lock()


@socketio.on('get_companion_voices')
def handle_get_companion_voices():
    from model_config import get_companion_voices_enabled
    from utils.provider_gateway import gateway

    if gateway() is not None:
        return
    with _companion_voices_selection_lock:
        emit('companion_voices_changed', {'enabled': get_companion_voices_enabled()})


@socketio.on('set_companion_voices')
def handle_set_companion_voices(data=None):
    from model_config import get_companion_voices_enabled, persist_companion_voices_enabled
    from utils.provider_gateway import gateway

    if gateway() is not None or not isinstance(data, dict):
        return
    enabled = data.get('enabled')
    if not isinstance(enabled, bool):
        return
    with _companion_voices_selection_lock:
        try:
            persist_companion_voices_enabled(enabled)
        except OSError:
            emit('companion_voices_changed', {'enabled': get_companion_voices_enabled()})
            return
        emit('companion_voices_changed', {'enabled': enabled}, broadcast=True)


@socketio.on('set_model_provider')
def handle_set_provider(data):
    """Handle provider selection from web UI settings dropdown.

    #113: during a live turn or the welcome-back scene the change is queued
    like a Save and applied on the game thread at that scope's safe boundary,
    so one turn never runs on two providers.
    """
    from utils.provider_gateway import hosted_settings_refusal
    if hosted_settings_refusal(emit, 'set_model_provider'):
        return
    try:
        import model_config
        provider = data.get('provider', 'legacy')
        # Validate before persistence, but do not switch live model bindings
        # until the durable write succeeds. A rejected save must not silently
        # change the provider used by the running game.
        if provider not in model_config.PROVIDER_MODELS:
            raise ValueError(f"Unknown provider: {provider}. Valid: {list(model_config.PROVIDER_MODELS.keys())}")

        def apply_provider():
            with _provider_selection_lock:
                model_config.persist_provider(provider)
                model_config.set_provider(provider)
                from utils.startup_provider_recovery import notify_configuration_saved
                notify_configuration_saved()
            debug(f"Model provider set to: {provider}", category="web_interface")
            return True, provider

        from utils.capture.live_provider_call import (
            get_active_welcome_scope,
            get_lifecycle_turn_scopes,
        )
        turn_scopes = get_lifecycle_turn_scopes()
        scope = turn_scopes[0] if turn_scopes else get_active_welcome_scope()
        if scope is None:
            # No turn or welcome is running: apply now, as before #113. The
            # startup wizard's configuration wait runs inside a turn scope, so
            # its Settings save is queued there and drained by that wait.
            apply_provider()
            emit('provider_changed', {'provider': provider}, broadcast=True)
            return

        from uuid import uuid4
        from flask import current_app, has_request_context, request
        from utils.capture.live_provider_call import queue_live_save

        # The record completes on the game thread, outside this request:
        # capture the server and the requester now. Imports stay local so the
        # handler runs on its own (the provider handler contract tests).
        server = current_app.extensions['socketio'] if has_request_context() else None
        session_id = (getattr(request, 'sid', None) if has_request_context() else None) or 'unknown-session'

        def notify(event, payload, to_requester):
            if server is None:
                emit(event, payload)
            elif to_requester:
                server.emit(event, payload, to=session_id)
            else:
                server.emit(event, payload)

        def complete_provider(outcome):
            success, message = outcome
            if success:
                notify('provider_changed', {'provider': provider}, False)
            else:
                notify('error', {'message': f"Failed to set provider: {message}"}, True)

        def cancel_provider(operation_id, cause):
            notify('system_message', {
                'content': 'Waiting provider change cancelled by %s.' % cause['kind'],
                'status': 'cancelled', 'operation_id': operation_id,
                'superseding_operation_id': cause['operation_id'],
            }, True)

        # One id per request: queue_live_save drops a pending record with the
        # same id, and choosing A, B, then A again must end on A.
        queued_id = queue_live_save(
            apply_provider, complete_provider,
            "provider:%s:%s" % (session_id, uuid4()),
            scope=scope, cancel=cancel_provider,
        )
        if queued_id is None:
            # The scope sealed before the enqueue: wait for ITS quiescence,
            # then re-dispatch against freshly read scopes, as Save does.
            scope.quiescent.wait()
            return handle_set_provider(data)
        emit('system_message', {
            'content': 'Provider change pending.'
        })

    except ValueError as e:
        error(f"Invalid provider: {e}", category="web_interface")
        emit('error', {'message': str(e)})
    except Exception as e:
        error(f"Error setting provider: {e}", exception=e, category="web_interface")
        emit('error', {'message': f"Failed to set provider: {str(e)}"})


@socketio.on('get_local_endpoint')
def handle_get_local_endpoint():
    """Report the Local/Custom endpoint for UI sync. Never returns the raw key."""
    try:
        import model_config
        ep = model_config.get_local_endpoint()
        emit('local_endpoint_changed', {
            'base_url': ep['base_url'],
            'model': ep['model'],
            'has_key': bool(ep['api_key']) and ep['api_key'] != 'not-needed',
        })
    except Exception as e:
        error(f"Error getting local endpoint: {e}", exception=e, category="web_interface")
        emit('local_endpoint_changed',
             {'base_url': 'http://localhost:1234/v1', 'model': '', 'has_key': False})


@socketio.on('set_local_endpoint')
def handle_set_local_endpoint(data):
    """Persist the Local/Custom endpoint. Applies live (openai_client reads it per call)."""
    from utils.provider_gateway import hosted_settings_refusal
    if hosted_settings_refusal(emit, 'set_local_endpoint'):
        return
    try:
        import model_config
        data = data or {}
        # Blank api_key => keep the existing stored key (UI promises "leave blank
        # to keep" and the field auto-clears after save); a value sets it.
        raw_key = (data.get('api_key') or '').strip()
        model_config.persist_local_endpoint(
            base_url=data.get('base_url', ''),
            api_key=(raw_key if raw_key else None),
            model=data.get('model', ''))
        from utils.startup_provider_recovery import notify_configuration_saved
        notify_configuration_saved('lmstudio')
        debug("Local endpoint updated via web UI", category="web_interface")
        ep = model_config.get_local_endpoint()
        emit('local_endpoint_changed', {
            'base_url': ep['base_url'],
            'model': ep['model'],
            'has_key': bool(ep['api_key']) and ep['api_key'] != 'not-needed',
        }, broadcast=True)
    except Exception as e:
        error(f"Error setting local endpoint: {e}", exception=e, category="web_interface")
        emit('error', {'message': "Failed to save local endpoint"})


@socketio.on('get_openai_key')
def handle_get_openai_key():
    """Report ONLY whether an OpenAI key is configured. Never sends the secret.
    ``keychain`` is False when a saved key lives in user_settings.json (#1399 G3)."""
    try:
        emit('openai_key_status', _openai_key_status())
    except Exception as e:
        error(f"Error getting openai key status: {e}", exception=e, category="web_interface")
        emit('openai_key_status', {'has_key': False, 'keychain': True})


def _openai_key_status():
    """{'has_key', 'keychain'}: booleans only, never the key."""
    import model_config, config as _cfg
    from utils.secret_store import durable_store_available
    live = bool(getattr(_cfg, "OPENAI_API_KEY", "")) and \
        getattr(_cfg, "OPENAI_API_KEY", "") != "your_openai_api_key_here"
    return {'has_key': bool(model_config.has_openai_key() or live),
            'keychain': durable_store_available()}


@socketio.on('set_openai_key')
def handle_set_openai_key(data):
    """Set the OpenAI key from the UI: check it once, update config live AND
    persist. No echo.

    #1399 G1: a non-blank key is first checked with one free models.list
    (utils/openai_key_check). Only a key OpenAI rejects (401) is not saved;
    every other result saves it, so a rate limit, an empty account or an
    unreachable OpenAI never makes the player type the key again. The result
    reaches the browser as a typed slug in 'openai_key_check'; the key, the
    raw exception and the response body are never logged or sent.

    Scope of the live update: writing config.OPENAI_API_KEY reaches every reader
    that reads it at call time: every call of a running game (each provider
    request takes the key anew), utils/openai_client.get_openai_client and the
    per-request toolkit generators. No restart is needed, and the page says so
    while a game runs. The PERSISTED key is applied at startup (see the
    boot-time apply_persisted_openai_key above).
    """
    from utils.provider_gateway import hosted_settings_refusal
    if hosted_settings_refusal(emit, 'set_openai_key'):
        return
    try:
        import model_config, config as _cfg
        from utils.openai_key_check import REJECTED, check_openai_key
        api_key = ((data or {}).get('api_key') or '').strip()
        if not api_key:
            # Blank submit: do NOT wipe an existing key (prevents accidental erase
            # from a double-click after the field auto-clears). No check is made.
            status = _openai_key_status()
            emit('openai_key_status', status)
            emit('openai_key_check', {'result': 'no_new_key', 'has_key': status['has_key']})
            return
        emit('openai_key_check', {'result': 'checking'})
        check = check_openai_key(api_key)
        # Saving wakes the wizard, which can change phase before the acknowledgement.
        retrying_setup = (startup_phase == 'startup_configuration_required'
                          and model_config.get_provider() in ('openai', 'legacy'))
        if check['result'] != REJECTED:
            _cfg.OPENAI_API_KEY = api_key            # live: all config.OPENAI_API_KEY readers
            model_config.persist_openai_key(api_key) # survive restart
            from utils.startup_provider_recovery import notify_configuration_saved
            notify_configuration_saved('legacy')
            notify_configuration_saved('openai')
            from web import scene_images
            if scene_images.reset_availability():  # a new key: try scene images again
                socketio.emit('scene_images_state', scene_images.availability())
            debug("OpenAI API key updated via web UI", category="web_interface")
        emit('openai_key_check', {
            'result': check['result'],
            'wait_seconds': check['wait_seconds'],
            'game_running': check['result'] != REJECTED and not retrying_setup and _game_thread_running(),
        })
        emit('openai_key_status', _openai_key_status(), broadcast=True)
    except Exception:
        # Generic, and no exception text: it could carry key material (#1399).
        error("Error setting openai key", category="web_interface")
        emit('error', {'message': "Failed to set OpenAI API key"})

@socketio.on('get_gemini_key')
def handle_get_gemini_key():
    """Report ONLY whether a Gemini key is configured. Never sends the secret."""
    try:
        import model_config, config as _cfg
        stored = model_config.has_gemini_key()
        live = bool(getattr(_cfg, "GEMINI_API_KEY", "")) and \
            getattr(_cfg, "GEMINI_API_KEY", "") != "your_gemini_api_key_here"
        emit('gemini_key_status', {'has_key': bool(stored or live)})
    except Exception as e:
        error(f"Error getting gemini key status: {e}", exception=e, category="web_interface")
        emit('gemini_key_status', {'has_key': False})

@socketio.on('set_gemini_key')
def handle_set_gemini_key(data):
    """Set the Gemini key from the UI: update config live AND persist. No echo.

    The runtime Gemini client (utils/capture/gemini_caller._get_client) reads
    config.GEMINI_API_KEY lazily on first use and caches the client. So a key set
    in Settings BEFORE the first Gemini call -- the intended flow -- is fully
    covered. If a Gemini client was already created earlier this session, the new
    key applies after the next restart (the persisted key is re-applied at boot).
    Mirrors handle_set_openai_key.
    """
    from utils.provider_gateway import hosted_settings_refusal
    if hosted_settings_refusal(emit, 'set_gemini_key'):
        return
    try:
        import model_config, config as _cfg
        api_key = ((data or {}).get('api_key') or '').strip()
        if not api_key:
            # Blank submit: do NOT wipe an existing key. Report status only.
            live = bool(getattr(_cfg, "GEMINI_API_KEY", "")) and \
                getattr(_cfg, "GEMINI_API_KEY", "") != "your_gemini_api_key_here"
            emit('gemini_key_status', {'has_key': model_config.has_gemini_key() or live})
            return
        _cfg.GEMINI_API_KEY = api_key            # live: config.GEMINI_API_KEY readers
        model_config.persist_gemini_key(api_key) # survive restart
        from utils.startup_provider_recovery import notify_configuration_saved
        notify_configuration_saved('gemini')
        debug("Gemini API key updated via web UI", category="web_interface")
        emit('gemini_key_status', {'has_key': model_config.has_gemini_key()}, broadcast=True)
    except Exception as e:
        error(f"Error setting gemini key: {e}", exception=e, category="web_interface")
        emit('error', {'message': "Failed to set Gemini API key"})  # generic: no key leak

@socketio.on('get_claude_key')
def handle_get_claude_key():
    """#1289: report ONLY whether a Claude key is configured. Never sends the secret."""
    try:
        import model_config, config as _cfg
        stored = model_config.has_claude_key()
        live = bool(getattr(_cfg, "CLAUDE_API_KEY", "")) and \
            getattr(_cfg, "CLAUDE_API_KEY", "") != "your_claude_api_key_here"
        emit('claude_key_status', {'has_key': bool(stored or live)})
    except Exception as e:
        error(f"Error getting claude key status: {e}", exception=e, category="web_interface")
        emit('claude_key_status', {'has_key': False})

@socketio.on('set_claude_key')
def handle_set_claude_key(data):
    """#1289: set the Claude key from the UI: update config live AND persist. No echo.

    The Claude adapter (core/ai/claude_client.py) reads config.CLAUDE_API_KEY on
    every request, so a saved key applies to the next call. Mirrors
    handle_set_gemini_key.
    """
    from utils.provider_gateway import hosted_settings_refusal
    if hosted_settings_refusal(emit, 'set_claude_key'):
        return
    try:
        import model_config, config as _cfg
        api_key = ((data or {}).get('api_key') or '').strip()
        if not api_key:
            # Blank submit: do NOT wipe an existing key. Report status only.
            live = bool(getattr(_cfg, "CLAUDE_API_KEY", "")) and \
                getattr(_cfg, "CLAUDE_API_KEY", "") != "your_claude_api_key_here"
            emit('claude_key_status', {'has_key': model_config.has_claude_key() or live})
            return
        _cfg.CLAUDE_API_KEY = api_key            # live: the Claude adapter reads it per request
        model_config.persist_claude_key(api_key) # survive restart
        from utils.startup_provider_recovery import notify_configuration_saved
        notify_configuration_saved('claude')
        debug("Claude API key updated via web UI", category="web_interface")
        emit('claude_key_status', {'has_key': model_config.has_claude_key()}, broadcast=True)
    except Exception as e:
        error(f"Error setting claude key: {e}", exception=e, category="web_interface")
        emit('error', {'message': "Failed to set Claude API key"})  # generic: no key leak

def _log_endpoint_failure(step, exc):
    # Provider prose may contain credentials. Record structured diagnostics only.
    file_only(f"Endpoint {step}: {type(exc).__name__} status={getattr(exc, 'status_code', None)}",
              warning=True)


@socketio.on('test_local_endpoint')
def handle_test_local_endpoint(data):
    """Isolated liveness probe for the Local/Custom endpoint. Tests POSTED values
    (not saved), cheapest-first (models.list, then a 1-token chat). Emits
    {ok, detail}. Never echoes the key. Does NOT use capture_and_fanout/the 67
    callsite paths.
    """
    from utils.provider_gateway import hosted_settings_refusal
    if hosted_settings_refusal(emit, 'test_local_endpoint'):
        return
    data = data or {}
    base_url = (data.get('base_url') or '').strip()
    api_key = (data.get('api_key') or '').strip() or 'not-needed'
    model = (data.get('model') or '').strip()

    if not base_url:
        emit('local_endpoint_test_result', {'ok': False, 'detail': 'Base URL is required.'})
        return
    try:
        client = OpenAI(base_url=base_url, api_key=api_key, timeout=10.0, max_retries=0)
    except Exception as e:
        _log_endpoint_failure('client', e)
        emit('local_endpoint_test_result', {'ok': False, 'detail': ENDPOINT_FAILURE})
        return
    try:
        result = client.models.list()
        names = [m.id for m in (getattr(result, 'data', None) or [])]
        detail = (f'Connected. {len(names)} model(s) available.' if names
                  else 'Connected. Server responded (no models listed).')
        if model and names and model not in names:
            detail += f' Warning: "{model}" not in the model list.'
        emit('local_endpoint_test_result', {'ok': True, 'detail': detail})
        return
    except Exception as list_err:
        # A chat probe can still succeed when the list operation is unsupported.
        _log_endpoint_failure('models.list', list_err)
    if not model:
        emit('local_endpoint_test_result',
             {'ok': False, 'detail': ENDPOINT_FAILURE})
        return
    try:
        client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": "Reply with OK only."}],
        )
        emit('local_endpoint_test_result',
             {'ok': True, 'detail': f'Connected. Chat completion succeeded with "{model}".'})
    except Exception as chat_err:
        _log_endpoint_failure('chat', chat_err)
        emit('local_endpoint_test_result', {'ok': False, 'detail': ENDPOINT_FAILURE})

@socketio.on('generate_image')
def handle_generate_image(data):
    """A scene image (web/scene_images.py, ported from the hosted version): the
    director model draws the narration with the typed cast and one character
    reference sheet. Every outcome answers at once or within the call's 180 s
    timeout, to every connection (#1396, #1640). Only an account that
    cannot use the image models turns scene images off for this session:
    the pages grey the button (scene_images_state), and the refusal
    shows a popup, except through the hosted gateway, whose key is not the
    player's. Any other failure answers once and leaves the button
    usable. The reason comes from typed fields only; the provider's message
    text is never read, logged or shown."""
    data = data if isinstance(data, dict) else {}
    correlation = {'request_id': data.get('request_id'), 'source_message_id': data.get('source_message_id')}
    prompt = data.get('prompt', '')
    if not isinstance(prompt, str) or not prompt.strip():
        emit('image_generation_error', dict(correlation, message='No prompt provided'))
        return
    from web import scene_images
    if len(prompt) > scene_images.MAX_PROMPT_CHARS:
        emit('image_generation_error', dict(correlation, message=scene_images.PROMPT_TOO_LONG_MESSAGE))
        return
    state = scene_images.availability()
    if not state['available']:
        # Off for this session: answer now, with no provider call.
        emit('image_generation_error', dict(correlation, reason=state['reason'],
                                            message=scene_images.failure_message(state['reason'], scene_images.via_gateway())))
        return
    from utils.file_operations import safe_read_json
    # The adventure as it is now: a switch during the call files nothing under the next one.
    party = safe_read_json('party_tracker.json') or {}
    layout = data.get('layout') if data.get('layout') in scene_images.SIZES else 'desktop'
    try:
        # The OpenAI client (#1399: base_url pinned to the OpenAI API or the hosted gateway)
        from utils.openai_client import openai_api_client
        with openai_api_client(timeout=scene_images.CALL_TIMEOUT, max_retries=0) as client:
            try:
                result = scene_images.generate_scene_image(client, prompt, party, layout=layout)
            except Exception as first_error:
                if scene_images.failure_reason(first_error) != 'refused':
                    raise
                # A content refusal, by the typed code (#855): rewrite (T089) and retry once
                try:
                    from utils.prompt_sanitizer import sanitize_prompt
                    safer = sanitize_prompt(prompt)
                except Exception:
                    safer = None
                if not safer:
                    _emit_late_image_answer('image_generation_error',
                                            dict(correlation, message=scene_images.REFUSED_MESSAGE))
                    return
                result = scene_images.generate_scene_image(client, safer, party, layout=layout)
        from utils.session_spend import record_generation, record_other
        record_other("portrait")  # #1388: the picture is counted, not priced
        if result['usage'] is not None:
            # The director's tokens at the catalog's list price; never the turn's.
            record_generation(scene_images.models()[0], result['usage'], current_turn_only=True)
        _emit_late_image_answer('image_generated', dict(
            correlation, image_url=result['local_url'], local_url=result['local_url'], prompt=prompt))
    except Exception as exc:
        reason = scene_images.failure_reason(exc)
        hosted = scene_images.via_gateway()  # the gateway's key is not the player's account
        message = _play_refusal_text(exc, "Image generation failed") or scene_images.failure_message(reason, hosted)
        warning("SCENE_IMAGE: failed (%s, HTTP %s, reason %s)" % (
            type(exc).__name__, getattr(exc, 'status_code', None), reason), category="web_interface")
        answer = dict(correlation, message=message)
        if reason in scene_images.UNAVAILABLE_REASONS:
            answer['reason'] = reason
            if scene_images.mark_unavailable(reason):
                change = scene_images.availability()
                if scene_images.notifies(reason, hosted):
                    change.update(notify=True, message=message)
                socketio.emit('scene_images_state', change)
        _emit_late_image_answer('image_generation_error', answer)

# REMOVED - Duplicate handler was here (lines 2725-2940)
# The actual working implementation is in the second handle_generate_unified_assets function at line 4157

# The speech service's own limit on one request's input, not a cost cap (#325).
TTS_INPUT_LIMIT = 4096
# #325 H2: the most pieces one request reads (8 x 4096 = 32,768 characters at most, about
# 33 minutes of audio held in memory); a longer text is refused before any speech call.
TTS_MAX_PIECES = 8
# #325-P: a narration over TTS_SHORT_FIRST_FROM characters starts with a piece of at
# most TTS_FIRST_PIECE_LIMIT, so its first sound comes after one short speech call.
TTS_SHORT_FIRST_FROM = 2000
TTS_FIRST_PIECE_LIMIT = 1000
# #325-P1: seconds one piece's speech fetch may take in all: the connect, all the bytes
# and the one counted reissue. Past it the reply is speech_unavailable, not permanent.
TTS_FETCH_DEADLINE = 30.0
_SENTENCE_ENDS = ".!?"
# Layer III bitrates (kbit/s) by bitrate index, and sample rates (Hz) by rate index.
_MP3_BITRATES = {1: (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
                 2: (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)}
_MP3_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def _split_speech_text(text, limit=TTS_INPUT_LIMIT, first_limit=None):
    """#325: ``text`` in order, in pieces of at most ``limit`` characters whose join is
    ``text``. A piece ends after the last sentence end in its window (., ! or ? before
    whitespace, or a line break, with the whitespace after it), else after its last
    whitespace, else at ``limit``. A whitespace-only piece cannot be spoken: it joins the
    piece before when that fits, else it is dropped (it is silent). #325-P:
    ``first_limit``, when given, bounds the first spoken piece in place of ``limit``."""
    size = first_limit or limit
    if len(text) <= size:
        return [text]
    pieces = []
    rest = text
    while rest:
        if len(rest) <= size:
            cut = len(rest)
        else:
            window = rest[:size]
            cut = 0
            for index in range(len(window) - 1, -1, -1):
                char = window[index]
                if char == "\n" or (char in _SENTENCE_ENDS and index + 1 < len(window)
                                     and window[index + 1].isspace()):
                    cut = index + 1
                    break
            if cut:
                while cut < len(window) and window[cut].isspace():
                    cut += 1
            else:
                for index in range(len(window) - 1, -1, -1):
                    if window[index].isspace():
                        cut = index + 1
                        break
            if not cut:
                cut = size
        piece, rest = rest[:cut], rest[cut:]
        if piece.strip():
            pieces.append(piece)
        elif pieces and len(pieces[-1]) + len(piece) <= limit:
            pieces[-1] += piece
        if pieces:
            size = limit
    return pieces


def _speech_plan(text):
    """#325-P: the pieces a client fetches one at a time, in order, each one ordinary
    /api/tts request on its one-piece path. Over TTS_SHORT_FIRST_FROM characters the
    first is at most TTS_FIRST_PIECE_LIMIT, so the first sound comes after one short
    call, even when that costs one more speech request than one /api/tts call with the
    whole text (the owner's choice); where it would make more than TTS_MAX_PIECES
    pieces, the plain split is kept. Silent (whitespace-only) pieces are left out. None
    when /api/tts would refuse the whole text for TTS_MAX_PIECES (#325 H2)."""
    if len(text) > TTS_MAX_PIECES * TTS_INPUT_LIMIT:
        return None
    pieces = [piece for piece in _split_speech_text(text) if piece.strip()]
    if len(pieces) > TTS_MAX_PIECES:
        return None
    if len(text) > TTS_SHORT_FIRST_FROM:
        short_first = [piece for piece in _split_speech_text(text, TTS_INPUT_LIMIT, TTS_FIRST_PIECE_LIMIT) if piece.strip()]
        if len(short_first) <= TTS_MAX_PIECES:
            pieces = short_first
    return pieces


class _UnreadSpeech(Exception):
    """#325 H1: a speech clip the join does not read; the whole clip is refused."""


class _SpeechDeadline(Exception):
    """#325-P1: a piece's speech fetch that did not end within TTS_FETCH_DEADLINE."""


def _read_speech_by(response, deadline):
    """#325-P1: the bytes of a streamed speech response, read whole by ``deadline``
    (time.monotonic()). A break in the body, or the deadline passing while it comes, raises
    the SDK's own error for it, as when the SDK reads the body itself, so the counted
    reissue and the spend count treat it as before."""
    import httpx
    import openai

    parts = []
    try:
        for chunk in response.iter_bytes():
            parts.append(chunk)
            if time.monotonic() > deadline:
                raise openai.APITimeoutError(request=response.http_request)
    except httpx.TimeoutException as exc:
        raise openai.APITimeoutError(request=response.http_request) from exc
    except httpx.RequestError as exc:
        raise openai.APIConnectionError(request=response.http_request) from exc
    return b"".join(parts)


def _mp3_frame_size(header):
    """#325: the byte length of the Layer III frame that starts with these 4 header bytes,
    or None when they are not one this code reads."""
    if len(header) < 4 or header[0] != 0xFF or (header[1] & 0xE0) != 0xE0:
        return None
    version = (header[1] >> 3) & 0x03  # 3: MPEG-1, 2: MPEG-2, 0: MPEG-2.5
    layer = (header[1] >> 1) & 0x03  # 1: Layer III
    bitrate_index = header[2] >> 4
    rate_index = (header[2] >> 2) & 0x03
    if version == 1 or layer != 1 or bitrate_index in (0, 15) or rate_index == 3:
        return None
    bitrate = _MP3_BITRATES[1 if version == 3 else 2][bitrate_index] * 1000
    rate = _MP3_RATES[version][rate_index]
    padding = (header[2] >> 1) & 0x01
    return (144 if version == 3 else 72) * bitrate // rate + padding


def _mp3_without_lead(data, drop_tag):
    """#325: one speech clip's MP3 bytes for the middle of a joined clip. Read from the
    binary headers only: an ID3v2 tag at the start (``drop_tag``) and a first Layer III
    frame that is a Xing/Info header (it describes this clip alone) are left out. #325 H1:
    None unless the bytes after the tag are whole Layer III frames to the last byte, so an
    empty clip, other audio, a trailing tag or a clip cut short is never joined. #325 N5:
    a 128-byte ID3v1 tag that starts where the frames end is left out too. #325 N6: None
    for a clip whose only frame is a Xing/Info header (no audio frame at all)."""
    start = 0
    if len(data) >= 10 and data[:3] == b"ID3" and all(byte < 0x80 for byte in data[6:10]):
        size = (data[6] << 21) | (data[7] << 14) | (data[8] << 7) | data[9]
        start = 10 + size + (10 if data[5] & 0x10 else 0)
        if start > len(data):
            return None
    kept = b"" if drop_tag else data[:start]
    frame = _mp3_frame_size(data[start:start + 4])
    at = start
    end = len(data)
    while at < end:
        if at == end - 128 and data[at:at + 3] == b"TAG":
            end = at  # #325 N5: an ID3v1 tag after the last frame describes this clip alone
            break
        size = _mp3_frame_size(data[at:at + 4])
        if size is None or at + size > end:
            return None
        at += size
    if frame is None:
        return None
    header = data[start:start + 4]
    version = (header[1] >> 3) & 0x03
    mono = (header[3] >> 6) == 3
    side = (17 if mono else 32) if version == 3 else (9 if mono else 17)
    tag_at = start + 4 + (0 if header[1] & 0x01 else 2) + side
    if data[tag_at:tag_at + 4] in (b"Xing", b"Info"):
        if start + frame >= end:
            return None  # #325 N6: nothing to hear once the Info frame is left out
        return kept + data[start + frame:end]
    return kept + data[start:end]


def _joined_speech(clips):
    """#325: speech clips, in order, as one MP3. The first keeps its ID3 tag; no clip keeps
    a Xing/Info header, so a player reads the length of the whole join. #325 H1: a clip the
    join does not read raises _UnreadSpeech as soon as it comes, so given a generator no
    later clip is asked for and no passage is ever left out of a 200."""
    parts = []
    for index, clip in enumerate(clips):
        part = _mp3_without_lead(clip, index > 0)
        if part is None:
            raise _UnreadSpeech("speech clip %d is not MP3 frames the join reads (%d bytes)"
                                % (index + 1, len(clip)))
        parts.append(part)
    return b"".join(parts)


def _speech_refused_for_good(exc):
    """#1786: whether the provider will keep refusing, from the SDK's typed fields: the model is gone
    or the key is refused. Anything else may pass."""
    return (getattr(exc, "status_code", None) in (401, 403, 404)
            or getattr(exc, "code", None) == "model_not_found" or getattr(exc, "param", None) == "model")


@app.route('/api/tts/plan', methods=['POST'])
def plan_tts():
    """#325-P: a narration's pieces, for a client that plays each while it fetches the
    next, so the first sound is the first piece's time. No speech call is made here and
    nothing is counted; every piece is then one ordinary /api/tts request."""
    data = request.get_json(silent=True)
    text = data.get('text', '') if isinstance(data, dict) else ''
    if not text or not isinstance(text, str):
        return jsonify({'error': 'No text provided'}), 400
    pieces = _speech_plan(text)
    if pieces is None:
        # #325 H2: refused as /api/tts refuses the whole text, before any call.
        print(f"ERROR: TTS plan refused: {len(text)} characters need over {TTS_MAX_PIECES} pieces")
        return jsonify({'error': 'Speech is unavailable.', 'code': 'speech_unavailable', 'permanent': False}), 500
    return jsonify({'pieces': pieces})


@app.route('/api/tts', methods=['POST'])
def generate_tts():
    """Generate text-to-speech audio using OpenAI TTS API"""
    try:
        data = request.get_json()
        text = data.get('text', '')
        voice = data.get('voice', None)  # Get voice from request, or use default
        model = data.get('model', None)  # Get model from request (tts-1 or tts-1-hd)
        
        if not text:
            return jsonify({'error': 'No text provided'}), 400
        
        import config
        from model_config import TTS_MODEL, TTS_VOICE, TTS_SPEED
        
        # Use provided voice or fall back to config default
        # Valid voices: alloy, echo, fable, onyx, nova, shimmer
        valid_voices = ['alloy', 'echo', 'fable', 'onyx', 'nova', 'shimmer']
        if voice and voice in valid_voices:
            selected_voice = voice
        else:
            selected_voice = TTS_VOICE
        
        # Use provided model or fall back to config default
        valid_models = ['tts-1', 'tts-1-hd']
        if model and model in valid_models:
            selected_model = model
        else:
            selected_model = TTS_MODEL
        
        # Initialize the OpenAI client (#1399: base_url pinned to the OpenAI API)
        from utils.openai_client import call_with_counted_reissue, openai_api_client
        client = openai_api_client()
        
        from utils.session_spend import record_other

        def speak(piece):
            # #325-P1: one deadline for the whole fetch of this piece: the connect, all
            # the bytes and the one counted reissue. It runs on a worker, so this reply
            # is never later than the deadline; past it the reply is speech_unavailable,
            # not permanent, and a press asks again. No call starts after the deadline.
            deadline = time.monotonic() + TTS_FETCH_DEADLINE

            def attempt():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise _SpeechDeadline("no speech call starts after the deadline")
                with client.audio.speech.with_streaming_response.create(
                    model=selected_model,
                    voice=selected_voice,
                    input=piece,
                    speed=TTS_SPEED,
                    timeout=remaining,
                ) as response:
                    return _read_speech_by(response, deadline)

            fetched = {}
            done = threading.Event()

            def fetch():
                try:
                    # Generate speech (#1994: one counted reissue, only on a short wait;
                    # a longer one returns speech_unavailable so the button can retry)
                    fetched['clip'] = call_with_counted_reissue(attempt, "speech", max_delay=5.0)
                    record_other("voice")  # #1388: billed per character, counted, not priced
                except Exception as exc:
                    fetched['error'] = exc
                finally:
                    done.set()

            threading.Thread(target=fetch, name="speech-fetch", daemon=True).start()
            if not done.wait(max(0.0, deadline - time.monotonic())):
                raise _SpeechDeadline("speech piece not fetched within %.0f s" % TTS_FETCH_DEADLINE)
            if 'clip' not in fetched:
                raise fetched.get('error') or RuntimeError("the speech fetch ended without a clip")
            return fetched['clip']

        # #325: text over the service's limit is read in pieces, every piece
        # fetched before the first byte, so a failed piece fails the whole clip.
        if len(text) > TTS_MAX_PIECES * TTS_INPUT_LIMIT:
            raise ValueError("Text over %d characters" % (TTS_MAX_PIECES * TTS_INPUT_LIMIT))
        pieces = _split_speech_text(text, TTS_INPUT_LIMIT)
        if not pieces:
            # Only whitespace, past the limit: nothing to speak, no call.
            raise ValueError("No speakable text")
        if len(pieces) > TTS_MAX_PIECES:
            # #325 H2: refused whole, before any call, never read in part.
            raise ValueError("Text needs %d pieces, over %d" % (len(pieces), TTS_MAX_PIECES))
        if len(pieces) > 1:
            # #325 H1: one piece at a time, each checked as it comes (a generator).
            clips = (speak(piece) for piece in pieces)
            return Response(
                _joined_speech(clips),
                mimetype='audio/mpeg',
                headers={
                    'Content-Type': 'audio/mpeg',
                    'Cache-Control': 'no-cache'
                }
            )
        # #325-P1: the clip, read whole within the deadline
        return Response(
            speak(pieces[0]),
            mimetype='audio/mpeg',
            headers={
                'Content-Type': 'audio/mpeg',
                'Cache-Control': 'no-cache'
            }
        )
        
    except Exception as e:
        error_msg = _play_refusal_text(e, "TTS generation failed") or f"TTS generation failed: {str(e)}"
        print(f"ERROR: {error_msg}")
        # #1786: the provider's words stay in this log; the player gets the DM's notice.
        return jsonify({'error': 'Speech is unavailable.', 'code': 'speech_unavailable',
                        'permanent': _speech_refused_for_good(e)}), 500

""" BEGIN COMMENTED OUT DUPLICATE CODE
                                bestiary_data = safe_read_json(bestiary_path) or {}
                                
                                # Ensure 'monsters' key exists (consistent with existing bestiary structure)
                                if 'monsters' not in bestiary_data:
                                    bestiary_data['monsters'] = {}
                                
                                # Save under the 'monsters' key to match how we read it
                                bestiary_data['monsters'][asset['id']] = {
                                    'name': asset['name'],
                                    'description': description
                                }
                                safe_write_json(bestiary_path, bestiary_data)
                                
                                completed += 1
                                percent = int((completed / total_assets) * 30)  # 30% for descriptions
                                emit('unified_generation_progress', {
                                    'percent': percent,
                                    'message': f"Generated description for {asset['name']}",
                                    'asset_id': asset['id'],
                                    'status': 'Description Generated'
                                })
                                
                                # Rate limiting
                                time.sleep(2)
                            except Exception as e:
                                error(f"TOOLKIT: Failed to generate description for {asset['name']}: {e}")
                    
                    # Generate NPC descriptions
                    if npcs_needing_descriptions:
                        context = extract_module_context_for_npcs(module_name)
                        
                        # Load NPC compendium
                        npc_compendium_path = 'data/bestiary/npc_compendium.json'
                        npc_compendium = safe_read_json(npc_compendium_path) or {}
                        
                        # Ensure proper structure
                        if 'npcs' not in npc_compendium:
                            npc_compendium['npcs'] = {}
                        
                        for i, asset in enumerate(npcs_needing_descriptions):
                            try:
                                info(f"TOOLKIT: Generating description for NPC: {asset['name']}")
                                # Use existing NPC description generation logic
                                prompt = f"Generate a 150-200 word visual description for {asset['name']} suitable for AI image generation."
                                # This would call the actual AI API
                                description = "Generated description placeholder"  # Replace with actual API call
                                
                                # Save to NPC compendium
                                npc_compendium['npcs'][asset['id']] = {
                                    'name': asset['name'],
                                    'description': description,
                                    'module': module_name,
                                    'generated_at': datetime.now().isoformat()
                                }
                                
                                completed += 1
                                percent = int((completed / total_assets) * 30)
                                emit('unified_generation_progress', {
                                    'percent': percent,
                                    'message': f"Generated description for {asset['name']}",
                                    'asset_id': asset['id'],
                                    'status': 'Description Generated'
                                })
                                
                                time.sleep(2)
                            except Exception as e:
                                error(f"TOOLKIT: Failed to generate NPC description for {asset['name']}: {e}")
                        
                        # Update metadata and save compendium
                        npc_compendium['total_npcs'] = len(npc_compendium.get('npcs', {}))
                        npc_compendium['last_updated'] = datetime.now().isoformat()
                        safe_write_json(npc_compendium_path, npc_compendium)
                
                # Phase 2: Generate images
                if generate_images:
                    emit('unified_generation_progress', {
                        'percent': 30,
                        'message': 'Phase 2: Generating images...'
                    })
                    
                    # Create directories for raw images
                    raw_images_dir = os.path.join('raw_images', 'modules', module_name)
                    os.makedirs(os.path.join(raw_images_dir, 'monsters'), exist_ok=True)
                    os.makedirs(os.path.join(raw_images_dir, 'npcs'), exist_ok=True)
                    
                    assets_needing_images = [a for a in assets if not a['has_image'] or overwrite]
                    
                    for i, asset in enumerate(assets_needing_images):
                        try:
                            if asset['type'] == 'monster':
                                info(f"TOOLKIT: Generating image for monster: {asset['name']}")
                                # generator = MonsterImageGenerator(style)  # This class doesn't exist
                                
                                # Get description from bestiary
                                bestiary_data = safe_read_json('data/bestiary/monster_compendium.json') or {}
                                description = bestiary_data.get(asset['id'], {}).get('description', '')
                                
                                if description:
                                    # Generate image (this would call DALL-E)
                                    # For now, placeholder
                                    image_path = f"raw_images/modules/{module_name}/monsters/{asset['id']}.jpg"
                                    thumb_path = f"modules/{module_name}/media/monsters/{asset['id']}_thumb.jpg"
                                    
                                    # Copy to module media folder
                                    module_media_dir = os.path.join('modules', module_name, 'media', 'monsters')
                                    os.makedirs(module_media_dir, exist_ok=True)
                                    
                                    # In real implementation, this would:
                                    # 1. Generate image with DALL-E
                                    # 2. Save raw to raw_images
                                    # 3. Create compressed version
                                    # 4. Create thumbnail
                                    # 5. Copy to module media folder
                                    
                                    completed += 1
                                    percent = 30 + int((completed / total_assets) * 70)
                                    emit('unified_generation_progress', {
                                        'percent': percent,
                                        'message': f"Generated image for {asset['name']}",
                                        'asset_id': asset['id'],
                                        'status': 'Image Generated'
                                    })
                                    
                                    time.sleep(3)  # Rate limiting for image generation
                            
                            elif asset['type'] == 'npc':
                                info(f"TOOLKIT: Generating portrait for NPC: {asset['name']}")
                                # generator = NPCImageGenerator(style)  # This is also a placeholder
                                
                                # Get description from NPC compendium first
                                description = ''
                                npc_compendium_path = 'data/bestiary/npc_compendium.json'
                                if os.path.exists(npc_compendium_path):
                                    npc_compendium = safe_read_json(npc_compendium_path) or {}
                                    npcs_dict = npc_compendium.get('npcs', {})
                                    if asset['id'] in npcs_dict:
                                        description = npcs_dict[asset['id']].get('description', '')
                                
                                # Fall back to temp file if not in compendium
                                if not description:
                                    desc_file = f'temp/npc_descriptions_{module_name}.json'
                                    descriptions = safe_read_json(desc_file) or {}
                                    desc_data = descriptions.get(asset['id'], {})
                                    if isinstance(desc_data, dict):
                                        description = desc_data.get('description', '')
                                    else:
                                        description = desc_data
                                
                                if description:
                                    # Generate portrait
                                    image_path = f"raw_images/modules/{module_name}/npcs/{asset['id']}.png"
                                    thumb_path = f"modules/{module_name}/media/npcs/{asset['id']}_thumb.jpg"
                                    
                                    # Copy to module media folder
                                    module_media_dir = os.path.join('modules', module_name, 'media', 'npcs')
                                    os.makedirs(module_media_dir, exist_ok=True)
                                    
                                    completed += 1
                                    percent = 30 + int((completed / total_assets) * 70)
                                    emit('unified_generation_progress', {
                                        'percent': percent,
                                        'message': f"Generated portrait for {asset['name']}",
                                        'asset_id': asset['id'],
                                        'status': 'Portrait Generated'
                                    })
                                    
                                    time.sleep(3)
                                    
                        except Exception as e:
                            error(f"TOOLKIT: Failed to generate image for {asset['name']}: {e}")
                            emit('unified_generation_progress', {
                                'percent': percent,
                                'message': f"Failed: {asset['name']} - {str(e)}",
                                'asset_id': asset['id'],
                                'status': 'Failed'
                            })
                
                # Complete
                emit('unified_generation_complete', {
                    'message': f'Successfully processed {completed} assets'
                })
                info(f"TOOLKIT: Unified generation complete for module {module_name}")
                
            except Exception as e:
                error(f"TOOLKIT: Unified generation failed: {e}")
                emit('unified_generation_error', {'error': str(e)})
        
        # Start generation in background thread
        thread = threading.Thread(target=generate_assets)
        thread.daemon = True
        thread.start()
        
END COMMENTED OUT DUPLICATE CODE """

def extract_module_context_for_monsters(module_name):
    """Extract context for monster description generation"""
    try:
        from utils.file_operations import safe_read_json
        import os
        
        context_parts = []
        
        # Read module plot
        plot_file = os.path.join('modules', module_name, 'module_plot.json')
        if os.path.exists(plot_file):
            plot_data = safe_read_json(plot_file)
            if plot_data:
                context_parts.append(f"Module: {module_name}")
                context_parts.append(f"Setting: {plot_data.get('setting', 'Fantasy world')}")
                context_parts.append(f"Theme: {plot_data.get('theme', 'Adventure')}")
        
        return "\n".join(context_parts)
        
    except Exception as e:
        error(f"Failed to extract monster context: {e}")
        return f"Module: {module_name}"

GAME_LOOP_STOP_LINE = (
    "Forgive me, I've lost my place in the story. Press Start Game and we'll pick up "
    "where we left off. If I stumble again, Load will take us back to your last save."
)


def _announce_game_loop_end(loop_thread):
    """Tell the browser the game loop has ended, once its thread really has, so
    a snapshot reads game_running false and Start comes back (#1808). A Load or
    Reset that stopped it, a pause, or a newer game already say what happens next."""
    global _game_input_permission
    loop_thread.join()
    with _ui_operation_lock:
        if game_thread is not loop_thread or _restore_pauses_gameplay(_ui_operations['restore']):
            return
        ended = _input_permission_projection()
        _game_input_permission = ended
    socketio.emit('game_loop_ended', {'input_permission': ended})


def _queue_game_loop_stop_line():
    """The game loop has ended on an error: one stop line, cached so a reload
    still shows it (#1392). A paused web (a Load or Reset in progress) does not
    cache, and a sink that fails is not trusted: either way the line is shown
    live only, as before."""
    payload = {
        'type': 'narration',
        'channel': 'main',
        'content': GAME_LOOP_STOP_LINE,
        'message_id': f"msg-{uuid4().hex}",
        'timestamp': datetime.now().isoformat(),
    }
    try:
        delivered = _queue_safe_player_output(payload) is True
    except Exception:
        delivered = False
    if not delivered:
        game_output_queue.put(payload)


def run_game_loop():
    """Run the main game loop with enhanced error handling"""
    try:
        # Start the output sender thread
        output_thread = threading.Thread(target=send_output_to_clients, daemon=True)
        output_thread.start()
        
        # Run the main game
        from updates.save_game_manager import RestoreRequest
        if isinstance(sys.stdin, WebInput):
            sys.stdin.park_input = _park_web_input
        handoff = dm_main.main_game_loop()
        if isinstance(handoff, dm_main.WebRecoveryPause):
            _pause_web_gameplay(handoff.message)
        if isinstance(handoff, RestoreRequest):
            from utils.capture.live_provider_call import (
                model_restore_owner_id,
                release_lifecycle_owner,
            )

            # #270: main_game_loop claimed the owner record for the model's
            # Load; a fault before its terminal lets followers run again.
            owned = model_restore_owner_id()
            try:
                previous_clean = _web_restore_state().get('can_resume') is not False
                _finish_web_restore(
                    handoff.manager,
                    _apply_web_restore(handoff.manager, handoff.save_folder, previous_clean),
                    owned,
                )
            finally:
                release_lifecycle_owner(owned)
    except (BrokenPipeError, OSError) as e:
        # Handle broken pipe errors specifically
        try:
            print(f"Stream error detected: {e}")
        except Exception:
            pass  # If even this fails, continue silently
        
        try:
            # Attempt to reset streams
            sys.stdout = WebOutputCapture(debug_output_queue, original_stdout)
            sys.stderr = WebOutputCapture(debug_output_queue, original_stderr, is_error=True)
            sys.stdin = WebInput(user_input_queue)
            try:
                print("Stream recovery attempted")
            except Exception:
                pass
        except Exception:
            try:
                print("Stream recovery failed")
            except Exception:
                pass
        
        # The loop has ended: one stop line, cached for a reload (#1392).
        try:
            _queue_game_loop_stop_line()
        except Exception:
            pass
    except Exception as e:
        # Handle other errors with more detail
        import traceback
        internal_error = f"Game error: {str(e)}"
        try:
            print(f"Game loop error: {internal_error}")
            print(f"Traceback: {traceback.format_exc()}")
        except Exception:
            pass
        
        try:
            _queue_game_loop_stop_line()
        except Exception:
            pass
    finally:
        try:
            # #214 r9 section 3: teardown supersedes + reaps a pending
            # background welcome (discard, never apply) before scope abort.
            dm_main.shutdown_welcome_lifecycle("engine_stop")
        except Exception:
            pass
        try:
            # #2021 J1b-2: a due announcement is dropped, a running one reaped.
            dm_main.shutdown_build_due("engine_stop")
        except Exception:
            pass
        try:
            from utils.capture.live_provider_call import abort_live_turn_scope

            abort_live_turn_scope()
        except Exception:
            pass
        # Restore original streams safely
        try:
            sys.stdout = original_stdout
            sys.stderr = original_stderr
            sys.stdin = original_stdin
        except Exception:
            # If restoration fails, try to at least restore stdout
            try:
                sys.stdout = original_stdout
            except Exception:
                pass
        try:
            # Publish this worker's final status before another Start can admit a new worker.
            if not _web_gameplay_paused():
                from core.managers.status_manager import status_ready

                status_ready()
        finally:
            threading.Thread(target=_announce_game_loop_end, args=(threading.current_thread(),), daemon=True).start()

def send_output_to_clients():
    """Send queued output to all connected clients"""
    global module_progress_queue
    from datetime import datetime
    timestamp = datetime.now().strftime("%H:%M:%S")
    print(f"DEBUG: [Web Interface] [{timestamp}] send_output_to_clients thread started")
    last_token_update = time.time()
    from utils.provider_gateway import browser_debug_allowed
    
    while True:
        try:
            # Send game output
            _emit_pending_game_output(socketio.emit)
            
            # Send debug output
            while not debug_output_queue.empty():
                try:
                    msg = debug_output_queue.get()
                    if browser_debug_allowed():  # #2070: a hosted world sends none
                        socketio.emit('debug_output', msg)
                except Exception:
                    # If queue operation or emit fails, just continue
                    break
            
            # Send module progress updates
            if not module_progress_queue.empty():
                from datetime import datetime
                timestamp = datetime.now().strftime("%H:%M:%S")
                print(f"DEBUG: [Web Interface] [{timestamp}] Module progress queue has items, processing...")
            while not module_progress_queue.empty():
                try:
                    from datetime import datetime
                    timestamp = datetime.now().strftime("%H:%M:%S")
                    progress_data = module_progress_queue.get()
                    print(f"DEBUG: [Web Interface] [{timestamp}] Got progress data from queue: Stage {progress_data.get('stage')}")
                    progress_data = _remember_module_progress(progress_data)
                    socketio.emit('module_creation_progress', progress_data)
                    print(f"DEBUG: [Web Interface] [{timestamp}] Emitted module_creation_progress - Stage {progress_data.get('stage')}/{progress_data.get('total_stages')}")
                except Exception as e:
                    from datetime import datetime
                    timestamp = datetime.now().strftime("%H:%M:%S")
                    print(f"DEBUG: [Web Interface] [{timestamp}] Failed to emit module progress: {e}")
                    import traceback
                    traceback.print_exc()
                    # If queue operation or emit fails, just continue
                    break
            
            # Try to send token updates every 2 seconds (completely isolated)
            current_time = time.time()
            # #2070: a hosted world sends no token_update (no zeros either).
            if current_time - last_token_update > 2 and browser_debug_allowed():
                last_token_update = current_time  # Update time FIRST to prevent retry loops
                try:
                    # Try to import and get stats
                    from utils.openai_usage_tracker import get_usage_stats
                    stats = get_usage_stats()
                    # Send to UI silently
                    update = {
                        'tpm': stats.get('tpm', 0),
                        'rpm': stats.get('rpm', 0),
                        'total_tokens': stats.get('total_tokens', 0),
                    }
                    spend = _session_spend_snapshot()
                    if spend is not None:  # #2042: a hosted world sends none
                        update['spend'] = spend
                    socketio.emit('token_update', update)
                except:
                    # If anything fails, just send zeros (but don't spam)
                    try:
                        socketio.emit('token_update', {
                            'tpm': 0,
                            'rpm': 0,
                            'total_tokens': 0
                        })
                    except:
                        pass  # Even sending zeros failed, just skip
                        
        except Exception:
            # If any other error occurs, just continue
            pass
        
        time.sleep(0.1)  # Small delay to prevent CPU spinning

def send_output_to_clients_original():
    """Send queued output to all connected clients"""
    last_token_update = time.time()
    from utils.provider_gateway import browser_debug_allowed
    
    while True:
        try:
            # Send game output
            while not game_output_queue.empty():
                try:
                    msg = game_output_queue.get()
                    socketio.emit('game_output', msg)
                except Exception:
                    # If queue operation or emit fails, just continue
                    break
            
            # Send debug output
            while not debug_output_queue.empty():
                try:
                    msg = debug_output_queue.get()
                    if browser_debug_allowed():  # #2070
                        socketio.emit('debug_output', msg)
                except Exception:
                    # If queue operation or emit fails, just continue
                    break
            
            # Send token updates every 2 seconds
            current_time = time.time()
            if current_time - last_token_update > 2 and browser_debug_allowed():  # #2070
                try:
                    from utils.token_tracker import get_tracker
                    tracker = get_tracker()
                    stats = tracker.get_stats()
                    socketio.emit('token_update', {
                        'tpm': stats['tpm'],
                        'rpm': stats['rpm'],
                        'total_tokens': stats['total_tokens']
                    })
                except (ImportError, AttributeError, Exception):
                    # If token tracking fails for any reason, send zeros to UI
                    # Don't let token errors block the main output processing
                    try:
                        socketio.emit('token_update', {
                            'tpm': 0,
                            'rpm': 0,
                            'total_tokens': 0
                        })
                    except Exception:
                        # If even sending zeros fails, just skip token updates
                        pass
                finally:
                    # Always update the timestamp to prevent infinite retries
                    last_token_update = current_time
        except Exception:
            # If any other error occurs, just continue
            pass
        
        time.sleep(0.1)  # Small delay to prevent CPU spinning

def _web_start_path():
    """One process-local boot choice drives both browser and console URLs."""
    if app.config['TOOLKIT_ONLY']:
        return '/toolkit'
    return '/' if app.config['PLAYER_UI'] == 'legacy' else '/play/'


def open_browser():
    """Open the web browser after a short delay"""
    time.sleep(1.5)  # Wait for server to start
    try:
        import config
        port = getattr(config, 'WEB_PORT', 8357)
    except ImportError:
        port = 8357
    if _served_port is not None:
        port = _served_port
    start_path = _web_start_path()
    webbrowser.open(f'http://localhost:{port}{start_path}')


# ============================================================================
# NPC MANAGEMENT API ENDPOINTS
# ============================================================================

@app.route('/api/toolkit/modules/<module_name>/npcs')
def get_module_npcs(module_name):
    """
    Scans a module for NPCs and checks for portraits in the pack's npcs/ folder
    and optionally in the live game folder.
    """
    if not TOOLKIT_AVAILABLE:
        return jsonify([]), 503
    
    pack_name = request.args.get('pack')
    from web.media_paths import refused_name  # #1998
    refused = refused_name(module_name=module_name, pack_name=pack_name)
    if refused:
        return jsonify(refused), 400
    include_local = request.args.get('include_local', 'false').lower() == 'true'

    if not pack_name:
        return jsonify({'error': 'A target pack must be specified.'}), 400
        
    try:
        import os
        from utils.file_operations import safe_read_json
        
        npcs_found = {}
        
        # Always scan a module to get the list of required NPCs
        areas_dir = os.path.join('modules', module_name, 'areas')
        if os.path.exists(areas_dir):
            for filename in os.listdir(areas_dir):
                if filename.endswith('_BU.json'):
                    area_path = os.path.join(areas_dir, filename)
                    area_data = safe_read_json(area_path)
                    if area_data and 'locations' in area_data:
                        for location in area_data.get('locations', []):
                            if 'npcs' in location and location['npcs']:
                                for npc in location['npcs']:
                                    if isinstance(npc, dict) and 'name' in npc:
                                        npc_name = npc['name']
                                        npc_id = npc_name.lower().replace(' ', '_').replace("'", "").replace("-", "_")
                                        if npc_id not in npcs_found:
                                            npcs_found[npc_id] = {'name': npc_name, 'id': npc_id}
                                    elif isinstance(npc, str):
                                        npc_name = npc
                                        npc_id = npc_name.lower().replace(' ', '_').replace("'", "").replace("-", "_")
                                        if npc_id not in npcs_found:
                                            npcs_found[npc_id] = {'name': npc_name, 'id': npc_id}

        # Check portrait existence based on findings
        npc_list = []
        pack_npcs_dir = os.path.join('graphic_packs', pack_name, 'npcs')
        local_npcs_dir = os.path.join('web', 'static', 'media', 'npcs')  # Correct NPC location
        
        for npc_id, npc_info in npcs_found.items():
            result = {
                'name': npc_info['name'],
                'id': npc_id,
                'has_portrait': False,
                'is_local': False,
                'pack_name': pack_name,
            }

            # Check 1: In the pack's 'npcs' folder
            if os.path.exists(pack_npcs_dir):
                for ext in ['.png', '.jpg', '_thumb.png', '_thumb.jpg']:
                    if os.path.exists(os.path.join(pack_npcs_dir, f'{npc_id}{ext}')):
                        result['has_portrait'] = True
                        break

            # Check 2: In the live 'web/static/media/npcs' folder (if requested)
            if include_local:
                # Check for any NPC asset in the game folder
                if os.path.exists(local_npcs_dir):
                    for ext in ['.png', '.jpg', '_thumb.png', '_thumb.jpg', '_video.mp4']:
                        if os.path.exists(os.path.join(local_npcs_dir, f'{npc_id}{ext}')):
                            result['is_local'] = True
                            break

            npc_list.append(result)
        
        npc_list.sort(key=lambda x: x['name'])
        
        info(f"TOOLKIT: Found {len(npc_list)} NPCs for module '{module_name}' (Include Local: {include_local})")
        return jsonify(npc_list)
        
    except Exception as e:
        error(f"TOOLKIT: Failed to get NPCs for module {module_name}: {e}")
        return jsonify({'error': str(e)}), 500

def _run_npc_description_job(
    module_name,
    npcs,
    provider_snapshot,
    *,
    job_id=None,
    target_room=None,
    compendium_path,
    descriptions_file,
    request_delay=2,
):
    """Run T095 with per-item isolation and one terminal event on every path."""
    if not job_id:
        job_id = f"npc-description-{uuid4().hex}"
    total = len(npcs)
    completed = 0
    failures = []
    job_error = None

    try:
        if not _provider_credentials_available(provider_snapshot):
            raise RuntimeError(
                f"{provider_snapshot} provider credentials are not configured"
            )

        import config
        if provider_snapshot in ("openai", "claude"):
            mini_cfg = config.MINI_UTIL_GPT54MINI_NONE
        elif provider_snapshot == "gemini":
            mini_cfg = config.MINI_UTIL_GEMINI_FLASH_LOW
        elif provider_snapshot == "lmstudio":
            mini_cfg = config.MINI_UTIL_LMSTUDIO
        elif provider_snapshot == "legacy":
            mini_cfg = config.MINI_UTIL_LEGACY
        else:
            raise ValueError(f"Unsupported model provider: {provider_snapshot}")
        module_context = extract_module_context_for_npcs(module_name)

        for index, npc_data in enumerate(npcs):
            npc_name = "Unknown NPC"
            try:
                if not isinstance(npc_data, dict):
                    raise ValueError("NPC request item must be an object")
                npc_name = npc_data.get("name")
                npc_id = npc_data.get("id")
                if not isinstance(npc_name, str) or not npc_name.strip():
                    raise ValueError("NPC request item has no usable name")
                if not isinstance(npc_id, str) or not npc_id.strip():
                    raise ValueError("NPC request item has no usable ID")

                prompt = f"""Generate a rich, descriptive prompt for an AI image generator to create a fantasy character portrait.

NPC Name: {npc_name}
Module Context: {module_context}

The output should be a single paragraph that is itself a high-quality image prompt. It must include:
1.  **Physical Appearance:** Race, build, key features.
2.  **Clothing & Gear:** Detailed description of their armor, clothes, and weapons (sheathed or at rest).
3.  **Background/Setting:** A description of the environment (e.g., 'standing in a sun-dappled ancient forest', 'leaning against a table in a rustic tavern', 'in a dimly lit dungeon corridor').
4.  **Atmosphere & Lighting:** Keywords for the mood (e.g., 'cinematic lighting', 'magical aura', 'dust motes in the air', 'soft morning light').

The character must appear friendly, capable, and trustworthy, like a potential party ally. Do NOT use words like 'photorealistic', 'photo', 'cosplay', '3D render'. Focus on descriptive language for a digital painting.
Use only standard ASCII characters in the prompt -- no smart quotes, no em-dashes, no Unicode symbols.

Return only the image prompt as prose, without JSON, headings, or commentary.
"""

                response = capture_and_fanout(
                    "T095",
                    api_client.create_completion,
                    _request_provider=provider_snapshot,
                    messages=[
                        {
                            "role": "system",
                            "content": "You are an expert AI prompt engineer specializing in fantasy character art. Your task is to write image generation prompts, not narrative descriptions. The prompts you write will be used to create digital paintings.",
                        },
                        {"role": "user", "content": prompt},
                    ],
                    model=mini_cfg["model"],
                    temperature=0.8,
                    response_format=None,
                    **{k: v for k, v in mini_cfg.items() if k != "model"},
                )

                if USAGE_TRACKING_AVAILABLE:
                    try:
                        from utils.openai_usage_tracker import get_global_tracker
                        tracker = get_global_tracker()
                        tracker.track(
                            response,
                            context={
                                'endpoint': 'web_validation',
                                'purpose': 'validate_web_response',
                                'interface': 'web',
                            },
                        )
                    except Exception:
                        pass

                description = validate_generated_prose(
                    sanitize_text(response.choices[0].message.content),
                )
                generated_at = datetime.now().isoformat()
                entry = {
                    'name': npc_name.strip(),
                    'description': description,
                    'module': module_name,
                    'generated_at': generated_at,
                }
                legacy_entry = {
                    'name': npc_name.strip(),
                    'description': description,
                    'generated_at': generated_at,
                }
                merge_npc_description_pair(
                    compendium_path,
                    descriptions_file,
                    {npc_id: entry},
                    {npc_id: legacy_entry},
                )

                completed += 1
                info(
                    f"TOOLKIT: Generated description for {npc_name} "
                    f"({index + 1}/{total})"
                )
                _emit_job_event(
                    'npc_description_progress',
                    {
                        'current': index + 1,
                        'total': total,
                        'npc_name': npc_name,
                        'status': 'success',
                    },
                    job_id=job_id,
                    target_room=target_room,
                )
            except Exception as exc:
                failure = {'npc_name': npc_name, 'error': str(exc)}
                failures.append(failure)
                error(f"TOOLKIT: Failed to generate description for {npc_name}: {exc}")
                _emit_job_event(
                    'npc_description_progress',
                    {
                        'current': index + 1,
                        'total': total,
                        'npc_name': npc_name,
                        'status': 'error',
                        'error': str(exc),
                    },
                    job_id=job_id,
                    target_room=target_room,
                )

            if request_delay and index < total - 1:
                time.sleep(request_delay)

        info(f"TOOLKIT: Completed description generation for module {module_name}")
    except Exception as exc:
        job_error = str(exc)
        error(f"TOOLKIT: Description generation failed: {exc}")
    finally:
        success = job_error is None and not failures and completed == total
        terminal_payload = {
            'job_id': job_id,
            'success': success,
            'status': 'complete' if success else 'failed',
            'module_name': module_name,
            'provider': provider_snapshot,
            'completed': completed,
            'failed': total - completed,
            'total': total,
        }
        if job_error is not None:
            terminal_payload['error'] = job_error
        elif failures:
            terminal_payload['errors'] = failures
        _emit_job_event(
            'npc_description_complete',
            terminal_payload,
            job_id=job_id,
            target_room=target_room,
        )

    return terminal_payload


@app.route('/api/toolkit/npcs/fetch-descriptions', methods=['POST'])
def fetch_npc_descriptions():
    """Start a background T095 NPC description generation job."""
    if not TOOLKIT_AVAILABLE:
        return jsonify({'success': False, 'error': 'Toolkit not available'}), 503

    data = request.json or {}
    module_name = data.get('module_name')
    npcs = data.get('npcs', [])
    from web.media_paths import refused_name  # #1998
    refused = refused_name(module_name=module_name, npc_id=npcs, dict_items=('npc_id',))
    if refused:
        return jsonify(refused), 400
    if not module_name or not isinstance(npcs, list) or not npcs:
        return jsonify({'success': False, 'error': 'Missing module name or NPC list'}), 400

    from model_config import get_provider
    provider_snapshot = get_provider()
    job_id, target_room = _job_identity(data, 'npc-description')
    npc_snapshot = [dict(item) if isinstance(item, dict) else item for item in npcs]
    descriptions_file = f'temp/npc_descriptions_{module_name}.json'
    thread = threading.Thread(
        target=_run_npc_description_job,
        kwargs={
            'module_name': module_name,
            'npcs': npc_snapshot,
            'provider_snapshot': provider_snapshot,
            'job_id': job_id,
            'target_room': target_room,
            'compendium_path': NPC_COMPENDIUM_PATH,
            'descriptions_file': descriptions_file,
        },
        daemon=True,
    )
    thread.start()

    info(f"TOOLKIT: Started description generation for {len(npcs)} NPCs in {module_name}")
    return jsonify({
        'success': True,
        'job_id': job_id,
        'message': 'Description generation started.',
    })

def extract_module_context_for_npcs(module_name):
    """
    Extracts the FULL context from a module, including the entire plot file
    and all area files, to ensure maximum accuracy for NPC descriptions.
    """
    try:
        from utils.file_operations import safe_read_json
        import os
        import json
        
        context_parts = []
        
        # Header for the entire context block
        context_parts.append(f"--- START OF CONTEXT FOR MODULE: {module_name} ---")

        # 1. Read and append the entire module plot (statuses from the engine's quest record)
        plot_file = os.path.join('modules', module_name, 'module_plot.json')
        if os.path.exists(plot_file):
            from utils import quest_record
            plot_data = quest_record.module_plot(module_name)
            if plot_data:
                context_parts.append("\n--- MODULE PLOT FILE: module_plot.json ---")
                context_parts.append(json.dumps(plot_data, indent=2))
        
        # 2. Read and append EVERY area file (_BU.json version)
        areas_dir = os.path.join('modules', module_name, 'areas')
        if os.path.exists(areas_dir):
            area_files = sorted([f for f in os.listdir(areas_dir) if f.endswith('_BU.json')])
            for filename in area_files:
                area_path = os.path.join(areas_dir, filename)
                area_data = safe_read_json(area_path)
                if area_data:
                    context_parts.append(f"\n--- AREA FILE: {filename} ---")
                    context_parts.append(json.dumps(area_data, indent=2))
        
        context_parts.append(f"\n--- END OF CONTEXT FOR MODULE: {module_name} ---")
        
        # Join all parts into a single, massive string
        full_context = "\n".join(context_parts)
        info(f"TOOLKIT: Compiled full module context for '{module_name}', total length: {len(full_context)} characters.")
        return full_context

    except Exception as e:
        error(f"Failed to extract full module context: {e}")
        return f"Error building context for adventure module: {module_name}"

@app.route('/api/toolkit/npcs/description', methods=['GET', 'POST'])
def handle_npc_description():
    """
    Gets or sets a single NPC's description from the temporary JSON file.
    """
    if not TOOLKIT_AVAILABLE:
        return jsonify({'success': False, 'error': 'Toolkit not available'}), 503

    if request.method == 'GET':
        module_name = request.args.get('module')
        npc_id = request.args.get('npc_id')
        from web.media_paths import refused_name  # #1998
        refused = refused_name(module_name=module_name, npc_id=npc_id)
        if refused:
            return jsonify(refused), 400
        
        if not module_name or not npc_id:
            return jsonify({'error': 'Missing module or NPC ID'}), 400
        
        try:
            from utils.file_operations import safe_read_json
            
            # Check NPC compendium first
            npc_compendium_path = 'data/bestiary/npc_compendium.json'
            if os.path.exists(npc_compendium_path):
                npc_compendium = safe_read_json(npc_compendium_path) or {}
                npcs_dict = npc_compendium.get('npcs', {})
                if npc_id in npcs_dict:
                    return jsonify({'description': npcs_dict[npc_id].get('description', '')})
            
            # Fall back to temp file
            descriptions_file = f'temp/npc_descriptions_{module_name}.json'
            descriptions = safe_read_json(descriptions_file) or {}
            
            if npc_id in descriptions:
                desc_data = descriptions[npc_id]
                if isinstance(desc_data, dict):
                    return jsonify({'description': desc_data.get('description', '')})
                else:
                    return jsonify({'description': desc_data})
            
            return jsonify({'description': ''})
                
        except Exception as e:
            error(f"TOOLKIT: Failed to load NPC description: {e}")
            return jsonify({'error': str(e)}), 500
    
    if request.method == 'POST':
        data = request.json
        module_name = data.get('module_name')
        npc_id = data.get('npc_id')
        from web.media_paths import refused_name  # #1998
        refused = refused_name(module_name=module_name, npc_id=npc_id)
        if refused:
            return jsonify(refused), 400
        npc_name = data.get('npc_name')
        description = data.get('description')
        
        if not all([module_name, npc_id, description]):
            return jsonify({'success': False, 'error': 'Missing required fields'}), 400
        
        try:
            from utils.encoding_utils import sanitize_text
            
            sanitized_description = sanitize_text(description)
            clean_name = npc_name or npc_id.replace('_', ' ').title()
            updated_at = datetime.now().isoformat()
            primary_entry = {
                'name': clean_name,
                'description': sanitized_description,
                'module': module_name,
                'updated_at': updated_at,
            }
            descriptions_file = f'temp/npc_descriptions_{module_name}.json'
            legacy_entry = {
                'name': clean_name,
                'description': sanitized_description,
                'updated_at': updated_at,
            }
            merge_npc_description_pair(
                NPC_COMPENDIUM_PATH,
                descriptions_file,
                {npc_id: primary_entry},
                {npc_id: legacy_entry},
            )
            
            info(f"TOOLKIT: Description for NPC '{clean_name}' (ID: {npc_id}) was updated")
            return jsonify({'success': True})
            
        except Exception as e:
            error(f"TOOLKIT: Failed to save NPC description: {e}")
            return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/toolkit/npcs/generate-portraits', methods=['POST'])
def generate_npc_portraits():
    """Generate portrait images for selected NPCs using NPCGenerator"""
    if not TOOLKIT_AVAILABLE:
        return jsonify({'success': False, 'error': 'Toolkit not available'}), 503
    
    data = request.json
    module_name = data.get('module_name')
    pack_name = data.get('pack_name')
    model = data.get('model', 'dall-e-3')
    style = data.get('style', 'photorealistic')
    style_prompt = data.get('style_prompt', '')
    npcs = data.get('npcs', [])
    from web.media_paths import refused_name  # #1998
    refused = refused_name(module_name=module_name, pack_name=pack_name, npc_id=npcs, dict_items=('npc_id',))
    if refused:
        return jsonify(refused), 400
    
    if not all([module_name, pack_name, npcs]):
        return jsonify({'success': False, 'error': 'Missing required fields'}), 400
    
    # Start background thread for portrait generation
    def generate_portraits():
        try:
            from core.toolkit.npc_generator import NPCGenerator
            from utils.file_operations import safe_read_json
            import asyncio
            
            # Get API key
            try:
                from config import OPENAI_API_KEY
            except ImportError:
                OPENAI_API_KEY = None
                error("TOOLKIT: OpenAI API key not found")
                return
            
            if not OPENAI_API_KEY:
                error("TOOLKIT: OpenAI API key not configured")
                return
                
            # Initialize NPC generator
            generator = NPCGenerator(api_key=OPENAI_API_KEY)
            
            # Load descriptions from NPC compendium first
            npc_compendium_path = 'data/bestiary/npc_compendium.json'
            npc_compendium = safe_read_json(npc_compendium_path) or {}
            npcs_dict = npc_compendium.get('npcs', {})
            
            # Also load temp file for backward compatibility
            descriptions_file = f'temp/npc_descriptions_{module_name}.json'
            temp_descriptions = safe_read_json(descriptions_file) or {}
            
            # Prepare NPC data with descriptions
            npcs_with_descriptions = []
            for npc_data in npcs:
                npc_id = npc_data['id']
                npc_name = npc_data['name']
                
                # Get description from compendium first, then temp file
                description = ''
                if npc_id in npcs_dict:
                    description = npcs_dict[npc_id].get('description', '')
                
                if not description and npc_id in temp_descriptions:
                    npc_desc_data = temp_descriptions[npc_id]
                    if isinstance(npc_desc_data, dict):
                        description = npc_desc_data.get('description', '')
                    else:
                        description = npc_desc_data
                
                if not description:
                    description = f'A fantasy NPC named {npc_name}'
                
                npcs_with_descriptions.append({
                    'id': npc_id,
                    'name': npc_name,
                    'description': description
                })
            
            # Create progress callback
            def progress_callback(progress_data):
                socketio.emit('npc_portrait_progress', progress_data)
            
            # Run the async batch generation
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            
            result = loop.run_until_complete(
                generator.batch_generate_portraits(
                    npcs=npcs_with_descriptions,
                    pack_name=pack_name,
                    style=style,
                    model=model,
                    progress_callback=progress_callback
                )
            )
            
            # Update pack manifest to include NPC count
            update_pack_manifest_with_npcs(pack_name)
            
            # Log results
            info(f"TOOLKIT: Completed portrait generation - {len(result['successful'])} successful, {len(result['failed'])} failed")
            
            # Emit completion with detailed results
            socketio.emit('npc_generation_complete', {
                'module_name': module_name,
                'pack_name': pack_name,
                'successful': result.get('successful', []),
                'failed': result.get('failed', []),
                'total': len(result.get('successful', [])) + len(result.get('failed', []))
            })
            
        except Exception as e:
            error(f"TOOLKIT: Portrait generation failed: {e}")
    
    # Start background thread
    thread = threading.Thread(target=generate_portraits)
    thread.daemon = True
    thread.start()
    
    info(f"TOOLKIT: Started portrait generation for {len(npcs)} NPCs")
    return jsonify({'success': True, 'message': 'Portrait generation started.'})

def update_pack_manifest_with_npcs(pack_name):
    """Update pack manifest to include NPC information"""
    try:
        from utils.file_operations import safe_read_json, safe_write_json
        import os
        
        manifest_path = os.path.join('graphic_packs', pack_name, 'manifest.json')
        manifest = safe_read_json(manifest_path) or {}
        
        # Count NPCs
        npcs_dir = os.path.join('graphic_packs', pack_name, 'npcs')
        npc_count = 0
        npc_list = []
        
        if os.path.exists(npcs_dir):
            for filename in os.listdir(npcs_dir):
                if filename.endswith('.png') and not filename.endswith('_thumb.png'):
                    npc_id = filename[:-4]  # Remove .png
                    npc_list.append(npc_id)
                    npc_count += 1
        
        # Update manifest
        manifest['total_npcs'] = npc_count
        manifest['npcs_included'] = sorted(npc_list)
        manifest['last_modified'] = datetime.now().strftime("%Y-%m-%d")
        
        safe_write_json(manifest_path, manifest)
        info(f"TOOLKIT: Updated manifest for pack '{pack_name}' with {npc_count} NPCs")
        
    except Exception as e:
        error(f"TOOLKIT: Failed to update pack manifest: {e}")

def create_live_assets_backup_pack():
    """
    Creates a backup pack from the current live game assets.
    This preserves ALL assets currently in use, regardless of their source.
    """
    try:
        import os
        import shutil
        from datetime import datetime
        import json
        
        # Generate backup pack name with timestamp
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_name = f"live_backup_{timestamp}"
        backup_dir = os.path.join('graphic_packs', backup_name)
        
        # Create the backup pack directory
        os.makedirs(backup_dir, exist_ok=True)
        
        # Define source and destination paths
        live_monsters_dir = os.path.join('web', 'static', 'media', 'monsters')
        live_npcs_dir = os.path.join('web', 'static', 'media', 'npcs')
        backup_monsters_dir = os.path.join(backup_dir, 'monsters')
        backup_npcs_dir = os.path.join(backup_dir, 'npcs')
        
        copied_monsters = 0
        copied_npcs = 0
        
        # Copy monster assets if they exist
        if os.path.exists(live_monsters_dir) and os.listdir(live_monsters_dir):
            os.makedirs(backup_monsters_dir, exist_ok=True)
            for filename in os.listdir(live_monsters_dir):
                src_path = os.path.join(live_monsters_dir, filename)
                dest_path = os.path.join(backup_monsters_dir, filename)
                if os.path.isfile(src_path):
                    shutil.copy2(src_path, dest_path)
                    copied_monsters += 1
        
        # Copy NPC assets if they exist
        if os.path.exists(live_npcs_dir) and os.listdir(live_npcs_dir):
            os.makedirs(backup_npcs_dir, exist_ok=True)
            for filename in os.listdir(live_npcs_dir):
                src_path = os.path.join(live_npcs_dir, filename)
                dest_path = os.path.join(backup_npcs_dir, filename)
                if os.path.isfile(src_path):
                    shutil.copy2(src_path, dest_path)
                    copied_npcs += 1
        
        # Create manifest for the backup pack
        manifest = {
            "name": backup_name,
            "display_name": f"Live Assets Backup ({datetime.now().strftime('%Y-%m-%d %H:%M')})",
            "description": f"Automatic backup of all live game assets. Contains {copied_monsters} monster files and {copied_npcs} NPC files.",
            "is_backup": True,
            "backup_type": "live_assets",
            "backup_date": datetime.now().isoformat(),
            "monster_count": copied_monsters,
            "npc_count": copied_npcs,
            "created_by": "System"
        }
        
        manifest_path = os.path.join(backup_dir, 'manifest.json')
        with open(manifest_path, 'w') as f:
            json.dump(manifest, f, indent=2)
        
        info(f"TOOLKIT: Created live assets backup pack '{backup_name}' with {copied_monsters} monsters and {copied_npcs} NPCs")
        
        return {
            "success": True,
            "backup_name": backup_name,
            "monsters": copied_monsters,
            "npcs": copied_npcs
        }
        
    except Exception as e:
        error(f"TOOLKIT: Failed to create live assets backup: {e}")
        return {
            "success": False,
            "error": str(e)
        }

def copy_pack_monsters_to_game(pack_name):
    """
    Replaces live monster assets with assets from the specified pack.
    Note: Backup should be done at pack level before calling this.
    """
    try:
        import os
        import shutil

        # Define source and destination paths
        source_dir = os.path.join('graphic_packs', pack_name, 'monsters')
        live_dir = os.path.join('web', 'static', 'media', 'monsters')

        if not os.path.exists(source_dir):
            info(f"TOOLKIT: Pack '{pack_name}' has no 'monsters' folder. Skipping monster asset copy.")
            return

        # Clear existing live directory
        if os.path.exists(live_dir):
            shutil.rmtree(live_dir)
        
        # Create fresh live directory
        os.makedirs(live_dir, exist_ok=True)

        # 3. Copy all files from the pack's monster folder to the live folder
        copied_count = 0
        for filename in os.listdir(source_dir):
            src_path = os.path.join(source_dir, filename)
            dest_path = os.path.join(live_dir, filename)
            if os.path.isfile(src_path):
                shutil.copy2(src_path, dest_path)
                copied_count += 1
        
        info(f"TOOLKIT: Copied {copied_count} monster files from pack '{pack_name}' to live game folder.")

    except Exception as e:
        error(f"TOOLKIT: Failed to copy monster assets to game folder: {e}")

def copy_pack_npcs_to_game(pack_name):
    """
    Replaces live NPC assets with assets from the specified pack.
    Note: Backup should be done at pack level before calling this.
    """
    try:
        import os
        import shutil
        
        pack_npcs_dir = os.path.join('graphic_packs', pack_name, 'npcs')
        game_npcs_dir = os.path.join('web', 'static', 'media', 'npcs')
        
        if not os.path.exists(pack_npcs_dir):
            info(f"TOOLKIT: Pack '{pack_name}' has no NPCs folder")
            return
        
        # Clear existing live directory
        if os.path.exists(game_npcs_dir):
            shutil.rmtree(game_npcs_dir)
        
        # Create fresh live directory
        os.makedirs(game_npcs_dir, exist_ok=True)
        
        # Copy all NPC files to game folder
        copied_count = 0
        for filename in os.listdir(pack_npcs_dir):
            src_path = os.path.join(pack_npcs_dir, filename)
            dest_path = os.path.join(game_npcs_dir, filename)
            
            # Convert PNG thumbnails to JPG for game use
            if filename.endswith('_thumb.png'):
                from PIL import Image
                img = Image.open(src_path)
                if img.mode == 'RGBA':
                    # Convert RGBA to RGB for JPG
                    rgb_img = Image.new('RGB', img.size, (255, 255, 255))
                    rgb_img.paste(img, mask=img.split()[3] if len(img.split()) > 3 else None)
                    img = rgb_img
                jpg_filename = filename[:-4] + '.jpg'  # Replace .png with .jpg
                jpg_path = os.path.join(game_npcs_dir, jpg_filename)
                img.save(jpg_path, 'JPEG', quality=85)
                info(f"TOOLKIT: Converted {filename} to {jpg_filename}")
            else:
                # Copy other files as-is
                shutil.copy2(src_path, dest_path)
                copied_count += 1
        
        info(f"TOOLKIT: Copied {copied_count} NPC files from pack '{pack_name}' to game folder")
        
    except Exception as e:
        error(f"TOOLKIT: Failed to copy NPCs to game folder: {e}")

@app.route('/api/toolkit/packs/<pack_name>/npcs/<npc_id>/thumbnail')
def get_npc_thumbnail(pack_name, npc_id):
    """Serve NPC thumbnail image from a specific graphic pack."""
    from web.media_paths import refused_name  # #1998
    refused = refused_name(pack_name=pack_name, npc_id=npc_id)
    if refused:
        return jsonify(refused), 400
    if not TOOLKIT_AVAILABLE:
        return '', 404
    
    try:
        from flask import send_from_directory
        import os
        
        npcs_dir = os.path.abspath(os.path.join('graphic_packs', pack_name, 'npcs'))
        
        # Try to find a thumbnail first (png or jpg)
        for ext in ['.png', '.jpg']:
            thumb_filename = f'{npc_id}_thumb{ext}'
            thumb_path = os.path.join(npcs_dir, thumb_filename)
            if os.path.exists(thumb_path):
                info(f"TOOLKIT: Serving NPC thumbnail {thumb_filename} from {pack_name}")
                return send_from_directory(npcs_dir, thumb_filename)
        
        # If no thumbnail, try to find the full portrait
        for ext in ['.png', '.jpg']:
            portrait_filename = f'{npc_id}{ext}'
            portrait_path = os.path.join(npcs_dir, portrait_filename)
            if os.path.exists(portrait_path):
                info(f"TOOLKIT: Serving NPC portrait {portrait_filename} from {pack_name}")
                return send_from_directory(npcs_dir, portrait_filename)
        
        # If nothing is found, return a 404
        warning(f"TOOLKIT: No image found for NPC {npc_id} in {pack_name}")
        return '', 404
        
    except Exception as e:
        error(f"TOOLKIT: Failed to serve NPC thumbnail for {npc_id} in {pack_name}: {e}")
        return '', 500

@app.route('/api/toolkit/packs/<pack_name>/npcs/<npc_id>/image')
def get_npc_image(pack_name, npc_id):
    """Serve full NPC image from a specific graphic pack."""
    from web.media_paths import refused_name  # #1998
    refused = refused_name(pack_name=pack_name, npc_id=npc_id)
    if refused:
        return jsonify(refused), 400
    if not TOOLKIT_AVAILABLE:
        return '', 404
    
    try:
        from flask import send_from_directory
        import os
        
        npcs_dir = os.path.abspath(os.path.join('graphic_packs', pack_name, 'npcs'))
        
        # Try to find the full image (png or jpg)
        for ext in ['.png', '.jpg']:
            image_filename = f'{npc_id}{ext}'
            image_path = os.path.join(npcs_dir, image_filename)
            if os.path.exists(image_path):
                info(f"TOOLKIT: Serving NPC image {image_filename} from {pack_name}")
                return send_from_directory(npcs_dir, image_filename)
        
        warning(f"TOOLKIT: No full image found for NPC {npc_id} in {pack_name}")
        return '', 404
        
    except Exception as e:
        error(f"TOOLKIT: Failed to serve NPC image for {npc_id} in {pack_name}: {e}")
        return '', 500

@app.route('/api/toolkit/packs/<pack_name>/npcs/<npc_id>/video')
def get_npc_video(pack_name, npc_id):
    """Serve NPC video from a specific graphic pack."""
    from web.media_paths import refused_name  # #1998
    refused = refused_name(pack_name=pack_name, npc_id=npc_id)
    if refused:
        return jsonify(refused), 400
    if not TOOLKIT_AVAILABLE:
        return '', 404
    
    try:
        from flask import send_from_directory
        import os
        
        npcs_dir = os.path.abspath(os.path.join('graphic_packs', pack_name, 'npcs'))
        
        # Try to find video files with different naming patterns
        video_patterns = [
            f'{npc_id}_video.mp4',
            f'{npc_id}_video_low.mp4',
            f'{npc_id}.mp4'
        ]
        
        for video_filename in video_patterns:
            video_path = os.path.join(npcs_dir, video_filename)
            if os.path.exists(video_path):
                info(f"TOOLKIT: Serving NPC video {video_filename} from {pack_name}")
                return send_from_directory(npcs_dir, video_filename)
        
        warning(f"TOOLKIT: No video found for NPC {npc_id} in {pack_name}")
        return '', 404
        
    except Exception as e:
        error(f"TOOLKIT: Failed to serve NPC video for {npc_id} in {pack_name}: {e}")
        return '', 500

@app.route('/api/toolkit/npcs/export-to-pack', methods=['POST'])
def export_npcs_to_pack():
    """Copies selected NPC portraits from the live game folder to a specified pack."""
    if not TOOLKIT_AVAILABLE:
        return jsonify({'success': False, 'error': 'Toolkit not available'}), 503
        
    try:
        import os
        import shutil
        
        data = request.json
        pack_name = data.get('pack_name')
        npc_ids = data.get('npc_ids', [])
        from web.media_paths import refused_name  # #1998
        refused = refused_name(pack_name=pack_name, npc_id=npc_ids)
        if refused:
            return jsonify(refused), 400

        if not pack_name or not npc_ids:
            return jsonify({'success': False, 'error': 'Missing pack name or NPC IDs.'}), 400

        source_dir = os.path.join('web', 'static', 'media', 'npcs')  # Correct NPC location
        dest_dir = os.path.join('graphic_packs', pack_name, 'npcs')
        os.makedirs(dest_dir, exist_ok=True)

        exported_count = 0
        skipped_count = 0

        for npc_id in npc_ids:
            exported = False
            # Try to export any NPC asset found (image, thumbnail, or video)
            for ext in ['.png', '.jpg', '_thumb.png', '_thumb.jpg', '_video.mp4']:
                source_file = os.path.join(source_dir, f"{npc_id}{ext}")
                if os.path.exists(source_file):
                    dest_file = os.path.join(dest_dir, f"{npc_id}{ext}")
                    shutil.copy2(source_file, dest_file)
                    if not exported:  # Count once per NPC, not per file
                        exported_count += 1
                        exported = True
                    info(f"TOOLKIT: Exported NPC asset '{npc_id}{ext}' to pack '{pack_name}'")
            
            if not exported:
                skipped_count += 1
                warning(f"TOOLKIT: Could not find any assets for '{npc_id}' in local game files to export.")

        # After exporting, update the destination pack's manifest
        update_pack_manifest_with_npcs(pack_name)

        info(f"TOOLKIT: Export complete - {exported_count} portraits exported, {skipped_count} skipped")
        return jsonify({
            'success': True,
            'message': f"Exported {exported_count} NPC portraits to '{pack_name}'.",
            'exported_count': exported_count,
            'skipped_count': skipped_count
        })

    except Exception as e:
        error(f"TOOLKIT: Failed to export NPCs to pack: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


# ============================================================================
# REACT PLAYER FRONTEND (P4 standalone) - serves web/frontend/dist at /play
# ============================================================================

@app.route('/play')
@app.route('/play/')
@app.route('/play/<path:filename>')
def serve_react_play(filename='index.html'):
    """Serve the built React player app (web/frontend/dist).

    The app is built with Vite base '/play/', so its hashed assets resolve to
    /play/assets/... and are served by this same route. Unknown paths fall
    back to index.html for navigation, never for a missing static asset.
    The launcher prepares the build; unavailable bundles return a setup hint.
    """
    from flask import send_from_directory
    from werkzeug.utils import safe_join
    from run_web import _react_bundle_is_usable
    import os
    dist_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'frontend', 'dist')
    requested_path = safe_join(dist_dir, filename)
    if requested_path is None:
        abort(404)
    if not os.path.isfile(requested_path):
        if filename != 'index.html' and (filename.startswith('assets/') or os.path.splitext(filename)[1]):
            return ('React asset not found. Retry setup with python run_web.py --prepare-frontend.', 404)
        filename = 'index.html'
    if filename == 'index.html' and not _react_bundle_is_usable(dist_dir):
        return ("React frontend is unavailable or incomplete. Run 'python run_web.py --prepare-frontend'. "
                "Or stop the server and explicitly run 'python run_web.py --ui legacy'.", 503)
    response = send_from_directory(dist_dir, filename)
    if filename == 'index.html':
        version_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'VERSION')
        try:
            with open(version_path, 'r', encoding='utf-8') as version_file:
                version = version_file.read().strip()
        except OSError:
            version = '0.3.2'
        # send_from_directory streams files in direct-passthrough mode.  The
        # index is tiny; materialize it so the server can inject the local
        # version before returning the React shell.
        response.direct_passthrough = False
        response.set_data(response.get_data(as_text=True).replace('__NEQ_VERSION__', version))
    return response


# ============================================================================
# MODULE BUILDER SOCKET HANDLERS
# ============================================================================

# In-memory state for the build process to handle cancellation
build_process_thread = None
cancel_build_flag = threading.Event()

@socketio.on('request_module_list')
def handle_request_module_list():
    """Scans for modules using the ModuleStitcher and returns a detailed list."""
    try:
        # This function provides all the necessary details: level, areas, locations, etc.
        from core.generators.module_stitcher import list_available_modules
        
        detailed_modules = list_available_modules()
        info(f"MODULE_BUILDER: Found {len(detailed_modules)} modules to display.")
        
        # The frontend is already set up to handle this detailed data structure.
        emit('module_list_response', detailed_modules)
        
    except Exception as e:
        error(f"Error fetching detailed module list: {e}")
        emit('module_list_response', [])  # Send an empty list on error

def simulate_build_process(params):
    """Run the toolkit build through the hidden managed lifecycle."""
    global cancel_build_flag
    cancel_build_flag.clear()

    try:
        from core.ai.module_creation_contract import normalize_user_module_name
        from core.generators.module_builder import (
            ModuleCreationCancelledError,
            ModuleCreationFailedError,
            ai_driven_module_creation,
        )

        module_name = params.get('module_name', 'New_Module')
        narrative = params.get('narrative', 'A classic fantasy adventure')
        num_areas = params.get('num_areas', 5)
        locations_per_area = params.get('locations_per_area', 3)
        per_area_locations = params.get('per_area_locations')
        # Accept apostrophes, hyphens and the like rather than rejecting the
        # build outright (issue #131).
        module_name = normalize_user_module_name(module_name) or 'New_Module'

        def progress_callback(payload):
            if cancel_build_flag.is_set():
                raise ModuleCreationCancelledError("Module generation cancelled")
            socketio.emit('module_progress', dict(payload))
            return True

        def engine_stop():
            # #1253 MI-5: a cancelled build also ends a wait on a slow rules engine.
            if cancel_build_flag.is_set():
                raise ModuleCreationCancelledError("Module generation cancelled")

        from core.nql import apply as nql_apply
        nql_apply.engine_stop_check.set(engine_stop)

        creation_params = {
            'narrative': narrative,
            'module_name': module_name,
            'num_areas': num_areas,
            'locations_per_area': locations_per_area,
        }
        if per_area_locations is not None:
            creation_params['per_area_locations'] = per_area_locations
        creator_details = {}
        success, created_name = ai_driven_module_creation(
            creation_params,
            progress_callback=progress_callback,
            policy="toolkit",
            result_details=creator_details,
        )
        if not success or not created_name:
            raise RuntimeError("Module generation failed")
        from web.map_art import generate_module_art
        art_message = generate_module_art(created_name, params.get('map_art'),
                                          cancel_build_flag.is_set, progress_callback)
        socketio.emit(
            'module_complete',
            {
                'module_name': created_name,
                **creator_details,
                'message': f'Module "{created_name}" successfully generated.' + art_message,
            },
        )
    except ModuleCreationCancelledError:
        info("Module build cancelled by operator.")
        socketio.emit(
            'module_error',
            {'error': 'Module generation cancelled.', 'cancelled': True},
        )
    except Exception as e:
        file_only(f"Module build failed: {type(e).__name__}", warning=True)
        socketio.emit('module_error', {'error': str(e)})


@socketio.on('set_build_art')
def handle_build_art(data):
    from utils.provider_gateway import hosted_settings_refusal
    if hosted_settings_refusal(emit, 'set_build_art'):
        return
    from web.map_art import choose_art
    with _ui_operation_lock:
        updated = choose_art(_ui_operations.get('module'), data)
        if updated is None:
            return
        _ui_operations['module'] = updated
    socketio.emit('module_creation_progress', updated)


@socketio.on('start_build')
def handle_start_build(data):
    """Starts the module build process in a background thread."""
    from utils.provider_gateway import hosted_settings_refusal
    if hosted_settings_refusal(emit, 'start_build'):
        return
    global build_process_thread
    if build_process_thread and build_process_thread.is_alive():
        emit('module_error', {'error': 'A build is already in progress.'})
        return

    info(f"Starting build for module: {data.get('module_name')}")
    emit('build_started', {'message': 'Build process initiated...'})
    
    build_process_thread = threading.Thread(target=simulate_build_process, args=(data,))
    build_process_thread.start()

@socketio.on('cancel_build')
def handle_cancel_build():
    """Sets a flag to cancel the ongoing build process."""
    from utils.provider_gateway import hosted_settings_refusal
    if hosted_settings_refusal(emit, 'cancel_build'):
        return
    global cancel_build_flag
    if build_process_thread and build_process_thread.is_alive():
        info("Cancellation request received for module build.")
        cancel_build_flag.set()
    else:
        emit('module_error', {'error': 'No active build to cancel.'})

@socketio.on('generate_unified_assets')
def handle_generate_unified_assets(data):
    """Generate missing descriptions and images for module assets"""
    from utils.provider_gateway import hosted_settings_refusal
    if hosted_settings_refusal(emit, 'generate_unified_assets'):
        return
    module_name = data.get('module_name')
    assets = data.get('assets', [])
    options = data.get('options', {})
    from web.media_paths import refused_name  # #1998
    refused = refused_name(module_name=module_name, asset_id=assets, style=options.get('style', 'photorealistic'), dict_items=('asset_id',))
    if refused:
        emit('unified_generation_complete', {'success': False, 'message': refused['error'], 'reason': refused['reason']})
        return
    
    # Debug logging
    info(f"TOOLKIT: Received generation request for module: {module_name}")
    info(f"TOOLKIT: Assets count: {len(assets)}")
    info(f"TOOLKIT: Options received: {options}")
    info(f"TOOLKIT: Overwrite setting: {options.get('overwrite', False)}")
    info(f"TOOLKIT: Generate images: {options.get('generate_images', True)}")
    info(f"TOOLKIT: Generate descriptions: {options.get('generate_descriptions', True)}")
    
    def generate_assets():
        try:
            info(f"TOOLKIT: generate_assets() thread started")
            socketio.emit('unified_generation_progress', {
                'percent': 0,
                'message': 'Thread started, initializing generators...'
            })
            
            import asyncio
            from utils.bestiary_updater import BestiaryUpdater
            from core.toolkit.npc_generator import NPCGenerator
            from core.toolkit.monster_generator import MonsterGenerator
            from pathlib import Path
            import time
            import json
            from utils.file_operations import safe_read_json, safe_write_json
            
            info(f"TOOLKIT: Imports completed, processing {len(assets)} assets")
            
            total_assets = len(assets)
            completed = 0
            
            # Initialize generators
            bestiary_updater = BestiaryUpdater()
            npc_generator = NPCGenerator()
            
            # Extract module context once for all descriptions
            module_context = bestiary_updater.extract_all_area_context(module_name)
            
            # Phase 1: Generate descriptions for assets without them (or all if overwrite)
            overwrite = options.get('overwrite', False)
            if overwrite and options.get('generate_descriptions', True):
                # If overwrite is enabled, generate for all assets
                description_targets = assets
            else:
                # Otherwise only generate for assets without descriptions
                description_targets = [a for a in assets if not a.get('has_description')]
            
            if description_targets:
                socketio.emit('unified_generation_progress', {
                    'percent': 0,
                    'message': f"Generating descriptions for {len(description_targets)} assets..."
                })
                
                # Separate monsters and NPCs
                monsters_to_describe = [a for a in description_targets if a['type'] == 'monster']
                npcs_to_describe = [a for a in description_targets if a['type'] == 'npc']
                
                # Generate monster descriptions
                if monsters_to_describe:
                    async def generate_monster_descriptions():
                        nonlocal completed
                        for asset in monsters_to_describe:
                            try:
                                description_found = False
                                description_text = ""
                                monster_data = None
                                bestiary_entry = {}
                                
                                # First check if description exists in bestiary
                                bestiary_path = MONSTER_COMPENDIUM_PATH
                                if os.path.exists(bestiary_path):
                                    bestiary_data = safe_read_json(bestiary_path) or {}
                                    monsters_dict = bestiary_data.get('monsters', {})
                                    if asset['id'] in monsters_dict:
                                        monster_entry = monsters_dict[asset['id']]
                                        if isinstance(monster_entry, dict):
                                            bestiary_entry.update(monster_entry)
                                        if monster_entry.get('description'):
                                            description_found = True
                                            description_text = monster_entry['description']
                                            info(f"Using existing description from bestiary for {asset['name']}")
                                
                                # If not in bestiary, generate new description
                                if not description_found:
                                    monster_data = await bestiary_updater.generate_monster_description(
                                        asset['name'], 
                                        module_context
                                    )
                                    if monster_data:
                                        description_text = monster_data.get('description', '')
                                        info(f"Generated new description for {asset['name']}")
                                
                                # Save to module's monster file AND bestiary
                                if description_text:
                                    # Save to module file
                                    monster_file = Path(f"modules/{module_name}/monsters/{asset['id']}.json")
                                    if monster_file.exists():
                                        existing_data = safe_read_json(str(monster_file))
                                        if existing_data:
                                            existing_data['description'] = description_text
                                            safe_write_json(str(monster_file), existing_data)
                                    
                                    # Also save transactionally so concurrent jobs
                                    # cannot replace the complete compendium document.
                                    bestiary_path = MONSTER_COMPENDIUM_PATH
                                    if isinstance(monster_data, dict):
                                        bestiary_entry.update(monster_data)
                                    bestiary_entry.update({
                                        'name': asset['name'],
                                        'description': description_text,
                                    })
                                    merge_compendium_entries(
                                        bestiary_path,
                                        'monsters',
                                        {asset['id']: bestiary_entry},
                                        overwrite=True,
                                    )
                                    info(f"Saved {asset['name']} description to both module and bestiary")
                                    
                                    completed += 1
                                    progress = int((completed / total_assets) * 100)
                                    socketio.emit('unified_generation_progress', {
                                        'percent': progress,
                                        'message': f"Generated description for {asset['name']}...",
                                        'asset_id': asset.get('id'),
                                        'asset_name': asset.get('name'),
                                        'status': 'Description Generated'
                                    })
                            except Exception as e:
                                error(f"Failed to generate description for {asset['name']}: {e}")
                                completed += 1
                    
                    # Run async function
                    asyncio.run(generate_monster_descriptions())
                
                # Generate NPC descriptions
                if npcs_to_describe:
                    async def generate_npc_descriptions():
                        nonlocal completed
                        for asset in npcs_to_describe:
                            try:
                                description_found = False
                                description_text = ""
                                existing_npc_entry = {}

                                # First check if description exists in NPC compendium
                                npc_compendium_path = 'data/bestiary/npc_compendium.json'
                                if os.path.exists(npc_compendium_path):
                                    compendium_data = safe_read_json(npc_compendium_path) or {}
                                    npcs_dict = compendium_data.get('npcs', {})
                                    if asset['id'] in npcs_dict:
                                        npc_entry = npcs_dict[asset['id']]
                                        if isinstance(npc_entry, dict):
                                            existing_npc_entry.update(npc_entry)
                                        if npc_entry.get('description'):
                                            description_found = True
                                            description_text = npc_entry['description']
                                            info(f"Using existing description from compendium for {asset['name']}")

                                # If not in compendium, check area files
                                if not description_found:
                                    areas_dir = Path(f"modules/{module_name}/areas")
                                    if areas_dir.exists():
                                        for area_file in areas_dir.glob("*.json"):
                                            if area_file.stem.endswith('_BU'):
                                                continue
                                            area_data = safe_read_json(str(area_file))
                                            if area_data and 'locations' in area_data:
                                                for location in area_data['locations']:
                                                    if 'npcs' in location:
                                                        for npc in location['npcs']:
                                                            if isinstance(npc, dict):
                                                                npc_name = npc.get('name', '')
                                                                npc_id = npc_name.lower().replace(' ', '_').replace("'", "")
                                                                if npc_id == asset['id']:
                                                                    description_text = npc.get('description', '')
                                                                    if description_text:
                                                                        description_found = True
                                                                        info(f"Using existing description from area file for {asset['name']}")
                                                                    break
                                                    if description_found:
                                                        break
                                            if description_found:
                                                break

                                # #218: there is no AI fallback; an NPC with no compendium or
                                # area description is skipped and counted, as before.
                                if not description_found:
                                    info(f"No description found for {asset['name']}; skipped")
                                    completed += 1
                                    continue

                                # Save to NPC compendium
                                if description_text:
                                    npc_compendium_path = NPC_COMPENDIUM_PATH
                                    generated_at = datetime.now().isoformat()
                                    primary_entry = dict(existing_npc_entry)
                                    primary_entry.update({
                                        'name': asset['name'],
                                        'description': description_text,
                                        'module': module_name,
                                        'generated_at': generated_at,
                                    })
                                    legacy_entry = {
                                        'name': asset['name'],
                                        'description': description_text,
                                        'generated_at': generated_at,
                                    }
                                    merge_npc_description_pair(
                                        npc_compendium_path,
                                        f'temp/npc_descriptions_{module_name}.json',
                                        {asset['id']: primary_entry},
                                        {asset['id']: legacy_entry},
                                    )
                                    info(f"Saved {asset['name']} description to NPC compendium")

                                    completed += 1
                                    progress = int((completed / total_assets) * 100)
                                    socketio.emit('unified_generation_progress', {
                                        'percent': progress,
                                        'message': f"Generated description for {asset['name']}...",
                                        'asset_id': asset.get('id'),
                                        'asset_name': asset.get('name'),
                                        'status': 'Description Generated'
                                    })
                            except Exception as e:
                                error(f"Failed to generate description for {asset['name']}: {e}")
                                completed += 1

                    # Run async function
                    asyncio.run(generate_npc_descriptions())
            
            # Phase 2: Generate images for assets without them (or all if overwrite)
            generate_images = options.get('generate_images', True)
            overwrite = options.get('overwrite', False)
            info(f"TOOLKIT: Phase 2 - Image generation. Generate images: {generate_images}, Overwrite: {overwrite}")
            info(f"TOOLKIT: Assets with images: {[a['name'] for a in assets if a.get('has_image')]}")
            info(f"TOOLKIT: Assets without images: {[a['name'] for a in assets if not a.get('has_image')]}")

            if generate_images:
                if overwrite:
                    # If overwrite is enabled, generate for all assets that were selected
                    image_targets = assets
                    info(f"TOOLKIT: Overwrite enabled - will generate for all {len(image_targets)} assets")
                else:
                    # Otherwise only generate for assets without images
                    image_targets = [a for a in assets if not a.get('has_image')]
                    info(f"TOOLKIT: Overwrite disabled - will generate only for {len(image_targets)} assets without images")
            else:
                image_targets = []
                info(f"TOOLKIT: Image generation disabled by user - skipping")

            if image_targets:
                socketio.emit('unified_generation_progress', {
                    'phase': 'images',
                    'percent': 0,
                    'message': f"Generating images for {len(image_targets)} assets..."
                })
                
                # Separate monsters and NPCs for image generation
                monsters_to_image = [a for a in image_targets if a['type'] == 'monster']
                npcs_to_image = [a for a in image_targets if a['type'] == 'npc']
                
                # Generate NPC portraits
                for asset in npcs_to_image:
                    try:
                        # Get NPC description - check multiple sources
                        description = ""

                        # First check NPC compendium
                        npc_compendium_path = 'data/bestiary/npc_compendium.json'
                        if os.path.exists(npc_compendium_path):
                            compendium_data = safe_read_json(npc_compendium_path) or {}
                            npcs_dict = compendium_data.get('npcs', {})
                            if asset['id'] in npcs_dict:
                                description = npcs_dict[asset['id']].get('description', '')

                        # If no description in compendium, check area files
                        if not description:
                            areas_dir = Path(f"modules/{module_name}/areas")
                            if areas_dir.exists():
                                for area_file in areas_dir.glob("*.json"):
                                    if area_file.stem.endswith('_BU'):
                                        continue  # Skip backup files
                                    area_data = safe_read_json(str(area_file))
                                    if area_data and 'locations' in area_data:
                                        for location in area_data['locations']:
                                            if 'npcs' in location:
                                                for npc in location['npcs']:
                                                    if isinstance(npc, dict):
                                                        npc_name = npc.get('name', '')
                                                        npc_id = npc_name.lower().replace(' ', '_').replace("'", "")
                                                        if npc_id == asset['id']:
                                                            description = npc.get('description', '')
                                                            break
                                            if description:
                                                break
                                    if description:
                                        break

                        # If still no description, check character file
                        if not description:
                            npc_file = Path(f"modules/{module_name}/characters/{asset['id']}.json")
                            if npc_file.exists():
                                npc_data = safe_read_json(str(npc_file))
                                if npc_data:
                                    description = npc_data.get('description', '')

                        # Fallback description
                        if not description:
                            description = f"A fantasy NPC named {asset['name']}"

                        # Generate portrait using selected style and model
                        style = options.get('style', 'photorealistic')
                        model = options.get('model', 'dall-e-3')
                        result = npc_generator.generate_npc_portrait(
                            npc_id=asset['id'],
                            npc_name=asset['name'],
                            npc_description=description,
                            style=style,
                            model=model,
                            pack_name=None  # We'll save directly to module
                        )

                        if result['success']:
                            # Get image from result (either image_object or download from URL)
                            from PIL import Image
                            import requests
                            from io import BytesIO

                            img = None

                            # Try getting image_object first (returned when pack_name=None)
                            if result.get('image_object'):
                                img = result['image_object']
                                info(f"Using image object from NPC generator for {asset['name']}")
                            # Otherwise download from URL
                            elif result.get('image_url') and result['image_url'] != 'base64_image':
                                response = requests.get(result['image_url'])
                                img = Image.open(BytesIO(response.content))
                                info(f"Downloaded image from URL for {asset['name']}")

                            if img:
                                # Save original uncompressed PNG to raw_images folder
                                raw_dir = Path('raw_images') / 'npcs' / module_name
                                raw_dir.mkdir(parents=True, exist_ok=True)
                                raw_path = raw_dir / f"{asset['id']}.png"
                                img.save(raw_path, 'PNG')

                                # Save to module media folder
                                media_dir = Path(f"modules/{module_name}/media/npcs")
                                media_dir.mkdir(parents=True, exist_ok=True)

                                # Convert to RGB if needed (JPEG doesn't support transparency)
                                if img.mode == 'RGBA':
                                    rgb_img = Image.new('RGB', img.size, (255, 255, 255))
                                    rgb_img.paste(img, mask=img.split()[3] if len(img.split()) > 3 else None)
                                    img_to_save = rgb_img
                                else:
                                    img_to_save = img

                                # Save compressed JPEG (matching monster generator quality)
                                img_to_save.save(media_dir / f"{asset['id']}.jpg", 'JPEG', quality=95)

                                # Create and save thumbnail as JPEG
                                thumb = img_to_save.copy()
                                thumb.thumbnail((128, 128), Image.Resampling.LANCZOS)
                                thumb.save(media_dir / f"{asset['id']}_thumb.jpg", 'JPEG', quality=85)

                                info(f"Saved NPC images for {asset['name']} to {media_dir}")
                            else:
                                error(f"No image data available for {asset['name']}")
                        
                        completed += 1
                        progress = int((completed / total_assets) * 100)
                        socketio.emit('unified_generation_progress', {
                            'phase': 'images',
                            'percent': progress,
                            'message': f"Generated portrait for {asset['name']}..."
                        })
                        
                        # Rate limiting between API calls
                        time.sleep(3)
                        
                    except Exception as e:
                        error(f"Failed to generate image for NPC {asset['name']}: {e}")
                        completed += 1
                
                # Generate monster images
                if monsters_to_image:
                    style = options.get('style', 'photorealistic')
                    model = options.get('model', 'dall-e-3')
                    
                    # Initialize monster generator (it gets API key from config)
                    monster_generator = MonsterGenerator()
                    
                    for asset in monsters_to_image:
                        try:
                            info(f"Generating image for monster: {asset['name']}")
                            
                            # Get monster description
                            description = ""
                            
                            # First check monster compendium
                            monster_compendium_path = 'data/bestiary/monster_compendium.json'
                            if os.path.exists(monster_compendium_path):
                                compendium_data = safe_read_json(monster_compendium_path) or {}
                                monsters_dict = compendium_data.get('monsters', {})
                                if asset['id'] in monsters_dict:
                                    description = monsters_dict[asset['id']].get('description', '')
                            
                            # If no description in compendium, check module file
                            if not description:
                                monster_file = Path(f"modules/{module_name}/monsters/{asset['id']}.json")
                                if monster_file.exists():
                                    monster_data = safe_read_json(str(monster_file))
                                    if monster_data:
                                        description = monster_data.get('description', '')
                            
                            # Fallback description
                            if not description:
                                description = f"A fearsome {asset['name']} monster"
                            
                            # Generate the image
                            result = monster_generator.generate_monster_image(
                                monster_id=asset['id'],
                                style=style,
                                model=model,
                                pack_name=None  # Save to module instead of pack
                            )
                            
                            if result.get('success'):
                                info(f"Successfully generated image for {asset['name']}")
                                
                                # Copy the generated images to the module's media folder
                                import shutil
                                module_media_dir = Path(f"modules/{module_name}/media/monsters")
                                module_media_dir.mkdir(parents=True, exist_ok=True)
                                
                                # Copy main image and thumbnail from the result paths
                                if result.get('image_path'):
                                    source_image = Path(result['image_path'])
                                    if source_image.exists():
                                        dest_image = module_media_dir / f"{asset['id']}.jpg"
                                        shutil.copy2(source_image, dest_image)
                                        info(f"Copied image to module: {dest_image}")
                                
                                if result.get('thumbnail_path'):
                                    source_thumb = Path(result['thumbnail_path'])
                                    if source_thumb.exists():
                                        dest_thumb = module_media_dir / f"{asset['id']}_thumb.jpg"
                                        shutil.copy2(source_thumb, dest_thumb)
                                        info(f"Copied thumbnail to module: {dest_thumb}")
                                
                                socketio.emit('unified_generation_progress', {
                                    'percent': int((completed + 1) / total_assets * 100),
                                    'message': f"Generated image for {asset['name']}",
                                    'asset_id': asset['id'],
                                    'asset_name': asset['name'],
                                    'status': 'Image Generated'
                                })
                            else:
                                error(f"Failed to generate image for {asset['name']}: {result.get('error')}")
                                socketio.emit('unified_generation_progress', {
                                    'percent': int((completed + 1) / total_assets * 100),
                                    'message': f"Failed to generate image for {asset['name']}: {result.get('error')}",
                                    'asset_id': asset['id'],
                                    'asset_name': asset['name'],
                                    'status': 'Failed'
                                })
                            
                            completed += 1
                            
                            # Rate limiting between API calls
                            time.sleep(3)
                            
                        except Exception as e:
                            error(f"Failed to generate image for monster {asset['name']}: {e}")
                            completed += 1
                            socketio.emit('unified_generation_progress', {
                                'percent': int(completed / total_assets * 100),
                                'message': f"Error generating {asset['name']}: {str(e)}",
                                'asset_id': asset['id'],
                                'asset_name': asset['name'],
                                'status': 'Error'
                            })
            
            info(f"TOOLKIT: Generation completed. Description targets: {len(description_targets) if 'description_targets' in locals() else 0}, Image targets: {len(image_targets) if 'image_targets' in locals() else 0}")
            socketio.emit('unified_generation_complete', {
                'success': True,
                'message': f"Successfully generated assets for {module_name}",
                'generated_count': len(description_targets) if 'description_targets' in locals() else 0 + len(image_targets) if 'image_targets' in locals() else 0
            })
            
        except Exception as e:
            error(f"Asset generation failed: {e}")
            socketio.emit('unified_generation_complete', {
                'success': False,
                'error': str(e)
            })
    
    # Run generation in background thread
    info(f"TOOLKIT: About to start background thread for generation")
    import threading
    thread = threading.Thread(target=generate_assets)
    thread.daemon = True
    thread.start()
    info(f"TOOLKIT: Background thread started")
    
    return {'status': 'started'}

@socketio.on('trigger_update')
def handle_trigger_update():
    """Handle auto-update request from client"""
    from utils.capture import waiting_child
    from utils.provider_gateway import hosted_settings_refusal
    if hosted_settings_refusal(emit, 'trigger_update'):
        return
    if desktop_mode():
        emit('update_error', {'error': UPDATES_THROUGH_APP})
        return

    global _web_update_active
    with _web_update_admission_lock:
        already_running = _web_update_active
        _web_update_active = True
    if already_running:
        emit('update_error', {'error': 'An update is already in progress.', 'busy': True})
        return

    try:
        error_payload = _run_web_update()
    finally:
        waiting_child.release()
        # A requester can retry as soon as it receives the owner's failure.
        with _web_update_admission_lock:
            _web_update_active = False
    if error_payload is not None:
        _notify_web_update('update_error', error_payload)


def _notify_web_update(event_type, payload):
    try:
        emit(event_type, payload)
    except Exception:
        # Losing a requester notification does not change the update result.
        pass


def _run_web_update():
    import subprocess
    from utils.capture import waiting_child

    update_state = {
        'status': 'running', 'log': [], 'error': None, 'complete': None,
        '_requesterSid': request.sid,
    }

    def emit_update(event_type, payload):
        if event_type == 'update_log':
            update_state['log'] = [*update_state['log'], payload.get('message', '')]
        elif event_type == 'update_complete':
            update_state.update(status='complete', complete=payload.get('message'))
        _remember_ui_operation('update', update_state)
        _notify_web_update(event_type, payload)

    def fail_update(message):
        update_state.update(status='failed', error=message)
        _remember_ui_operation('update', update_state)
        return {'error': message}

    try:
        emit_update('update_log', {'message': 'Starting auto-update...'})
        print("[AUTO_UPDATE] Handler triggered")  # Console debug
        # Get the current working directory
        repo_path = os.getcwd()
        print(f"[AUTO_UPDATE] Current directory: {repo_path}")  # Console debug
        emit_update('update_log', {'message': f'Repository path: {repo_path}'})

        # Normalize path separators for Git (Git expects forward slashes even on Windows)
        # C:\dungeon_master_v1 -> C:/dungeon_master_v1
        git_safe_path = repo_path.replace('\\', '/')
        print(f"[AUTO_UPDATE] Git safe path: {git_safe_path}")  # Console debug
        emit_update('update_log', {'message': f'Git path format: {git_safe_path}'})

        # Step 1: Git pull with safe.directory config applied directly
        # Use -c flag to pass safe.directory config inline (avoids persistent config issues)
        git_cmd = ["git", "-c", f"safe.directory={git_safe_path}", "pull"]
        print(f"[AUTO_UPDATE] Git command: {' '.join(git_cmd)}")  # Console debug
        emit_update('update_log', {'message': f'Running: git -c safe.directory={git_safe_path} pull'})
        emit_update('update_log', {'message': 'Pulling latest code from GitHub...'})

        result = subprocess.run(
            git_cmd,
            capture_output=True,
            text=True,
            timeout=30,
            cwd=repo_path
        )

        if result.returncode != 0:
            return fail_update(f'Git pull failed: {result.stderr}')

        emit_update('update_log', {'message': f'Git: {result.stdout.strip()}'})

        # Step 2: Pip install
        waiting_child.hold()  # until the restart, or handle_trigger_update's release
        emit_update('update_log', {'message': 'Updating dependencies...'})

        pip_cmd = [sys.executable, "-m", "pip", "install", "-r", "requirements.txt", "--upgrade"]

        result = subprocess.run(
            pip_cmd,
            capture_output=True,
            text=True,
            timeout=120
        )

        if result.returncode != 0:
            return fail_update(f'Pip install failed: {result.stderr}')

        emit_update('update_log', {'message': 'Dependencies updated successfully!'})

        # Keep /play/ deployable after an update. Reuse the same freshness
        # check/build path as the normal launcher instead of re-execing a
        # server that may point at stale or missing frontend assets.
        if app.config['PLAYER_UI'] == 'react' and not app.config['TOOLKIT_ONLY']:
            from run_web import ensure_react_frontend
            emit_update('update_log', {'message': 'Checking React player build...'})
            if not ensure_react_frontend(repo_root=repo_path, npm_timeout=300):
                return fail_update('React player build failed; server was not restarted.')

        # Step 3: Restart server
        emit_update('update_complete', {'message': 'Update complete! Server restarting...'})

        # Give client time to receive message
        socketio.sleep(1)

        # Restart the server process
        from utils.provider_gateway import child_argv
        os.execv(sys.executable, ['python'] + child_argv(sys.argv))

    except Exception as e:
        return fail_update(str(e))

# #2021 J1b-2: how long a Load, Reset or Exit waits for a stopped
# announcement to be discarded by the game thread (its call stops at the next
# poll; the input pump discards it within half a second).
_ANNOUNCEMENT_STOP_SECONDS = 30


def _health_state():
    """The world's state for GET /health and the shutdown wait (#1681, #1682)."""
    from utils.capture.live_provider_call import (
        active_build_fence, get_active_announcement_scope,
        get_active_welcome_scope, get_live_turn_scope,
    )
    from utils.version_checker import get_local_version
    # #2018: a running in-game build counts; still 0 or 1. #2021 J1b-2: and
    # a new place's announcement while it is being written.
    in_flight = int(
        get_live_turn_scope() is not None
        or get_active_welcome_scope() is not None
        or get_active_announcement_scope() is not None
        or active_build_fence() is not None
    )
    restore = _web_restore_state()
    return {
        'version': get_local_version(),
        'ready': _server_serving.is_set(),
        'in_flight': in_flight,
        'background_pending': activity.sends_in_flight(),
        'at_start': not _game_thread_running() and not restore.get('pending'),
        'save_seq': activity.save_seq(),
        'last_activity': activity.last_activity(),
    }


_server_serving = threading.Event()


@app.route('/health')
def health():
    state = _health_state()
    if _hero_launch and _hero_launch.expected:
        state['hero'] = _hero_launch.identity() if _hero_launch.operation else _hero_launch.expected
    return jsonify(state)


@app.route('/shutdown', methods=['POST'])
@_hero_gate.participant
def shutdown():
    """Graceful stop for a launcher holding the launch token (desktop shell or
    world supervisor): raise the Quit stop, let the turn and the model sends
    finish, then exit 0. There is no timer: /health keeps reporting in_flight
    and background_pending while it waits."""
    if not _LOCAL_TOKEN:
        abort(404)
    if _shutdown_requested.is_set():
        return jsonify({'status': 'stopping'}), 202
    _shutdown_requested.set()
    withdrawn = _hero_gate.withdraw_for_shutdown()
    play_allowance.cancel_timer()  # #2072

    def stop_when_quiet():
        try:
            _quit_stop(lambda event, payload: socketio.emit(event, payload))
        except Exception as exc:
            print(f"ERROR raising the Quit stop for shutdown: {exc}")
        # Stop the worker first. A switching handler may itself need that
        # handback before it can clear its disk reservation.
        if withdrawn is not None:
            withdrawn.wait()
        while True:
            state = _health_state()
            if state['in_flight'] == 0 and state['background_pending'] == 0:
                break
            time.sleep(0.25)
        try:
            if message_cache_loaded():
                save_message_cache()
            else:
                # #2086: never loaded (no page, no line) or a restore replaced
                # the file: the deque is not the player's story; keep the file.
                print("INFO: MESSAGE_CACHE: shutdown save skipped; the on-screen story was never loaded")
        except Exception as exc:
            print(f"ERROR saving the message cache at shutdown: {exc}")
        print("INFO: Shutdown requested by the launcher; the game is quiet. Exiting.")
        sys.stdout.flush()
        sys.stderr.flush()
        _flush_learned_record()
        os._exit(0)

    threading.Thread(target=stop_when_quiet, name="neq-shutdown", daemon=True).start()
    return jsonify({'status': 'stopping'}), 202


def _await_hero_listener(server):
    """Observe the first running server loop before releasing any WSGI request."""
    admitted = threading.Event()
    application = server.app
    original = server.service_actions

    def waiting(environ, start_response):
        if not admitted.wait(5):
            return Response(status=503)(environ, start_response)
        return application(environ, start_response)

    def observe():
        original()
        _server_serving.set()
        try:
            # Run the health handler inside the listener process. No external
            # probe, credentials or request can authorize the switch.
            with app.app_context():
                response = health().get_json()
            _hero_gate.slots = _hero_launch.ready(response)
        except BaseException:
            _server_serving.clear()
            raise
        server.service_actions = original
        server.app = application
        admitted.set()

    server.app = waiting
    server.service_actions = observe


def serve(selected_ui, toolkit=False, no_browser=False, bound_socket=None):
    """Run the server in this process (run_web --serve, or this file as a
    script). With bound_socket (--port / --port-or-free: bind first, then
    serve) it serves on that socket; without one it binds config.WEB_PORT as
    before."""
    from utils.provider_gateway import refuse_local_provider_on_gateway
    refuse_local_provider_on_gateway()  # #1995: before any bind
    global _served_port
    app.config.update(PLAYER_UI=selected_ui, TOOLKIT_ONLY=toolkit)
    # Create templates directory if it doesn't exist
    os.makedirs('templates', exist_ok=True)
    
    if not no_browser:
        # Start browser opening in a separate thread
        browser_thread = threading.Thread(target=open_browser, daemon=True)
        browser_thread.start()
    
    print("Starting NeverEndingQuest Web Interface...")
    if bound_socket is None and _hero_launch and _hero_launch.operation:
        from utils.local_server import bind_listen
        import config
        bound_socket = bind_listen(getattr(config, 'WEB_PORT', 8357), host=WEB_HOST)
    if bound_socket is not None:
        from werkzeug.serving import make_server
        _served_port = bound_socket.getsockname()[1]
        server = make_server(WEB_HOST, _served_port, app, threaded=True, fd=bound_socket.fileno())
        print(f"Serving at http://127.0.0.1:{_served_port}{_web_start_path()}")
        if _hero_launch and _hero_launch.operation:
            _await_hero_listener(server)
        else:
            if _hero_launch:
                _hero_gate.slots = _hero_launch.ready()
            _server_serving.set()
        server.serve_forever()
        if _hero_launch and _hero_launch.operation:
            raise RuntimeError("listener stopped before readiness")
        return
    try:
        import config
        port = getattr(config, 'WEB_PORT', 8357)
    except ImportError:
        port = 8357
    start_path = _web_start_path()
    print(f"Opening browser at http://localhost:{port}{start_path}")
    
    # Run the Flask app with SocketIO
    _server_serving.set()
    if _hero_launch:
        _hero_gate.slots = _hero_launch.ready()
    socketio.run(app,
                host=WEB_HOST,
                port=port,
                debug=False,
                use_reloader=False,
                allow_unsafe_werkzeug=True)


if __name__ == '__main__':
    from utils.provider_gateway import take_from_argv
    take_from_argv(sys.argv)  # #1682
    from run_web import parse_args, select_ui, ensure_react_frontend, check_frontend_tools
    boot_args = parse_args()
    if boot_args.frontend_ready:
        from pathlib import Path
        from run_web import _react_build_is_current
        sys.exit(0 if _react_build_is_current(Path(__file__).resolve().parent / 'frontend',
                                              shipped=boot_args.shipped_frontend) else 1)
    if boot_args.check_frontend_tools:
        sys.exit(0 if check_frontend_tools() else 1)
    if boot_args.prepare_frontend:
        sys.exit(0 if ensure_react_frontend(shipped=boot_args.shipped_frontend) else 1)
    if boot_args.toolkit:
        selected_ui = 'react'
    else:
        available = False if boot_args.ui == 'legacy' else ensure_react_frontend(shipped=boot_args.shipped_frontend)
        selected_ui = select_ui(boot_args.ui, available)
        if selected_ui is None:
            print('[SETUP] React is not ready. No game was started; retry setup or use --ui legacy.')
            sys.exit(1)
    from run_web import bind_for_args
    serve(selected_ui, boot_args.toolkit, no_browser=boot_args.no_browser,
          bound_socket=bind_for_args(boot_args))
