"""Recording settings, stored as JSON in data/settings.json.

Convention (important for parallel work): settings.json is a shared
file with one top-level key per feature. This module owns the
"recording" key only. It reads the whole file, replaces only its own
namespace and writes it back atomically, so another feature (the
notifications settings, for example) keeps its own top-level key.

Shape (recording key):

  auto_cache: {
    enabled: bool,           auto-queue new clips without a schedule
    cameras: [str]           camera names to auto-cache; empty means
                             every camera
  }
  schedules: [               watch windows: auto-download clips as
                             they appear during set hours
    {camera: str,
     enabled: bool,          default true
     days: [0-6],            weekdays on which to watch; empty or
                             missing means every day (0 = Monday)
     start: "HH:MM",
     end: "HH:MM"}           end before start means the window runs
                             past midnight, e.g. 22:00 - 06:00
  ]
  cache: {
    max_gb: number or null   cap on cached data in GB; null means no
                             size cap
    max_clips: int           cap on the number of cached clips; 0
                             means no count cap
    cleanup_interval_min: number   how often the scheduler checks the
                             caps (default 15)
  }

Runtime state (the eviction list and the last cleanup result) is not
kept here; it lives in RecordingState (state.py) so settings.json
holds only what the user set.
"""

import json
import os
import tempfile
import threading

from . import settings

DEFAULTS = {
    # Auto-cache new clips as they appear on the sync module
    # (on by default; the Settings toggle turns it
    # off). Empty cameras means "all cameras".
    "auto_cache": {"enabled": True, "cameras": []},
    "schedules": [],
    "cache": {
        "max_gb": 50,
        "max_clips": 0,
        "cleanup_interval_min": 15,
    },
}

VALID_DAYS = set(range(7))


class SettingsError(ValueError):
    """Raised when a PUT would leave the recording settings invalid."""


def _deep_merge(base, overlay):
    out = json.loads(json.dumps(base))
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _valid_time(text):
    if not isinstance(text, str):
        return False
    parts = text.split(":")
    if len(parts) != 2:
        return False
    try:
        hh, mm = int(parts[0]), int(parts[1])
    except ValueError:
        return False
    return 0 <= hh <= 23 and 0 <= mm <= 59


def validate(data):
    """Check a full recording settings dict; raise SettingsError with a
    readable message on the first problem."""
    if not isinstance(data, dict):
        raise SettingsError("recording settings must be an object")

    auto = data.get("auto_cache") or {}
    if not isinstance(auto, dict):
        raise SettingsError("auto_cache must be an object")
    if not isinstance(auto.get("enabled", False), bool):
        raise SettingsError("auto_cache.enabled must be true or false")
    cameras = auto.get("cameras", [])
    if not isinstance(cameras, list) or any(
        not isinstance(c, str) or not c.strip() for c in cameras
    ):
        raise SettingsError("auto_cache.cameras must be a list of camera names")

    schedules = data.get("schedules") or []
    if not isinstance(schedules, list):
        raise SettingsError("schedules must be a list")
    for i, sched in enumerate(schedules):
        where = f"schedules[{i}]"
        if not isinstance(sched, dict):
            raise SettingsError(f"{where} must be an object")
        camera = sched.get("camera")
        if not isinstance(camera, str) or not camera.strip():
            raise SettingsError(f"{where} needs a camera name")
        if not isinstance(sched.get("enabled", True), bool):
            raise SettingsError(f"{where}.enabled must be true or false")
        days = sched.get("days") or []
        if not isinstance(days, list) or any(d not in VALID_DAYS for d in days):
            raise SettingsError(
                f"{where}.days must be a list of weekdays 0 (Mon) to 6 (Sun)"
            )
        if not _valid_time(sched.get("start")):
            raise SettingsError(f"{where}.start must be a time like \"08:00\"")
        if not _valid_time(sched.get("end")):
            raise SettingsError(f"{where}.end must be a time like \"18:00\"")

    cache = data.get("cache") or {}
    if not isinstance(cache, dict):
        raise SettingsError("cache must be an object")
    max_gb = cache.get("max_gb")
    if max_gb is not None:
        if not isinstance(max_gb, (int, float)) or isinstance(max_gb, bool) \
                or max_gb <= 0:
            raise SettingsError("cache.max_gb must be a positive number or null")
    max_clips = cache.get("max_clips", 0)
    if not isinstance(max_clips, int) or isinstance(max_clips, bool) \
            or max_clips < 0:
        raise SettingsError("cache.max_clips must be 0 (no cap) or a positive count")
    interval = cache.get("cleanup_interval_min", 15)
    if not isinstance(interval, (int, float)) or isinstance(interval, bool) \
            or interval <= 0:
        raise SettingsError("cache.cleanup_interval_min must be a positive number of minutes")

    return data


class RecordingSettingsStore:
    """Reads and writes the "recording" key of the shared settings file.

    Writes re-read the file first so a concurrent write from another
    feature's module (its own key, same file) is not lost, then write
    the merged result atomically via a temp file in the same folder.
    """

    def __init__(self, path=None):
        self.path = path or settings.settings_file()
        self._lock = threading.Lock()

    def load(self):
        with self._lock:
            raw = None
            try:
                with open(self.path, encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    raw = data.get("recording")
            except (OSError, ValueError):
                raw = None
            return _deep_merge(DEFAULTS, raw) if isinstance(raw, dict) \
                else json.loads(json.dumps(DEFAULTS))

    def update(self, patch):
        """Merge patch over the stored settings, validate, and write.
        Returns the new settings. Raises SettingsError if invalid (the
        file is left untouched)."""
        if not isinstance(patch, dict):
            raise SettingsError("settings patch must be an object")
        with self._lock:
            current = None
            try:
                with open(self.path, encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    current = data
            except (OSError, ValueError):
                current = {}
            if not isinstance(current, dict):
                current = {}

            existing = current.get("recording")
            if not isinstance(existing, dict):
                existing = {}
            # Merge over the defaults so a patch never drops keys the
            # user has not set but load() would return.
            merged = _deep_merge(_deep_merge(DEFAULTS, existing), patch)
            validate(merged)

            current["recording"] = merged
            directory = os.path.dirname(self.path) or "."
            os.makedirs(directory, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=directory, prefix=".settings-",
                                       suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(current, f, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, self.path)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            return merged