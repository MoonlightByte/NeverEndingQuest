"""Best-effort OS-backed secret storage for local operator credentials.

When an OS keyring is available (Windows Credential Manager, macOS Keychain,
etc.) provider keys are kept there and never in the game's JSON settings file.
On systems without one, secrets are written to user_settings.json (owner-only
where the file system supports it) so they survive a restart (#1399).
"""

from __future__ import annotations

import logging


_SERVICE_NAME = "NeverEndingQuest"
_session_secrets = {}
_warned_about_keyring = False


def _keyring():
    """Return the optional keyring module, or None when no backend is usable."""
    global _warned_about_keyring
    try:
        import keyring

        keyring.get_keyring()
        return keyring
    except Exception:
        if not _warned_about_keyring:
            logging.getLogger(__name__).warning(
                "No OS credential store is available; provider keys stay in "
                "user_settings.json (owner-only, gitignored). Install the "
                "'keyring' package to use your OS credential manager instead."
            )
            _warned_about_keyring = True
        return None


def durable_store_available():
    """True when an OS credential store is usable (#1399 G3). False means a
    saved key is kept in user_settings.json, which Settings tells the player."""
    return _keyring() is not None


def get_secret(name):
    """Return a stored secret without ever logging it."""
    keyring = _keyring()
    if keyring is not None:
        try:
            value = keyring.get_password(_SERVICE_NAME, name)
            if value:
                return value
        except Exception:
            pass
    return _session_secrets.get(name)


def drop_waiting_child():
    """End a provider child that waits for the next call: what it was started
    under has changed. Imports nothing; without such a child it does nothing."""
    import sys
    waiting = sys.modules.get("utils.capture.waiting_child")
    drop = getattr(waiting, "drop", None)  # none yet while the module is still being loaded, and then no child either
    if drop is not None:
        drop()


def set_secret(name, value):
    """Store a secret in the OS keyring, falling back to this process only.

    Returns True only when the value reached a store that outlives this
    process. A False return means the secret is memory-only, and the caller
    MUST keep its own durable copy -- discarding it would lose the user's
    credential at the next restart.
    """
    value = (value or "").strip()
    if not value:
        delete_secret(name)
        return True
    drop_waiting_child()

    keyring = _keyring()
    if keyring is not None:
        try:
            keyring.set_password(_SERVICE_NAME, name, value)
            _session_secrets.pop(name, None)
            return True
        except Exception:
            pass
    _session_secrets[name] = value
    return False


def delete_secret(name):
    """Remove a secret from both the OS keyring and this process."""
    drop_waiting_child()
    _session_secrets.pop(name, None)
    keyring = _keyring()
    if keyring is not None:
        try:
            keyring.delete_password(_SERVICE_NAME, name)
        except Exception:
            # Missing entries and unavailable backends are both safe no-ops.
            pass
