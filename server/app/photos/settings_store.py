"""The choices for regular photos, in photos/settings.json.

  {"cameras": {"<camera id>": {"every": "off|1|2|4|6|day", "at": "12:00",
                               "from": "", "to": "", "since": "<UTC>"}},
   "keep_days": 365,        0 keeps every photo
   "keep_daily": true,      the photo nearest daily_at is never aged out
   "daily_at": "12:00"}
"""

import datetime as dt
import json
import logging
import os
import re
import threading

from . import plan, store

log = logging.getLogger("blinklocal.photos")

KEEP_DAYS = (30, 90, 180, 365, 730, 0)
CAMERA = {"every": "off", "at": "12:00", "from": "", "to": "", "since": None}
DEFAULTS = {"keep_days": 365, "keep_daily": True, "daily_at": "12:00"}
TIME = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
_lock = threading.Lock()


def _file():
    return os.path.join(store.root(), "settings.json")


def _time(value):
    return isinstance(value, str) and bool(TIME.fullmatch(value))


def _camera(value):
    """A stored camera choice, with anything damaged put back to off."""
    out = dict(CAMERA)
    if isinstance(value, dict):
        out.update({k: value[k] for k in CAMERA if k in value})
    try:
        _check_camera(out)
    except ValueError:
        return dict(CAMERA)
    return out


def _check_camera(cfg):
    if cfg["every"] not in plan.EVERY:
        raise ValueError("Choose how often from the list.")
    if not _time(cfg["at"]):
        raise ValueError("Choose a time.")
    for key in ("from", "to"):
        if cfg[key] != "" and not _time(cfg[key]):
            raise ValueError("Choose a time, or leave it empty.")
    if cfg["from"] and cfg["from"] == cfg["to"]:
        raise ValueError("The start and end times are the same.")


def load():
    try:
        with open(_file(), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    cams = data.get("cameras")
    out = {"cameras": {str(k): _camera(v) for k, v in cams.items()
                       if store.CAMERA_ID.fullmatch(str(k))}
           if isinstance(cams, dict) else {}}
    keep = data.get("keep_days")
    out["keep_days"] = keep if keep in KEEP_DAYS and not isinstance(keep, bool) \
        else DEFAULTS["keep_days"]
    daily = data.get("keep_daily")
    out["keep_daily"] = daily if isinstance(daily, bool) else True
    at = data.get("daily_at")
    out["daily_at"] = at if _time(at) else DEFAULTS["daily_at"]
    return out


def camera(settings, camera_id):
    return settings["cameras"].get(str(camera_id)) or dict(CAMERA)


def update(patch, now, known=None):
    """Merge a change. known is the camera ids on the account; a change to
    any other is refused. Raises ValueError with a message for the page."""
    if not isinstance(patch, dict) or not patch:
        raise ValueError("Nothing to change.")
    if set(patch) - {"cameras", *DEFAULTS}:
        raise ValueError("That setting is not known.")
    with _lock:
        data = load()
        if "keep_days" in patch:
            if isinstance(patch["keep_days"], bool) or patch["keep_days"] not in KEEP_DAYS:
                raise ValueError("Choose how long to keep photos from the list.")
            data["keep_days"] = patch["keep_days"]
        if "keep_daily" in patch:
            if not isinstance(patch["keep_daily"], bool):
                raise ValueError("keep_daily must be true or false.")
            data["keep_daily"] = patch["keep_daily"]
        if "daily_at" in patch:
            if not _time(patch["daily_at"]):
                raise ValueError("Choose a time.")
            data["daily_at"] = patch["daily_at"]
        cams = patch.get("cameras", {})
        if not isinstance(cams, dict):
            raise ValueError("The list of cameras is not valid.")
        for cid, change in cams.items():
            if not store.CAMERA_ID.fullmatch(str(cid)) or (
                    known is not None and cid not in known):
                raise ValueError("That camera is not on the account.")
            if not isinstance(change, dict) or set(change) - {"every", "at", "from", "to"}:
                raise ValueError("That setting is not known.")
            before = camera(data, cid)
            after = {**before, **change}
            _check_camera(after)
            if after != before:
                # So that a change never takes a photo for a time that had
                # already gone by when it was made.
                after["since"] = now.astimezone(dt.timezone.utc).isoformat()
            data["cameras"][cid] = after
        store.write_json(_file(), data)
    return data
