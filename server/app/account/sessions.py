"""Sign-in sessions: the cookie token and its server-side record.

The browser gets an opaque random token in the blink_session cookie;
the record (token -> user, expiry) lives in data/accounts/sessions.json
(directory 0700, file 0600, like the Blink token cache). Sessions are
server-side so an admin disabling an account or a password change can
end them, and the token itself never appears in the users file.
"""

import json
import logging
import os
import secrets
import tempfile
import threading
import time
from typing import Any

log = logging.getLogger("account.sessions")

COOKIE_NAME = "blink_session"
MAX_SESSIONS = 200  # oldest are evicted beyond this

_lock = threading.Lock()


def sessions_path() -> str:
    from .store import accounts_dir

    return os.path.join(accounts_dir(), "sessions.json")


def _read() -> list[dict[str, Any]]:
    try:
        with open(sessions_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return []
    except (json.JSONDecodeError, OSError):
        return []
    return data.get("sessions", []) if isinstance(data, dict) else []


def _write(sessions: list[dict[str, Any]]) -> None:
    from . import store

    store.ensure_dirs()
    directory = os.path.dirname(sessions_path())
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".sessions-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "sessions": sessions}, fh, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, sessions_path())
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _purge_expired(sessions: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    return [s for s in sessions if s.get("expires_at", 0) > now]


def create_session(user_id: str, session_days: int) -> str:
    now = time.time()
    token = secrets.token_urlsafe(32)
    with _lock:
        sessions = _purge_expired(_read(), now)
        sessions = sorted(sessions, key=lambda s: s.get("created_at", 0))
        if len(sessions) >= MAX_SESSIONS:
            sessions = sessions[-(MAX_SESSIONS - 1):]
        sessions.append(
            {
                "token": token,
                "user_id": user_id,
                "created_at": now,
                "expires_at": now + session_days * 86400,
                "last_seen_at": now,
            }
        )
        _write(sessions)
    log.info("session created for user %s (%d days)", user_id, session_days)
    return token


def resolve(token: str) -> dict[str, Any] | None:
    """The session record for a token, or None when missing or expired."""
    if not token:
        return None
    now = time.time()
    with _lock:
        sessions = _read()
        kept = _purge_expired(sessions, now)
        hit = next((s for s in kept if secrets.compare_digest(s["token"], token)), None)
        if hit is not None:
            hit["last_seen_at"] = now
        if len(kept) != len(sessions):  # only rewrite when something expired
            _write(kept)
        return hit


def destroy_session(token: str) -> bool:
    with _lock:
        sessions = _read()
        kept = [s for s in sessions if not secrets.compare_digest(s["token"], token)]
        if len(kept) == len(sessions):
            return False
        _write(kept)
        return True


def destroy_other_sessions(token: str, user_id: str) -> int:
    """End the user's other sessions (after a password change)."""
    with _lock:
        sessions = _read()
        kept = [
            s
            for s in sessions
            if secrets.compare_digest(s["token"], token) or s.get("user_id") != user_id
        ]
        removed = len(sessions) - len(kept)
        if removed:
            _write(kept)
        return removed


def destroy_user_sessions(user_id: str) -> int:
    """End every session of a user (after disabling or deleting)."""
    with _lock:
        sessions = _read()
        kept = [s for s in sessions if s.get("user_id") != user_id]
        removed = len(sessions) - len(kept)
        if removed:
            _write(kept)
        return removed