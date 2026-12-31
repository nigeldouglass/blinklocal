"""Making a highlights video: a few seconds of each chosen clip, redrawn
to one size and speed, with the time and camera on it, then joined.

Each part is made by itself, so a clip that can't be read is left out
instead of spoiling the video, and only one is ever open at a time. The
parts keep their sound uncompressed until the end: compressing each one
would leave a click at every join.

One build at a time. It runs at the lowest priority and stands still
while a live view, a recording or a clip copy is going on.
"""

import datetime
import logging
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

from ..clips import moments, motionpic, settings as clip_settings
from . import picking, shelf as shelf_mod

log = logging.getLogger("blinklocal.highlights")

WIDTH, HEIGHT, FPS, RATE = 1280, 720, 30, 48000
WORK_SECONDS = 15 * 60          # of work, not counting time spent waiting
WAIT_SECONDS = 60 * 60          # in all, for live view and copying
QUIET_SECONDS = 3               # a queue of clips pauses between copies
NEED_BYTES = 500 * 1024 * 1024
PREFIX = "blink-highlights"
# In the Docker image these come with ffmpeg (fonts-dejavu-core).
FONTS = ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
         "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
         "/System/Library/Fonts/Supplemental/Arial Bold.ttf")

JobError, Cancelled = moments.JobError, moments.Cancelled


class Busy(Exception):
    """Another video is being made."""


def temp_dir():
    return os.environ.get("HIGHLIGHTS_TMP_DIR") or os.path.join(
        tempfile.gettempdir(), PREFIX)


def purge():
    """Start-up: a build that a restart cut short can't be carried on."""
    path = temp_dir()
    if not os.path.islink(path):
        shutil.rmtree(path, ignore_errors=True)


def font():
    return next((f for f in FONTS if os.path.exists(f)), None)


def clock(when):
    return f"{when.hour % 12 or 12}:{when.minute:02d} {'AM' if when.hour < 12 else 'PM'}"


def _step_aside():
    """Lowest priority for this thread and the ffmpeg it starts. Linux
    keeps a priority per thread; elsewhere it would slow the whole app."""
    if sys.platform.startswith("linux"):
        try:
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 19)
        except OSError:
            pass


class Build:
    def __init__(self, store, shelf, busy, kind, day, by=None):
        self.id = secrets.token_urlsafe(9)
        self.store, self.shelf, self.busy = store, shelf, busy
        self.kind, self.day, self.by = kind, day, by
        self.video_id = shelf_mod.make_id(kind, day)
        self.state = "working"          # ready | failed | cancelled
        self.message = "Choosing the clips"
        self.waiting = None
        self.error = None
        self.cancel = threading.Event()
        self.waited = 0.0
        self.began = time.monotonic()
        self.dir = None
        self.labels = font() is not None
        self.formats = set()            # of the parts made so far

    def running(self):
        return self.state == "working"

    def public(self):
        return {"id": self.id, "video": self.video_id, "kind": self.kind,
                "date": self.day.isoformat(), "state": self.state,
                "message": f"Waiting while {self.waiting}" if self.waiting
                else self.message, "error": self.error}

    # ---------- giving way ----------

    def check(self, proc=None):
        """Stop if asked to, and wait while something else needs the
        server. A running ffmpeg is frozen for as long as that takes."""
        if self.cancel.is_set():
            raise Cancelled()
        reason = self.busy()
        if reason:
            self._wait(reason, proc)
        if time.monotonic() - self.began - self.waited > WORK_SECONDS:
            raise JobError("Making the video took too long, so it was stopped.")

    def _wait(self, reason, proc):
        self.waiting, start, quiet = reason, time.monotonic(), None
        if proc is not None:
            proc.send_signal(signal.SIGSTOP)
        try:
            while quiet is None or time.monotonic() - quiet < QUIET_SECONDS:
                if self.cancel.wait(0.5):
                    raise Cancelled()
                if self.waited + time.monotonic() - start > WAIT_SECONDS:
                    raise JobError("The server was busy for an hour, so the "
                                   "video was not made. Try again later.")
                now = self.busy()
                if now:
                    self.waiting, quiet = now, None
                elif quiet is None:
                    quiet = time.monotonic()
        finally:
            self.waited += time.monotonic() - start
            self.waiting = None
            if proc is not None:
                proc.send_signal(signal.SIGCONT)

    def ffmpeg(self, *args):
        """True when it worked. Runs in the build's own folder."""
        self.check()
        with tempfile.TemporaryFile() as err:
            proc = subprocess.Popen(
                [clip_settings.FFMPEG_BIN, "-nostdin", "-v", "error",
                 "-protocol_whitelist", "file,pipe", *args[:-1], "-y", args[-1]],
                stdout=subprocess.DEVNULL, stderr=err, cwd=self.dir)
            try:
                while proc.poll() is None:
                    self.check(proc)
                    try:
                        proc.wait(0.3)
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
            if proc.returncode == 0:
                return True
            err.seek(0)
            log.warning("ffmpeg stopped on a highlights part: %s",
                        err.read(1500).decode("utf-8", "replace"))
        return False

    # ---------- the work ----------

    def run(self):
        _step_aside()
        try:
            self.dir = tempfile.mkdtemp(dir=moments._own_folder(temp_dir()))
            if shutil.disk_usage(self.dir).free < NEED_BYTES:
                raise JobError("The server does not have enough free space.")
            if self.labels:         # a plain name needs no quoting in a filter
                shutil.copyfile(font(), os.path.join(self.dir, "label.ttf"))
            self._work()
            self.state = "ready"
        except Cancelled:
            self.state = "cancelled"
        except JobError as exc:
            self.error, self.state = str(exc), "failed"
        except Exception:
            log.exception("making a highlights video failed")
            self.error, self.state = "The video could not be made.", "failed"
        finally:
            if self.dir:
                shutil.rmtree(self.dir, ignore_errors=True)

    def _choose(self, clips):
        """The parts to use, best first. Looking for movement in a clip
        takes a second or two, so it stops when there are enough."""
        moving, still = [], []
        for clip in picking.in_order(clips):
            if len(moving) >= picking.MAX_CLIPS \
                    or len(moving) + len(still) >= 2 * picking.MAX_CLIPS:
                break
            self.message = f"Looking for the best moments ({len(moving) + len(still) + 1})"
            self.check()
            path = self.store.clip_path(clip["id"])
            info = moments.probe(path)
            if info is None or info["seconds"] < picking.SHORTEST:
                continue
            clip = {**clip, "path": path, "length": info["seconds"],
                    "sound": bool(info["audio"]),
                    "best": motionpic.best_time(path, info["seconds"])}
            (still if clip["best"] is None else moving).append(clip)
        return (moving + still)[:picking.MAX_CLIPS]

    def _part(self, clip, seconds, name):
        """One part, exactly as long as its frames. False if the clip
        can't be read."""
        start, seconds = picking.window(clip["best"], clip["length"], seconds)
        frames = int(seconds * FPS)
        seconds = frames / FPS
        look = (f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease"
                ":out_range=tv,"
                f"pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={FPS},"
                # A clip can end a frame or two before it says it does.
                f"tpad=stop_mode=clone:stop_duration=1")
        label = ""
        if self.labels:
            text = f"{clock(clip['when'])}  {clip['camera']}"
            with open(os.path.join(self.dir, "label.txt"), "w",
                      encoding="utf-8") as fh:
                fh.write("".join(c for c in text if c.isprintable())[:60])
            label = (",drawtext=fontfile=label.ttf:textfile=label.txt:"
                     "expansion=none:fontsize=28:fontcolor=white:box=1:"
                     # Clear of Blink's logo and of a player's controls.
                     "boxcolor=black@0.55:boxborderw=12:x=w-tw-28:y=28")
        sound = (f"aresample={RATE},aformat=sample_fmts=s16:channel_layouts=stereo,"
                 f"apad,atrim=0:{seconds:.4f},afade=t=in:d=0.15,"
                 f"afade=t=out:st={max(0, seconds - 0.15):.3f}:d=0.15,"
                 "asetpts=PTS-STARTPTS")

        def make(label):
            source = ["-ss", str(start), "-t", f"{seconds + 1:.3f}",
                      "-f", "mov", "-i", clip["path"]]
            if not clip["sound"]:
                source += ["-f", "lavfi", "-i", f"anullsrc=r={RATE}:cl=stereo"]
            made = os.path.join(self.dir, name)
            ok = self.ffmpeg(
                *source, "-map", "0:v:0",
                "-map", "0:a:0" if clip["sound"] else "1:a:0",
                "-vf", f"{look}{label},format=yuv420p", "-af", sound,
                "-frames:v", str(frames), "-t", f"{seconds:.4f}",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                "-profile:v", "high", "-level", "4.0", "-bf", "0",
                "-threads", "2", "-video_track_timescale", "30000",
                "-color_range", "tv", "-colorspace", "bt709",
                "-color_primaries", "bt709", "-color_trc", "bt709",
                "-c:a", "pcm_s16le", name)
            info = moments.probe(made) if ok else None
            if info is not None:
                self.formats.add(info["format"][0])
            return info is not None

        if make(label):
            return start, seconds
        if label and make(""):
            # This ffmpeg can't write on the picture. The page lists the
            # times and cameras as well, so the video is still worth having.
            log.info("highlights: no time and camera on the picture")
            self.labels = False
            return start, seconds
        return None

    def _work(self):
        self.check()
        found = picking.candidates(self.store, self.kind, self.day).get(self.day, [])
        here = [c for c in found if c["here"]
                and os.path.exists(self.store.clip_path(c["id"]))]
        if len(here) < picking.MIN_CLIPS:
            raise JobError(too_little(len(here), len(found) - len(here)))
        chosen = self._choose(here)
        if len(chosen) < picking.MIN_CLIPS:
            raise JobError("Too few of these clips can be read.")
        length = picking.part_length(len(chosen))
        best = chosen[0]["id"]
        parts, at, files = [], 0.0, []
        for n, clip in enumerate(sorted(chosen, key=lambda c: c["when"]), 1):
            self.message = f"Cutting clip {n} of {len(chosen)}"
            name = f"part{n}.mov"
            made = self._part(clip, length, name)
            if made is None:
                continue
            start, seconds = made
            parts.append({"clip": clip["id"], "camera": clip["camera"],
                          "time": clip["when"].isoformat(timespec="seconds"),
                          "subject": clip["subject"], "from": start,
                          "at": round(at, 2), "seconds": round(seconds, 2)})
            files.append(name)
            at += seconds
        if len(parts) < picking.MIN_CLIPS:
            raise JobError("Too few of these clips can be read.")
        self.message = "Joining the parts"
        with open(os.path.join(self.dir, "list.txt"), "w") as fh:
            fh.writelines(f"file '{f}'\n" for f in files)
        # The parts share one video format, so they join as they are.
        video = ["copy"] if len(self.formats) == 1 else [
            "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt",
            "yuv420p", "-threads", "2"]
        if not self.ffmpeg("-f", "concat", "-safe", "0", "-i", "list.txt",
                           "-map", "0:v:0", "-map", "0:a:0", "-c:v", *video,
                           "-c:a", "aac", "-b:a", "128k",
                           "-movflags", "+faststart", "out.mp4"):
            raise JobError("The parts could not be joined.")
        out = os.path.join(self.dir, "out.mp4")
        info = moments.probe(out)
        if info is None:
            raise JobError("The parts could not be joined.")
        cover = next((p for p in parts if p["clip"] == best), parts[0])
        has_picture = self.ffmpeg(
            "-ss", f"{cover['at'] + 0.4 * cover['seconds']:.2f}", "-i", "out.mp4",
            "-frames:v", "1", "-vf", "scale=640:-2", "-q:v", "4", "cover.jpg")
        self.check()
        now = datetime.datetime.now()
        self.shelf.put(
            self.video_id, out,
            os.path.join(self.dir, "cover.jpg") if has_picture else None,
            {"made_at": int(time.time()), "seconds": round(info["seconds"], 1),
             # Made before the day was over, so later clips are missing.
             "early": now < picking.period(self.kind, self.day)[1],
             "not_here": len(found) - len(here), "parts": parts})


def too_little(here, away):
    """Why there is no video for a day."""
    n = "No clips" if not here else "Only 1 clip" if here == 1 \
        else f"Only {here} clips"
    text = (f"{n} with something to show. A video needs at least "
            f"{picking.MIN_CLIPS}.")
    if away:
        text += (f" {away} more {'is' if away == 1 else 'are'} not on this "
                 "server.")
    return text


class Maker:
    """Keeps the one build that is running, or the last one."""

    def __init__(self, store, shelf, busy=lambda: None):
        self.store, self.shelf, self.busy = store, shelf, busy
        self._lock = threading.Lock()
        self.job = None

    def start(self, kind, day, by=None):
        with self._lock:
            job = self.job
            if job is not None and job.running():
                if job.kind == kind and job.day == day and not job.cancel.is_set():
                    return job
                raise Busy()
            job = self.job = Build(self.store, self.shelf, self.busy, kind,
                                   day, by)
        threading.Thread(target=job.run, daemon=True, name="highlights").start()
        return job

    def stop(self):
        with self._lock:
            if self.job is not None and self.job.running():
                self.job.cancel.set()
