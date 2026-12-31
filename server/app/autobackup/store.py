"""Settings and state, in data/autobackup/ (0700).

  settings.json  when, what and where. Never the password.
  password       the share's password, alone in a 0600 file. It is never
                 sent back by the API and never logged.
  state.json     how the last backup went
  copied.json    which version of each tag file the backup has
"""

import datetime as dt
import json
import os
import re
import tempfile
import threading

from .. import config
from . import places

PARTS = ("videos", "thumbnails", "tags", "photos", "highlights", "settings")
DEFAULTS = {
    "on": False, "unit": "days", "every": 1, "time": "03:30",
    "parts": list(PARTS), "cameras": None, "changed_at": "",
    # What the folders inside the backup are called.
    "folders": {"videos": "videos", "thumbnails": "thumbnails", "tags": "tags"},
    "place": None,      # {kind, server, share, folder, username, id}
}
TAKEN = {"photos", "highlights", "settings"}
MOST = {"days": 30, "hours": 23}
lock = threading.RLock()


def _path(name):
    return os.path.join(config.DATA_DIR, "autobackup", name)


def _write(name, text):
    os.makedirs(_path(""), mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=_path(""), prefix=".new-")      # 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, _path(name))
    except BaseException:
        os.unlink(tmp)
        raise


def load(name):
    try:
        with open(_path(name), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(name, data):
    _write(name, json.dumps(data, indent=1))


def check(patch):
    """Raises ValueError with what is wrong."""
    unit, every = patch["unit"], patch["every"]
    if unit not in MOST:
        raise ValueError("Choose days or hours.")
    if isinstance(every, bool) or not isinstance(every, int) or not 1 <= every <= MOST[unit]:
        raise ValueError(f"Choose a number from 1 to {MOST[unit]}.")
    if not isinstance(patch["time"], str) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", patch["time"]):
        raise ValueError("Choose a time.")
    if not isinstance(patch["parts"], list) or not set(patch["parts"]) <= set(PARTS):
        raise ValueError("Choose what to back up.")
    cams = patch["cameras"]
    if cams is not None and not (isinstance(cams, list) and all(isinstance(c, str) for c in cams)):
        raise ValueError("Choose the cameras.")
    folders = patch["folders"]
    if not isinstance(folders, dict) or set(folders) != set(DEFAULTS["folders"]):
        raise ValueError("Name the folders.")
    try:
        names = [places.clean_name(n, "folder names").lower() for n in folders.values()]
    except places.PlaceError as exc:
        raise ValueError(str(exc)) from exc
    if len(set(names)) != len(names) or set(names) & TAKEN or any(n[0] == "." or n[-1] in ". " for n in names):
        raise ValueError("Give each folder its own name. Photos, highlights and settings are taken.")
    if patch["on"] and not patch["parts"]:
        raise ValueError("Choose something to back up.")
    if patch["on"] and cams == []:
        raise ValueError("Choose at least one camera.")


def settings():
    stored = load("settings.json")
    out = {k: stored.get(k, v) for k, v in DEFAULTS.items()}
    if not isinstance(out["place"], dict) or out["place"].get("kind") not in ("share", "folder"):
        out["place"] = None
    try:
        check(out)
    except (ValueError, TypeError):
        out = {**DEFAULTS, "place": out["place"]}
    out["on"] = out["on"] is True and out["place"] is not None
    return out


def update(patch, now=None):
    with lock:
        old = settings()
        new = {**old, **patch}
        check(new)
        if new["on"] and not new["place"]:
            raise ValueError("Choose where backups go first.")
        if any(new[k] != old[k] for k in ("on", "unit", "every", "time")):
            new["changed_at"] = (now or dt.datetime.now()).isoformat(timespec="seconds")
        save("settings.json", new)
        return new


def password():
    try:
        with open(_path("password"), encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return ""


def set_password(text):
    if text:
        _write("password", text)
    elif os.path.exists(_path("password")):
        os.remove(_path("password"))


def state():
    return load("state.json")


def note(**changes):
    with lock:
        save("state.json", {**state(), **changes})


def folder():
    return os.environ.get("BACKUP_DIR", "/backups")


def connect(place, secret=None):
    """Open a place. `secret` is a password that isn't saved yet."""
    if place["kind"] == "folder":
        return places.Folder(folder())
    return places.Share(place.get("server"), place.get("share"), place.get("folder"),
                        place.get("username") or "", password() if secret is None else secret,
                        port=int(os.environ.get("BACKUP_SMB_PORT", "445")))


def moment(text):
    try:
        return dt.datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def next_run(s, st):
    """When the next backup is due, in the server's own time, or None."""
    if not s["on"]:
        return None
    changed = moment(s["changed_at"]) or dt.datetime(2000, 1, 1)
    last = moment(st.get("started"))
    if last and last > changed:
        retry = moment(st.get("retry_at"))
        if retry:
            return retry
    else:
        last = None
    if s["unit"] == "hours":
        return (last or changed) + dt.timedelta(hours=s["every"])
    hour, minute = map(int, s["time"].split(":"))
    if last:
        day = last.date() + dt.timedelta(days=s["every"])
        return dt.datetime.combine(day, dt.time(hour, minute))
    first = dt.datetime.combine(changed.date(), dt.time(hour, minute))
    return first if first > changed else first + dt.timedelta(days=1)
