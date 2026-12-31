"""Alert settings for the whole system, as JSON in data/settings.json.

The admin's part is the ntfy server and the low battery level. "enabled",
"events" and "quiet_hours" date from when alerts were the same for
everyone: they are no longer changed here, and are the starting choices of
anyone who has not made their own (people.py). An old "topic" is ignored,
because each person now has a private one (phones.py).

Convention (important for parallel work): settings.json is a shared file
with one top-level key per feature. This module owns the "notifications"
key only. It reads the whole file, replaces only its own namespace and
writes it back atomically, so another feature (for example the AI
settings) can keep its own top-level key in the same file.
Nothing else in the app should import this module's internals; the
endpoints in api.py are the interface.
"""

import json
import logging
import os
import re
import tempfile
import threading
from typing import Any

log = logging.getLogger("notifications.settings")

DATA_DIR = os.environ.get("DATA_DIR", "/data")
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
NAMESPACE = "notifications"

TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

# Event types the poller produces, plus AI categories shown
# as separate toggles (person/vehicle). See poller.py for the rule.
EVENT_TYPES = ("motion", "armed", "low_battery")
EVENT_CATEGORIES = ("person", "vehicle")

DEFAULTS: dict[str, Any] = {
    "enabled": True,
    # ntfy server. Empty means use the NTFY_URL environment variable,
    # then the compose default below.
    "ntfy_url": "",
    # ntfy basic-auth credentials (the server runs with default access
    # deny). NTFY_USER / NTFY_PASSWORD environment variables take
    # precedence; these are the fallback. Prefer the environment: the
    # password then never touches this file. See ntfy.auth_header.
    "ntfy_user": "",
    "ntfy_password": "",
    "events": {
        "motion": True,
        "armed": True,
        "low_battery": True,
        "person": True,
        "vehicle": True,
    },
    "battery_threshold_pct": 20,
    "quiet_hours": {"enabled": False, "start": "23:00", "end": "06:30"},
}

# Used when neither the settings file nor NTFY_URL names a server.
# This is the ntfy service in docker-compose.yml (port 80 inside the
# compose network).
DEFAULT_NTFY_URL = "http://ntfy:80"

_lock = threading.Lock()


def _default() -> dict[str, Any]:
    return json.loads(json.dumps(DEFAULTS))  # deep copy


def _read_file() -> dict[str, Any]:
    """The whole settings.json as a dict. Empty when missing or unreadable."""
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, OSError):
        # Do not lose another feature's data silently: keep a copy and start clean.
        try:
            backup = SETTINGS_FILE + ".corrupt"
            os.replace(SETTINGS_FILE, backup)
            log.error("settings.json was unreadable; copied to %s", backup)
        except OSError:
            pass
        return {}


def _write_file(data: dict[str, Any]) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=DATA_DIR, prefix=".settings-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        os.replace(tmp, SETTINGS_FILE)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def get_settings() -> dict[str, Any]:
    """Stored notifications settings merged over the defaults."""
    with _lock:
        stored = _read_file().get(NAMESPACE) or {}
    merged = _merge(_default(), stored)
    for key in ("events", "quiet_hours"):  # damaged by hand
        if not isinstance(merged[key], dict):
            merged[key] = _default()[key]
    return merged


def _merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    """Deep-merge dicts; other values in extra replace base."""
    out = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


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
    log.info("notification settings updated")
    return merged


def _validate(patch: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(patch, dict):
        raise ValueError("Body must be a JSON object.")
    clean: dict[str, Any] = {}

    if "enabled" in patch:
        clean["enabled"] = bool(patch["enabled"])

    if "ntfy_url" in patch:
        url = (patch["ntfy_url"] or "").strip()
        if url and not re.match(r"^https?://", url):
            raise ValueError("ntfy_url must start with http:// or https://.")
        clean["ntfy_url"] = url

    for key in ("ntfy_user", "ntfy_password"):
        if key in patch:
            value = patch[key]
            if value is not None and not isinstance(value, str):
                raise ValueError(f"{key} must be a string.")
            clean[key] = (value or "").strip()

    if "events" in patch:
        events = patch["events"]
        if not isinstance(events, dict):
            raise ValueError("events must be an object of true/false toggles.")
        bad = set(events) - set(EVENT_TYPES) - set(EVENT_CATEGORIES)
        if bad:
            raise ValueError(f"Unknown event toggles: {', '.join(sorted(bad))}.")
        clean["events"] = {k: bool(v) for k, v in events.items()}

    if "battery_threshold_pct" in patch:
        value = patch["battery_threshold_pct"]
        if not isinstance(value, (int, float)) or not 1 <= value <= 100:
            raise ValueError("battery_threshold_pct must be a number from 1 to 100.")
        clean["battery_threshold_pct"] = int(value)

    if "quiet_hours" in patch:
        clean["quiet_hours"] = validate_quiet_hours(patch["quiet_hours"])

    unknown = set(clean) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"Unknown settings keys: {', '.join(sorted(unknown))}.")
    return clean


def validate_quiet_hours(qh: Any) -> dict[str, Any]:
    if not isinstance(qh, dict):
        raise ValueError("quiet_hours must be an object.")
    out: dict[str, Any] = {}
    if "enabled" in qh:
        out["enabled"] = bool(qh["enabled"])
    for key in ("start", "end"):
        if key in qh:
            if not TIME_RE.match(str(qh[key] or "")):
                raise ValueError(f"quiet_hours.{key} must be HH:MM in 24-hour time.")
            out[key] = str(qh[key])
    return out


def ntfy_url(settings: dict[str, Any] | None = None) -> str:
    """The ntfy server URL: settings value, then NTFY_URL env, then compose default."""
    settings = settings or get_settings()
    return (
        (settings.get("ntfy_url") or "").strip()
        or os.environ.get("NTFY_URL", "").strip()
        or DEFAULT_NTFY_URL
    )


def in_quiet_hours(qh: dict[str, Any], now_local=None) -> bool:
    """True when the current local time is inside a quiet hours window.

    The window may wrap past midnight (23:00 to 06:30).
    """
    if not qh.get("enabled"):
        return False
    try:
        start_h, start_m = map(int, str(qh.get("start", "00:00")).split(":"))
        end_h, end_m = map(int, str(qh.get("end", "00:00")).split(":"))
    except ValueError:
        return False
    now_local = now_local or __import__("datetime").datetime.now()
    minutes_now = now_local.hour * 60 + now_local.minute
    start = start_h * 60 + start_m
    end = end_h * 60 + end_m
    if start <= end:
        return start <= minutes_now < end
    return minutes_now >= start or minutes_now < end