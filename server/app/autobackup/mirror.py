"""What a backup folder looks like, and copying what is missing into it.

  videos/<camera>/2026-12-30 18-05-00 <clip>.mp4
  thumbnails/<camera>/2026-12-30 18-05-00 <clip>.jpg
  tags/<camera>/2026-12-30 18-05-00 <clip>.json    tags and description
  photos/, highlights/                             as in the data folder
  settings/2026-12-31 03-30-00/                    the last ten versions
  clips.csv             every clip with its tags and description
  clips_index.json      the app's own list, needed to restore

The first three folders can be given other names in the settings. Clips
are only ever added. One that is deleted from the app stays here.
"""

import csv
import datetime as dt
import hashlib
import io
import json
import logging
import re
from collections import namedtuple

from ..backup import contents
from ..restore import layout
from . import places, store

log = logging.getLogger("blinklocal.autobackup")

KEEP_SETTINGS = 10
ROOM = 200 * 1024 * 1024
PART = {"videos": "videos", "thumbnails": "cache", "tags": "tags",
        "photos": "photos", "highlights": "highlights", "settings": "settings"}
KINDS = {"videos": ("clips/", ".mp4"), "thumbnails": ("clips/", ".jpg"),
         "tags": ("ai/metadata/", ".json")}
SETTINGS_DAY = re.compile(r"\d{4}-\d\d-\d\d \d\d-\d\d-\d\d")

README = """These are automatic backups.

There is a folder each for videos, thumbnails and tags, by camera. The
date and time come first in each name. Open clips.csv in a spreadsheet to
see every clip with its tags and description.

To restore, open Settings, System, Automatic backup in the app and choose
Restore from this backup.

Passwords and keys are never put here. Don't rename the files or delete
clips_index.json: the app needs both to restore.
"""


def camera_folder(name):
    name = re.sub(r"[^\w &()+.,'-]", "-", str(name or "")).strip(" .")
    return name[:60] or "Camera"


def _stem(rec):
    try:
        at = dt.datetime.fromisoformat(str(rec.get("timestamp")).replace("Z", "+00:00")).astimezone()
        when = at.strftime("%Y-%m-%d %H-%M-%S")
    except ValueError:
        when = "no date"
    return f"{when} {rec['id']}"


def backup_name(name, clips, folders):
    """Where a file of the data folder goes, or None to leave it out."""
    for kind, (start, end) in KINDS.items():
        if name.startswith(start) and name.endswith(end):
            rec = clips.get(name[len(start):-len(end)])
            if rec:
                return f"{folders[kind]}/{camera_folder(rec.get('camera'))}/{_stem(rec)}{end}"
    if name.startswith(("photos/", "highlights/")):
        return name if layout.part_of(name) else None
    if name.startswith("ai/") and layout.part_of(name) == "tags" or name == "clips/metadata.json":
        return f"{folders['tags']}/app/" + name.replace("/", "--")
    return None


def tree(place, folders, look=lambda: None):
    """{name in the data folder: (name in the backup, size, modified)}."""
    out = {}

    def walk(folder, name_of):
        look()
        files, inner = place.sizes(folder)
        for f, info in files.items():
            name = name_of(f"{folder}/{f}")
            if name and layout.part_of(name) and name not in out:
                out[name] = (f"{folder}/{f}", *info)
        for f in inner:
            walk(f"{folder}/{f}", name_of)

    for kind, (start, end) in KINDS.items():
        def clip_file(path, start=start, end=end, app=folders[kind] + "/app/"):
            if end == ".json" and path.startswith(app):
                return path[len(app):].replace("--", "/")
            return start + path[:-len(end)].rpartition(" ")[2] + end if path.endswith(end) else None
        walk(folders[kind], clip_file)
    walk("photos", lambda p: p)
    walk("highlights", lambda p: p)
    return out


def _old_index(place):
    try:
        data = json.loads(place.read("clips_index.json") or b"{}")
        clips = data.get("clips")
        return {k: v for k, v in clips.items() if isinstance(v, dict) and str(v.get("id")) == k}
    except (ValueError, AttributeError):
        return {}


def _safe(value):
    """A spreadsheet would run text that starts like a formula."""
    value = " ".join(str(value or "").split())
    return "'" + value if value[:1] in ("=", "+", "-", "@") else value


def _sheet(place, clips, record, folders):
    """clips.csv. Clips the app no longer has keep the row they had."""
    kept = {}
    try:
        text = (place.read("clips.csv") or b"").decode("utf-8-sig")
        for row in list(csv.reader(io.StringIO(text)))[1:]:
            if len(row) == 7:
                kept[row[6]] = row
    except (UnicodeDecodeError, csv.Error):
        pass
    for cid, rec in clips.items():
        ai = record(cid) or {}
        if cid in kept and not ai:
            continue
        kept[cid] = [_stem(rec)[:19], _safe(rec.get("camera")), str(rec.get("duration") or ""),
                     _safe(", ".join(str(t) for t in ai.get("tags") or [])), _safe(ai.get("summary")),
                     f"{folders['videos']}/{camera_folder(rec.get('camera'))}/{_stem(rec)}.mp4", cid]
    out = io.StringIO()
    sheet = csv.writer(out)
    sheet.writerow(["time", "camera", "seconds", "tags", "description", "file", "clip"])
    sheet.writerows(sorted(kept.values(), reverse=True))
    return out.getvalue().encode("utf-8-sig")


def _settings(place, box, now):
    files = box.files("settings")
    digest = hashlib.sha256(b"".join(n.encode() + (s if isinstance(s, bytes) else b"")
                                     for n, s, _, _ in files)).hexdigest()
    _, there = place.sizes("settings")
    there = sorted(f for f in there if SETTINGS_DAY.fullmatch(f))
    if files and (digest != store.state().get("settings_digest") or not there):
        folder = "settings/" + now.strftime("%Y-%m-%d %H-%M-%S")
        for name, source, _, _ in files:
            place.write(f"{folder}/{name}", source)
        store.note(settings_digest=digest)
        there.append(folder.partition("/")[2])
    for old in there[:-KEEP_SETTINGS]:
        place.remove_folder("settings/" + old)


def copy(place, box, parts, job, record):
    """Bring the backup up to date. `job` has look(), which raises when it
    should stop, and the counts the page shows."""
    if place.marker() != store.settings()["place"]["id"]:
        raise places.PlaceError(
            "The backup folder isn't the one you chose, or it is empty. Check that the "
            "right drive is connected, or choose the place again to start a new backup.")
    now = dt.datetime.now()
    job.say("Checking what is there")
    folders = store.settings()["folders"]
    have = tree(place, folders, job.look)
    copied = store.load("copied.json")
    if copied.get("place") != store.settings()["place"]["id"]:
        copied = {"place": store.settings()["place"]["id"], "files": {}}
    seen = copied["files"]

    clips = {**_old_index(place), **{c["id"]: c for c in box.clips()}}
    todo = []
    for part in ("tags", "thumbnails", "videos", "photos", "highlights"):
        if part not in parts:
            continue
        for name, source, size, when in box.files(PART[part]):
            target = backup_name(name, clips, folders)
            if target is None:
                continue
            old, stamp = have.get(name), [size, when.timestamp()]
            if old is None or old[1] != size or (part == "tags" and seen.get(name) != stamp):
                todo.append((name, source, old[0] if old else target, size, stamp, part))
    job.total = sum(t[3] for t in todo)
    free = place.free()
    if free is not None and free < job.total + ROOM:
        raise places.PlaceError(f"There isn't enough space for this backup. It needs "
                                f"{job.total / 1e9:.1f} GB and {free / 1e9:.1f} GB is free.")
    place.write("How to restore.txt", README.encode())
    if {"videos", "tags"} & set(parts):
        index = json.dumps({"clips": clips}, indent=1).encode()
        place.write("clips_index.json", index)
        place.write("clips.csv", _sheet(place, clips, record, folders))
    if "settings" in parts:
        _settings(place, box, now)
    job.say("Copying")
    counts = {}
    try:
        for name, source, target, size, stamp, part in todo:
            job.look()
            if place.write(target, source, job.step):
                counts[part] = counts.get(part, 0) + 1
                if part == "tags":
                    seen[name] = stamp
    finally:
        store.save("copied.json", copied)
    return counts


# ---------- reading a backup folder as if it were a zip ----------

Info = namedtuple("Info", "filename file_size date_time place_name flag_bits")


class AsZip:
    """Enough of zipfile.ZipFile for restore/unpack.py."""

    def __init__(self, place):
        self.place = place
        top, _ = place.sizes("")
        if layout.README not in top or "clips_index.json" not in top:
            place.close()
            raise places.PlaceError("There is no backup in this place yet.")

        def info(name, where, size, modified):
            return Info(name, size, dt.datetime.fromtimestamp(modified).timetuple()[:6], where, 0)

        self.infos = [info(layout.README, layout.README, *top["clips_index.json"]),
                      info(layout.INDEX, "clips_index.json", *top["clips_index.json"])]
        self.infos += [info(n, *found) for n, found in tree(place, store.settings()["folders"]).items()]
        _, days = place.sizes("settings")
        days = sorted(d for d in days if SETTINGS_DAY.fullmatch(d))
        if days:
            self._settings("settings/" + days[-1], "", info)

    def _settings(self, base, inner, info):
        files, folders = self.place.sizes(base + inner)
        for f, found in files.items():
            self.infos.append(info(f"{inner}/{f}".strip("/"), f"{base}{inner}/{f}", *found))
        for f in folders:
            self._settings(base, f"{inner}/{f}", info)

    def infolist(self):
        return [_Entry(i) for i in self.infos]

    def read(self, entry):
        return self.place.read(entry.info.place_name) or b""

    def open(self, entry):
        return self.place.open(entry.info.place_name)

    def close(self):
        self.place.close()


class _Entry:
    def __init__(self, info):
        self.info, self.filename, self.file_size = info, info.filename, info.file_size
        self.date_time, self.flag_bits = info.date_time, 0

    def is_dir(self):
        return False
