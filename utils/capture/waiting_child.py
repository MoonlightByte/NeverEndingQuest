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
"""

import atexit
import os
import re
import subprocess
import sys
import threading
import time

# A player who is away does not keep the memory in use.
IDLE_SECONDS = 600
# A child that is still importing after this long is not worth waiting for.
START_SECONDS = 20

# What the child imports ahead, by the provider of the call.
_PACKAGES = {"openai": "openai", "legacy": "openai", "lmstudio": "openai",
             "gemini": "gemini", "claude": "http"}

_SECRET_NAME = re.compile("KEY|TOKEN|SECRET|PASSW|CREDENTIAL", re.IGNORECASE)

_lock = threading.Lock()
_waiting = None


def environment():
    """The environment a waiting child is started with: no key, no token."""
    return {name: value for name, value in os.environ.items() if not _SECRET_NAME.search(name)}


def withheld():
    """What ``environment`` leaves out, as it is now: sent with the request."""
    return {name: value for name, value in os.environ.items() if _SECRET_NAME.search(name)}


class WaitingChild:
    def __init__(self, process, reader, key):
        self.process = process
        self.reader = reader
        self.key = key
        self.started = time.monotonic()
        self.timer = None

    def usable(self, key):
        return (
            self.key == key and self.process.poll() is None and not self.reader.finished
            and (self.reader.ready or time.monotonic() - self.started < START_SECONDS)
        )

    def stop(self):
        """End it at once: it holds nothing, so nothing can be lost."""
        if self.timer is not None:
            self.timer.cancel()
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
        key = _key(provider)
        if _waiting is not None:
            if _waiting.usable(key):
                return
            stale, _waiting = _waiting, None
        try:
            child = WaitingChild(*start(key[0]), key)
            child.timer = threading.Timer(IDLE_SECONDS, _drop_idle, args=(child,))
            child.timer.daemon = True
            child.timer.start()
            _waiting = child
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
    if not child.usable(_key(provider)):
        child.stop()
        return None
    child.timer.cancel()
    return child


def drop():
    """End the waiting child: settings, provider or key changed, or the game ends."""
    global _waiting
    with _lock:
        child, _waiting = _waiting, None
    if child is not None:
        child.stop()


def _drop_idle(child):
    global _waiting
    with _lock:
        if _waiting is not child:
            return
        _waiting = None
    child.stop()


atexit.register(drop)
