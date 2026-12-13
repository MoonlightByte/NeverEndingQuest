# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""The learned record of how long the AI takes to respond (#1981 S3, plan
section 12.7).

One small file in the game folder, data/response_times.json, holding typed
numbers only: no prompt, answer, key, address or provider error text.

It learns only from real play with a real provider (the auditor's ruling R2,
2026-12-11): a try is learned from only when the caller has verified that it
went to the real provider endpoint through the game's own live route (the
provider child saw a TLS session to the pinned OpenAI host, or, for Local, a
connection to the player's own endpoint), and never while a test or kit
switch is in force (pytest, multi-model capture, model evaluation). A stub
or shim transport never produces that proof, so it is never learned from.

- Remote calls on the silent-provider ladder (live_provider_call.ladder_windows)
  keep, per task id | provider | model | effort, their last 200 tries in
  order, each a pair [seconds, answered]:
  - an answered try: its longest silence (from the request's delivery to the
    first stream event, then between events, to the answer), rounded up to
    0.1 s;
  - a try cut by its silence window: the silence it had reached (its window),
    as answered 0: the try needed at least that long (a censored value).
  Window 1 is the 95th percentile of these tries taken with the Kaplan-Meier
  estimate, which counts a cut try as "at least its window", so the record
  does not drift below the true 95th percentile because the slowest tries
  are the ones cut (auditor review of 16a624c4, F1). It is learned once a key
  has 30 answered tries, rounded up to the second and held between
  FIRST_WINDOW_FLOOR and FIRST_WINDOW_CEILING (3 and 12 s, the owner's
  ceiling, 2026-12-11). While the estimate is undefined (more than 5 of
  every 100 tries were cut beyond every answer, as in an outage), the last
  learned value stands ("p"), so an outage neither widens nor narrows the
  windows; until a key has learned, the archived estimate stands. A call at
  reasoning effort medium or above keeps its one 60 s window (the owner's
  number); its tries are kept.
- Local/Custom keeps its rate (seconds to the first chunk per 1k prompt
  characters) per endpoint and model, answered tries only; the endpoint is a
  hash, never its address. Its 95th percentile is the slowest sample until
  there are 20, so it learns from its first answer exactly as before; it is
  learned in memory in every process, as before, and kept in the file only in
  play and only for a call verified to have reached the player's own
  endpoint (the in-process route has no such proof and is not kept).

The file is used only in the game's own play (main_game_loop: the web
player, the desktop app and the terminal, and a headless session), never by
tests or tools, and never on a hosted game (a provider gateway): there each world
is a separate folder and the record belongs to the server. It is read once,
kept in memory, and written at most once per turn (at the turn's first
answer, and at exit), merged with what the file holds then, so a second
process on the same folder loses nothing but a race. A turn's write runs in
a thread of its own, outside the lock that calls read the record under, so
no call waits on it; the write at exit waits for one still running. The
game's own exits that end the process at once (os._exit: Load, Reset, the
launcher's Shutdown) call flush_before_exit() first, which waits at most
EXIT_FLUSH_SECONDS. Each key is kept in the order it was last learned from;
once 500 keys exist, a new key replaces the least recently used one.

The record is advice only: a missing, unreadable, damaged, oversized or
not-regular file (a FIFO, a directory) reads as empty, so the fixed table
stands, and no failure in this module ever reaches a call or stops a turn
(every public function returns its "nothing learned" value instead). Only a
missing file, or one read whole but damaged, is replaced by a write; any
other (unreadable, not regular, oversized, or of a newer version) is never
written over. A newer version's verdict is kept by the file's stat, so it is
not read again at every turn; an unreadable file is tried again at the next
write. A version-1 file (written only by unreleased builds of this module,
some of them under stub transports in test folders) reads as damaged and is
replaced. Each write goes to a temporary file of its own in data/,
synced, then replaces the record in one step (os.replace), so a reader sees
the old record or the new one, never a part. The endpoint hash in a Local key
only names the endpoint; nothing is trusted or checked by it.
"""

import atexit
import functools
import hashlib
import json
import math
import os
import stat
import tempfile
import threading

PATH = os.path.join("data", "response_times.json")
# 2: version 1 was written only by unreleased builds, some of them under stub
# transports, so a version-1 file is never learned from (read as damaged).
_VERSION = 2
_KEEP = 200
_LEARN_AFTER = 30
# Window 1 learned from the record is held to these, in seconds. The ceiling
# is the owner's (2026-12-11: 12 s, so a learned ladder is at most 12, 18,
# 27, 41, 61 s); a learned value above it is held to it.
FIRST_WINDOW_FLOOR = 3
FIRST_WINDOW_CEILING = 12
_UNDEFINED_ABOVE = 0.05
_SECTIONS = ("remote", "local")
_MAX_KEYS = 500
_MAX_KEY_CHARS = 200
_MAX_SAMPLE = 3600.0
_MAX_FILE_BYTES = 8 * 1024 * 1024
# The longest an exit that skips atexit (os._exit) waits for the last write.
EXIT_FLUSH_SECONDS = 1.0
_NO_TURN = object()

# Read verdicts of the file.
_MISSING, _OURS, _DAMAGED, _NEWER, _UNREADABLE = "missing", "ours", "damaged", "newer", "unreadable"
_REPLACEABLE = (_MISSING, _OURS, _DAMAGED)

_lock = threading.Lock()      # the record in memory; held briefly, never over I/O
_io_lock = threading.Lock()   # one write at a time in this process
_enabled = False
_loaded = False
_record = {name: {} for name in _SECTIONS}
_pending = {name: {} for name in _SECTIONS}
# #1981 S3 L1: tries learned in memory only (a Local rate not proven sent to
# the player's own endpoint, such as the in-process route's): never written,
# and kept in memory across each write, which otherwise rebuilds the record
# from the file.
_memory_only = {name: {} for name in _SECTIONS}
_written_turn = _NO_TURN
_not_ours = None              # the stat of a newer version's file
_writer = None                # the thread of the last turn's write


def _debug(message):
    try:
        from utils.enhanced_logger import file_only

        file_only(message, category="ai_routing")
    except Exception:
        pass


def _advice_only(default=None):
    """The record is advice only: any failure in it leaves the fixed table in
    force (the function's "nothing learned" value) and never stops a turn."""
    def wrap(function):
        @functools.wraps(function)
        def guarded(*args, **kwargs):
            try:
                return function(*args, **kwargs)
            except Exception as exc:
                _debug("RESPONSE_TIMES_FAILED %s %s" % (function.__name__, type(exc).__name__))
                return default
        return guarded
    return wrap


def enable():
    """Use the file in this process (the game's play loop only)."""
    global _enabled
    _enabled = True


def _kit_or_test():
    """A test or kit switch is in force: pytest, multi-model capture or model
    evaluation. The record then neither learns nor advises (the fixed table
    stands), so a kit run is the same on every machine."""
    import sys

    if "pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    if os.environ.get("NEQ_MODEL_EVAL_PRIMARY", "").strip():
        return True
    try:
        from utils.capture import multi_model_capture

        return bool(multi_model_capture._capture_enabled())
    except Exception:
        return True


def active():
    if not _enabled or _kit_or_test():
        return False
    try:
        from utils.provider_gateway import gateway

        return gateway() is None
    except Exception:
        return False


def remote_key(task_id, provider, model, effort):
    return "|".join((
        str(task_id or ""), str(provider or ""), str(model or ""),
        str(effort).lower() if effort else "default",
    ))


def local_key(base_url, model):
    digest = hashlib.sha256(str(base_url or "").encode("utf-8")).hexdigest()[:16]
    return "local:%s|%s" % (digest, model or "")


def percentile_95(samples):
    """Nearest rank: the smallest sample at or above 95% of them."""
    ordered = sorted(samples)
    if not ordered:
        return None
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def km_percentile_95(tries):
    """The 95th percentile of [seconds, answered] tries by the Kaplan-Meier
    estimate: an answered try ends at its seconds, a cut try is still going
    at its seconds (censored). The smallest answered time where at most 5 of
    every 100 tries are estimated to go on, or None when the estimate never
    gets there (too many tries cut beyond every answer). With no cut tries it
    is percentile_95 of the answers."""
    ordered = sorted(tries, key=lambda item: (item[0], not item[1]))
    at_risk, surviving, index = len(ordered), 1.0, 0
    while index < len(ordered):
        seconds, ended, cut = ordered[index][0], 0, 0
        while index < len(ordered) and ordered[index][0] == seconds:
            if ordered[index][1]:
                ended += 1
            else:
                cut += 1
            index += 1
        if ended:
            surviving *= 1.0 - ended / at_risk
            if surviving <= _UNDEFINED_ABOVE + 1e-12:
                return seconds
        at_risk -= ended + cut
    return None


def _up(value, step):
    return math.ceil(value / step - 1e-9) * step


def _sample(value):
    """A typed sample in range, or None: a damaged value is dropped."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        value = float(value)
    except (OverflowError, ValueError):
        return None
    return value if math.isfinite(value) and 0.0 <= value <= _MAX_SAMPLE else None


def _clean_try(item):
    if not isinstance(item, list) or len(item) != 2:
        return None
    seconds, answered = _sample(item[0]), item[1]
    if seconds is None or isinstance(answered, bool) or answered not in (0, 1):
        return None
    return [seconds, int(answered)]


def _clean_entry(entry):
    if not isinstance(entry, dict):
        return None
    tries = entry.get("t")
    if not isinstance(tries, list):
        return None
    kept = [item for item in map(_clean_try, tries[-_KEEP:]) if item is not None]
    cleaned = {"t": kept}
    learned = _sample(entry.get("p"))
    if learned is not None:
        cleaned["p"] = learned
    return cleaned


def _file_stat():
    try:
        st = os.stat(PATH)
    except OSError:
        return None
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_mode)


def _read_file():
    """The file's record, cleaned, and its verdict.

    _MISSING: no file. _OURS: read. _DAMAGED: read whole, but not a record
    (not JSON, not UTF-8, another shape): both read as empty and may be
    replaced. _NEWER (a newer version) and _UNREADABLE (an error opening or
    reading it, not a regular file, or over 8 MB) read as empty and are never
    written over. A FIFO or a device is opened without waiting and not read.
    """
    record = {name: {} for name in _SECTIONS}
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(PATH, flags)
    except FileNotFoundError:
        return record, _MISSING
    except Exception as exc:
        _debug("RESPONSE_TIMES_UNREADABLE %s" % type(exc).__name__)
        return record, _UNREADABLE
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            _debug("RESPONSE_TIMES_UNREADABLE not a regular file")
            return record, _UNREADABLE
        if info.st_size > _MAX_FILE_BYTES:
            _debug("RESPONSE_TIMES_UNREADABLE size")
            return record, _UNREADABLE
        chunks, size = [], 0
        while size <= _MAX_FILE_BYTES:
            chunk = os.read(descriptor, min(1 << 20, _MAX_FILE_BYTES + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        raw = b"".join(chunks)
    except Exception as exc:
        _debug("RESPONSE_TIMES_UNREADABLE %s" % type(exc).__name__)
        return record, _UNREADABLE
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass
    if len(raw) > _MAX_FILE_BYTES:
        _debug("RESPONSE_TIMES_UNREADABLE size")
        return record, _UNREADABLE
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:  # not JSON, not UTF-8, nested too deep, ...
        _debug("RESPONSE_TIMES_DAMAGED %s" % type(exc).__name__)
        return record, _DAMAGED
    if not isinstance(data, dict):
        _debug("RESPONSE_TIMES_DAMAGED shape")
        return record, _DAMAGED
    version = data.get("version")
    if isinstance(version, bool) or version != _VERSION:
        if isinstance(version, int) and not isinstance(version, bool) and version > _VERSION:
            _debug("RESPONSE_TIMES_UNREADABLE version newer")
            return record, _NEWER
        _debug("RESPONSE_TIMES_DAMAGED version")
        return record, _DAMAGED
    for name in _SECTIONS:
        section = data.get(name)
        if not isinstance(section, dict):
            continue
        # The most recently learned keys are last.
        for key, entry in list(section.items())[-_MAX_KEYS:]:
            cleaned = _clean_entry(entry)
            if isinstance(key, str) and len(key) <= _MAX_KEY_CHARS and cleaned is not None:
                record[name][key] = cleaned
    return record, _OURS


def _merge_entry(base, extra):
    """base's tries then extra's (the last 200), and extra's learned value if
    it has one."""
    merged = {"t": (list(base.get("t", [])) + list(extra.get("t", [])))[-_KEEP:]}
    learned = extra.get("p", base.get("p"))
    if learned is not None:
        merged["p"] = learned
    return merged


def _evict(target):
    """Make room for one more key: the least recently learned ones go."""
    while len(target) >= _MAX_KEYS:
        target.pop(next(iter(target)))


def _merge_into(target, section):
    for key, extra in section.items():
        entry = target.pop(key, None)
        if entry is None:
            _evict(target)
            entry = {"t": []}
        target[key] = _merge_entry(entry, extra)


def _ensure_loaded():
    """Merge the file into memory once, the first time the file is in use.
    Called under _lock; reads the file (bounded, never waiting on it)."""
    global _loaded, _not_ours
    if _loaded or not active():
        return
    _loaded = True
    from_file, verdict = _read_file()
    if verdict == _NEWER:
        _not_ours = _file_stat()
    for name in _SECTIONS:
        merged = {}
        _merge_into(merged, from_file[name])
        _merge_into(merged, _record[name])
        _record[name] = merged


def _add(target, key, item, learned=None):
    entry = target.pop(key, None)
    if entry is None:
        _evict(target)
        entry = {"t": []}
    target[key] = entry
    if item is not None:
        entry["t"] = (entry["t"] + [item])[-_KEEP:]
    if learned is not None:
        entry["p"] = learned
    return entry


def _learn(entry):
    """The key's learned 95th percentile: Kaplan-Meier over its tries once it
    has 30 answered ones; while that is undefined, the last learned value."""
    if entry is None:
        return None
    tries = entry.get("t", [])
    if sum(1 for item in tries if item[1]) >= _LEARN_AFTER:
        estimate = km_percentile_95(tries)
        if estimate is not None:
            entry["p"] = estimate
    return entry.get("p")


def _write(wait=False):
    """Merge what is pending into the file's current record and replace it.

    The I/O runs outside _lock. Only a missing file, our own record, or one
    read whole but damaged is replaced; otherwise the samples stay pending.
    One write at a time in this process: a turn's write that finds another
    running leaves its samples for the next one; ``wait`` (at exit) waits."""
    global _record
    if not _io_lock.acquire(blocking=wait):
        return
    try:
        with _lock:
            if not any(_pending[name] for name in _SECTIONS):
                return
            snapshot = {name: dict(_pending[name]) for name in _SECTIONS}
            for name in _SECTIONS:
                _pending[name].clear()
        written = None
        try:
            written = _write_file(snapshot)
        finally:
            with _lock:
                if written is None:
                    # Not written: the samples go back in front of any that
                    # came in meanwhile.
                    for name in _SECTIONS:
                        later = _pending[name]
                        _pending[name] = {}
                        _merge_into(_pending[name], snapshot[name])
                        _merge_into(_pending[name], later)
                else:
                    # What is learned in memory only (L1), then the file as
                    # written, then what came in meanwhile. Memory-only keys
                    # go first, so they are the oldest: when the 500 keys are
                    # full, one of them gives way, never a proven key from the
                    # file (the reviewer's note on #2455).
                    for name in _SECTIONS:
                        merged = {}
                        _merge_into(merged, _memory_only[name])
                        _merge_into(merged, written[name])
                        _merge_into(merged, _pending[name])
                        _record[name] = merged
    finally:
        _io_lock.release()


def _write_file(snapshot):
    """The record written, or None when it was not (left for a later write)."""
    global _not_ours
    folder = os.path.dirname(PATH)
    if not os.path.isdir(folder):
        return None
    if _not_ours is not None and _file_stat() == _not_ours:
        return None
    merged, verdict = _read_file()
    if verdict not in _REPLACEABLE:
        # A newer game's record (kept by its stat), or one this process cannot
        # read whole now (tried again at the next write): left as it is; this
        # process learns in memory.
        if verdict == _NEWER:
            _not_ours = _file_stat()
        return None
    _not_ours = None
    for name in _SECTIONS:
        _merge_into(merged[name], snapshot[name])
    data = {"version": _VERSION}
    data.update(merged)
    partial = None
    try:
        # A temporary file of this write's own (two processes never share
        # one), synced, then one atomic replace.
        descriptor, partial = tempfile.mkstemp(prefix="response_times.json.", suffix=".tmp", dir=folder)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            # Keys in the order they were last learned from (not sorted): the
            # first is the one replaced when a 501st key comes.
            json.dump(data, handle, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(partial, PATH)
    except Exception as exc:
        _debug("RESPONSE_TIMES_NOT_WRITTEN %s" % type(exc).__name__)
        if partial is not None:
            try:
                os.unlink(partial)
            except OSError:
                pass
        return None
    return merged


def _note(section, key, item, turn_key=None, persist=True):
    global _written_turn
    if len(key) > _MAX_KEY_CHARS:
        return
    in_play = active()
    if section == "remote" and not in_play:
        return
    write_now = False
    with _lock:
        _ensure_loaded()
        entry = _add(_record[section], key, item)
        learned = _learn(entry) if section == "remote" else None
        if not persist:
            _add(_memory_only[section], key, item)
            return
        # A try proven sent to the real endpoint goes to the file at the next
        # write in play (Local learned before play waits for it).
        _add(_pending[section], key, item, learned)
        if in_play and item[1] and turn_key != _written_turn:
            # At most one write per turn: at its first answer.
            _written_turn = turn_key
            write_now = True
    if write_now:
        _start_write()


def _start_write():
    """The turn's write, off the answering call's path."""
    global _writer
    _writer = threading.Thread(target=_write_quietly, name="response-times-write", daemon=True)
    _writer.start()


def _write_quietly():
    try:
        _write()
    except Exception as exc:
        _debug("RESPONSE_TIMES_NOT_WRITTEN %s" % type(exc).__name__)


@_advice_only()
def note_answer(task_id, provider, model, effort, longest_silence, turn_key=None, verified=False):
    """An answered try on the ladder: its longest silence, in seconds. Learned
    from only when ``verified`` is True: the caller saw the try go to the real
    provider endpoint through the game's own live route."""
    seconds = _sample(longest_silence)
    if seconds is None or verified is not True:
        return
    _note("remote", remote_key(task_id, provider, model, effort),
          [round(_up(seconds, 0.1), 1), 1], turn_key=turn_key)


@_advice_only()
def note_cut(task_id, provider, model, effort, silence, verified=False):
    """A try on the ladder cut while silent: the silence it had reached when
    it was cut (its window), as a try still going at that time. Only when
    ``verified`` is True, as for note_answer."""
    seconds = _sample(silence)
    if seconds is None or verified is not True:
        return
    _note("remote", remote_key(task_id, provider, model, effort), [round(seconds, 1), 0])


@_advice_only()
def first_window(task_id, provider, model, effort):
    """The learned window 1 in whole seconds, or None until the key has
    learned (30 answered tries with a defined estimate)."""
    if not active():
        return None
    with _lock:
        _ensure_loaded()
        learned = _learn(_record["remote"].get(remote_key(task_id, provider, model, effort)))
    if learned is None:
        return None
    return min(FIRST_WINDOW_CEILING, max(FIRST_WINDOW_FLOOR, math.ceil(learned - 1e-9)))


@_advice_only()
def note_local_rate(base_url, model, rate, turn_key=None, verified=False):
    """One answered Local/Custom call's rate (seconds per 1k characters). It is
    learned in memory as before (main's rule); it goes to the file only when
    ``verified`` is True (the call reached the player's own endpoint)."""
    value = _sample(rate)
    if value is None or not base_url:
        return
    _note("local", local_key(base_url, model), [round(_up(value, 0.01), 2), 1], turn_key=turn_key,
          persist=verified is True)


@_advice_only()
def local_rate(base_url, model):
    """The endpoint's learned rate, or None when it has never answered."""
    with _lock:
        _ensure_loaded()
        entry = _record["local"].get(local_key(base_url, model))
        samples = [item[0] for item in entry["t"] if item[1]] if entry else []
    return percentile_95(samples)


@_advice_only()
def flush():
    """Write what is pending (at exit), after any write already running."""
    if not active():
        return
    with _lock:
        _ensure_loaded()
    _write(wait=True)


def flush_before_exit(limit=EXIT_FLUSH_SECONDS):
    """Before the game ends its process with os._exit (which skips atexit):
    write what is pending, waiting at most ``limit`` seconds. Never raises."""
    try:
        if not _enabled:
            return
        exiting = threading.Thread(target=flush, name="response-times-exit", daemon=True)
        exiting.start()
        exiting.join(limit)
    except Exception:
        pass


atexit.register(flush)
