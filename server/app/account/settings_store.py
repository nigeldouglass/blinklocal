"""Global app settings, stored as JSON in data/settings.json.

Same convention as the notifications module: settings.json is a shared
file with one top-level key per feature. This module owns the "app"
namespace only (settings that do not belong to any other module:
session lifetime, auth enforcement, login lockout, re-login backoff,
email masking). notifications, clips and ai keep their own keys; the
file is read, only "app" is replaced, and it is written back atomically.

DATA_DIR is read on every call (not at import) so tests can point the
module at a temporary directory.
"""

import json
import logging
import os
import tempfile
import threading
import time
from typing import Any

log = logging.getLogger("account.settings")

NAMESPACE = "app"

DEFAULTS: dict[str, Any] = {
    # How long a sign-in cookie lasts (days).
    "session_days": 30,
    # When true, /api routes need a signed-in user (401 without one).
    # Fail closed: on by default. The gate only engages once at least
    # one user exists, so a fresh install is never locked out before
    # the admin is bootstrapped; it engages immediately after that.
    "enforce_auth": True,
    # When true, X-Forwarded-For is trusted for login lockout keys.
    # Only enable when a trusted reverse proxy sets the header and
    # clients cannot supply it directly; the socket peer is used
    # otherwise, so lockouts cannot be evaded by rotating the header.
    "trusted_proxy": False,
    # Login rate limiting: at most this many failed sign-ins per IP
    # within the window, then a lockout of this many minutes.
    "login_max_attempts": 10,
    "login_lockout_minutes": 5,
    # Minimum seconds between two Blink re-login attempts, so a bad
    # password cannot hammer Blink's servers into a lockout.
    "relogin_backoff_seconds": 60,
    # Mask the Blink account email in API responses.
    "mask_email": True,
}

_lock = threading.Lock()


def data_dir() -> str:
    return os.environ.get("DATA_DIR", "/data")


def settings_path() -> str:
    return os.path.join(data_dir(), "settings.json")


def _default() -> dict[str, Any]:
    return json.loads(json.dumps(DEFAULTS))


def _read_file() -> dict[str, Any]:
    """The whole settings.json as a dict. Empty when missing or unreadable."""
    try:
        with open(settings_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, OSError):
        # Do not lose another feature's data silently: keep a copy, start clean.
        try:
            backup = settings_path() + ".corrupt"
            os.replace(settings_path(), backup)
            log.error("settings.json was unreadable; copied to %s", backup)
        except OSError:
            pass
        return {}


def _write_file(data: dict[str, Any]) -> None:
    directory = data_dir()
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".settings-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        os.replace(tmp, settings_path())
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    """Deep-merge dicts; other values in extra replace base."""
    out = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


# Tiny mtime cache so the gate middleware can check settings per request
# without re-reading the file every time.
_cache: dict[str, Any] = {"mtime": None, "settings": None}


def get_settings() -> dict[str, Any]:
    """Stored app settings merged over the defaults. Never raises."""
    path = settings_path()
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = None
    with _lock:
        if _cache["settings"] is not None and _cache["mtime"] == mtime:
            return _cache["settings"]
        stored = _read_file().get(NAMESPACE) or {}
        settings = _merge(_default(), stored)
        _cache.update({"mtime": mtime, "settings": settings})
        return settings


def update_settings(patch: dict[str, Any]) -> dict[str, Any]:
    """Validate and merge a patch into the stored settings.

    Keeps any other top-level keys in settings.json untouched. Raises
    ValueError with a clear message on an invalid patch.
    """
    patch = _validate(patch)
    with _lock:
        data = _read_file()
        stored = data.get(NAMESPACE) or {}
        merged = _merge(_merge(_default(), stored), patch)
        data[NAMESPACE] = merged
        _write_file(data)
        _cache["mtime"] = None  # force a re-read on the next get_settings()
    log.info("app settings updated")
    return merged


def _validate(patch: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(patch, dict):
        raise ValueError("Body must be a JSON object.")
    clean: dict[str, Any] = {}

    if "session_days" in patch:
        value = patch["session_days"]
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 365:
            raise ValueError("session_days must be a whole number from 1 to 365.")
        clean["session_days"] = value

    if "enforce_auth" in patch:
        clean["enforce_auth"] = bool(patch["enforce_auth"])

    if "trusted_proxy" in patch:
        clean["trusted_proxy"] = bool(patch["trusted_proxy"])

    if "login_max_attempts" in patch:
        value = patch["login_max_attempts"]
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 100:
            raise ValueError("login_max_attempts must be a whole number from 1 to 100.")
        clean["login_max_attempts"] = value

    if "login_lockout_minutes" in patch:
        value = patch["login_lockout_minutes"]
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not 1 <= value <= 1440:
            raise ValueError("login_lockout_minutes must be a number from 1 to 1440.")
        clean["login_lockout_minutes"] = int(value)

    if "relogin_backoff_seconds" in patch:
        value = patch["relogin_backoff_seconds"]
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 <= value <= 3600:
            raise ValueError("relogin_backoff_seconds must be a number from 0 to 3600.")
        clean["relogin_backoff_seconds"] = int(value)

    if "mask_email" in patch:
        clean["mask_email"] = bool(patch["mask_email"])

    unknown = set(patch) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"Unknown settings keys: {', '.join(sorted(unknown))}.")
    return clean