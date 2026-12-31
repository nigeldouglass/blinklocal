"""Where regular photos are kept.

  photos/<camera id>/<YYYY-MM>/20261230T120000Z.jpg     the photo
                               20261230T120000Z.s.jpg   a small version
                               index.json               {id: [bytes, source]}

A photo's name is the UTC time it was taken, so sorting names sorts photos
and nothing has to be opened to list them. The month indexes add the size
and where the photo came from. They are read once and then kept in memory;
one that is missing or damaged is made again from the files beside it.

Everything here stays inside the photos folder. Deleting builds each path
from a checked camera id and photo id, and refuses links.
"""

import bisect
import datetime as dt
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time

from .. import config
from ..clips import settings as clip_settings
from ..health.checks import DISK_LOW_BYTES, DISK_LOW_SHARE

log = logging.getLogger("blinklocal.photos")

UTC = dt.timezone.utc
CAMERA_ID = re.compile(r"[A-Za-z0-9]{1,40}")
PHOTO_ID = re.compile(r"\d{8}T\d{6}Z")
MONTH = re.compile(r"\d{4}-\d{2}")
SMALL_WIDTH = 480
SOURCES = ("schedule", "refresh")


def root():
    return os.path.join(config.DATA_DIR, "photos")


def _private_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def write_json(path, data):
    _private_dir(os.path.dirname(path))
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")  # 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, sort_keys=True)
        os.replace(tmp, path)
    except BaseException:
        _unlink(tmp)
        raise


def _unlink(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def photo_id(when):
    return when.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def taken_at(pid):
    return dt.datetime.strptime(pid, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)


def _off(local, at):
    """Minutes between a local time and a clock time on the same day."""
    hour, minute = at.split(":")
    return abs(local.hour * 60 + local.minute - int(hour) * 60 - int(minute))


def fingerprint(path):
    """What the picture shows, as one value: the same picture gives the
    same value even when the file around it was written again. None when it
    can't be read as a picture."""
    try:
        proc = subprocess.run(
            [clip_settings.FFMPEG_BIN, "-v", "error", "-xerror", "-i", path,
             "-frames:v", "1", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-"],
            capture_output=True, timeout=30)
    except (subprocess.SubprocessError, OSError):
        return None
    if proc.returncode or not proc.stdout:
        return None
    return hashlib.sha256(proc.stdout).hexdigest()


def disk_low():
    try:
        got = shutil.disk_usage(_private_dir(root()))
    except OSError:
        return False
    return got.free < min(DISK_LOW_BYTES, got.total * DISK_LOW_SHARE)


class PhotoStore:
    def __init__(self):
        self._lock = threading.RLock()
        self._photos = None          # camera -> {id: [bytes, source]}
        self._order = {}             # camera -> ids, oldest first
        self._local = {}             # id -> its local time

    # ------------------------------------------------------------ paths

    def _month_dir(self, cid, month):
        if not CAMERA_ID.fullmatch(cid) or not MONTH.fullmatch(month):
            raise ValueError("not a photo folder")
        return os.path.join(root(), cid, month)

    def path(self, cid, pid, small=False):
        if not PHOTO_ID.fullmatch(pid):
            raise ValueError("not a photo")
        return os.path.join(self._month_dir(cid, f"{pid[:4]}-{pid[4:6]}"),
                            pid + (".s.jpg" if small else ".jpg"))

    def _inside(self, folder):
        """A real folder of ours, not a link to somewhere else."""
        return os.path.realpath(folder) == os.path.join(
            os.path.realpath(root()), *folder.split(os.sep)[-2:])

    # ---------------------------------------------------------- reading

    def _load(self):
        if self._photos is not None:
            return
        photos = {}
        for cam in _folders(root(), CAMERA_ID):
            for month in _folders(cam.path, MONTH):
                if self._inside(month.path):
                    found = self._load_month(month.path)
                    if found:
                        photos.setdefault(cam.name, {}).update(found)
        self._photos = photos
        self._order = {cid: sorted(ids) for cid, ids in photos.items()}

    def _load_month(self, folder):
        path = os.path.join(folder, "index.json")
        try:
            with open(path, encoding="utf-8") as fh:
                listed = json.load(fh)
        except (OSError, ValueError):
            listed = None
        good = {}
        for pid, row in (listed.items() if isinstance(listed, dict) else ()):
            if PHOTO_ID.fullmatch(pid) and isinstance(row, list) and len(row) == 2 \
                    and isinstance(row[0], int):
                good[pid] = [row[0], row[1] if row[1] in SOURCES else ""]
        # The files are the truth; the index only saves looking at each.
        here = {e.name[:-4] for e in os.scandir(folder)
                if e.name.endswith(".jpg") and PHOTO_ID.fullmatch(e.name[:-4])
                and e.is_file(follow_symlinks=False)}
        out = {pid: good.get(pid) or [self._size(folder, pid), ""] for pid in here}
        if out != listed:
            try:
                write_json(path, out)
            except OSError as exc:
                log.warning("photo index not saved: %s", exc)
        return out

    @staticmethod
    def _size(folder, pid):
        total = 0
        for end in (".jpg", ".s.jpg"):
            try:
                total += os.path.getsize(os.path.join(folder, pid + end))
            except OSError:
                pass
        return total

    def local(self, pid):
        got = self._local.get(pid)
        if got is None:
            got = self._local[pid] = taken_at(pid).astimezone()
        return got

    def day(self, pid):
        return self.local(pid).date().isoformat()

    def has(self, cid, pid):
        with self._lock:
            self._load()
            return pid in self._photos.get(cid, {})

    def summary(self):
        """camera -> count, bytes, first and last photo."""
        with self._lock:
            self._load()
            return {cid: {"count": len(ids),
                          "bytes": sum(r[0] for r in self._photos[cid].values()),
                          "first": ids[0], "last": ids[-1]}
                    for cid, ids in self._order.items() if ids}

    def describe(self, cid, pid):
        return {"id": pid, "time": taken_at(pid).isoformat(), "day": self.day(pid)}

    def page(self, cid, before=None, day=None, limit=48):
        """Newest first. Returns (photos, whether there are older ones)."""
        with self._lock:
            self._load()
            ids = self._order.get(cid, [])
            if before:
                ids = ids[:bisect.bisect_left(ids, before)]
            if day:
                ids = self._of_days(ids, day, day)
            return ([self.describe(cid, p) for p in reversed(ids[-limit:])],
                    len(ids) > limit)

    def _of_days(self, ids, first, last):
        """The ids of some local days, found by their UTC dates and one
        day either side, so that only those have their time worked out."""
        one = dt.timedelta(days=1)
        a = (dt.date.fromisoformat(first) - one).strftime("%Y%m%d")
        b = (dt.date.fromisoformat(last) + 2 * one).strftime("%Y%m%d")
        near = ids[bisect.bisect_left(ids, a):bisect.bisect_left(ids, b)]
        return [p for p in near if first <= self.day(p) <= last]

    def beside(self, cid, pid):
        """The photos just before and after, for the larger view."""
        with self._lock:
            self._load()
            ids = self._order.get(cid, [])
            i = bisect.bisect_left(ids, pid)
            if i >= len(ids) or ids[i] != pid:
                return None
            return {**self.describe(cid, pid),
                    "older": ids[i - 1] if i else None,
                    "newer": ids[i + 1] if i + 1 < len(ids) else None}

    def days(self, cid, month):
        """local day -> number of photos, for one month of the calendar."""
        first = dt.date.fromisoformat(month + "-01")
        last = (first + dt.timedelta(days=31)).replace(day=1) - dt.timedelta(days=1)
        out = {}
        with self._lock:
            self._load()
            for pid in self._of_days(self._order.get(cid, []),
                                     first.isoformat(), last.isoformat()):
                out[self.day(pid)] = out.get(self.day(pid), 0) + 1
        return out

    def daily(self, cid, first, last, at):
        """local day -> the photo nearest a clock time."""
        out = {}
        with self._lock:
            self._load()
            for pid in self._of_days(self._order.get(cid, []), first, last):
                off = _off(self.local(pid), at)
                day = self.day(pid)
                if day not in out or off < out[day][1]:
                    out[day] = (pid, off)
        return out

    # ---------------------------------------------------------- writing

    def add(self, cid, when, picture, source):
        """Keep a copy of a picture. Returns its id. The small version
        goes first: a photo is only counted once its own file is there."""
        pid = photo_id(when)
        final, small = self.path(cid, pid), self.path(cid, pid, small=True)
        folder = _private_dir(os.path.dirname(final))
        for path in (os.path.dirname(folder), folder):
            os.chmod(path, 0o700)
        if not self._inside(folder):
            raise OSError("the photo folder is a link")
        fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
        os.close(fd)
        try:
            if self._shrink(picture, tmp):
                os.replace(tmp, small)
            shutil.copyfile(picture, tmp)
            os.chmod(tmp, 0o600)
            os.replace(tmp, final)
        finally:
            _unlink(tmp)
        with self._lock:
            self._load()
            photos = self._photos.setdefault(cid, {})
            photos[pid] = [self._size(folder, pid), source]
            ids = self._order.setdefault(cid, [])
            i = bisect.bisect_left(ids, pid)
            if i == len(ids) or ids[i] != pid:
                ids.insert(i, pid)
            self._save_month(cid, pid[:6])
        return pid

    @staticmethod
    def _shrink(picture, out):
        try:
            proc = subprocess.run(
                [clip_settings.FFMPEG_BIN, "-y", "-v", "error", "-i", picture,
                 "-vf", f"scale='min({SMALL_WIDTH},iw)':-2", "-frames:v", "1",
                 "-q:v", "5", "-f", "mjpeg", out],
                capture_output=True, timeout=30)
        except (subprocess.SubprocessError, OSError):
            return False
        return proc.returncode == 0 and os.path.getsize(out) > 0

    def _save_month(self, cid, ym):
        """The files are already right, so a full disk here loses nothing:
        the index is put right at the next start."""
        rows = {p: r for p, r in self._photos.get(cid, {}).items()
                if p.startswith(ym)}
        try:
            write_json(os.path.join(self._month_dir(cid, f"{ym[:4]}-{ym[4:]}"),
                                    "index.json"), rows)
        except OSError as exc:
            log.warning("photo index not saved: %s", exc)

    def delete(self, cid, pids):
        """Delete photos by id. Returns how many went."""
        months, gone = set(), 0
        with self._lock:
            self._load()
            for pid in pids:
                if pid not in self._photos.get(cid, {}):
                    continue
                path = self.path(cid, pid)
                if not self._inside(os.path.dirname(path)):
                    log.warning("not deleting through a link: %s", path)
                    continue
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    log.warning("photo %s not deleted: %s", pid, exc)
                    continue
                _unlink(self.path(cid, pid, small=True))
                del self._photos[cid][pid]
                self._local.pop(pid, None)
                months.add(pid[:6])
                gone += 1
            if gone:
                self._order[cid] = sorted(self._photos[cid])
            for ym in months:
                self._save_month(cid, ym)
        return gone

    def old(self, settings, now):
        """camera -> the ids that are past the time to keep."""
        if not settings["keep_days"]:
            return {}
        limit = (now.astimezone().date()
                 - dt.timedelta(days=settings["keep_days"])).isoformat()
        out = {}
        with self._lock:
            self._load()
            for cid, ids in self._order.items():
                if not ids:
                    continue
                # Names are in UTC and days are local, so each is checked.
                stop = bisect.bisect_left(ids, limit.replace("-", "") + "T99")
                old = [p for p in ids[:stop] if self.day(p) < limit]
                if old and settings["keep_daily"]:
                    kept = {pid for pid, _ in self.daily(
                        cid, self.day(old[0]), self.day(old[-1]),
                        settings["daily_at"]).values()}
                    old = [p for p in old if p not in kept]
                if old:
                    out[cid] = old
        return out

    def size_of(self, found):
        with self._lock:
            return sum(self._photos[cid][p][0] for cid, ids in found.items() for p in ids)

    def tidy(self, settings, now):
        """Delete what is past its time, and what a crash left behind."""
        gone = sum(self.delete(cid, ids)
                   for cid, ids in self.old(settings, now).items())
        for cam in _folders(root(), CAMERA_ID):
            for month in _folders(cam.path, MONTH):
                if not self._inside(month.path):
                    continue
                for entry in os.scandir(month.path):
                    if entry.name.endswith(".tmp") and time.time() - entry.stat(
                            follow_symlinks=False).st_mtime > 3600:
                        _unlink(entry.path)
        if gone:
            log.info("deleted %d photos past the time to keep", gone)
        return gone


def _folders(path, name):
    try:
        return [e for e in os.scandir(path) if name.fullmatch(e.name)
                and e.is_dir(follow_symlinks=False)]
    except OSError:
        return []
