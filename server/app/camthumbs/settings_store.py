"""Camera thumbnail settings, stored in data/settings.json.

Same shared-file convention as the other settings stores: one
top-level key per feature, this module owns "cameras" only, and
writes merge the whole file back so other features' keys survive.

Shape:

  {"cameras": {"thumbs": {
     "auto": true,            # run the scheduled grab at all
     "time": "06:00",         # local time of day for the scheduled grab
     "source": "live",        # "live" or "latest_clip"
     "last_run": "2026-12-30" # date the scheduled grab last ran
  }}}
"""

import json
import os
import re
import threading

from .. import config

SETTINGS_FILE = os.path.join(config.DATA_DIR, "settings.json")
DEFAULTS = {"auto": True, "time": "06:00", "source": "live",
            "last_run": None}
SOURCES = ("live", "latest_clip")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_lock = threading.Lock()


def _load_file():
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def get_settings():
    """The effective thumbnail settings, defaults overlaid."""
    with _lock:
        stored = _load_file().get("cameras", {}).get("thumbs", {})
        if not isinstance(stored, dict):
            stored = {}
    out = dict(DEFAULTS)
    out.update({k: v for k, v in stored.items() if k in DEFAULTS})
    return out


def update_settings(patch):
    """Merge a patch over the stored settings.

    Raises ValueError on a bad time, source or auto flag so the
    router can answer 400 instead of saving nonsense.
    """
    if not isinstance(patch, dict):
        raise ValueError("patch must be an object")
    if "auto" in patch and not isinstance(patch["auto"], bool):
        raise ValueError("auto must be true or false")
    if "time" in patch and not (
            isinstance(patch["time"], str) and _TIME_RE.match(patch["time"])):
        raise ValueError("time must be HH:MM (24 hour)")
    if "source" in patch and patch["source"] not in SOURCES:
        raise ValueError("source must be one of: " + ", ".join(SOURCES))
    with _lock:
        data = _load_file()
        cam = data.setdefault("cameras", {})
        thumbs = cam.setdefault("thumbs", {})
        if not isinstance(thumbs, dict):
            thumbs = {}
            cam["thumbs"] = thumbs
        thumbs.update({k: v for k, v in patch.items() if k in DEFAULTS})
        with open(SETTINGS_FILE, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
    return get_settings()
