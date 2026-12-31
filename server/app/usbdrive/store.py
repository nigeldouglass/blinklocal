"""Which USB drives are out of use, and which clips wait for them.

Ejected drives are kept in data/usb_drive.json, so a restart does not go
looking for them:

    {"ejected": {"<sync id>": {name, cameras, at, by, seen_off, tries,
                               next_try}}}

seen_off says Blink has listed the drive as not in use since. Until then
the eject is asked for but not confirmed.

Drives that Blink lists as not in use, though nobody ejected them, are
only remembered while the app runs. Their clips wait too.
"""

import json
import logging
import os
import tempfile
import threading
import time

from .. import config

log = logging.getLogger("usb_drive")

FILE = "usb_drive.json"
EJECTED = ("The USB drive is ejected, and this clip is only on the drive. "
           "Put the drive back to watch it.")
MISSING = ("The USB drive is not working, and this clip is only on the drive. "
           "Check it is plugged in to the sync module.")

_lock = threading.RLock()
_kept = {"path": None, "ejected": {}}
_missing = {}       # sync id -> camera names


def _path():
    return os.path.join(config.DATA_DIR, FILE)


def _load():
    path = _path()
    if _kept["path"] == path:
        return _kept["ejected"]
    found = {}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        for key, entry in data["ejected"].items():
            at = entry.get("at")
            if isinstance(at, (int, float)):
                found[str(key)] = {
                    "name": str(entry.get("name") or ""),
                    "cameras": [str(c) for c in entry.get("cameras") or []],
                    "at": at, "by": str(entry.get("by") or ""),
                    "seen_off": entry.get("seen_off") is True,
                    "tries": int(entry.get("tries") or 0),
                    "next_try": entry.get("next_try") or 0}
    except FileNotFoundError:
        pass
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        # Nothing is lost by forgetting: Blink's own state still says
        # whether the drive is in use.
        log.warning("%s could not be read: %s", FILE, exc)
    _kept.update(path=path, ejected=found)
    return found


def _save(entries):
    folder = os.path.dirname(_path())
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix="." + FILE)    # 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"ejected": entries}, fh, indent=1)
        os.replace(tmp, _path())
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    _kept.update(path=_path(), ejected=entries)


def ejected() -> dict:
    with _lock:
        return {k: dict(v) for k, v in _load().items()}


def get(sync_id):
    return ejected().get(str(sync_id))


def put(sync_id, entry):
    """Remember a drive as ejected, or forget it when entry is None."""
    with _lock:
        entries = dict(_load())
        if entry is None:
            if entries.pop(str(sync_id), None) is None:
                return
        else:
            entries[str(sync_id)] = entry
        _save(entries)


def new_entry(name, cameras, by, now=None):
    return {"name": name, "cameras": sorted(cameras), "at": now or time.time(),
            "by": by, "seen_off": False, "tries": 0, "next_try": 0}


def set_missing(sync_id, cameras):
    """cameras is None when the drive is in use."""
    with _lock:
        if cameras is None:
            _missing.pop(str(sync_id), None)
        else:
            _missing[str(sync_id)] = sorted(cameras)


def _matches(cameras, rec):
    # With no camera names to go by, every clip waits.
    names = {c.casefold() for c in cameras}
    return not names or str(rec.get("camera") or "").strip().casefold() in names


def waits(rec):
    """Why a clip can't be fetched from its drive now, or None. For clips
    that would have to come from the drive."""
    with _lock:
        if any(_matches(e["cameras"], rec) for e in _load().values()):
            return EJECTED
        if any(_matches(c, rec) for c in _missing.values()):
            return MISSING
    return None


def on_drive_of(rec, cameras) -> bool:
    """The clip is only on the drive that these cameras save to."""
    return (not rec.get("cached") and rec.get("in_manifest") is not False
            and _matches(cameras, rec))
