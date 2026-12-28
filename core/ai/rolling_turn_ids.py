# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""Private rolling-cut identities for the authoritative exploration history."""

from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile
from threading import RLock
from uuid import UUID, uuid4, uuid5
from weakref import ref

from core.ai import history_markers as hm

HISTORY_PATH = Path("modules/conversation_history/conversation_history.json")
SIDECAR_PATH = HISTORY_PATH.with_name(".rolling_turn_ids.json")
_VERSION = 2
_HEADER_BYTES = 304  # Space for the saved turn and the one operation reviewing it.
_TURN_BYTES = 39  # A canonical UUID, two quotes and one separator.
_TURNS_PREFIX = b'"turns":'
SAVE_BINDING_KEY = "rolling_turn_identity"
_lock = RLock()
_turns = {}


def is_live_history_path(path):
    path = os.fspath(path)
    return os.path.normcase(os.path.basename(path)) == HISTORY_PATH.name and (
        os.path.normcase(os.path.abspath(path)) == os.path.normcase(os.path.abspath(HISTORY_PATH))
    )


class _TrackedTurn(dict):
    # The UUID lives only in the external table, even during play.
    __slots__ = ("__weakref__",)

    def __deepcopy__(self, memo):
        turn = _TrackedTurn()
        memo[id(self)] = turn
        turn.update(deepcopy(dict(self), memo))
        identity = _identity(self)
        if identity is not None:
            _remember(turn, identity)
        return turn


def _identity(message):
    with _lock:
        tracked = _turns.get(id(message))
        return tracked[1] if tracked is not None and tracked[0]() is message else None


def _remember(message, identity):
    key = id(message)

    def forget(reference):
        with _lock:
            tracked = _turns.get(key)
            if tracked is not None and tracked[0] is reference:
                _turns.pop(key, None)

    with _lock:
        _turns[key] = (ref(message, forget), identity)


def _bind_turn(message, identity):
    turn = _TrackedTurn(message)
    _remember(turn, identity)
    return turn


def _uuid_version(identity):
    if isinstance(identity, str):
        try:
            parsed = UUID(identity)
            if str(parsed) == identity:
                return parsed.version
        except ValueError:
            pass
    return None


def is_turn_id(identity):
    return _uuid_version(identity) in (4, 5)


def has_recovered_turns(turns):
    """A v5 ID labels a raw turn read without authenticated coverage."""
    return any(_uuid_version(turn) == 5 for turn in turns)


def _eligible(message):
    return hm.player_input(message) is not None and hm.ROUND_FIELD not in message


def accept_player_turn(content, player_input, scope):
    """Bind the input being accepted by the current exploration turn."""
    return _bind_turn(hm.player_turn(content, player_input), scope.operation_id)


def recover_unbound_turns(history):
    """A historical input without a binding cannot authorize a rolling cut."""
    if not isinstance(history, list):
        return
    for index in _positions(history):
        if _identity(history[index]) is None:
            recovered = str(uuid5(uuid4(), "nql.rolling.recovered-turn"))
            history[index] = _bind_turn(history[index], recovered)


def turn_ids(messages):
    return tuple(identity for message in messages if (identity := _identity(message)) is not None)


def _digest(history):
    # This verifies alignment with one exact snapshot. Coverage uses only UUIDs.
    encoded = json.dumps(history, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return sha256(encoded.encode("ascii")).hexdigest()


def _epoch():
    from core.managers.campaign_manager import _load_campaign_lifecycle_epoch

    return _load_campaign_lifecycle_epoch("modules/campaign.json")


def _read_header(path):
    # The live campaign ID survives trimming without reading the old turn array.
    if not stat.S_ISREG(path.lstat().st_mode):
        return None
    with path.open("rb") as stream:
        line = stream.readline(_HEADER_BYTES + 1)
    if len(line) > _HEADER_BYTES or not line.endswith(b",\n"):
        return None
    header = json.loads(line[:-2] + b"}")
    if (isinstance(header, dict) and header.get("version") == _VERSION
            and _uuid_version(header.get("campaign")) == 4):
        return header
    return None


def _positions(history):
    return [index for index, message in enumerate(history) if _eligible(message)]


def checkpoint_turn_ids(history):
    """Snapshot bindings in typed player-turn order, including any holes."""
    return [_identity(history[index]) for index in _positions(history)]


def restore_checkpoint_turns(history, expected, live_history):
    """Carry forward only bindings still backed by the live history."""
    positions = _positions(history)
    live_positions = _positions(live_history)
    if isinstance(expected, list) and len(expected) == len(positions) == len(live_positions):
        for index, live_index, identity in zip(positions, live_positions, expected):
            live = live_history[live_index]
            if identity is not None and identity == _identity(live) and history[index] == live:
                history[index] = _bind_turn(history[index], identity)
    recover_unbound_turns(history)


def _read_turns(path, header, history):
    if not isinstance(history, list) or header.get("history") != _digest(history):
        return None
    positions = _positions(history)
    # The shared fixed-width encoding bounds input by retained typed turns,
    # including a large history. The header has its own fixed bound.
    bound = _HEADER_BYTES + len(_TURNS_PREFIX) + 3 + _TURN_BYTES * len(positions)
    with path.open("rb") as stream:
        raw = stream.read(bound + 1)
    if len(raw) > bound:
        return None
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        return None
    turns = payload.pop("turns", None)
    if (payload != header or not isinstance(turns, list) or len(turns) != len(positions)
            or not all(is_turn_id(turn) for turn in turns) or len(set(turns)) != len(turns)):
        return None
    return dict(zip(positions, turns))


def bind_loaded_history(history):
    """Restore external IDs only when the current live history aligns."""
    try:
        header = _read_header(SIDECAR_PATH)
        if header is not None and header.get("epoch") == _epoch():
            rows = _read_turns(SIDECAR_PATH, header, history)
            if rows is not None:
                for index, identity in rows.items():
                    history[index] = _bind_turn(history[index], identity)
                return history
    except (OSError, ValueError, TypeError, RecursionError):
        pass
    recover_unbound_turns(history)
    return history


def _stage(path, header, turns):
    staged = None
    try:
        line = json.dumps(header, ensure_ascii=True, separators=(",", ":"))[:-1] + ",\n"
        if len(line) > _HEADER_BYTES or not all(is_turn_id(turn) for turn in turns):
            return None
        with NamedTemporaryFile(mode="w", encoding="ascii", newline="\n", prefix=f"{path.name}.",
                                suffix=".tmp", dir=path.parent, delete=False) as stream:
            staged = Path(stream.name)
            stream.write(line + _TURNS_PREFIX.decode("ascii"))
            json.dump(turns, stream, ensure_ascii=True, separators=(",", ":"))
            stream.write("}")
            stream.flush()
            os.fsync(stream.fileno())
        return staged
    except (OSError, ValueError, TypeError, RecursionError):
        discard(staged)
        return None


def stage_history_snapshot(history, normalized):
    """Stage alongside the ordinary writer, for publication under its commit guard."""
    if not isinstance(history, list):
        return None
    try:
        epoch = _epoch()
        try:
            live = _read_header(SIDECAR_PATH)
        except (OSError, ValueError, TypeError, RecursionError):
            live = None
        campaign = live["campaign"] if live is not None and live.get("epoch") == epoch else str(uuid4())
        header = {"version": _VERSION, "campaign": campaign, "epoch": epoch,
                  "history": _digest(normalized)}
        turns = checkpoint_turn_ids(history)
        # Bind once, at the first durable input after a save. Rewinding
        # history on handback must not make the receipt available again.
        saved = live.get("savedTurn") if live and campaign == live["campaign"] else None
        if _uuid_version(saved) == 4 and turns:
            if turns[-1] == saved and "reviewTurn" not in live:
                header["savedTurn"] = saved  # welcome, before any new input
            elif (turns[-2:-1] == [saved] and _uuid_version(turns[-1]) == 4
                  and live.get("reviewTurn", turns[-1]) == turns[-1]):
                header.update(savedTurn=saved, reviewTurn=turns[-1])
        return _stage(SIDECAR_PATH, header, turns)
    except (OSError, ValueError, TypeError, RecursionError):
        return None


def publish(staged, path=SIDECAR_PATH):
    if staged is not None:
        try:
            os.replace(staged, path)
            return True
        except OSError:
            discard(staged)
    return False


def discard(path):
    if path is not None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def player_turn_id():
    from utils.capture.live_provider_call import get_live_turn_scope

    turn = getattr(get_live_turn_scope(), "operation_id", None)
    return turn if _uuid_version(turn) == 4 else None


def previous_turn_saved(history):
    """Only the immediate predecessor of this actual input can supply the receipt."""
    current = player_turn_id()
    if not current or not isinstance(history, list):
        return False
    try:
        header = _read_header(SIDECAR_PATH)
        saved = header.get("savedTurn") if header else None
        if (_uuid_version(saved) != 4 or header.get("reviewTurn") != current
                or "epoch" not in header or header["epoch"] != _epoch()):
            return False
        pair = [saved, current]
        # Require two real, typed inputs. Never infer either from old text
        # envelopes or skip an intervening combat turn or dice answer.
        inputs = [
            _identity(m) if isinstance(m.get(hm.PLAYER_INPUT_FIELD), str) else None
            for m in history if isinstance(m, dict) and m.get("role") == "user" and (
                hm.PLAYER_INPUT_FIELD in m or hm.ROUND_FIELD in m or m.get(hm.MARKER_FIELD) == hm.CHECK_CONTINUATION)
        ]
        if inputs[-2:] != pair:
            return False
        # A torn or stale sidecar is not evidence, even on a review retry.
        rows = _read_turns(SIDECAR_PATH, header, json.loads(HISTORY_PATH.read_bytes()))
        return bool(rows and list(rows.values())[-2:] == pair)
    except (OSError, ValueError, TypeError, RecursionError):
        return False


def publish_player_save(metadata):
    """Called under the snapshot lock only after the final metadata write."""
    binding = metadata.get(SAVE_BINDING_KEY, {})
    saved = binding.get("savedTurn")
    if saved is None:
        return
    try:
        header = _read_header(SIDECAR_PATH)
        if (header and header["campaign"] == binding["campaign"] and header.get("epoch") == _epoch()
                and header.get("savedTurn") != saved):
            rows = _read_turns(SIDECAR_PATH, header, json.loads(HISTORY_PATH.read_bytes()))
            if rows and next(reversed(rows.values())) == saved:
                header.pop("reviewTurn", None)  # a fresh save on the next input
                publish(_stage(SIDECAR_PATH, dict(header, savedTurn=saved), list(rows.values())))
    except (OSError, ValueError, TypeError, RecursionError):
        pass


def copy_for_save(save_root, save_id, metadata, player_turn=None):
    """Bind the optional IDs to the final metadata of this exact Save."""
    from utils.encoding_utils import safe_json_load

    root = Path(save_root)
    try:
        live = _read_header(SIDECAR_PATH)
        if live is not None and live.get("epoch") == _epoch():
            history = safe_json_load(root / HISTORY_PATH, quiet=True)
            rows = _read_turns(SIDECAR_PATH, live, history)
            if rows is not None:
                campaign = live["campaign"]
                dest = root / SIDECAR_PATH
                header = {"version": _VERSION, "campaign": campaign, "save": save_id,
                          "history": live["history"]}
                if publish(_stage(dest, header, list(rows.values())), dest):
                    binding = metadata[SAVE_BINDING_KEY] = {"campaign": campaign, "save": save_id}
                    # A toolbar or menu snapshot must not inherit a chat
                    # receipt, even when it includes precisely the same turns.
                    if rows and _uuid_version(player_turn) == 4:
                        last = next(reversed(rows))
                        if rows[last] == player_turn and isinstance(history[last].get(hm.PLAYER_INPUT_FIELD), str):
                            binding["savedTurn"] = player_turn
                return frozenset(rows.values())
    except (OSError, ValueError, TypeError, RecursionError):
        pass
    return None


def restore_for_load(save_root):
    """Adopt turns only from a sidecar independently bound by the Save metadata."""
    from utils.encoding_utils import safe_json_load

    root = Path(save_root)
    try:
        metadata = safe_json_load(root / "save_metadata.json", quiet=True)
        binding = metadata.get(SAVE_BINDING_KEY) if isinstance(metadata, dict) else None
        if (isinstance(binding, dict) and _uuid_version(binding.get("campaign")) == 4
                and _uuid_version(binding.get("save")) == 4):
            path = root / SIDECAR_PATH
            try:
                header = _read_header(path)
                if (header is not None and header.get("campaign") == binding["campaign"]
                        and header.get("save") == binding["save"]):
                    rows = _read_turns(path, header, safe_json_load(root / HISTORY_PATH, quiet=True))
                    if rows is not None:
                        live = {"version": _VERSION, "campaign": binding["campaign"],
                                "epoch": _epoch(), "history": header["history"]}
                        saved = binding.get("savedTurn")
                        if rows and _uuid_version(saved) == 4 and next(reversed(rows.values())) == saved:
                            live["savedTurn"] = saved
                        if publish(_stage(SIDECAR_PATH, live, list(rows.values()))):
                            return
            except (OSError, ValueError, TypeError, RecursionError):
                pass
            # Keep the independently authenticated campaign lineage without
            # adopting foreign or damaged turn IDs.
            live = {"version": _VERSION, "campaign": binding["campaign"],
                    "epoch": _epoch(), "history": None}
            if publish(_stage(SIDECAR_PATH, live, [])):
                return
    except (OSError, ValueError, TypeError, RecursionError):
        pass
    discard(SIDECAR_PATH)
