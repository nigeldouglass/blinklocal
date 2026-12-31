"""Backfill job: make the missing Messages-safe share variants.

Started from the Settings screen (admin only, like the other mutation
endpoints), in the same shape as the AI tagging backfill in ai/
backfill.py: one run at a time, progress readable from the status
endpoint, stoppable mid-run. The targets are every cached clip whose
<id>_share.mp4 is not on disk yet; clips that already have one are
skipped cheaply (one os.path.exists each), so re-running is free.

ffmpeg re-encoding is CPU-bound, so the job runs one clip at a time
unlike the download pool. A clip that fails is recorded and the run
carries on; the failures are visible in the status and retried on the
next run (nothing is ever marked permanently bad).
"""

from __future__ import annotations

import logging
import os
import threading
import time

from . import transcode

log = logging.getLogger("blinklocal")


class ShareVariantJobError(RuntimeError):
    pass


def idle_status():
    return {
        "state": "idle",
        "total": 0, "done": 0, "failed": 0, "left": 0,
        "failures": [],
    }


class ShareVariantJob:
    """One pass of "make every missing share variant"."""

    def __init__(self, clip_store):
        self.store = clip_store
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self.total = 0
        self.done = 0
        self.failed = 0
        self.failures = []  # [{id, error}]
        self.state = "idle"
        self.started_at = None
        self.finished_at = None

    # ---------- lifecycle ----------

    def start(self):
        if self.is_running():
            raise ShareVariantJobError(
                "a share-variant backfill is already running")
        targets = self._missing()
        self.total = len(targets)
        self.done = self.failed = 0
        self.failures = []
        self.state = "running" if targets else "idle"
        self.started_at = time.time()
        self.finished_at = None
        self._stop.clear()
        if not targets:
            log.info("share-variant backfill: nothing to do, "
                     "every cached clip has one")
            return self.status()
        self._thread = threading.Thread(target=self._run, args=(targets,),
                                        daemon=True,
                                        name="share-variant-backfill")
        self._thread.start()
        log.info("share-variant backfill started: %s clip(s) to make",
                 self.total)
        return self.status()

    def stop(self):
        if not self.is_running():
            return self.status()
        self._stop.set()
        return self.status()

    def is_running(self):
        return self._thread is not None and self._thread.is_alive()

    def status(self):
        with self._lock:
            left = max(0, self.total - self.done - self.failed)
            return {
                "state": self.state,
                "total": self.total,
                "done": self.done,
                "failed": self.failed,
                "left": left if self.state == "running" else 0,
                "failures": list(self.failures),
            }

    # ---------- the pass ----------

    def _missing(self):
        """Cached clips without a variant on disk. Cheap check only."""
        out = []
        for rec in self.store.all_clips():
            if not rec.get("cached"):
                continue
            try:
                path = self.store.share_path(rec["id"])
            except (ValueError, KeyError):
                continue
            if not os.path.exists(path):
                out.append(rec)
        return out

    def _run(self, targets):
        try:
            for rec in targets:
                if self._stop.is_set():
                    break
                clip_id = rec["id"]
                if self.store.get(clip_id) is None:
                    with self._lock:    # deleted since the job started
                        self.total -= 1
                    continue
                try:
                    transcode.make_share_variant(
                        self.store.clip_path(clip_id),
                        self.store.share_path(clip_id))
                    with self._lock:
                        self.done += 1
                    self.store.update(clip_id, share_cached=True)
                    self.store.clear_strays(clip_id)
                except (transcode.ShareError, ValueError, OSError) as exc:
                    log.warning("share variant for clip %s failed: %s",
                                clip_id, exc)
                    with self._lock:
                        self.failed += 1
                        self.failures.append({"id": clip_id,
                                              "error": str(exc)})
                    self.store.update(clip_id, share_cached=False)
        finally:
            with self._lock:
                self.state = "stopped" if self._stop.is_set() else "done"
            self.finished_at = time.time()
            log.info("share-variant backfill %s: %s made, %s failed",
                     self.state, self.done, self.failed)


# The app runs one job at a time, like ai.backfill._JOB.
_JOB = {"job": None}


def start_backfill(clip_store):
    job = _JOB["job"]
    if job is not None and job.is_running():
        raise ShareVariantJobError(
            "a share-variant backfill is already running")
    job = ShareVariantJob(clip_store)
    _JOB["job"] = job
    job.start()
    return job


def status():
    job = _JOB["job"]
    return job.status() if job is not None else idle_status()


def stop_backfill():
    job = _JOB["job"]
    return job.stop() if job is not None else idle_status()


def reset():
    """For tests: forget the finished job."""
    _JOB["job"] = None