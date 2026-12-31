"""Batch tagging passes over the clip index.

Started from the AI settings screen (admin only, like the other
mutation endpoints), in one of three modes:

  backfill  every indexed clip that has no tags yet (start_backfill with
            mode "backfill", the default)
  refresh   every indexed clip, tagged or not, with the tags and summary
            already on each one passed to the model so it can add what is
            missing (mode "refresh")
  redo      a whole-library start over from scratch (mode "redo"): every
            clip is tagged fresh with the current settings. Clips already
            on this server are not downloaded again. Nothing already on
            the clip is shown to the model.

It runs through the clip index with several clips in flight at once, not
one at a time:

  * each clip is queued on the existing download worker and the job
    waits for it to be cached; up to `workers` clips are in flight at
    once, defaulting to the worker's own download concurrency (env
    CLIPS_DOWNLOAD_CONCURRENCY, 1-4, default 3). Keeping that many
    clips queued is what keeps the worker's slots busy: the download is
    the slow part of a backfill, the wait for Blink's cloud copy;
  * the tagging call itself goes through app/ai/gate.py, a bounded queue
    of `tag_concurrency` slots (default 2, set in the AI settings),
    because the local AI server cannot take every clip at once. So
    three clips may be downloading while only two tags are being made,
    and the third clip's tag waits its turn.

Progress is readable at any time (done / left / failures) and the run
can be stopped; stopping leaves the clips tagged so far tagged and
nothing in flight is lost. A failed clip is not dropped: it goes back
on a retry queue and is tried again while the job runs, backing off
progressively, so the job only ends when every clip is tagged or
finally failed. Failures worth retrying (busy 409, timeout, connection
error, download failure) keep retrying; failures that are the model's
own (its output cannot be parsed) hit a cap of attempts and are then
finally recorded as failed, so a poison clip cannot loop for ever.

Restarting mid-backfill is safe: clips already tagged are not in the
target list at all, and clips left mid-download go back in the queue at
startup (store.reset_in_flight).

The run never holds a lock across a clip: each step goes through the
clip store and this service's public functions, so a running stack
keeps working while the backfill chews through the library.
"""

import datetime
import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError

from ..clips import settings as clip_settings
from ..usbdrive import store as usb_drive
from . import gate, gave_up, service, store

log = logging.getLogger("blinklocal.ai")

# How long to wait for one clip to reach the cache before giving up.
# The download worker polls every couple of seconds, so this is
# generous headroom for a slow sync module or a big clip.
CLIP_WAIT_SECONDS = 300
POLL_SECONDS = 1.0

# What a run does with the clips in the index:
#   backfill  clips that have no tags yet
#   refresh   every clip, with the tags already on it passed to the
#             model so it can add what is missing
MODE_BACKFILL = "backfill"
MODE_REFRESH = "refresh"
MODE_REDO = "redo"
MODES = (MODE_BACKFILL, MODE_REFRESH, MODE_REDO)

# How long to give clips still in flight when a run stops or finishes
# before reporting it over.
DRAIN_SECONDS = 5.0

# A clip that fails is not dropped: it goes back on a retry queue and
# is tried again while the job runs. The backoff between rounds grows
# 30 s, 1 min, 2 min, then caps at 5 min. Failures worth retrying for
# ever (busy 409, timeout, connection error, download failure) never
# count against the cap and retry until they succeed or Stop ends the
# job; failures that are the model's own (its output cannot be parsed)
# hit the cap after RETRY_MAX_ATTEMPTS attempts and are then finally
# recorded as failed, so a poison clip cannot loop for ever.
RETRY_BACKOFF_S = (30, 60, 120, 300)
RETRY_MAX_ATTEMPTS = 10

# The phases of the pipeline, in the order a clip goes through them,
# and what each row counts. A clip counts in a row only once that phase
# has genuinely finished for it, so the rows move at their own speed:
# downloads lead, frames and tags follow. Tags and summary share one row
#: the model call returns both together.
#   downloaded  the clip is on the local disk (already cached counts)
#   frames      full-clip tagging sampled frames from the clip (the
#               record says how many)
#   tagged      the model call came back and the record is stored, with
#               its tags and one-sentence summary
PHASES = ("downloaded", "frames", "tagged")
PHASE_LABELS = {
    "downloaded": "Downloading",
    "frames": "Frames",
    "tagged": "Tags and summary",
}

# Fallback when no clip store is wired (scripts, tests): read the index
# file straight from disk. Same defaults as the clips module.
INDEX_FILE = os.environ.get(
    "CLIPS_INDEX",
    os.path.join(store.DATA_DIR, "clips_index.json"))


class BackfillError(RuntimeError):
    pass


class FileClipIndex:
    """Fallback view of the clip index file for the backfill, used only
    when the app's ClipStore is not wired (scripts, standalone tests).
    In the deployed app main.py calls ai_router.set_clip_store() with
    the live store, so the backfill's queue lands where the download
    worker reads it; writing this file instead is invisible to the
    worker and the 5-minute re-index overwrites it."""

    def __init__(self, index_file=INDEX_FILE):
        self.index_file = index_file
        self._lock = threading.RLock()

    def _load(self):
        try:
            with open(self.index_file) as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return {"updated_at": None, "clips": {}}
        if not isinstance(data.get("clips"), dict):
            return {"updated_at": None, "clips": {}}
        return data

    def _save(self, data):
        data["updated_at"] = _now_iso()
        tmp = self.index_file + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(data, fh, indent=1)
        os.replace(tmp, self.index_file)

    def all_clips(self):
        with self._lock:
            return [dict(r) for r in self._load()["clips"].values()]

    def get(self, clip_id):
        with self._lock:
            return dict(self._load()["clips"].get(str(clip_id)) or {}) or None

    def enqueue(self, clip_id):
        with self._lock:
            data = self._load()
            rec = data["clips"].get(str(clip_id))
            if rec is None:
                return None
            rec["state"] = "queued"
            rec["error"] = None
            rec["enqueued_at"] = _now_iso()
            self._save(data)
            return dict(rec)


def _now_iso():
    return datetime.datetime.now().isoformat(timespec="seconds")


class BackfillJob:
    """One backfill run. Kept as a single instance at a time; a new
    start replaces nothing while one is running (the router refuses).

    workers is how many clips are in flight at once (download and tag
together); None means the download worker's own concurrency, so the
queue ahead of it is always full. Clamped to 1-4.
    """

    def __init__(self, clip_store, frame_mode=None, workers=None,
                 mode=MODE_BACKFILL, only=None):
        self.clip_store = clip_store
        self.frame_mode = frame_mode      # None: use the AI setting
        self.workers = _workers(workers)
        # "backfill": clips with no tags yet. "refresh": every clip, with
        # the tags and summary already on it passed to the model.
        # "redo": every clip, tagged fresh from the copy on this server.
        self.mode = mode if mode in MODES else MODE_BACKFILL
        # The ids of the clips someone chose, or None for all of them.
        self.only = None if only is None else {str(i) for i in only}
        self._stop = threading.Event()
        self._thread = None
        self._failures = []
        self._counts = threading.Lock()
        self.reset_counts()

    # --- progress ------------------------------------------------------------

    def reset_counts(self):
        self.total = 0
        self.done = 0
        self.failed = 0
        # Per-phase counts, plus which clips are already counted in each
        # phase, so a clip can never be counted twice in one row.
        self.phases = {phase: 0 for phase in PHASES}
        self._phase_seen = {}
        self.started_at = None
        self.finished_at = None
        self.state = "idle"           # idle | running | stopping | done
        self.last_error = None
        # Clips waiting to be retried (the retry queue), and the clips
        # already tagged in this run, so a queued clip is never tagged
        # twice over.
        self._retry_count = 0
        self._retrying = []
        self._done_ids = set()

    def status(self):
        left = max(0, self.total - self.done - self.failed)
        return {
            "running": self.state in ("starting", "running", "stopping"),
            "state": self.state,
            "mode": self.mode,
            "chosen": self.only is not None,
            "total": self.total,
            "done": self.done,
            "failed": self.failed,
            "left": left,
            "will_retry": self._retry_count,
            "retrying": list(self._retrying),
            "phases": dict(self.phases),
            "phase_labels": dict(PHASE_LABELS),
            "failures": list(self._failures),
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "last_error": self.last_error,
        }

    # --- control ---------------------------------------------------------------

    def start(self):
        if self._thread and self._thread.is_alive():
            raise BackfillError("A backfill is already running")
        # Compute the target list on the caller's thread so a fresh
        # status (e.g. in the router's 201 response) is never a race.
        try:
            targets = self._targets()
        except Exception as exc:  # noqa: BLE001 - report, do not raise raw
            raise BackfillError(f"could not read the clip index: {exc}")
        self._stop.clear()
        self._failures = []
        self.total = len(targets)
        self.done = 0
        self.failed = 0
        self.started_at = service._now()
        self.finished_at = None
        self.last_error = None
        self._retry_count = 0
        self._retrying = []
        self._done_ids = set()
        self.state = "running"
        self._thread = threading.Thread(target=self._run, args=(targets,),
                                        name="ai-backfill", daemon=True)
        self._thread.start()
        return self.total

    def stop(self):
        """Ask the run to stop after the current clip."""
        if not (self._thread and self._thread.is_alive()):
            raise BackfillError("No backfill is running")
        self._stop.set()
        self.state = "stopping"

    # --- the run ----------------------------------------------------------------

    def _targets(self):
        """The clips this run is for, oldest first.

        mode "backfill": the indexed clips with no tags yet.
        mode "refresh": every indexed clip, tagged or not; the tags each
        one already carries are passed to the model as context.
        mode "redo": every indexed clip, tagged or not, from scratch.
        """
        recs = self.clip_store.all_clips()
        out = []
        for rec in recs:
            clip_id = rec.get("id")
            if not clip_id:
                continue
            if self.only is not None and str(clip_id) not in self.only:
                continue
            if self.mode == MODE_BACKFILL:
                if service.is_tagged(clip_id):
                    continue
            out.append(rec)
        out.sort(key=lambda r: r.get("timestamp") or "")
        return out

    def _existing_tags(self, rec):
        """Tags the clip already carries, for the refresh pass: the
        applied ones plus anything a suggestion is waiting on, so the
        model sees the whole current picture."""
        record = service.get_record(rec.get("id")) or {}
        tags = [str(t) for t in (record.get("tags") or []) if str(t).strip()]
        for s in record.get("suggestions") or []:
            tag = str((s or {}).get("tag", "")).strip()
            if tag and tag not in tags:
                tags.append(tag)
        return tags

    def _existing_summary(self, rec):
        """The one-sentence summary the clip already carries, for the
        refresh pass: the model sees it and writes a better one if it
        can. Empty string when the clip has no summary."""
        record = service.get_record(rec.get("id")) or {}
        return str(record.get("summary") or "").strip()

    def _wait_for_clip(self, clip_id):
        """Wait (bounded) for the download worker to cache this clip."""
        deadline = time.time() + CLIP_WAIT_SECONDS
        while time.time() < deadline and not self._stop.is_set():
            rec = self.clip_store.get(clip_id)
            if rec is None:
                return None
            if rec.get("cached") and rec.get("state") == "done":
                return rec
            if rec.get("state") == "failed":
                raise service.RetryableTaggingError(
                    f"download failed: {rec.get('error') or 'unknown error'}")
            time.sleep(POLL_SECONDS)
        return None

    def _clip_dict(self, rec):
        return {
            "id": rec["id"],
            "camera": rec.get("camera"),
            "timestamp": rec.get("timestamp"),
            "duration_s": rec.get("duration"),
            "size_bytes": rec.get("size"),
        }

    def _record_done(self):
        with self._counts:
            self.done += 1

    def _record_failure(self, clip_id, exc):
        message = f"{clip_id}: {exc}"
        with self._counts:
            self.failed += 1
            self._failures.append(message)
            self.last_error = message
        gave_up.note(clip_id, exc)
        log.warning("AI backfill clip %s failed: %s", clip_id, exc)

    def _mark_phase(self, clip_id, phase):
        """Count this clip as finished in one phase. Idempotent: a clip
        that is already in place (a redo of a cached clip, or a second
        pass over the same clip) counts once, never twice."""
        with self._counts:
            seen = self._phase_seen.setdefault(clip_id, set())
            if phase in seen:
                return
            seen.add(phase)
            if phase in self.phases:
                self.phases[phase] += 1

    def _clip_ready(self, clip_id):
        """Is the clip on the local disk? The store says so once the
        worker has moved the .part into place; the file itself is the
        fallback, for a redo that re-queues a clip that is cached."""
        rec = self.clip_store.get(clip_id)
        if rec and rec.get("cached"):
            return True
        path = service.resolve_clip(clip_id)
        return bool(path) and os.path.exists(path)

    def _mark_phases_of(self, clip_id):
        """Count whichever rows are in place for this clip: the clip on
        disk, and frames sampled from it (the record says how many when
        full-clip tagging ran)."""
        if self._clip_ready(clip_id):
            self._mark_phase(clip_id, "downloaded")
        rec = self.clip_store.get(clip_id)
        if rec and rec.get("frames_sampled"):
            self._mark_phase(clip_id, "frames")

    def _tag_one(self, rec):
        """One clip end to end: wait for its download, then tag it.
        Runs on a pool thread. Never raises; it returns (status, error)
        and lets the run decide what a failure means."""
        clip_id = rec.get("id")
        if self._stop.is_set():
            return "stopped", None
        try:
            current = self.clip_store.get(clip_id)
            if current is None:
                # Deleted since the run started, or while waiting to retry.
                with self._counts:
                    self.total = max(0, self.total - 1)
                return "gone", None
            if self.mode == MODE_REDO and self._clip_ready(clip_id):
                # The copy here is the same clip, so there is nothing to
                # gain from fetching it off the USB drive again.
                self._mark_phases_of(clip_id)
            elif not (current.get("cached") and current.get("state") == "done"):
                # An ejected drive comes back, so the clip is tried again.
                waits = usb_drive.waits(current)
                if waits:
                    raise service.RetryableTaggingError(waits)
                # Use the existing download path: queue it if not cached.
                self.clip_store.enqueue(clip_id)
                current = self._wait_for_clip(clip_id)
                if current is None:
                    if self._stop.is_set():
                        return "stopped", None
                    raise service.RetryableTaggingError(
                        "clip did not finish downloading in time")
                self._mark_phases_of(clip_id)
            else:
                # Already on disk (a redo, or a clip the worker got
                # before this run reached it): the download row counts
                # straight away.
                self._mark_phases_of(clip_id)
            # Tagging is what the AI server cannot do all at once, so
            # hold one slot of the bounded queue for the whole call.
            # The refresh pass also hands over the tags and summary
            # already on the clip; the other passes send none, they
            # start from the frames.
            refresh = self.mode == MODE_REFRESH
            prior = self._existing_tags(current) if refresh else None
            prior_summary = self._existing_summary(current) if refresh else ""
            with gate.gated():
                rec = service.tag_clip(self._clip_dict(current),
                                       frame_mode=self.frame_mode,
                                       existing_tags=prior,
                                       existing_summary=prior_summary,
                                       **({"replace": True}
                                          if self.mode == MODE_REDO else {}))
            # The model call is done and the record is stored, so the
            # Tags and summary row counts. The Frames row catches up
            # when the clip was tagged from sampled frames.
            self._mark_phase(clip_id, "tagged")
            if str((rec or {}).get("frames_sampled") or ""):
                self._mark_phase(clip_id, "frames")
            self._record_done()
            return "done", None
        except Exception as exc:  # noqa: BLE001 - the run decides what
            # to do with it: requeue the clip, or finally record it
            # once a poison clip hits the cap.
            return "failed", exc

    # --- the retry queue ----------------------------------------------------

    def _save_retry_queue(self, entries):
        """Persist the pending-retry set with the job state, so a
        restart does not lose the queued clips. The run's thread itself
        cannot survive a restart (the app does not start a job on its
        own at boot); the next run picks the clips up from here, with
        their attempt counts and backoff intact."""
        data = [{"rec": e["rec"], "tries": e["tries"], "perm": e["perm"],
                 "not_before": e["not_before"]} for e in entries]
        path = _retry_state_path()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = f"{path}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            os.replace(tmp, path)
        except OSError as exc:
            log.warning("AI backfill: could not persist the retry "
                        "queue: %s", exc)

    def _load_retry_queue(self):
        """Clips an earlier run left queued (a restart, or a crash
        between saves). They keep their attempt counts, so the poison
        cap still bites; clips tagged in the meantime are dropped."""
        try:
            with open(_retry_state_path(), encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        out = []
        for item in data:
            if (not isinstance(item, dict)
                    or not isinstance(item.get("rec"), dict)):
                continue
            clip_id = item["rec"].get("id")
            if clip_id is None:
                continue
            if service.is_tagged(clip_id):
                continue            # tagged in the meantime
            try:
                out.append({"rec": item["rec"],
                            "tries": int(item.get("tries") or 0),
                            "perm": int(item.get("perm") or 0),
                            "not_before": float(item.get("not_before") or 0)})
            except (TypeError, ValueError):
                continue
        return out

    def _publish_retry_count(self, entries):
        self._retry_count = len(entries)
        self._retrying = sorted(str(e["rec"].get("id")) for e in entries)

    def _requeue_due(self, retry_queue, pool, pending, workers):
        """Send the clips whose backoff has run out back into flight.
        Clips already tagged in this run are dropped: the queue is
        never a second bite at a clip that has one."""
        now = time.time()
        keep = []
        for entry in retry_queue:
            clip_id = str((entry.get("rec") or {}).get("id"))
            if (clip_id in self._done_ids
                    or entry["not_before"] > now
                    or len(pending) >= workers
                    or self._stop.is_set()):
                keep.append(entry)
                continue
            pending[pool.submit(self._tag_one, entry["rec"])] = entry
        retry_queue[:] = keep
        self._publish_retry_count(retry_queue)

    def _wait_for_retry(self, retry_queue):
        """Hold the job open while clips are queued but not yet due,
        sleeping in slices so Stop is noticed quickly. This is what
        keeps the job alive after the main pass: a failed clip is
        never just dropped while the job runs."""
        while not self._stop.is_set() and retry_queue:
            wait = min(e["not_before"] for e in retry_queue) - time.time()
            if wait <= 0:
                return
            time.sleep(min(wait, POLL_SECONDS))

    def _settle(self, outcome, entry, retry_queue):
        """One clip came back. "done" and "stopped" are over; a failure
        goes back on the retry queue, or is finally recorded as failed
        once a poison clip hits the cap."""
        status, exc = outcome
        clip_id = str((entry.get("rec") or {}).get("id"))
        if status == "done":
            with self._counts:
                self._done_ids.add(clip_id)
            return
        if status != "failed":
            return
        transient = isinstance(exc, service.RetryableTaggingError)
        entry["tries"] += 1
        if not transient:
            entry["perm"] += 1
            if entry["perm"] >= RETRY_MAX_ATTEMPTS:
                self._record_failure(clip_id, exc)
                return
        backoff = RETRY_BACKOFF_S[min(entry["tries"] - 1,
                                      len(RETRY_BACKOFF_S) - 1)]
        entry["not_before"] = time.time() + backoff
        retry_queue.append(entry)
        self._save_retry_queue(retry_queue)
        self._publish_retry_count(retry_queue)
        log.info("AI backfill clip %s failed (%s); will retry in %ds",
                 clip_id,
                 "transient error" if transient
                 else f"attempt {entry['perm']} of {RETRY_MAX_ATTEMPTS}",
                 backoff)

    def _run(self, targets):
        workers = self.workers
        log.info("AI %s: %d clip(s) to tag, %d in flight, %s tag(s) "
                 "at a time", self.mode, self.total, workers,
                 gate.configured_limit())

        pool = ThreadPoolExecutor(max_workers=workers,
                                  thread_name_prefix="ai-backfill")
        pending = {}          # future -> entry, for the ones in flight
        # Clips an earlier run left queued keep their place, with their
        # attempt counts; this run retries them alongside the main pass.
        retry_queue = self._load_retry_queue()
        if retry_queue:
            queued_ids = {str((e.get("rec") or {}).get("id"))
                          for e in retry_queue}
            # A queued clip must not also be a main-pass target: it
            # would be tried twice per round and the poison cap would
            # count every failure twice.
            targets = [t for t in targets
                       if str(t.get("id")) not in queued_ids]
            self.total = len(targets) + len(retry_queue)
            log.info("AI backfill: %d clip(s) left queued by an earlier "
                     "run, retrying them too", len(retry_queue))
        index = 0
        try:
            while not self._stop.is_set():
                # Top up to `workers` clips in flight from the main pass.
                while (index < len(targets) and len(pending) < workers
                       and not self._stop.is_set()):
                    rec = targets[index]
                    index += 1
                    pending[pool.submit(self._tag_one, rec)] = {
                        "rec": rec, "tries": 0, "perm": 0, "not_before": 0.0}
                # Main pass done? Work the retry queue. The job stays
                # alive while anything is still queued, so a failed clip
                # is never just dropped: it is tried again on the
                # progressive backoff until it succeeds, hits the poison
                # cap, or Stop ends it.
                if index >= len(targets) and retry_queue:
                    self._requeue_due(retry_queue, pool, pending, workers)
                    if retry_queue and not pending:
                        self._wait_for_retry(retry_queue)
                        continue
                if not pending:
                    break
                try:
                    for future in as_completed(list(pending),
                                               timeout=POLL_SECONDS):
                        entry = pending.pop(future, None)
                        if entry is None:
                            continue
                        self._settle(future.result(), entry, retry_queue)
                except TimeoutError:
                    pass      # none finished this second; loop again
            # Give anything still in flight a moment to notice the stop
            # and return. Clips it never got to stay queued and are
            # picked up by the next run.
            if pending:
                try:
                    for future in as_completed(list(pending),
                                               timeout=DRAIN_SECONDS):
                        pending.pop(future, None)
                except TimeoutError:
                    pass
                stuck = sorted(str(e["rec"].get("id"))
                               for e in pending.values())
                if stuck:
                    log.info("AI backfill: %d clip(s) still in flight and "
                             "left queued: %s", len(stuck), ", ".join(stuck))
                    reset = getattr(self.clip_store, "reset_in_flight", None)
                    if reset:
                        reset()
        finally:
            pool.shutdown(wait=False)

        self.finished_at = service._now()
        stopped = self.state == "stopping"
        if stopped:
            # Stop halts everything, pending retries included: the queue
            # is cleared and the clips stay untagged for the next run.
            retry_queue = []
            log.info("AI backfill stopped: %d done, %d failed, %d left",
                     self.done, self.failed,
                     max(0, self.total - self.done - self.failed))
        else:
            log.info("AI backfill finished: %d tagged, %d failed of %d",
                     self.done, self.failed, self.total)
        self._save_retry_queue(retry_queue)
        self._publish_retry_count(retry_queue)
        self.state = "done"     # last, so "done" never shows old counts


# --- module-level job handle ----------------------------------------------------

_job = None
_job_lock = threading.Lock()


def _retry_state_path():
    """Where the pending-retry set is kept between runs, so a restart
    does not lose the queued clips."""
    return os.path.join(store.AI_DIR, "retry_queue.json")


def _workers(value):
    """Clamp the in-flight clip count to 1-4, or take the download
    worker's own concurrency when none was given."""
    if value is None:
        return clip_settings.download_concurrency()
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = clip_settings.download_concurrency()
    return max(1, min(n, clip_settings.DOWNLOAD_CONCURRENCY_MAX))


def start_backfill(clip_store, frame_mode=None, workers=None, mode=None,
                   only=None):
    """Start a backfill run against the given clip store. Returns the
    job (whose .status() the router serves). One at a time.

    workers is how many clips are in flight at once (None: the download
    worker's concurrency, settings.download_concurrency()).

    mode is "backfill" (untagged clips only, the default), "refresh"
    (every clip, existing tags and summary passed on for the model to
    improve) or "redo" (every clip, tagged fresh). only is a list of clip
    ids to keep to, or None for the whole index.

    In the deployed app main.py wires the live ClipStore in via
    ai_router.set_clip_store(), so the queue below is the one the
    download worker polls; FileClipIndex is the fallback only."""
    global _job
    with _job_lock:
        if _job and _job._thread and _job._thread.is_alive():
            raise BackfillError("A backfill is already running")
        _job = BackfillJob(clip_store, frame_mode, workers, mode, only)
        _job.start()
        return _job


def current_job():
    return _job


def stop_backfill():
    if not (_job and _job._thread and _job._thread.is_alive()):
        raise BackfillError("No backfill is running")
    _job.stop()
    return _job


def status():
    if _job is None:
        return {"running": False, "state": "idle", "mode": MODE_BACKFILL,
                "chosen": False, "total": 0, "done": 0,
                "failed": 0, "left": 0,
                "will_retry": 0, "retrying": [],
                "phases": {phase: 0 for phase in PHASES},
                "phase_labels": dict(PHASE_LABELS),
                "failures": [],
                "started_at": None, "finished_at": None, "last_error": None}
    return _job.status()