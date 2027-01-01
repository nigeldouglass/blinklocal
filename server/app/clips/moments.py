"""Share a whole moment: join its clips into one MP4, or into one for
each camera, on request.

A moment is only a way of looking at clips, so the joined file is never
part of the library. It is written to a temporary folder outside the
data folder (nothing there is backed up or listed), served for a few
minutes and then deleted. The folder is also emptied at start-up.

The clips' share copies (transcode.py) from one camera nearly always
have the same format, and those are joined without re-encoding, which
takes about a second. Anything else is brought to one format first.

Messages only takes a video up to a certain size. When one would be longer
or larger than that, the job stops in the state "choose", and the page
asks which is wanted: "fit", the clips from the start that do fit, or
"whole", everything, to save or to share with other apps.

The page asks for a job and then polls it. One job runs at a time. When
the polling stops, the page has gone, and the job stops too.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import shutil
import stat
import subprocess
import tempfile
import threading
import time

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from ..usbdrive import store as usb_drive
from . import services, settings, store as store_mod, transcode

log = logging.getLogger("blinklocal.moments")

MAX_CLIPS = 100
# What Messages still takes. 20 minutes is usually about 80 MB.
MESSAGE_SECONDS = 20 * 60
MESSAGE_BYTES = 95 * 1000 * 1000
KEEP_SECONDS = 10 * 60         # after it was last asked for
KEEP_BYTES = 500 * 1024 * 1024  # for all joined files together
GONE_SECONDS = 45              # no poll for this long: the page has gone
FETCH_SECONDS = 180            # with no clip arriving from the USB drive
FFMPEG_SECONDS = 900
PREFIX = "blink-moments"


class JobError(Exception):
    """Carries the sentence shown on the page."""


class Cancelled(Exception):
    pass


def temp_dir():
    return os.environ.get("MOMENTS_TMP_DIR") or os.path.join(
        tempfile.gettempdir(), PREFIX)


def _own_folder(path):
    """Create the folder, or check that the one there is ours: /tmp can
    be written to by others."""
    os.makedirs(path, mode=0o700, exist_ok=True)
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise OSError(f"{path} is not a folder of this app")
    os.chmod(path, 0o700)
    return path


def purge():
    """Start-up: nothing from before a restart is still wanted."""
    path = temp_dir()
    if os.path.islink(path):
        return
    shutil.rmtree(path, ignore_errors=True)


class Job:
    def __init__(self, store, ids, prepare, split=False, length=None):
        self.id = secrets.token_urlsafe(12)
        self.store = store
        self.ids = ids                  # oldest first
        self.prepare = prepare          # only if it is quick
        self.split = split              # one video for each camera
        self.mixed = False              # more than one camera
        self.length = length            # None (ask if it matters), fit or whole
        # ready | failed | cancelled | on_demand | choose
        self.state = "working"
        self.longest = None             # with "choose": {camera, seconds, size}
        self.trimmed = 0                # clips that did not fit in
        self.message = "Preparing the clips"
        self.error = None
        self.left_out = 0
        self.seconds = None
        self.size = None
        self.seen = time.monotonic()
        self.cancel = threading.Event()
        self.dir = None
        self.files = []                 # {path, name, camera, seconds, size}

    def running(self):
        return self.state == "working"

    def public(self):
        return {"id": self.id, "state": self.state, "message": self.message,
                "error": self.error, "left_out": self.left_out,
                "trimmed": self.trimmed, "longest": self.longest,
                "seconds": self.seconds, "size": self.size,
                "files": [{k: f[k] for k in ("name", "camera", "seconds", "size")}
                          for f in self.files]}

    # ---------- the work ----------

    def check(self):
        if self.cancel.is_set():
            raise Cancelled()
        if time.monotonic() - self.seen > GONE_SECONDS:
            raise Cancelled()

    def run(self):
        try:
            self.dir = tempfile.mkdtemp(dir=_own_folder(temp_dir()))
            self._work()
            self.seen = time.monotonic()
            self.state = "ready"
            self.message = "Ready"
        except Cancelled:
            self.state = "cancelled"
        except _Slow:
            self.state = "on_demand"
        except _Choose as exc:
            self.longest = exc.args[0]
            self.state = "choose"
        except JobError as exc:
            self.error = str(exc)
            self.state = "failed"
        except Exception:
            log.exception("joining a moment failed")
            self.error = "The clips could not be joined."
            self.state = "failed"
        if self.state != "ready":
            self.discard()

    def discard(self):
        if self.dir:
            shutil.rmtree(self.dir, ignore_errors=True)
        self.files = []

    def _here(self, clip_id):
        rec = self.store.get(clip_id) or {}
        return bool(rec.get("cached")) and os.path.exists(
            self.store.clip_path(clip_id))

    def _fetch_missing(self, ids):
        """Have the download worker copy what is still only on the USB
        drive. Returns the ids that can be used."""
        gone = set()
        waiting = []
        for cid in ids:
            if self._here(cid):
                continue
            rec = self.store.get(cid)
            waits = rec and rec.get("in_manifest") is not False \
                and usb_drive.waits(rec)
            if waits:
                raise JobError(waits)
            if self.prepare:
                raise _Slow()
            try:
                services.enqueue_download(self.store, cid)
                waiting.append(cid)
            except services.ClipServiceError:
                gone.add(cid)           # no longer on the drive
        total = len(waiting)
        moved = time.monotonic()
        while waiting:
            n = total - len(waiting) + 1
            self.message = ("Getting the clip from the USB drive" if total == 1
                            else f"Getting clip {n} of {total} from the USB drive")
            self.check()
            for cid in list(waiting):
                rec = self.store.get(cid) or {}
                if rec.get("state") == store_mod.STATE_DONE and self._here(cid):
                    waiting.remove(cid)
                    moved = time.monotonic()
                elif rec.get("state") == store_mod.STATE_FAILED:
                    waiting.remove(cid)
                    gone.add(cid)
                    moved = time.monotonic()
                elif rec.get("error") == "waiting for Blink login":
                    raise JobError("This server is not signed in to Blink, so it "
                                   "can't get the clips from the USB drive.")
            if waiting and time.monotonic() - moved > FETCH_SECONDS:
                raise JobError("Getting the clips from the USB drive took too "
                               "long. They may still arrive. Try again later.")
            if waiting:
                self.cancel.wait(1)
        self.left_out = len(gone)
        return [c for c in ids if c not in gone]

    def _work(self):
        recs = {c: self.store.get(c) or {} for c in self.ids}
        cameras = {c: str(recs[c].get("camera") or "").strip() for c in self.ids}
        groups = {}                     # camera, or "" for all -> parts
        for cid in self.ids:
            groups.setdefault(cameras[cid] if self.split else "", []).append(
                {"id": cid, "seconds": recs[cid].get("duration") or 0, "size": 0})
        # By the lengths on the list first, so that nothing is fetched
        # from the drive only to be left out.
        wanted = {p["id"] for g in self._fitting(groups).values() for p in g}
        ids = self._fetch_missing([c for c in self.ids if c in wanted])
        recs = {c: self.store.get(c) or {} for c in ids}
        self.mixed = len({cameras[c] for c in ids}) > 1
        parts, firsts, groups = [], {}, {}
        for n, cid in enumerate(ids, 1):
            self.message = f"Checking clip {n} of {len(ids)}"
            self.check()
            part = probe(self.store.share_path(cid))
            if part is None:
                if self.prepare:
                    raise _Slow()
                part = self._share_copy(cid)
            if part is None:
                self.left_out += 1
            else:
                parts.append(part)
                name = cameras[cid] if self.split else ""
                firsts.setdefault(name, cid)
                groups.setdefault(name, []).append(part)
        if not parts:
            raise JobError("None of these clips can be read.")
        groups = self._fitting(groups)
        parts = [p for group in groups.values() for p in group]
        need = 3 * sum(p["size"] for p in parts)
        if shutil.disk_usage(self.dir).free < need + 200 * 1024 * 1024:
            raise JobError("The server does not have enough free space to join "
                           "these clips.")
        made = []
        for name, group in groups.items():
            rec = dict(recs[firsts[name]])
            if self.mixed and not self.split:
                rec["camera"] = "Cameras"
            made.append({"name": _file_name(rec, firsts[name]), "camera": name,
                         **self._one_video(group, f"moment-{len(made)}.mp4")})
        kept = {os.path.basename(f["path"]) for f in made}
        for name in os.listdir(self.dir):       # only the results are kept
            if name not in kept:
                os.unlink(os.path.join(self.dir, name))
        self.seconds = round(sum(f["seconds"] for f in made), 1)
        self.size = sum(f["size"] for f in made)
        self.files = made

    def _one_video(self, parts, name):
        if any(p["audio"] for p in parts):
            parts = [p if p["audio"] else self._add_silence(p, parts)
                     for p in parts]
        if len({p["format"] for p in parts}) > 1:
            if self.prepare:
                raise _Slow()
            parts = self._one_format(parts)
        if self.length == "fit":        # its size can have changed
            parts = self._first(parts)
        self.message = ("Joining the clips" if len(parts) == 1
                        else f"Joining {len(parts)} clips")
        return self._join(parts, name)

    def _fitting(self, groups):
        """The groups as they are wanted. Stops to ask when one is more
        than Messages takes and nobody has said what to do about it."""
        if self.length == "whole":
            return groups
        if self.length == "fit":
            return {name: self._first(group) for name, group in groups.items()}
        for name, group in groups.items():
            seconds = sum(p["seconds"] for p in group)
            size = sum(p["size"] for p in group)
            if seconds > MESSAGE_SECONDS or size > MESSAGE_BYTES:
                raise _Choose({"camera": name, "seconds": round(seconds),
                               "size": size or None})
        return groups

    def _first(self, parts):
        """The parts from the start that Messages takes, at least one."""
        seconds = size = count = 0
        for p in parts:
            seconds += p["seconds"]
            size += p["size"]
            if count and (seconds > MESSAGE_SECONDS or size > MESSAGE_BYTES):
                break
            count += 1
        self.trimmed += len(parts) - count
        return parts[:count]

    def _share_copy(self, cid):
        """The clip has no usable share copy. One is made here for this
        job only: writing it beside the clip could collide with the
        download worker making its own."""
        self.message = "Converting a clip for sharing"
        out = os.path.join(self.dir, f"{cid}{transcode.SHARE_SUFFIX}")
        ok = self.ffmpeg("-f", "mov", "-i", self.store.clip_path(cid),
                         "-c:v", "libx264", "-profile:v", "high",
                         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                         out, may_fail=True)
        return probe(out) if ok else None

    def _add_silence(self, part, parts):
        """A clip with no sound track among others that have one."""
        rate, channels = next(p["audio"] for p in parts if p["audio"])
        out = self._temp()
        self.ffmpeg("-f", "mov", "-i", part["path"],
                    "-f", "lavfi", "-i",
                    f"anullsrc=r={rate}:cl={'mono' if channels == 1 else 'stereo'}",
                    "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
                    "-c:a", "aac", "-b:a", "128k", "-shortest", out)
        return probe(out) or part

    def _one_format(self, parts):
        """Clips of different sizes or speeds: all are redrawn at the
        largest size, with bars where the shape differs."""
        w = max(p["width"] for p in parts) // 2 * 2
        h = max(p["height"] for p in parts) // 2 * 2
        fps = 30 if max(p["fps"] for p in parts) > 25 else 25
        out = []
        for n, p in enumerate(parts, 1):
            self.message = f"Matching clip {n} of {len(parts)} to the others"
            made = self._temp()
            cmd = ["-f", "mov", "-i", p["path"]]
            cmd += ["-map", "0:v:0"] + (["-map", "0:a:0"] if p["audio"] else [])
            self.ffmpeg(
                *cmd, "-vf",
                f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
                f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps}",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                "-profile:v", "high", "-level", "4.1", "-pix_fmt", "yuv420p",
                "-video_track_timescale", "30000",
                "-c:a", "aac", "-b:a", "128k", "-ar", "16000", "-ac", "1", made)
            q = probe(made)
            if q is None:
                raise JobError("The clips could not be joined.")
            out.append(q)
        if len({p["format"] for p in out}) > 1:
            raise JobError("These clips are too different to join.")
        return out

    def _join(self, parts, name):
        listing = os.path.join(self.dir, "list.txt")
        with open(listing, "w", encoding="utf-8") as f:
            for p in parts:
                f.write("file '" + os.path.abspath(p["path"]).replace("'", "'\\''")
                        + "'\n")
        out = os.path.join(self.dir, name)
        self.ffmpeg("-f", "concat", "-safe", "0", "-i", listing,
                    "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", out)
        made = probe(out)
        if made is None:
            raise JobError("The clips could not be joined.")
        return {"path": out, "seconds": round(made["seconds"], 1),
                "size": made["size"]}

    def _temp(self):
        fd, path = tempfile.mkstemp(dir=self.dir, suffix=".mp4")
        os.close(fd)
        return path

    def ffmpeg(self, *args, may_fail=False):
        """Run ffmpeg, stopping it as soon as the job is cancelled."""
        with tempfile.TemporaryFile() as err:
            proc = subprocess.Popen(
                [settings.FFMPEG_BIN, "-nostdin", "-v", "error",
                 "-protocol_whitelist", "file,pipe", *args[:-1],
                 "-movflags", "+faststart", "-y", args[-1]],
                stdout=subprocess.DEVNULL, stderr=err)
            deadline = time.monotonic() + FFMPEG_SECONDS
            try:
                while proc.poll() is None:
                    self.check()
                    if time.monotonic() > deadline:
                        raise JobError("Joining the clips took too long.")
                    try:
                        proc.wait(0.2)
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
            if proc.returncode == 0:
                return True
            err.seek(0)
            log.warning("ffmpeg could not join or convert: %s",
                        err.read(2000).decode("utf-8", "replace"))
        if may_fail:
            return False
        raise JobError("The clips could not be joined.")


def _file_name(rec, clip_id):
    from .router import _download_filename
    return _download_filename(rec, clip_id)[:-4] + "_moment.mp4"


class _Slow(Exception):
    """Getting this ready ahead of a tap would cost real work."""


class _Choose(Exception):
    """More than Messages takes: the person has to say what they want."""


def probe(path):
    """What joining needs to know about a file, or None if it cannot be
    read. "format" is equal for files that can be joined as they are."""
    if not os.path.exists(path):
        return None
    try:
        # -f mov: the file is an MP4 or it is refused. Otherwise a file
        # holding a playlist could point ffmpeg at other files.
        info = json.loads(subprocess.run(
            [settings.FFPROBE_BIN, "-v", "error", "-f", "mov", "-show_streams",
             "-show_format", "-show_data_hash", "sha256", "-of", "json", path],
            capture_output=True, text=True, timeout=60, check=True).stdout)
        video = next(s for s in info["streams"] if s["codec_type"] == "video")
        audio = next((s for s in info["streams"]
                      if s["codec_type"] == "audio"), None)
        top, _, bottom = video.get("r_frame_rate", "0/1").partition("/")
        fps = float(top) / (float(bottom or 1) or 1)
        keys = ("codec_name", "width", "height", "pix_fmt", "time_base",
                "sample_aspect_ratio", "extradata_hash", "sample_rate",
                "channels")
        return {
            "path": path,
            "seconds": float(info["format"]["duration"]),
            "size": int(info["format"]["size"]),
            "width": int(video["width"]), "height": int(video["height"]),
            "fps": fps,
            "audio": (audio["sample_rate"], audio["channels"]) if audio else None,
            "format": tuple(tuple(s.get(k) for k in keys)
                            for s in (video, audio) if s),
        }
    except (subprocess.SubprocessError, OSError, ValueError, KeyError,
            StopIteration):
        return None


# ---------- one at a time, and nothing kept ----------

class Busy(Exception):
    pass


class Moments:
    def __init__(self):
        self._lock = threading.Lock()
        self._jobs = {}

    def start(self, store, ids, prepare=False, split=False, length=None):
        with self._lock:
            self._sweep()
            for job in self._jobs.values():
                if (job.ids, job.split, job.length) == (ids, split, length) \
                        and job.state in ("working", "ready") and (
                        prepare or not job.prepare or job.state == "ready"):
                    job.seen = time.monotonic()
                    return job
            for job in self._jobs.values():
                if not job.running() or job.cancel.is_set():
                    continue
                if prepare or not job.prepare:
                    raise Busy()
                # Getting ready ahead of time gives way to a real tap.
                job.cancel.set()
            job = Job(store, ids, prepare, split, length)
            self._jobs[job.id] = job
        threading.Thread(target=self._run, args=(job,), daemon=True,
                         name="moment-join").start()
        return job

    def _run(self, job):
        job.run()
        with self._lock:
            self._sweep()
        self._sweep_later()

    def _sweep_later(self):
        timer = threading.Timer(KEEP_SECONDS + 5, self._timed_sweep)
        timer.daemon = True
        timer.start()

    def _timed_sweep(self):
        with self._lock:
            self._sweep()
            left = any(j.files for j in self._jobs.values())
        if left:
            self._sweep_later()

    def _sweep(self):
        """Drop what is old, then the oldest until the rest fits."""
        now = time.monotonic()
        done = sorted((j for j in self._jobs.values() if not j.running()),
                      key=lambda j: j.seen, reverse=True)
        used = 0
        for n, job in enumerate(done):
            used += job.size or 0
            if now - job.seen > KEEP_SECONDS or (n and used > KEEP_BYTES):
                job.discard()
                self._jobs.pop(job.id, None)

    def get(self, job_id):
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job.seen = time.monotonic()
            return job

    def cancel(self, job_id):
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None and job.running():
                job.cancel.set()


_MOMENTS = Moments()


def check_ids(store, ids):
    """The clips, oldest first. Only ids in the clip index get past
    here, and ClipStore turns those into paths inside the clip folder."""
    if not isinstance(ids, list) or not 2 <= len(ids) <= MAX_CLIPS:
        raise services.ClipServiceError(
            400, f"Choose between 2 and {MAX_CLIPS} clips.")
    if not all(isinstance(i, str) for i in ids) or len(set(ids)) != len(ids):
        raise services.ClipServiceError(400, "The list of clips is not valid.")
    recs = [services._require_clip(store, i) for i in ids]
    recs.sort(key=lambda r: r.get("timestamp") or "")
    return [str(r["id"]) for r in recs], recs[0]


def create_router():
    router = APIRouter(prefix="/api/moments", tags=["moments"])

    def job_or_404(job_id):
        job = _MOMENTS.get(job_id)
        if job is None:
            raise HTTPException(404, "That video is no longer here. Try again.")
        return job

    @router.post("/share")
    def share(request: Request, payload: dict = Body(...)):
        """{"ids": [...], "prepare": true, "per_camera": true} - prepare is
        the page getting ready before anyone taps, and is skipped if it is
        not quick. per_camera makes one video for each camera. length is
        "fit" or "whole", once the person was asked (see the top)."""
        store = getattr(request.app.state, "clip_store", None)
        if store is None:
            raise HTTPException(503, "The clip library is not ready.")
        length = payload.get("length")
        if length not in (None, "fit", "whole"):
            raise HTTPException(400, "length must be fit or whole.")
        try:
            ids, _ = check_ids(store, payload.get("ids"))
            job = _MOMENTS.start(store, ids, payload.get("prepare") is True,
                                 payload.get("per_camera") is True, length)
        except services.ClipServiceError as exc:
            raise HTTPException(exc.status, exc.message)
        except Busy:
            raise HTTPException(409, "Another moment is being joined. Try "
                                     "again in a minute.")
        return JSONResponse(job.public(), status_code=202)

    @router.get("/share/{job_id}")
    def share_status(job_id: str):
        return job_or_404(job_id).public()

    @router.delete("/share/{job_id}")
    def share_cancel(job_id: str):
        _MOMENTS.cancel(job_id)
        return {"ok": True}

    @router.get("/share/{job_id}/file")
    def share_file(job_id: str, n: int = 0):
        job = job_or_404(job_id)
        files = job.files
        made = files[n] if job.state == "ready" and 0 <= n < len(files) else None
        if made is None or not os.path.exists(made["path"]):
            raise HTTPException(404, "That video is no longer here. Try again.")
        return FileResponse(made["path"], media_type="video/mp4",
                            filename=made["name"],
                            headers={"Cache-Control": "no-store"})

    return router
