"""Files for Apple Home, in data/applehome/ (0700).

  settings.json   on or off, the cameras, and the options
  token.json      SHA-256 of the bridge's token and when it was made. The
                  token itself is shown once and not kept. It is 256
                  random bits, so a plain hash is enough.
"""

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import tempfile
import threading
import time

from ..notifications import subjects

log = logging.getLogger("applehome.store")

SENSORS_MAX = 40
_lock = threading.RLock()


class SettingsError(ValueError):
    """The message is shown to people."""


def _dir() -> str:
    return os.path.join(os.environ.get("DATA_DIR", "/data"), "applehome")


def _path(name: str) -> str:
    return os.path.join(_dir(), name)


def _write(name: str, data: dict) -> None:
    os.makedirs(_dir(), mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=_dir(), prefix=".new-")   # 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        os.replace(tmp, _path(name))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read(name: str) -> dict:
    try:
        with open(_path(name), encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return data
        raise ValueError("not an object")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log.error("%s can't be read (%s)", name, exc)
        return {}


# ------------------------------------------------------------- settings

def get_settings() -> dict:
    with _lock:
        data = _read("settings.json")
    cameras = data.get("cameras")
    sensors = data.get("sensors")
    return {
        "enabled": data.get("enabled") is True,
        "arming": data.get("arming") is True,
        "reencode": data.get("reencode") is True,
        # Every camera seen on the account. They stay listed while Blink
        # is signed out, so nothing disappears from the rooms in Home.
        "cameras": {str(k): {"name": str(v.get("name") or ""),
                             "on": v.get("on") is not False}
                    for k, v in (cameras if isinstance(cameras, dict) else {}).items()
                    if isinstance(v, dict)},
        "sensors": [s for s in (sensors if isinstance(sensors, list) else [])
                    if isinstance(s, dict) and isinstance(s.get("id"), str)
                    and isinstance(s.get("subject"), str)
                    and (s.get("camera_id") is None
                         or isinstance(s["camera_id"], str))],
    }


def _change(fn) -> dict:
    with _lock:
        data = get_settings()
        before = json.dumps(data, sort_keys=True)
        fn(data)
        if json.dumps(data, sort_keys=True) != before:
            _write("settings.json", data)
    return data


def update(patch: dict) -> dict:
    """patch: enabled, arming, reencode, and cameras {id: on}."""
    def apply(data):
        for key in ("enabled", "arming", "reencode"):
            if key in patch:
                data[key] = patch[key] is True
        for camera_id, on in (patch.get("cameras") or {}).items():
            if camera_id not in data["cameras"]:
                raise SettingsError("That camera is not on the Blink account.")
            data["cameras"][camera_id]["on"] = on is True
    return _change(apply)


def see_cameras(cams: list) -> dict:
    """Note the cameras Blink lists now. One that has left the account
    stays until an admin turns it off, because taking an accessory away
    loses its room and automations in Home."""
    listed = {str(c["camera_id"]): str(c["name"]) for c in cams}

    def apply(data):
        for camera_id, name in listed.items():
            data["cameras"].setdefault(camera_id, {"on": True})["name"] = name
        if listed:
            for camera_id in [k for k, v in data["cameras"].items()
                              if k not in listed and not v["on"]]:
                del data["cameras"][camera_id]
    return _change(apply)


def add_sensor(subject: str, camera_id: str | None) -> dict:
    subject = re.sub(r"\s+", " ", str(subject or "")).strip().lower()
    if subject not in subjects.GROUPS and not subjects.WORD_RE.match(subject):
        raise SettingsError("Choose one word, such as hedgehog.")

    def apply(data):
        if camera_id is not None and camera_id not in data["cameras"]:
            raise SettingsError("That camera is not on the Blink account.")
        if any(s["subject"] == subject and s.get("camera_id") == camera_id
               for s in data["sensors"]):
            raise SettingsError("There is already a sensor for that.")
        if len(data["sensors"]) >= SENSORS_MAX:
            raise SettingsError(f"There can be up to {SENSORS_MAX} sensors.")
        data["sensors"].append({"id": secrets.token_hex(6), "subject": subject,
                                "camera_id": camera_id})
    return _change(apply)


def remove_sensor(sensor_id: str) -> dict:
    def apply(data):
        data["sensors"] = [s for s in data["sensors"] if s["id"] != sensor_id]
    return _change(apply)


# ------------------------------------------------------------- the token

def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def make_token() -> str:
    """A new token. The old one stops working."""
    token = "bah_" + secrets.token_urlsafe(32)
    with _lock:
        _write("token.json", {"sha256": _hash(token), "made_at": time.time()})
    return token


def cancel_token() -> None:
    with _lock:
        try:
            os.remove(_path("token.json"))
        except FileNotFoundError:
            pass


def token_made_at() -> float | None:
    with _lock:
        data = _read("token.json")
    made = data.get("made_at")
    return made if data.get("sha256") and isinstance(made, (int, float)) else None


def token_ok(token: str) -> bool:
    with _lock:
        known = _read("token.json").get("sha256")
    return (isinstance(known, str) and len(known) == 64 and bool(token)
            and hmac.compare_digest(_hash(token), known))
