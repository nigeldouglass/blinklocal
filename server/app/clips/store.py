"""The clip index and download-queue state, cached as JSON in data/.

One ClipStore holds every clip record: what the sync module manifest
says is on the USB drive, plus the local state we track (queued,
downloading, done, failed, whether the mp4 and thumbnail are cached).
Thread-safe: the FastAPI handlers, the download worker and the index
refresh all touch it.
"""

import datetime as dt
import logging
import json
import os
import re
import shutil
import threading

# Download states, in order. "indexed" means only the manifest knows
# about the clip; nothing has been requested locally yet.
STATE_INDEXED = "indexed"
STATE_QUEUED = "queued"
STATE_DOWNLOADING = "downloading"
STATE_DONE = "done"
STATE_FAILED = "failed"

DAY_TODAY = "today"
DAY_YESTERDAY = "yesterday"
DAY_OLDER = "older"


# Clip IDs are the only thing ever interpolated into a filesystem
# path. Manifest IDs are integers; accept only a single safe path
# component of letters, digits, '-' and '_'. Anything with a
# separator, '.', '..', a NUL byte or an empty string is rejected
# before any filesystem use.
_CLIP_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}\Z")

# Clips that leave the drive within this time count as one loss.
LOSS_WINDOW = dt.timedelta(hours=24)

# How many deleted clips are remembered, the newest first to stay.
MAX_DELETED = 5000


def same_clip(rec):
    """What stays the same about a clip when Blink gives it a new id:
    its camera, time and size. None when any of them is missing, and for
    a recording made in this app, which Blink never lists."""
    camera, at = rec.get("camera"), rec.get("timestamp")
    size = rec.get("drive_size") or rec.get("size")
    if not (isinstance(camera, str) and at and size) or rec.get("source") == "live":
        return None
    return (camera.strip(), str(at), int(size))


def validate_clip_id(clip_id) -> str:
    """Return the ID as a string, or raise ValueError if it is not a
    safe single path component."""
    cid = str(clip_id)
    if not _CLIP_ID_RE.match(cid):
        raise ValueError(f"invalid clip id: {clip_id!r}")
    return cid


def is_valid_clip_id(clip_id) -> bool:
    try:
        validate_clip_id(clip_id)
    except ValueError:
        return False
    return True


def _now_iso():
    return dt.datetime.now().isoformat(timespec="seconds")


def bytes_label(num):
    """38660997 -> "36.9 MB" (binary units).
    None stays None."""
    if num is None:
        return None
    num = float(num)
    for unit, step in (("TB", 1024**4), ("GB", 1024**3),
                       ("MB", 1024**2), ("KB", 1024)):
        if num >= step:
            return f"{num / step:.1f} {unit}"
    return f"{int(num)} B"


def duration_label(seconds):
    """42 -> "0:42"; 3723 -> "1:02:03". None stays None."""
    if seconds is None:
        return None
    seconds = int(round(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def day_bucket(timestamp_iso):
    """Group a clip timestamp into today / yesterday / older, local
    time. What the library filter uses."""
    if not timestamp_iso:
        return DAY_OLDER
    try:
        when = dt.datetime.fromisoformat(timestamp_iso)
        # Blink's times are in UTC; a time with no zone is already local.
        day = (when.astimezone() if when.tzinfo else when).date()
    except ValueError:
        return DAY_OLDER
    today = dt.date.today()
    if day == today:
        return DAY_TODAY
    if day == today - dt.timedelta(days=1):
        return DAY_YESTERDAY
    return DAY_OLDER


class ClipStore:
    def __init__(self, clips_dir, index_file):
        self.clips_dir = clips_dir
        self.index_file = index_file
        self._lock = threading.RLock()
        self._data = {"updated_at": None, "clips": {}}
        self._removed = set()   # ids deleted since the app started
        os.makedirs(clips_dir, exist_ok=True)
        self._load()

    # ---------- persistence ----------

    def _load(self):
        try:
            with open(self.index_file, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("clips"), dict):
                self._data = data
                # Backfill: some Blink account names carry a trailing
                # space ("Upper nest box "), which broke exact-match
                # camera filtering. Strip camera names on load so an
                # index written before this fix matches too.
                for rec in self._data["clips"].values():
                    if isinstance(rec.get("camera"), str):
                        rec["camera"] = rec["camera"].strip()
        except (OSError, ValueError):
            pass  # no or broken index yet; start empty

    def _save(self):
        self._data["updated_at"] = _now_iso()
        tmp = self.index_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._data, f, indent=1)
        os.replace(tmp, self.index_file)

    @property
    def updated_at(self):
        return self._data.get("updated_at")

    # ---------- paths ----------

    def _safe_path(self, clip_id, suffix):
        cid = validate_clip_id(clip_id)
        base = os.path.realpath(self.clips_dir)
        path = os.path.realpath(os.path.join(base, f"{cid}{suffix}"))
        # Defence in depth: the resolved path must sit directly in
        # clips_dir, whatever the ID was.
        if os.path.dirname(path) != base or not path.startswith(base + os.sep):
            raise ValueError(f"clip id escapes clips directory: {clip_id!r}")
        return path

    def clip_path(self, clip_id):
        return self._safe_path(clip_id, ".mp4")

    def thumb_path(self, clip_id):
        return self._safe_path(clip_id, ".jpg")

    def share_path(self, clip_id):
        """The Messages-safe variant made by clips.transcode (29 Dec)."""
        return self._safe_path(clip_id, "_share.mp4")

    # ---------- index ----------

    def merge_manifest(self, records, complete=False, cameras=()):
        """Add or update records from the drive's clip list. Everything
        else already on a record is kept.

        Blink can list a clip again under a new id. It is then still the
        same record, with its files, tags and favourite, and drive_id
        says what Blink calls it now. A clip somebody deleted here is not
        added again.

        complete says the list is the whole drive. Clips missing from two
        complete lists in a row are marked in_manifest=False and stay in
        the index. Only clips from `cameras` are marked: blinkpy leaves
        out clips from a camera it does not know, such as a renamed one."""
        with self._lock:
            now = _now_iso()
            listed = set()
            clips = self._data["clips"]
            by_drive = {str(r.get("drive_id") or i): i for i, r in clips.items()}
            by_same = self._by_same()
            deleted = {tuple(k) for k in self._data.get("deleted", [])}
            in_list = {str(r["id"]) for r in records}
            for rec in records:
                cid = drive_id = str(rec["id"])
                if not is_valid_clip_id(cid):
                    # Never index an ID that cannot be used safely as
                    # a filename; a poisoned manifest must not put
                    # traversal IDs into the store.
                    logging.getLogger(__name__).warning("skipping manifest record with unsafe id %r", cid)
                    continue
                same = same_clip(rec)
                if drive_id in by_drive:
                    cid = by_drive[drive_id]
                elif same in by_same:
                    cid = by_same[same]
                    if str(clips[cid].get("drive_id") or cid) in in_list:
                        continue    # listed twice: the id we have still works
                elif same in deleted:
                    continue
                listed.add(cid)
                merged = dict(clips.get(cid, {}))
                if merged and str(merged.get("drive_id") or cid) != drive_id \
                        and merged.get("state") == STATE_FAILED \
                        and not os.path.exists(self.clip_path(cid)):
                    # It failed under an id that no longer works.
                    merged.update(state=STATE_INDEXED, error=None)
                merged.pop("drive_id", None)
                if drive_id != cid:
                    merged["drive_id"] = drive_id
                by_drive[drive_id] = cid
                if same:
                    by_same[same] = cid
                camera = rec.get("camera")
                if isinstance(camera, str):
                    # Blink account names can carry stray spaces; keep
                    # the index tidy so filtering matches.
                    camera = camera.strip()
                for key in ("thumbnail_offset", "duration", "width", "height",
                            "error", "enqueued_at", "finished_at"):
                    merged.setdefault(key, None)
                merged.setdefault("state", STATE_INDEXED)
                merged.setdefault("thumbnail_cached", False)
                for key in ("missing_checks", "gone_at", "gone_lost",
                            "gone_of"):
                    merged.pop(key, None)
                self._removed.discard(cid)
                merged.update({
                    "id": cid,
                    "camera": camera,
                    "event": rec.get("event") or merged.get("event") or "Motion",
                    "timestamp": rec.get("timestamp"),
                    "size": rec.get("size"),
                    "drive_size": rec.get("size"),
                    "size_label": bytes_label(rec.get("size")),
                    "in_manifest": True,
                    "cached": os.path.exists(self.clip_path(cid)),
                    "duration_label": duration_label(merged["duration"]),
                    "indexed_at": now,
                })
                self._data["clips"][cid] = merged
            if complete:
                left = []
                for cid, rec in self._data["clips"].items():
                    if (cid in listed or not rec.get("in_manifest")
                            or rec.get("camera") not in cameras):
                        continue
                    rec["missing_checks"] = rec.get("missing_checks", 0) + 1
                    if rec["missing_checks"] >= 2:
                        rec["in_manifest"] = False
                        left.append(rec)
                if left:
                    self._note_loss(left)
                self._drop_empty_repeats()
            self._save()
            return len(records)

    def _by_same(self):
        """same_clip -> record id. Of several, the one worth most: with a
        video here, then a favourite, then on the drive."""
        out = {}
        for cid, rec in self._data["clips"].items():
            same = same_clip(rec)
            if same is None:
                continue
            worth = (bool(rec.get("cached")), bool(rec.get("favourite")),
                     bool(rec.get("in_manifest")))
            if same not in out or worth > out[same][0]:
                out[same] = (worth, cid)
        return {same: cid for same, (_, cid) in out.items()}

    def _drop_empty_repeats(self):
        """Take out records left from an id Blink no longer uses, when the
        clip is listed under another one and there is nothing to lose."""
        best = self._by_same()
        for cid, rec in list(self._data["clips"].items()):
            if (best.get(same_clip(rec), cid) != cid
                    and rec.get("in_manifest") is False
                    and not rec.get("favourite")
                    and not rec.get("thumbnail_cached")
                    and rec.get("state") not in (STATE_QUEUED, STATE_DOWNLOADING)
                    and not os.path.exists(self.clip_path(cid))):
                del self._data["clips"][cid]

    def _note_loss(self, left):
        """Note when these clips left the drive, and how much of it went
        within a day. Losing much of it at once means the drive was
        probably unplugged or replaced (see keep.py)."""
        now = dt.datetime.now(dt.timezone.utc)
        for rec in left:
            rec["gone_at"] = now.isoformat(timespec="seconds")

        def recent(rec):
            try:
                at = dt.datetime.fromisoformat(rec["gone_at"])
                return now - at < LOSS_WINDOW
            except (KeyError, TypeError, ValueError):
                return False

        clips = self._data["clips"].values()
        lost = [r for r in clips if recent(r)]
        of = len(lost) + sum(1 for r in clips if r.get("in_manifest"))
        for rec in lost:
            before = (rec.get("gone_lost") or 0) / (rec.get("gone_of") or 1)
            if len(lost) / of >= before:
                rec.update(gone_lost=len(lost), gone_of=of)

    def mark(self, clip_ids, key, value, only=None):
        """Set one field on several clips, or take it off when value is
        None. only(rec) picks which. Returns the changed records."""
        with self._lock:
            out = []
            for cid in dict.fromkeys(str(c) for c in clip_ids):
                rec = self._data["clips"].get(cid)
                if rec is None or (only is not None and not only(rec)):
                    continue
                if value is None:
                    rec.pop(key, None)
                else:
                    rec[key] = dict(value) if isinstance(value, dict) else value
                out.append(dict(rec))
            if out:
                self._save()
            return out

    # ---------- deleting ----------

    def _files(self, clip_id):
        video, picture = self.clip_path(clip_id), self.thumb_path(clip_id)
        # The video goes last: if another file can't be deleted, the clip
        # still plays and can be tried again.
        return (self.share_path(clip_id), picture, video + ".part",
                picture[:-4] + ".part.jpg", video)

    def remove(self, clip_id, why_not):
        """Delete this server's files for a clip, then its record.

        why_not(rec) is asked under the lock, so nothing can change
        between the check and the deletion; a reason it returns stops
        the deletion and is passed back. Returns None when the clip has
        gone. The record goes last: if a file can't be deleted the clip
        stays listed."""
        with self._lock:
            rec = self._data["clips"].get(str(clip_id))
            if rec is None:
                return "It is not in the library any more."
            reason = why_not(rec)
            if reason:
                return reason
            for path in self._files(clip_id):
                try:
                    os.remove(path)
                except FileNotFoundError:
                    pass
            del self._data["clips"][str(clip_id)]
            self._removed.add(str(clip_id))
            same = same_clip(rec)
            if same:
                before = [k for k in self._data.get("deleted", [])
                          if tuple(k) != same]
                self._data["deleted"] = (before + [list(same)])[-MAX_DELETED:]
            self._save()
            return None

    def clear_strays(self, clip_id):
        """Called after making a file for a clip: a picture or share copy
        that finished after the clip was deleted goes too."""
        with self._lock:
            if str(clip_id) in self._removed:
                for path in self._files(clip_id):
                    try:
                        os.remove(path)
                    except OSError:
                        pass

    def all_clips(self):
        with self._lock:
            clips = list(self._data["clips"].values())
        clips.sort(key=lambda r: r.get("timestamp") or "", reverse=True)
        return clips

    def get(self, clip_id):
        with self._lock:
            rec = self._data["clips"].get(str(clip_id))
            return dict(rec) if rec else None

    def search(self, camera=None, day=None, q=None, cached=None, ids=None):
        clips = self.all_clips()
        if camera:
            # Compare stripped and case-folded: account names can carry
            # stray spaces, and browsers trim option values.
            camera = str(camera).strip().casefold()
            clips = [
                c for c in clips
                if (c.get("camera") or "").strip().casefold() == camera
            ]
        if day in (DAY_TODAY, DAY_YESTERDAY, DAY_OLDER):
            clips = [c for c in clips if day_bucket(c.get("timestamp")) == day]
        if cached is True:
            # "Cached only": clips already downloaded to the NAS.
            clips = [c for c in clips if c.get("cached")]
        if ids is not None:
            clips = [c for c in clips if str(c.get("id")) in ids]
        if q:
            terms = q.lower().split()
            def matches(c):
                hay = " ".join(
                    str(c.get(k) or "")
                    for k in ("id", "camera", "event", "timestamp")
                ).lower()
                return all(t in hay for t in terms)
            clips = [c for c in clips if matches(c)]
        return clips

    def cameras(self):
        seen = []
        for c in self.all_clips():
            name = (c.get("camera") or "").strip()
            if name and name not in seen:
                seen.append(name)
        return seen

    def register_recording(self, clip_id, camera, timestamp, size,
                           event="Live view", source="live"):
        """Add a clip the app made itself (a live view recording, the
        A+ live view). It never came from the drive manifest, so
        in_manifest stays False and the manifest refresh never touches
        the record. The mp4 already exists on disk (the recorder wrote
        it); the caller then makes the thumbnail, the share variant
        and the AI tags. Returns the record."""
        if not is_valid_clip_id(clip_id):
            raise ValueError(f"bad clip id {clip_id!r}")
        with self._lock:
            rec = {
                "id": clip_id,
                "camera": (camera or "").strip(),
                "event": event,
                "timestamp": timestamp,
                "size": size,
                "size_label": bytes_label(size),
                "in_manifest": False,
                # local state: the recorder already wrote the mp4
                "state": STATE_DONE,
                "cached": True,
                "thumbnail_cached": False,
                "duration": None,
                "duration_label": None,
                "width": None,
                "height": None,
                "error": None,
                "source": source,
                "finished_at": _now_iso(),
                "indexed_at": _now_iso(),
            }
            self._data["clips"][clip_id] = rec
            self._removed.discard(clip_id)
            self._save()
            return dict(rec)

    def update(self, clip_id, **fields):
        with self._lock:
            rec = self._data["clips"].get(str(clip_id))
            if rec is None:
                return None
            rec.update(fields)
            if "duration" in fields:
                rec["duration_label"] = duration_label(rec.get("duration"))
            if "size" in fields:
                rec["size_label"] = bytes_label(rec.get("size"))
            self._save()
            return dict(rec)

    # ---------- download queue ----------

    def enqueue(self, clip_id):
        """Mark a clip queued. Returns the record, or None if the id is
        unknown, or raises ValueError if already done."""
        with self._lock:
            rec = self._data["clips"].get(str(clip_id))
            if rec is None:
                return None
            if rec.get("state") in (STATE_DONE, STATE_DOWNLOADING, STATE_QUEUED):
                return dict(rec)
            rec.update(
                state=STATE_QUEUED, error=None, enqueued_at=_now_iso()
            )
            self._save()
            return dict(rec)

    def force_queue(self, clip_id):
        """Re-queue a clip that is already downloaded (the redo-library
        job). The state goes back to queued and the cached flag, size and
        duration are cleared; the worker downloads a fresh copy and the
        downloader replaces the files in place (it writes a .part first),
        so nothing is deleted until the new download lands. In-flight
        clips are left alone: the worker will finish them. Raises
        KeyError for an unknown id."""
        with self._lock:
            rec = self._data["clips"].get(str(clip_id))
            if rec is None:
                raise KeyError(f"unknown clip id {clip_id!r}")
            if rec.get("state") in (STATE_DOWNLOADING, STATE_QUEUED):
                return dict(rec)
            rec.update(state=STATE_QUEUED,
                       cached=False,
                       size=None, size_label=None,
                       duration=None, duration_label=None,
                       error=None,
                       enqueued_at=_now_iso(),
                       finished_at=None)
            self._save()
            return dict(rec)

    def reset_in_flight(self):
        """Put every clip left in "downloading" back in the queue.

        A clip that was being downloaded when the app stopped is left
        in that state by the store, and nothing else moves it: it would
        never be retried and could not even be re-queued. Putting it
        back is safe because the downloader writes a .part file and
        moves it into place only when the clip is complete, so there is
        no half clip on disk to confuse. Returns the number reset.
        Called at startup (app/clips/clips.py) and when a backfill run
        is stopped with clips still in flight.
        """
        with self._lock:
            reset = 0
            for rec in self._data["clips"].values():
                if rec.get("state") == STATE_DOWNLOADING:
                    rec.update(state=STATE_QUEUED,
                               error="interrupted by a restart, retrying")
                    reset += 1
            if reset:
                self._save()
            return reset

    def recover_saved(self, probe):
        """Mark a failed clip as saved when its video is on this server.

        A second copy that fails to download leaves the first one in
        place, so the clip still plays but is listed as not saved.
        probe(path) returns the length in seconds, and raises when the
        file is not a playable video. Returns the number put right."""
        with self._lock:
            failed = [r["id"] for r in self._data["clips"].values()
                      if r.get("state") == STATE_FAILED]
        fixed = 0
        for clip_id in failed:
            path = self.clip_path(clip_id)
            try:
                size = os.path.getsize(path)
                duration = probe(path)
            except Exception:
                continue    # not here, or not a whole clip
            if not size or not duration:
                continue
            self.update(clip_id, state=STATE_DONE, cached=True, error=None,
                        size=size, duration=duration)
            fixed += 1
        return fixed

    def next_queued(self):
        """The oldest queued record, or None."""
        with self._lock:
            queued = [
                r for r in self._data["clips"].values()
                if r.get("state") == STATE_QUEUED
            ]
        if not queued:
            return None
        queued.sort(key=lambda r: r.get("enqueued_at") or "")
        return dict(queued[0])

    def claim_next(self, skip=None):
        """Take the oldest queued clip and mark it downloading, in one
        step. Returns the record, or None when nothing is queued.

        The download worker runs several clips at a time (see
        settings.download_concurrency), so looking up the next queued
        clip and marking it downloading have to be one atomic move:
        done as two steps two threads could both pick the same clip and
        download it twice. next_queued() stays for callers that only
        want to know what is next. skip(rec) leaves a clip in the queue,
        such as one whose USB drive is ejected.
        """
        with self._lock:
            queued = sorted(
                (r for r in self._data["clips"].values()
                 if r.get("state") == STATE_QUEUED
                 and not (skip is not None and skip(r))),
                key=lambda r: r.get("enqueued_at") or "",
            )
            if not queued:
                return None
            rec = queued[0]
            rec.update(state=STATE_DOWNLOADING, started_at=_now_iso(),
                       error=None)
            self._save()
            return dict(rec)

    def queue_state(self):
        """Queue view: every clip not just indexed, newest activity
        first, plus counts for the summary."""
        with self._lock:
            clips = list(self._data["clips"].values())
        counts = {}
        for c in clips:
            counts[c.get("state") or STATE_INDEXED] = (
                counts.get(c.get("state") or STATE_INDEXED, 0) + 1
            )
        active = [
            c for c in clips if c.get("state") != STATE_INDEXED
        ]
        active.sort(key=lambda r: r.get("finished_at") or r.get("enqueued_at") or "",
                    reverse=True)
        return {"counts": counts, "items": active}

    def summary(self):
        with self._lock:
            clips = list(self._data["clips"].values())
        try:
            free = shutil.disk_usage(self.clips_dir).free
            gb_free = round(free / 1024**3)
        except OSError:
            gb_free = None
        return {
            "clips": len(clips),
            "cached": sum(1 for c in clips if c.get("cached")),
            "thumbnails": sum(1 for c in clips if c.get("thumbnail_cached")),
            "queued": sum(1 for c in clips if c.get("state") in (STATE_QUEUED, STATE_DOWNLOADING)),
            "gb_free": gb_free,
            "updated_at": self._data.get("updated_at"),
        }