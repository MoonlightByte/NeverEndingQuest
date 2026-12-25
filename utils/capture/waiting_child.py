# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""One provider child started ahead of the next model call.

Every model call has its own child process. Most of its start is importing the
provider's package, and the player waits for it. While a call waits for the
model, the game starts the next call's child: it imports outside packages only
and then waits on stdin. It holds no key, no settings and no request: the child
reads config.py and the key store only after its request arrived, and what the
game's environment says about keys comes with that request too.

It is still one process per call. A waiting child is used once, and only when
it is alive and was started for the same provider, folder and gateway. When
none is waiting, the call starts its own child as before.

It costs about 50 MB. So it waits two minutes at most after the last answer,
and only while the machine has memory to spare.
"""

import atexit
import os
import re
import subprocess
import sys
import threading
import time

# After the last answer; a player who is away does not keep the memory in use.
IDLE_SECONDS = 120
# Free memory of the whole machine. Starting needs more than staying, so that
# a child's own memory does not end it again.
START_FREE_MB = 400
KEEP_FREE_MB = 300
CHECK_SECONDS = 5
# A child that is still importing after this long is not worth waiting for.
START_SECONDS = 20

# What the child imports ahead, by the provider of the call.
_PACKAGES = {"openai": "openai", "legacy": "openai", "lmstudio": "openai",
             "gemini": "gemini", "claude": "http"}

_SECRET_NAME = re.compile("KEY|TOKEN|SECRET|PASSW|CREDENTIAL", re.IGNORECASE)

_lock = threading.Lock()
_waiting = None
# True while an update replaces the packages that a child would load.
_held = False


def environment():
    """The environment a waiting child is started with: no key, no token."""
    return {name: value for name, value in os.environ.items() if not _SECRET_NAME.search(name)}


def withheld():
    """What ``environment`` leaves out, as it is now: sent with the request."""
    return {name: value for name, value in os.environ.items() if _SECRET_NAME.search(name)}


def free_mb():
    """Memory the machine can still give out, in MB; None when unknown."""
    try:
        if sys.platform == "win32":
            import ctypes

            class Status(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                    (name, ctypes.c_ulonglong) for name in (
                        "total", "available", "page_total", "page_available",
                        "virtual_total", "virtual_available", "extended")]

            status = Status(length=ctypes.sizeof(Status))
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return None
            return status.available // 2**20
        with open("/proc/meminfo", encoding="ascii") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, AttributeError):
        pass
    return None


def _spare(megabytes):
    """Unknown counts as too little: then every call runs as before."""
    free = free_mb()
    return free is not None and free >= megabytes


class WaitingChild:
    def __init__(self, process, reader, key):
        self.process = process
        self.reader = reader
        self.key = key
        self.started = self.last_used = time.monotonic()
        self.taken = threading.Event()

    def usable(self, key):
        return (
            self.key == key and self.process.poll() is None and not self.reader.finished
            and (self.reader.ready or time.monotonic() - self.started < START_SECONDS)
        )

    def stop(self):
        """End it at once: it holds nothing, so nothing can be lost."""
        self.taken.set()
        try:
            self.process.kill()
        except OSError:
            pass
        for stream in (self.process.stdin, self.process.stdout):
            if stream is self.process.stdout and self.reader.is_alive():
                self.reader.join(timeout=1)
            try:
                stream.close()
            except (OSError, ValueError, AttributeError):
                pass
        try:
            self.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass


def _key(provider):
    from utils.provider_gateway import gateway

    return (_PACKAGES.get(provider), sys.executable, os.getcwd(),
            os.environ.get("NEQ_DATA_DIR"), gateway())


def prepare(provider, start):
    """Have one child waiting for the next call to ``provider``.

    ``start(packages)`` returns its (process, reader). Never raises: without a
    waiting child the next call starts its own.
    """
    global _waiting
    if provider not in _PACKAGES or IDLE_SECONDS <= 0:
        return
    stale = None
    with _lock:
        if _held:
            return
        try:
            key = _key(provider)
        except Exception:
            # The folder cannot be read just now. An answer may be on its way.
            return
        if _waiting is not None:
            if _waiting.usable(key):
                _waiting.last_used = time.monotonic()
                return
            stale, _waiting = _waiting, None
        try:
            if _spare(START_FREE_MB):
                child = WaitingChild(*start(key[0]), key)
                _waiting = child
                threading.Thread(target=_watch, args=(child,), name="waiting-child", daemon=True).start()
        except Exception:
            # The call that is running now must not feel it.
            pass
    if stale is not None:
        stale.stop()


def take(provider):
    """The waiting child for this call, or None. It is no longer waiting then."""
    global _waiting
    with _lock:
        child, _waiting = _waiting, None
    if child is None:
        return None
    try:
        usable = child.usable(_key(provider))
    except Exception:
        usable = False
    if not usable:
        child.stop()
        return None
    child.taken.set()
    return child


def drop():
    """End the waiting child: settings, provider or key changed, or the game ends."""
    global _waiting
    with _lock:
        child, _waiting = _waiting, None
    if child is not None:
        child.stop()


def hold():
    """End the waiting child and start no other until ``release``: Windows
    replaces no library that a running process has open."""
    global _held
    with _lock:
        _held = True
    drop()


def release():
    global _held
    with _lock:
        _held = False


def _watch(child):
    """End ``child`` when nobody needed it for a while or memory runs short."""
    global _waiting
    while True:
        left = child.last_used + IDLE_SECONDS - time.monotonic()
        if child.taken.wait(max(0, min(left, CHECK_SECONDS))):
            return
        if time.monotonic() - child.last_used >= IDLE_SECONDS or not _spare(KEEP_FREE_MB):
            break
    with _lock:
        if _waiting is not child:
            return
        _waiting = None
    child.stop()


atexit.register(drop)
