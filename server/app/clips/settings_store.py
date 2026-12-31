"""Thumbnail settings, stored as JSON in data/settings.json.

Same convention as recording/settings_store.py: the file is shared
between features, one top-level key per feature, and this module owns
the "clips" key only. Reads re-read the file and writes merge the
whole file back, so another feature's key in the same file survives.

Shape:

  {"clips": {
     "thumbnail": {
       "mode": "movement",        "movement" picks a frame from the
                                  busiest part of the clip, "time" uses
                                  the two values below
       "offset_seconds": 3.0,     seconds into the clip to grab the
                                  frame from; the value the gallery
                                  tile still is cut at
       "short_clips_midpoint": true,   clips under 10 s take the
                                  midpoint instead of the offset
       "auto": true               generate a thumbnail as each clip
                                  is downloaded
     }
  }}

The defaults come from the environment (clips/settings.py), so an
operator who set THUMBNAIL_OFFSET_SECONDS keeps that value until
someone changes it in the app. The app's choice then wins: the whole
point of this module is that the value picked in Settings sticks
instead of resetting to the default on the next page load.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading

from .. import config
from . import settings as clip_settings

# Offset bounds. The gallery wants a frame with motion in it, so a
# minute in is already past any useful clip; beyond that it is a typo.
MODES = ("movement", "time")
MIN_OFFSET_SECONDS = 0.0
MAX_OFFSET_SECONDS = 60.0
BUILT_IN_OFFSET = 3.0


def _chosen_mode(stored) -> str:
    """The mode for a file that has none, from before there was a choice.

    Somebody who moved the time, or turned the middle of short clips
    off, picked how pictures are made and keeps that. So does an
    operator with THUMBNAIL_OFFSET_SECONDS set. Everyone else gets the
    default."""
    thumb = stored.get("thumbnail") if isinstance(stored, dict) else None
    thumb = thumb if isinstance(thumb, dict) else {}
    picked = (
        "THUMBNAIL_OFFSET_SECONDS" in os.environ
        or thumb.get("offset_seconds", BUILT_IN_OFFSET) != BUILT_IN_OFFSET
        or thumb.get("short_clips_midpoint", True) is not True
    )
    return "time" if picked else "movement"


class SettingsError(ValueError):
    """Raised for a patch that would leave the settings unusable."""


def settings_file() -> str:
    return os.environ.get(
        "CLIPS_SETTINGS_FILE",
        os.path.join(config.DATA_DIR, "settings.json"),
    )


def _defaults(stored=None) -> dict:
    """Where a value comes from when nobody has set one.

    The offset starts from the environment so an operator who set
    THUMBNAIL_OFFSET_SECONDS keeps it. The other two have no env var:
    they default to what the code has always done (short clips take
    the midpoint, thumbnails are made as clips arrive).
    """
    return {
        "thumbnail": {
            "mode": _chosen_mode(stored),
            "offset_seconds": float(clip_settings.THUMBNAIL_OFFSET_SECONDS),
            "short_clips_midpoint": True,
            "auto": True,
        },
    }


def validate(data: dict) -> dict:
    """Check the shape and bounds, returning the value unchanged."""
    if not isinstance(data, dict):
        raise SettingsError("settings must be an object")
    thumb = data.get("thumbnail")
    if thumb is None:
        raise SettingsError("thumbnail settings are missing")
    if not isinstance(thumb, dict):
        raise SettingsError("thumbnail settings must be an object")

    allowed = {"mode", "offset_seconds", "short_clips_midpoint", "auto"}
    unknown = set(thumb) - allowed
    if unknown:
        raise SettingsError(
            "unknown thumbnail setting: " + ", ".join(sorted(unknown))
        )

    if "mode" in thumb and thumb["mode"] not in MODES:
        raise SettingsError(
            "thumbnail.mode must be one of " + ", ".join(MODES))

    offset = thumb.get("offset_seconds")
    if not isinstance(offset, (int, float)) or isinstance(offset, bool):
        raise SettingsError("thumbnail.offset_seconds must be a number")
    if not MIN_OFFSET_SECONDS <= float(offset) <= MAX_OFFSET_SECONDS:
        raise SettingsError(
            "thumbnail.offset_seconds must be between "
            f"{MIN_OFFSET_SECONDS:g} and {MAX_OFFSET_SECONDS:g}"
        )

    for key in ("short_clips_midpoint", "auto"):
        if key in thumb and not isinstance(thumb[key], bool):
            raise SettingsError(f"thumbnail.{key} must be true or false")

    return data


def _deep_merge(base: dict, extra) -> dict:
    out = dict(base)
    if isinstance(extra, dict):
        for key, value in extra.items():
            if isinstance(value, dict) and isinstance(out.get(key), dict):
                out[key] = _deep_merge(out[key], value)
            else:
                out[key] = value
    return out


class ClipSettingsStore:
    """Reads and writes the "clips" key of the shared settings file."""

    def __init__(self, path=None):
        self.path = path or settings_file()
        self._lock = threading.Lock()

    def load(self) -> dict:
        with self._lock:
            raw = None
            try:
                with open(self.path, encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    raw = data.get("clips")
            except (OSError, ValueError):
                raw = None
            merged = _deep_merge(_defaults(raw), raw)
            try:
                validate(merged)
            except SettingsError:
                # A hand-edited file must not take the app down; fall
                # back to the environment defaults.
                merged = _defaults()
            return merged

    def update(self, patch) -> dict:
        """Merge patch over what is stored, validate, write atomically.
        Returns the new settings. Raises SettingsError if invalid, and
        leaves the file untouched."""
        if not isinstance(patch, dict):
            raise SettingsError("settings patch must be an object")
        with self._lock:
            current = self._read_file()
            existing = current.get("clips")
            if not isinstance(existing, dict):
                existing = {}
            asked = _deep_merge(existing, patch)
            merged = _deep_merge(_defaults(asked), asked)
            validate(merged)

            current["clips"] = merged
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

    def _read_file(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}


_store = None
_store_lock = threading.Lock()


def _get_store() -> ClipSettingsStore:
    """Built on first use, not at import, so a test that points
    CLIPS_SETTINGS_FILE at a temp file before calling gets it. Rebuilt
    if the path changes between calls."""
    global _store
    path = settings_file()
    with _store_lock:
        if _store is None or _store.path != path:
            _store = ClipSettingsStore(path)
        return _store


def get_settings() -> dict:
    """The stored settings, with the environment defaults filled in."""
    return _get_store().load()


def update_settings(patch: dict) -> dict:
    """Merge a patch over the stored settings and persist it."""
    return _get_store().update(patch)


def thumbnail_offset() -> float:
    """Seconds into a clip the gallery thumbnail is cut from."""
    return float(get_settings()["thumbnail"]["offset_seconds"])


def by_movement() -> bool:
    return get_settings()["thumbnail"]["mode"] == "movement"


def short_clips_midpoint() -> bool:
    return bool(get_settings()["thumbnail"]["short_clips_midpoint"])


def auto_thumbnail() -> bool:
    return bool(get_settings()["thumbnail"]["auto"])