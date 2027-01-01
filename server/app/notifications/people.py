"""Each person's own alert choices and phone account.

Kept in data/alerts/people.json (0600, folder 0700), because it holds the
password of each person's ntfy account so the app can show it again. That
password only lets a phone read that person's own alerts.

Anyone who has not changed anything gets the settings the app had when
alerts were the same for everybody (see settings_store.py), so nothing
changes for existing accounts until they choose to.
"""

import json
import logging
import os
import tempfile
import threading
from typing import Any

from . import settings_store, subjects

log = logging.getLogger("notifications.people")

_lock = threading.RLock()

MAX_SUBJECTS = 40
MAX_CAMERAS = 64
MAX_DESCRIBED = 10
DESCRIBED_LENGTH = 80


def _path() -> str:
    return os.path.join(settings_store.DATA_DIR, "alerts", "people.json")


def _read() -> dict[str, Any]:
    try:
        with open(_path(), "r", encoding="utf-8") as fh:
            people = json.load(fh)["people"]
        return {k: v for k, v in people.items() if isinstance(v, dict)}
    except FileNotFoundError:
        return {}
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        try:
            os.replace(_path(), _path() + ".corrupt")
            log.error("alerts/people.json was unreadable; kept as people.json.corrupt")
        except OSError:
            pass
        return {}


def _write(people: dict[str, Any]) -> None:
    folder = os.path.dirname(_path())
    os.makedirs(folder, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".people-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "people": people}, fh, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, _path())
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ------------------------------------------------------------ choices

def starting_settings() -> dict[str, Any]:
    """The choices of someone who has not made any."""
    was = settings_store.get_settings()
    events = was["events"]
    return {
        "enabled": bool(was["enabled"]),
        # "any" movement, or only the chosen "subjects".
        "about": "any" if events.get("motion", True) else "chosen",
        "subjects": [s for s in ("person", "vehicle") if events.get(s, True)],
        # With "chosen": also say when the AI could not look at a clip.
        "unsure": False,
        # Cameras left out, so that a new camera alerts from the start.
        "muted_cameras": [],
        "armed": bool(events.get("armed", True)),
        "low_battery": bool(events.get("low_battery", True)),
        "quiet_hours": dict(was["quiet_hours"]),
        # Camera name -> {"about", "subjects"}. One that is missing
        # follows the choices above.
        "camera_subjects": {},
        # Cameras that also alert for a package or delivery.
        "package_cameras": [],
        # One alert for several cameras at about the same time.
        "group_nearby": True,
        # Their ntfy app can replace an alert, as it does on Android.
        "ntfy_updates": False,
        "unusual": {
            "person": {"enabled": False, "start": "00:00", "end": "05:00",
                       "cameras": [], "in_quiet_hours": False},
            "absence": {"enabled": False, "animals": ["hedgehog"], "nights": 3},
        },
        # What to look for in a clip, in the person's own words (described.py).
        "described": {"enabled": False, "texts": []},
        # Last night in one alert, at a time they choose (morning.py).
        "morning": {"enabled": False, "time": "08:00"},
        # Channel name -> on. One that is missing uses its own default.
        "channels": {},
    }


def get_settings(user_id: str) -> dict[str, Any]:
    with _lock:
        stored = (_read().get(user_id) or {}).get("settings") or {}
    out = starting_settings()
    for key, value in stored.items():
        if key == "quiet_hours" and isinstance(value, dict):
            out[key].update(value)
        elif key == "unusual":
            for rule, was in out[key].items():
                kept = value.get(rule) if isinstance(value, dict) else None
                if isinstance(kept, dict):
                    was.update({k: v for k, v in kept.items()
                                if isinstance(v, type(was.get(k)))})
        elif key in ("described", "morning"):
            if isinstance(value, dict):
                out[key].update({k: v for k, v in value.items()
                                 if isinstance(v, type(out[key].get(k)))})
        elif key in ("camera_subjects", "package_cameras", "group_nearby",
                     "ntfy_updates") and not isinstance(value, type(out[key])):
            pass  # damaged by hand
        elif key == "camera_subjects":
            out[key] = {n: c for n, c in value.items() if isinstance(c, dict)
                        and c.get("about") in ("any", "chosen")
                        and isinstance(c.get("subjects"), list)}
        elif key in out:
            out[key] = value
    return out


def anyone_wants_alerts() -> bool:
    from ..account import store as accounts
    return any(get_settings(u["id"])["enabled"] for u in accounts.list_users()
               if not u.get("disabled"))


def update_settings(user_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    clean = _validate(patch)
    with _lock:
        now = get_settings(user_id)
        for key, value in clean.items():
            if key in ("quiet_hours", "channels", "described", "morning"):
                now[key] = {**now[key], **value}
            elif key == "camera_subjects":
                same = {n.lower() for n in value}
                now[key] = {**{n: c for n, c in now[key].items()
                               if n.strip().lower() not in same},
                            **{n: c for n, c in value.items() if c}}
                if len(now[key]) > MAX_CAMERAS:
                    raise ValueError("Too many cameras.")
            elif key == "unusual":
                for rule, part in value.items():
                    now[key][rule] = {**now[key][rule], **part}
                person = now[key]["person"]
                if person["start"] == person["end"]:
                    raise ValueError("Choose two different times.")
            else:
                now[key] = value
        people = _read()
        people.setdefault(user_id, {})["settings"] = now
        _write(people)
    return now


def _validate(patch: Any) -> dict[str, Any]:
    if not isinstance(patch, dict) or not patch:
        raise ValueError("Nothing to update.")
    clean: dict[str, Any] = {}
    for key, value in patch.items():
        if key in ("enabled", "unsure", "armed", "low_battery",
                   "group_nearby", "ntfy_updates"):
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be true or false.")
            clean[key] = value
        elif key == "about":
            if value not in ("any", "chosen"):
                raise ValueError("about must be any or chosen.")
            clean[key] = value
        elif key == "subjects":
            clean[key] = _words(value)
        elif key in ("muted_cameras", "package_cameras"):
            clean[key] = _cameras(key, value)
        elif key == "camera_subjects":
            if not isinstance(value, dict):
                raise ValueError("camera_subjects must be an object.")
            names = _cameras(key, list(value))
            clean[key] = dict(zip(names, map(_choice, value.values()), strict=True))
        elif key == "unusual":
            clean[key] = _unusual(value)
        elif key == "described":
            clean[key] = _described(value)
        elif key == "morning":
            clean[key] = _morning(value)
        elif key == "quiet_hours":
            clean[key] = settings_store.validate_quiet_hours(value)
        elif key == "channels":
            from . import channels
            if not isinstance(value, dict) or not all(
                    channels.get(k) and isinstance(v, bool)
                    for k, v in value.items()):
                raise ValueError("Unknown way of sending alerts.")
            clean[key] = dict(value)
        else:
            raise ValueError(f"Unknown setting: {key}")
    return clean


def _words(value: Any) -> list[str]:
    if not isinstance(value, list) or len(value) > MAX_SUBJECTS:
        raise ValueError(f"Choose up to {MAX_SUBJECTS} things.")
    words = [str(v).strip().lower() for v in value]
    if not all(subjects.WORD_RE.match(w) for w in words):
        raise ValueError("Use letters and numbers, up to 40 of them.")
    return list(dict.fromkeys(words))


def _cameras(key: str, value: Any) -> list[str]:
    if (not isinstance(value, list) or len(value) > MAX_CAMERAS
            or not all(isinstance(v, str) and 0 < len(v.strip()) <= 100
                       for v in value)):
        raise ValueError(f"{key} must be a list of camera names.")
    return list(dict.fromkeys(v.strip() for v in value))


def _choice(value: Any) -> dict[str, Any] | None:
    """One camera's own choice. None goes back to the usual one."""
    if value is None:
        return None
    if (not isinstance(value, dict) or set(value) != {"about", "subjects"}
            or value["about"] not in ("any", "chosen")):
        raise ValueError("A camera's choice needs about (any or chosen) and subjects.")
    return {"about": value["about"], "subjects": _words(value["subjects"])}


def _described(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or not value or set(value) - {"enabled", "texts"}:
        raise ValueError("described needs enabled or texts.")
    clean = dict(value)
    if not isinstance(value.get("enabled", False), bool):
        raise ValueError("enabled must be true or false.")
    if "texts" in value:
        texts = value["texts"]
        if (not isinstance(texts, list) or len(texts) > MAX_DESCRIBED
                or not all(isinstance(t, str) for t in texts)):
            raise ValueError(f"You can have up to {MAX_DESCRIBED} descriptions.")
        texts = [" ".join(t.split()) for t in texts]
        if not all(3 <= len(t) <= DESCRIBED_LENGTH and t.isprintable() for t in texts):
            raise ValueError(f"Use 3 to {DESCRIBED_LENGTH} characters.")
        clean["texts"] = list({t.lower(): t for t in reversed(texts)}.values())[::-1]
    return clean


def _morning(value: Any) -> dict[str, Any]:
    from . import morning
    if not isinstance(value, dict) or not value or set(value) - {"enabled", "time"}:
        raise ValueError("morning needs enabled or time.")
    if not isinstance(value.get("enabled", False), bool):
        raise ValueError("enabled must be true or false.")
    if "time" in value:
        at = settings_store.validate_quiet_hours({"start": value["time"]})["start"]
        if not morning.EARLIEST <= at <= morning.LATEST:
            raise ValueError("Choose a time from 4:00 AM to 11:00 AM.")
    return dict(value)


def _unusual(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or not value or not all(
            isinstance(v, dict) for v in value.values()):
        raise ValueError("unusual must be an object of rules.")
    clean: dict[str, Any] = {}
    for rule, patch in value.items():
        out = clean[rule] = {}
        for key, v in patch.items():
            at = (rule, key)
            if at in (("person", "enabled"), ("person", "in_quiet_hours"),
                      ("absence", "enabled")):
                if not isinstance(v, bool):
                    raise ValueError(f"{key} must be true or false.")
                out[key] = v
            elif at in (("person", "start"), ("person", "end")):
                out[key] = settings_store.validate_quiet_hours({key: v})[key]
            elif at == ("person", "cameras"):
                out[key] = _cameras(key, v)
            elif at == ("absence", "animals"):
                from . import unusual
                if not isinstance(v, list) or not all(a in unusual.ANIMALS for a in v):
                    raise ValueError("Choose animals the diary counts.")
                out[key] = list(dict.fromkeys(v))
            elif at == ("absence", "nights"):
                if type(v) is not int or not 2 <= v <= 14:
                    raise ValueError("Choose from 2 to 14 nights.")
                out[key] = v
            else:
                raise ValueError(f"Unknown setting: {rule} {key}")
    return clean


# ------------------------------------------------------------ phone account

def get_extra(user_id: str, key: str) -> Any:
    """phone: the ntfy account. origin: the address this person uses for
    the app, which alert links open."""
    with _lock:
        return (_read().get(user_id) or {}).get(key)


def set_extra(user_id: str, key: str, value: Any) -> None:
    with _lock:
        people = _read()
        mine = people.setdefault(user_id, {})
        if mine.get(key) == value:
            return
        if value is None:
            mine.pop(key, None)
        else:
            mine[key] = value
        _write(people)


def known_ids() -> list[str]:
    with _lock:
        return list(_read())


def forget(user_id: str) -> None:
    with _lock:
        people = _read()
        if people.pop(user_id, None) is not None:
            _write(people)
