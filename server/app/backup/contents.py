"""What goes into a backup.

The zip holds the same folders as the data folder, so restoring is
copying them back. Settings are named here one by one. Any file this
module doesn't know counts as a key, so a new secret can never slip into
an ordinary backup.
"""

import csv
import datetime as dt
import io
import json
import logging
import os
import re

from .. import config

log = logging.getLogger("blinklocal.backup")

PARTS = ("videos", "tags", "photos", "highlights", "settings", "cache", "keys")
WITH_CAMERAS = {"videos", "tags", "photos", "cache"}

SETTINGS = {
    "settings.json", "notifications_state.json", "arming.json",
    "usb_drive.json",
    "ai/settings.json", "alerts/people.json", "alerts/watch.json",
    "applehome/settings.json", "homeassistant/settings.json",
    "highlights/settings.json", "photos/settings.json",
    "recording/state.json", "health/settings.json", "health/history.csv",
    "health/state.json", "autobackup/settings.json",
}
# Notes the AI pages keep about every camera's clips.
TAG_NOTES = {"ai/learned.json", "ai/gave_up.json", "ai/embeddings.json",
             "ai/retry_queue.json"}
# Sign-ins of this moment, and things made again by themselves.
NEVER = {"accounts/sessions.json", "blink_login.json", "clips_index.json",
         "autobackup/state.json", "autobackup/copied.json", "camthumbs.json"}
OWN_FOLDERS = {"clips", "camthumbs", "photos", "highlights", "restore"}
SECRET = re.compile(r"password|token|secret|hash", re.I)

README = """This is a backup of BlinkLocal, made on {when}.

What is in it
{what}

The folders are the same as in the app's data folder.
clips/ holds the videos, named by clip number. clips.csv says which
camera and time each one is.

Putting it back
In the app, open Settings, System, Backup, and choose this zip under
Restore a backup. Or by hand:
1. Stop the app: docker compose stop webapp
2. Keep a copy of the data folder that is there now.
3. Copy the folders from this zip into the data folder.
4. Start the app: docker compose up -d webapp

clips_index.json is the list of clips. It replaces the one in the data
folder, so if this backup has only some cameras, or you have newer clips,
leave that file out. The app then lists only the clips that are still on
the USB drive.

{keys}
The .env file and the ntfy folder are never in this backup. Copy those
yourself. They sit next to the data folder.
"""


def _file(path):
    """(size, modified) of an ordinary file, or None. Links are refused."""
    try:
        if os.path.islink(path) or not os.path.isfile(path):
            return None
        info = os.stat(path)
        return info.st_size, dt.datetime.fromtimestamp(info.st_mtime)
    except OSError:
        return None


def _walk(folder, leave_out=()):
    for here, folders, names in os.walk(folder):
        folders[:] = sorted(f for f in folders if not f.startswith(".")
                            and not (here == folder and f in leave_out))
        for name in sorted(names):
            if not name.startswith(".") and not name.endswith((".tmp", ".part")):
                yield os.path.join(here, name)


def without_secrets(data):
    """The same settings with every password and token emptied."""
    if isinstance(data, dict):
        return {k: "" if SECRET.search(str(k)) and isinstance(v, str)
                else without_secrets(v) for k, v in data.items()}
    if isinstance(data, list):
        return [without_secrets(v) for v in data]
    return data


class Contents:
    """The files behind each choice. `names` is {camera id: name}, and
    `chosen` the camera names wanted, or None for all of them. Settings
    lose their passwords unless `secrets` is on."""

    def __init__(self, store, names, chosen=None, secrets=False):
        self.root = os.path.realpath(config.DATA_DIR)
        self.store, self.names, self.secrets = store, names, secrets
        self.chosen = None if chosen is None else set(chosen)

    def _wants(self, camera):
        return self.chosen is None or camera in self.chosen

    def _wants_id(self, camera_id):
        return self._wants(self.names.get(str(camera_id)))

    def clips(self):
        return [c for c in self.store.all_clips()
                if self._wants((c.get("camera") or "").strip())]

    def _add(self, out, path, name=None):
        got = _file(path)
        if got:
            name = name or os.path.relpath(path, self.root).replace(os.sep, "/")
            out.append((name, path, got[0], got[1]))

    def _loose(self):
        """Every small file outside the folders with their own choice."""
        settings = [os.path.join(self.root, f, "settings.json")
                    for f in ("photos", "highlights")]
        for path in [*_walk(self.root, OWN_FOLDERS), *settings]:
            rel = os.path.relpath(path, self.root).replace(os.sep, "/")
            if rel in SETTINGS:
                yield "settings", rel, path
            elif rel in TAG_NOTES:
                yield "tags", rel, path
            elif rel in NEVER or rel.startswith(("ai/metadata/", "ai/tags-before-")):
                continue
            else:
                yield "keys", rel, path
        # Tags of the oldest clips, kept beside the videos.
        yield "tags", "clips/metadata.json", os.path.join(self.root, "clips", "metadata.json")

    def files(self, part):
        """[(name in the zip, path or bytes, size, when)] for one choice."""
        out = []
        if part == "videos":
            for c in self.clips():
                self._add(out, self.store.clip_path(c["id"]), f"clips/{c['id']}.mp4")
        elif part == "tags":
            for c in self.clips():
                self._add(out, os.path.join(self.root, "ai", "metadata", f"{c['id']}.json"))
        elif part == "cache":
            for c in self.clips():
                self._add(out, self.store.thumb_path(c["id"]), f"clips/{c['id']}.jpg")
                self._add(out, self.store.share_path(c["id"]), f"clips/{c['id']}_share.mp4")
            for path in _walk(os.path.join(self.root, "camthumbs")):
                if self._wants_id(os.path.splitext(os.path.basename(path))[0]):
                    self._add(out, path)
            if self.chosen is None:
                self._add(out, os.path.join(self.root, "camthumbs.json"))
        elif part == "photos":
            base = os.path.join(self.root, "photos")
            for path in _walk(base):
                camera_id = os.path.relpath(path, base).split(os.sep)[0]
                if path != os.path.join(base, "settings.json") and self._wants_id(camera_id):
                    self._add(out, path)
        elif part == "highlights":
            for path in _walk(os.path.join(self.root, "highlights")):
                if os.path.basename(path) != "settings.json":
                    self._add(out, path)
        loose = part in ("settings", "keys") or (part == "tags" and self.chosen is None)
        for kind, rel, path in self._loose() if loose else ():
            if kind == part:
                if kind == "settings" and rel.endswith(".json") and not self.secrets:
                    self._clean(out, rel, path)
                else:
                    self._add(out, path)
        return out

    def _clean(self, out, rel, path):
        if not _file(path):
            return
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            log.warning("%s could not be read, so it is not in the backup", rel)
            return
        got = _file(path)
        if got:
            text = json.dumps(without_secrets(data), indent=1).encode()
            out.append((rel, text, len(text), got[1]))


def clip_list(clips, now):
    """clips_index.json for these clips, and a list a person can read."""
    index = json.dumps({"clips": {c["id"]: c for c in clips}}, indent=1).encode()
    text = io.StringIO()
    sheet = csv.writer(text)
    sheet.writerow(["file", "camera", "time", "seconds"])
    for c in clips:
        camera = str(c.get("camera") or "")
        # A spreadsheet would run a name that starts like a formula.
        sheet.writerow([f"clips/{c['id']}.mp4", "'" + camera if camera[:1] in "=+-@" and camera else camera,
                        c.get("timestamp") or "", c.get("duration") or ""])
    sheet_bytes = text.getvalue().encode("utf-8-sig")
    return [("clips_index.json", index, len(index), now),
            ("clips.csv", sheet_bytes, len(sheet_bytes), now)]


LABELS = {"videos": "Clip videos", "tags": "Tags and descriptions",
          "photos": "Regular photos", "highlights": "Highlights videos",
          "settings": "Settings", "cache": "Pictures and copies for sharing",
          "keys": "Accounts, passwords and keys"}


def entries(contents, parts):
    """Everything for the zip, in order, starting with how to restore."""
    now = dt.datetime.now()
    out = []
    for part in PARTS:
        if part in parts:
            out += contents.files(part)
    if {"videos", "tags"} & set(parts):
        out = clip_list(contents.clips(), now) + out
    cameras = "all cameras" if contents.chosen is None else ", ".join(sorted(contents.chosen))
    what = "\n".join(f"- {LABELS[p]}" + (f" ({cameras})" if p in WITH_CAMERAS else "")
                     for p in PARTS if p in parts)
    keys = ("THIS BACKUP HOLDS PASSWORDS AND KEYS. Anyone who has it could get into\n"
            "your Blink account and this app. Keep it somewhere locked.\n" if "keys" in parts else
            "Accounts, passwords and keys are not in it. After a restore onto a new\n"
            "computer, sign in to Blink again and type any AI, ntfy or Home Assistant\n"
            "keys again.\n")
    text = README.format(when=now.strftime("%d %B %Y at %H:%M").lstrip("0"),
                         what=what, keys=keys).encode()
    return [("How to restore.txt", text, len(text), now)] + out
