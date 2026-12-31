"""The season view: one photo a day joined into a time-lapse video.

For each day the photo nearest a chosen time is used. A day without one is
left out and reported, never filled in. Where asked for, such a day can use
the picture of a clip instead, and its date then says so on the video.

Each picture is first brought to one size with its date on it, then all are
joined, so one damaged picture costs one day and not the video. ffmpeg runs
at low priority and is paused for as long as anyone has a live view open.
One video is made at a time, in a temporary folder that nothing backs up,
and the last one is kept until the next is made or the server restarts.
"""

import datetime as dt
import functools
import logging
import os
import secrets
import shutil
import signal
import subprocess
import tempfile
import threading
import time

from ..clips import settings as clip_settings
from ..clips.moments import _own_folder, probe

log = logging.getLogger("blinklocal.photos")

MIN_DAYS = 3
MAX_SPAN = 800                  # days between the two dates
SPEEDS = (2, 5, 10)             # photos a second; each divides FPS
FPS = 30
WIDTH, HEIGHT = 1280, 720
WORK_SECONDS = 15 * 60          # of work, not counting pauses
PAUSE_SECONDS = 30 * 60
FAR_MINUTES = 120               # a photo this far from the time is counted
# DejaVu comes with ffmpeg in the server's image; the others are for
# running on a Mac.
FONTS = ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
         "/Library/Fonts/Arial Unicode.ttf",
         "/System/Library/Fonts/Supplemental/Arial.ttf")
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


class SeasonError(Exception):
    """Carries the sentence shown on the page."""


class Busy(Exception):
    pass


def temp_dir():
    return os.environ.get("SEASON_TMP_DIR") or os.path.join(
        tempfile.gettempdir(), "blink-season")


def purge():
    path = temp_dir()
    if not os.path.islink(path):
        shutil.rmtree(path, ignore_errors=True)


def show(day):
    d = dt.date.fromisoformat(day)
    return f"{d.day} {MONTHS[d.month - 1]} {d:%y}"


# ------------------------------------------------------- which pictures


def clip_pictures(clips, name, first, last, at):
    """local day -> (path, minutes from the time) from the clips' own
    pictures, for one camera."""
    want = (name or "").strip().casefold()
    hour, minute = (int(x) for x in at.split(":"))
    out = {}
    if not want:
        return out
    for rec in clips.all_clips():
        if not rec.get("thumbnail_cached") or \
                (rec.get("camera") or "").strip().casefold() != want:
            continue
        try:
            when = dt.datetime.fromisoformat(rec["timestamp"]).astimezone()
        except (KeyError, TypeError, ValueError):
            continue
        day = when.date().isoformat()
        if not first <= day <= last:
            continue
        off = abs(when.hour * 60 + when.minute - hour * 60 - minute)
        if day in out and off >= out[day][1]:
            continue
        path = clips.thumb_path(rec["id"])
        if os.path.isfile(path):
            out[day] = (path, off)
    return out


def choose(photos, clips, cid, name, first, last, at, use_clips):
    """The pictures for a period, oldest first, and what is missing."""
    a, b = dt.date.fromisoformat(first), dt.date.fromisoformat(last)
    found = photos.daily(cid, first, last, at)
    spare = clip_pictures(clips, name, first, last, at)
    fill = {d: v for d, v in spare.items() if d not in found}
    frames, missing = [], []
    for n in range((b - a).days + 1):
        day = (a + dt.timedelta(days=n)).isoformat()
        if day in found:
            pid, off = found[day]
            frames.append({"day": day, "path": photos.path(cid, pid),
                           "off": off, "clip": False})
        elif use_clips and day in fill:
            frames.append({"day": day, "path": fill[day][0],
                           "off": fill[day][1], "clip": True})
        elif missing and missing[-1][1] == (a + dt.timedelta(days=n - 1)).isoformat():
            missing[-1][1] = day
        else:
            missing.append([day, day])
    return {"frames": frames, "missing": missing, "span": (b - a).days + 1,
            "photo_days": len(found), "clip_days": len(fill)}


# ------------------------------------------------------- writing dates


@functools.lru_cache(maxsize=1)
def date_font():
    """A font ffmpeg can really write with here, or None. Tried once, as
    not every ffmpeg is built with drawtext."""
    for font in FONTS:
        if not os.path.isfile(font):
            continue
        try:
            proc = subprocess.run(
                [clip_settings.FFMPEG_BIN, "-v", "error", "-f", "lavfi", "-i",
                 "color=black:s=64x64", "-vf", f"drawtext=fontfile='{font}':text=1",
                 "-frames:v", "1", "-f", "null", "-"],
                capture_output=True, timeout=20)
        except (subprocess.SubprocessError, OSError):
            return None
        if proc.returncode == 0:
            return font
    return None


# ------------------------------------------------------------ the work


class Job:
    def __init__(self, cid, name, frames, speed, live):
        self.id = secrets.token_urlsafe(12)
        self.cid, self.name = cid, name
        self.frames, self.speed, self.live = frames, speed, live
        self.state = "working"       # ready | failed | cancelled
        self.message = "Starting"
        self.error = None
        self.dates = date_font() is not None
        self.used = self.from_clips = 0
        self.first = self.last = None
        self.size = self.seconds = None
        self.cancel = threading.Event()
        self.dir = self.path = None
        self._worked = self._paused = 0.0

    def public(self):
        return {"id": self.id, "camera_id": self.cid, "state": self.state,
                "message": self.message, "error": self.error, "days": self.used,
                "from_clips": self.from_clips, "first": self.first,
                "last": self.last, "seconds": self.seconds, "size": self.size,
                "dates": self.dates, "unreadable":
                len(self.frames) - self.used if self.state == "ready" else 0}

    def run(self):
        try:
            self.dir = tempfile.mkdtemp(dir=_own_folder(temp_dir()))
            self._work()
            self.state, self.message = "ready", "Ready"
        except _Cancelled:
            self.state = "cancelled"
        except SeasonError as exc:
            self.error, self.state = str(exc), "failed"
        except Exception:  # noqa: BLE001 - the page needs an answer
            log.exception("season video failed")
            self.error, self.state = "The video could not be made.", "failed"
        if self.state != "ready":
            self.discard()

    def discard(self):
        self.path = None
        if self.dir:
            shutil.rmtree(self.dir, ignore_errors=True)

    def _work(self):
        if shutil.disk_usage(self.dir).free < 500 * 1024 * 1024:
            raise SeasonError("The server does not have enough free space to "
                              "make the video.")
        good = []
        for n, frame in enumerate(self.frames, 1):
            self.message = f"Preparing day {n} of {len(self.frames)}"
            if self._prepare(frame, len(good)):
                good.append(frame)
        if len(good) < MIN_DAYS:
            raise SeasonError(too_few(len(good)))
        self.message = "Making the video"
        out = os.path.join(self.dir, "season.mp4")
        ok = self._ffmpeg(
            "-framerate", str(self.speed), "-i", "f%05d.jpg",
            "-vf", "scale=out_range=tv:out_color_matrix=bt709,format=yuv420p",
            "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-profile:v", "high", "-level", "4.0", "-g", str(FPS),
            "-color_range", "tv", "-colorspace", "bt709", "-color_primaries",
            "bt709", "-color_trc", "bt709", "-an", "-movflags", "+faststart", out)
        made = probe(out) if ok else None
        if made is None:
            raise SeasonError("The video could not be made.")
        for name in os.listdir(self.dir):
            if name != "season.mp4":
                os.unlink(os.path.join(self.dir, name))
        self.used = len(good)
        self.from_clips = sum(f["clip"] for f in good)
        self.first, self.last = good[0]["day"], good[-1]["day"]
        self.seconds, self.size = round(made["seconds"], 1), made["size"]
        self.path = out

    def _prepare(self, frame, n):
        draw = (f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,"
                f"pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2,setsar=1")
        if self.dates:
            # From a file, so that nothing in it is read as a command.
            with open(os.path.join(self.dir, "date.txt"), "w", encoding="utf-8") as fh:
                fh.write(show(frame["day"]) + (", from a clip" if frame["clip"] else ""))
            draw += (f",drawtext=fontfile='{date_font()}':textfile=date.txt:"
                     "fontcolor=white:fontsize=34:box=1:boxcolor=black@0.6:"
                     "boxborderw=12:x=28:y=h-th-30")
        elif frame["clip"]:
            return False                # it could not be told from a photo
        out = f"f{n:05d}.jpg"
        return self._ffmpeg("-i", frame["path"], "-vf", draw, "-frames:v", "1",
                            "-q:v", "2", "-pix_fmt", "yuvj420p", out) and \
            os.path.exists(os.path.join(self.dir, out))

    def _check_time(self):
        if self._worked > WORK_SECONDS:
            raise SeasonError("Making the video took too long. Try a shorter "
                              "period.")

    def _ffmpeg(self, *args):
        self._check_time()
        self._give_way()
        with tempfile.TemporaryFile() as err:
            proc = subprocess.Popen(
                ["nice", "-n", "15", clip_settings.FFMPEG_BIN, "-nostdin", "-y",
                 "-v", "error", "-threads", "2", *args],
                cwd=self.dir, stdout=subprocess.DEVNULL, stderr=err)
            try:
                while True:
                    began = time.monotonic()
                    try:
                        proc.wait(0.3)
                    except subprocess.TimeoutExpired:
                        pass
                    self._worked += time.monotonic() - began
                    if proc.returncode is not None:
                        break
                    self._check_time()
                    if self.cancel.is_set():
                        raise _Cancelled()
                    if self.live():
                        proc.send_signal(signal.SIGSTOP)
                        self._give_way()
                        proc.send_signal(signal.SIGCONT)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
            if proc.returncode:
                err.seek(0)
                log.warning("season video: ffmpeg: %s",
                            err.read(500).decode("utf-8", "replace"))
            return proc.returncode == 0

    def _give_way(self):
        before = self.message
        while not self.cancel.is_set() and self.live():
            self.message = "Waiting for the live view to close"
            self.cancel.wait(1)
            self._paused += 1
            if self._paused > PAUSE_SECONDS:
                raise SeasonError("A live view was open for a long time, so the "
                                  "video was not made. Try again later.")
        if self.cancel.is_set():
            raise _Cancelled()
        self.message = before


class _Cancelled(Exception):
    pass


def too_few(n):
    have = "No day has a photo" if not n else \
        "Only 1 day has a photo" if n == 1 else f"Only {n} days have a photo"
    return f"{have} in this period. A video needs at least {MIN_DAYS}."


class Seasons:
    """One job at a time, and the last one made."""

    def __init__(self, photos, clips, live):
        self.photos, self.clips, self.live = photos, clips, live
        self._lock = threading.Lock()
        self._job = None

    def look(self, cid, name, first, last, at, use_clips):
        use_clips = use_clips and date_font() is not None
        got = choose(self.photos, self.clips, cid, name, first, last, at, use_clips)
        n = len(got["frames"])
        return {"span": got["span"], "days": n, "photo_days": got["photo_days"],
                "clip_days": got["clip_days"] if date_font() else 0,
                "missing": got["missing"], "dates": date_font() is not None,
                "far": sum(f["off"] > FAR_MINUTES for f in got["frames"]),
                "problem": too_few(n) if n < MIN_DAYS else None}

    def start(self, cid, name, first, last, at, use_clips, speed):
        frames = choose(self.photos, self.clips, cid, name, first, last, at,
                        use_clips and date_font() is not None)["frames"]
        if len(frames) < MIN_DAYS:
            raise SeasonError(too_few(len(frames)))
        with self._lock:
            old = self._job
            if old and old.state == "working":
                raise Busy()
            if old:
                old.discard()
            job = self._job = Job(cid, name, frames, speed, self.live)
        threading.Thread(target=job.run, daemon=True, name="season-video").start()
        return job

    def get(self, job_id=None):
        job = self._job
        return job if job and job_id in (None, job.id) else None

    def cancel(self, job_id):
        job = self.get(job_id)
        if job and job.state == "working":
            job.cancel.set()
