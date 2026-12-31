"""Reads what blinkpy, the clip library and the server already know.

Nothing here asks Blink for anything: blinkpy keeps the answers from the
app's normal refresh. Any field may be missing, and a missing one is
None, never a guess.
"""

import datetime
import re
import shutil
import time
from collections.abc import Mapping

from ..clips import index as clips_index
from ..usbdrive import store as usb_drive

ONLINE_WORDS = {"online": True, "done": True, "offline": False}


def number(value, low, high):
    """A plain number inside a believable range, else None."""
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if low <= value <= high else None


def seconds(value):
    """Unix time from an ISO text or a number of seconds, else None."""
    if value in (None, "", 0):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        when = float(value)
    else:
        text = str(value).strip()
        if re.fullmatch(r"\d{9,11}", text):
            when = float(text)
        else:
            try:
                got = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                return None
            if got.tzinfo is None:      # Blink's times are in UTC
                got = got.replace(tzinfo=datetime.timezone.utc)
            when = got.timestamp()
    return when if 1_000_000_000 < when < time.time() + 86400 else None


def iso(when):
    return None if when is None else time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime(when))


def _word(value):
    if isinstance(value, bool):
        return value
    return ONLINE_WORDS.get(str(value or "").strip().lower())


def _dict(value):
    return value if isinstance(value, dict) else {}


def _values(mapping):
    if isinstance(mapping, Mapping):
        return list(mapping.values())
    return []


def _listed(home, *keys):
    """Entries of blinkpy's saved home screen by id."""
    return {str(e.get("id")): e for k in keys for e in _dict(home).get(k) or []
            if isinstance(e, dict)}


def _percent(value):
    used = number(str(value).strip().rstrip("%"), 0, 100) \
        if value is not None else None
    return None if used is None else round(used)


def _sync_online(sync, entry):
    # sync.status is only read at sign-in; the home screen comes with
    # every refresh.
    online = _word(entry.get("status"))
    return _word(getattr(sync, "status", None)) if online is None else online


def sync_online(client, sync):
    """True, False or None (not known), from the latest refresh."""
    listed = _listed(getattr(client, "homescreen", None), "sync_modules")
    return _sync_online(sync, listed.get(str(getattr(sync, "sync_id", None))) or {})


def _sync(sync, listed):
    entry = listed.get(str(getattr(sync, "sync_id", None))) or {}
    online = _sync_online(sync, entry)
    status = _dict(getattr(sync, "local_storage_status", None))
    storage = entry.get("local_storage_status")
    active = storage == "active" if isinstance(storage, str) else (
        getattr(sync, "local_storage", None))
    enabled = entry.get("local_storage_enabled")
    backup_on = status.get("sm_backup_enabled")
    full = status.get("usb_storage_full")
    ejected = usb_drive.get(getattr(sync, "sync_id", None))
    return {
        "id": str(getattr(sync, "sync_id", None)
                  or getattr(sync, "network_id", None) or "1"),
        "name": str(getattr(sync, "name", None) or "Sync module").strip(),
        "online": online,
        "firmware": getattr(sync, "version", None) or None,
        "drive": {
            "enabled": enabled if isinstance(enabled, bool) else None,
            "active": active if isinstance(active, bool) else None,
            # On purpose, from this app (see app/usbdrive).
            "ejected_at": iso(ejected["at"]) if ejected else None,
            "eject_confirmed": bool(ejected and ejected["seen_off"]),
            "used_pct": _percent(status.get("usb_storage_used")),
            "full": full if isinstance(full, bool) else None,
            "readable": status.get("usb_format_compatible")
            if isinstance(status.get("usb_format_compatible"), bool) else None,
            "backup_on": backup_on if isinstance(backup_on, bool) else None,
            "backup_at": iso(seconds(status.get("last_backup_completed"))),
            "backup_running": status.get("sm_backup_in_progress") is True,
        },
    }


def _camera(cam, listed):
    entry = listed.get(str(getattr(cam, "camera_id", None))) or {}
    signals = _dict(entry.get("signals"))
    online = _word(getattr(cam, "status", None))
    if online is None:
        online = _word(entry.get("status"))
    battery = getattr(cam, "battery", None)
    if battery is None:
        battery = entry.get("battery")
    if isinstance(battery, str):
        battery = battery.strip().lower() or None
    # blinkpy gives hundredths of a volt.
    volts = number(getattr(cam, "battery_voltage", None), 50, 700)

    def signal(value, bars):
        # Below nought is dBm, 1 to 5 is bars. Nought is "not known".
        got = number(value, -120, 5) or number(bars, -120, 5)
        return got or None

    temperature = number(getattr(cam, "temperature_c", None), -60, 80)
    sync = getattr(cam, "sync", None)
    return {
        "id": str(getattr(cam, "camera_id", None) or getattr(cam, "name", "")),
        "name": str(getattr(cam, "name", None) or "Camera").strip(),
        "sync_id": str(getattr(sync, "sync_id", None)
                       or getattr(sync, "network_id", None) or "1"),
        "online": online,
        "battery": battery if isinstance(battery, (str, int, float)) else None,
        "voltage": None if volts is None else round(volts / 100, 2),
        "battery_checked_at": iso(seconds(getattr(cam, "battery_check_time", None))),
        "wifi": signal(getattr(cam, "wifi_strength", None), signals.get("wifi")),
        "sync_signal": signal(getattr(cam, "sync_signal_strength", None),
                              signals.get("lfr")),
        "temperature_c": temperature,
        "firmware": getattr(cam, "version", None) or entry.get("fw_version") or None,
        "last_record": iso(seconds(getattr(cam, "last_record", None))),
    }


def battery_low(battery):
    """The same reading of Blink's battery word as the rest of the app."""
    if isinstance(battery, (int, float)):
        return battery <= 20
    if not battery or battery == "unknown":
        return None
    return bool(re.search("low|critical|replace", str(battery)))


def blink(session):
    """Sign-in, sync modules and cameras as blinkpy last saw them."""
    state = getattr(session, "state", None)
    client = getattr(session, "blink", None)
    signed_in = state == "logged_in" and client is not None
    out = {"state": state, "signed_in": signed_in, "last_heard": None,
           "syncs": [], "cameras": []}
    if not signed_in:
        return out
    home = _dict(getattr(client, "homescreen", None))
    syncs = _listed(home, "sync_modules")
    cams = _listed(home, "cameras", "owls", "doorbells")
    try:
        out["syncs"] = [_sync(s, syncs) for s in _values(getattr(client, "sync", None))]
        out["cameras"] = [_camera(c, cams)
                          for c in _values(getattr(client, "cameras", None))]
    except RuntimeError:
        # blinkpy was adding a camera while we looked. Next minute then.
        pass
    heard = [seconds(getattr(client, "last_refresh", None)),
             clips_index.last_answer.get("blink")]
    out["last_heard"] = max((h for h in heard if h), default=None)
    return out


def last_clips(store):
    """Camera name (folded) -> time of its newest clip from the drive."""
    out = {}
    for rec in store.all_clips() if store else []:
        name = str(rec.get("camera") or "").strip().casefold()
        when = seconds(rec.get("timestamp"))
        if when and rec.get("source") != "live":
            out[name] = max(out.get(name, 0), when)
    return out


def library(store, now):
    """Downloads that failed or are waiting."""
    clips = store.all_clips() if store else []
    failed = [c for c in clips if c.get("state") == "failed"
              and c.get("in_manifest") is not False]
    waiting = [c for c in clips if c.get("state") in ("queued", "downloading")]
    recent = [c for c in failed if now - (_local(c.get("started_at")) or 0) < 2 * 86400]
    return {"failed": len(failed), "failed_recently": len(recent),
            "waiting": len(waiting)}


def _local(text):
    """The clip store writes local times with no zone."""
    try:
        return datetime.datetime.fromisoformat(str(text)).timestamp()
    except ValueError:
        return None


def disk(path):
    try:
        got = shutil.disk_usage(path)
    except OSError:
        return {"free": None, "total": None}
    return {"free": got.free, "total": got.total}
