"""Finished highlights videos and their settings, in DATA_DIR/highlights.

Each video is <date>-<kind>.mp4 with a .jpg picture and a .json saying
what is in it. The .json is written last, so a video without one was
never finished. Only files with those names are ever deleted, and
nothing here knows where the clips are.
"""

import datetime
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time

from .. import config
from . import picking

log = logging.getLogger("blinklocal.highlights")

NAME = re.compile(r"(\d{4}-\d{2}-\d{2})-(day|night)")
TIME = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
DEFAULTS = {"auto": False, "time": "08:00", "keep_days": 14, "max_mb": 1000,
            "last_run": None}
KEEP_DAYS = (1, 365)
MAX_MB = (100, 20000)


def make_id(kind, day):
    return f"{day.isoformat()}-{kind}"


def _write(folder, name, text):
    """Replace a file in one step. mkstemp makes it 0600."""
    os.makedirs(folder, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".new-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, os.path.join(folder, name))
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _read(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


class Shelf:
    def __init__(self, folder=None):
        self.folder = folder or os.path.join(config.DATA_DIR, "highlights")
        self._lock = threading.RLock()

    # ---------- settings ----------

    def settings(self):
        stored = _read(os.path.join(self.folder, "settings.json"))
        out = dict(DEFAULTS)
        for key, value in stored.items():
            if key in out:
                try:
                    out[key] = self._checked(key, value)
                except ValueError:
                    pass                    # a damaged value: the default
        return out

    @staticmethod
    def _checked(key, value):
        if key == "auto":
            if not isinstance(value, bool):
                raise ValueError("auto must be true or false")
        elif key == "time":
            if not isinstance(value, str) or not TIME.fullmatch(value):
                raise ValueError("Choose a time.")
        elif key == "last_run":
            if value is not None:
                datetime.date.fromisoformat(str(value))
        else:
            low, high = KEEP_DAYS if key == "keep_days" else MAX_MB
            if isinstance(value, bool) or not isinstance(value, int) \
                    or not low <= value <= high:
                raise ValueError(f"Choose a number from {low} to {high}.")
        return value

    def save_settings(self, patch, now=None):
        """Merge a checked patch. Raises ValueError and saves nothing if
        any of it is wrong."""
        if not isinstance(patch, dict) or not patch:
            raise ValueError("There is nothing to save.")
        for key, value in patch.items():
            if key not in DEFAULTS:
                raise ValueError("That setting is not known.")
            self._checked(key, value)
        with self._lock:
            new = {**self.settings(), **patch}
            now = now or datetime.datetime.now()
            if patch.get("auto") and new["time"] <= now.strftime("%H:%M"):
                # Turned on after today's time: the first is tomorrow's.
                new["last_run"] = now.date().isoformat()
            _write(self.folder, "settings.json", json.dumps(new, indent=2))
        return new

    # ---------- videos ----------

    def path(self, video_id, ending):
        if not NAME.fullmatch(str(video_id)):
            raise ValueError("not a highlights video")
        return os.path.join(self.folder, f"{video_id}{ending}")

    def get(self, video_id):
        try:
            info = _read(self.path(video_id, ".json"))
            size = os.path.getsize(self.path(video_id, ".mp4"))
        except (ValueError, OSError):
            return None
        if not isinstance(info.get("parts"), list):
            return None
        day, kind = NAME.fullmatch(video_id).groups()
        return {**info, "id": video_id, "date": day, "kind": kind,
                "size": size}

    def videos(self):
        """Newest day first."""
        try:
            names = os.listdir(self.folder)
        except OSError:
            return []
        ids = {n[:-5] for n in names
               if n.endswith(".json") and NAME.fullmatch(n[:-5])}
        found = [v for v in map(self.get, ids) if v]
        return sorted(found, key=lambda v: (v["date"], v["kind"]), reverse=True)

    def used(self):
        total = 0
        try:
            for entry in os.scandir(self.folder):
                if entry.is_file(follow_symlinks=False):
                    total += entry.stat(follow_symlinks=False).st_size
        except OSError:
            pass
        return total

    def put(self, video_id, video, picture, info):
        """Take in a finished video, in place of any older one."""
        os.makedirs(self.folder, mode=0o700, exist_ok=True)
        with self._lock:
            for source, ending in ((picture, ".jpg"), (video, ".mp4")):
                if source is None:
                    continue
                fd, tmp = tempfile.mkstemp(dir=self.folder, prefix=".new-")
                os.close(fd)
                try:
                    shutil.copyfile(source, tmp)
                    os.replace(tmp, self.path(video_id, ending))
                except BaseException:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
                    raise
            _write(self.folder, f"{video_id}.json",
                   json.dumps(info, ensure_ascii=False))
        self.tidy(keep=video_id)

    def remove(self, video_id):
        for ending in (".json", ".jpg", ".mp4"):
            try:
                os.unlink(self.path(video_id, ending))
            except FileNotFoundError:
                pass
            except OSError as exc:
                log.warning("%s%s could not be deleted: %s", video_id,
                            ending, exc)

    def tidy(self, keep=None, now=None):
        """Delete what is past its days, then the oldest made until the
        rest fits, then whatever an interrupted copy left behind."""
        now = time.time() if now is None else now
        with self._lock:
            s = self.settings()
            videos = sorted(self.videos(), key=lambda v: v.get("made_at") or 0)
            for v in list(videos):
                if v["id"] != keep and now - (v.get("made_at") or 0) \
                        > s["keep_days"] * 86400:
                    self.remove(v["id"])
                    videos.remove(v)
            used = sum(v["size"] for v in videos)
            for v in videos:
                if used <= s["max_mb"] * 1024 * 1024:
                    break
                if v["id"] != keep:
                    self.remove(v["id"])
                    used -= v["size"]
            try:
                names = os.listdir(self.folder)
            except OSError:
                return
            for name in names:
                stem, ending = os.path.splitext(name)
                left = name.startswith(".new-") or (
                    ending in (".mp4", ".jpg") and NAME.fullmatch(stem)
                    and f"{stem}.json" not in names)
                path = os.path.join(self.folder, name)
                try:
                    if left and now - os.path.getmtime(path) > 3600:
                        os.unlink(path)
                except OSError:
                    pass


def day_from(text):
    """A date from the page. Raises ValueError for anything else."""
    if not isinstance(text, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise ValueError("Choose a day.")
    return datetime.date.fromisoformat(text)


def kind_from(text):
    if text not in picking.KINDS:
        raise ValueError("Choose the day or the night.")
    return text
