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
and only while the machine, and the game's own control group, have memory to
spare.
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
# Free memory of the machine, or of the game's own control group when that is
# less. Starting needs more than staying, so that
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


def _number(path):
    """The number in a file; None for "max" or a file that is not there."""
    try:
        with open(path, encoding="ascii") as f:
            return int(f.read())
    except (OSError, ValueError):
        return None


def _group_free_mb():
    """What the control groups of this process still allow, in MB; None without
    a limit. A hosted game can have a limit far below the machine's memory."""
    try:
        with open("/proc/self/cgroup", encoding="ascii") as f:
            groups = [line.rstrip("\n").split(":", 2) for line in f]
    except (OSError, ValueError):
        return None
    free = None
    for _group, controllers, path in groups:
        if controllers == "":
            root, limits = "/sys/fs/cgroup", ("memory.max", "memory.high")
            used, cache = "memory.current", "inactive_file"
        elif "memory" in controllers.split(","):
            root, limits = "/sys/fs/cgroup/memory", ("memory.limit_in_bytes",)
            used, cache = "memory.usage_in_bytes", "total_inactive_file"
        else:
            continue
        # A limit above this group holds for it too. In a container the path
        # may name a folder that only the host sees; its own is the root then.
        names = [name for name in path.split("/") if name]
        if ".." in names:
            names = []
        for depth in range(len(names), -1, -1):
            folder = "/".join([root, *names[:depth]])
            allowed = [n for n in (_number(folder + "/" + name) for name in limits) if n is not None]
            if not allowed:
                continue
            in_use = _number(folder + "/" + used)
            if in_use is None:
                return 0  # a limit, but not how near it is
            # File cache that the kernel gives back counts as free.
            try:
                with open(folder + "/memory.stat", encoding="ascii") as f:
                    in_use -= next((int(line.split()[1]) for line in f if line.split()[0] == cache), 0)
            except (OSError, ValueError, IndexError):
                pass
            left = max(0, min(allowed) - in_use) // 2**20
            free = left if free is None else min(free, left)
    return free


def free_mb():
    """Memory this game can still get, in MB; None when unknown."""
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
                    machine, group = int(line.split()[1]) // 1024, _group_free_mb()
                    return machine if group is None else min(machine, group)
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
        """End it at once: it holds nothing, so nothing can be lost. Never raises, and one step that fails keeps no
        other from being done."""
        self.taken.set()
        try:
            self.process.kill()
        except Exception:
            pass  # its stdin closes below, and that ends it too
        for stream in (self.process.stdin, self.process.stdout):
            try:
                if stream is self.process.stdout and self.reader.is_alive():
                    self.reader.join(timeout=1)
                stream.close()
            except Exception:
                pass
        try:
            self.process.wait(timeout=1)
        except Exception:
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
    """End the waiting child: settings, provider or key changed, or the game ends.
    Never raises: what the player changes does not depend on it. From the first
    line on no call can take that child any more."""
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
