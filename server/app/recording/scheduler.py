"""The recording scheduler: a background thread that keeps the local
cache in step with the sync module.

Each pass (default every 60 s):
  1. refreshes the clip index from the sync module manifest at most
     once per RECORDING_REFRESH_SECONDS (default 300), reusing the
     clips module's refresh (never duplicating blinkpy logic);
  2. queues every clip the manifest shows but the cache has not
     downloaded, when
       - auto-cache is on and the clip's camera is selected (empty
         camera list means all cameras), or
       - the camera has a watch window (schedule) covering this
         moment,
     and the clip is not on the eviction list (cleanup removed it on
     purpose; only a manual download brings it back);
  3. runs cache cleanup when the cleanup interval has passed, so the
     cache stays under its caps (max GB / max clips, oldest first).

Queued clips go through the clips module's normal queue: the clip
worker downloads them, thumbnails them, and the library shows the
CACHED badge. The scheduler never downloads anything itself.

The thread is stopped by app shutdown (stop() is called from
register_recording's cleanup); like the clip worker it is a daemon,
so a hung blinkpy call can never hold the process open.
"""

import datetime
import logging
import threading

from ..clips import index as clips_index
from ..clips import store as clips_store
from . import cache, schedule, settings, settings_store

log = logging.getLogger("blink_app.recording")


class RecordingScheduler:
    def __init__(self, get_clip_store, get_blink,
                 settings_store=None, state=None,
                 poll_seconds=None, refresh_seconds=None, now_fn=None):
        self._get_clip_store = get_clip_store
        self._get_blink = get_blink
        # now_fn exists for tests; production uses the local clock.
        self._now = now_fn or datetime.datetime.now
        self.settings_store = settings_store or settings_store.RecordingSettingsStore()
        self.state = state if state is not None else _default_state()
        self.poll_seconds = poll_seconds if poll_seconds is not None \
            else settings.poll_seconds()
        self.refresh_seconds = refresh_seconds if refresh_seconds is not None \
            else settings.refresh_seconds()
        self._stop = threading.Event()
        self._thread = None
        self._last_refresh = None

    # -- lifecycle ----------------------------------------------------

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="recording-scheduler")
        self._thread.start()

    def stop(self, timeout=5):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def _run(self):
        while not self._stop.wait(self.poll_seconds):
            try:
                self.pass_once()
            except Exception:
                log.exception("recording scheduler pass failed")

    # -- one pass -----------------------------------------------------

    def pass_once(self, force_refresh=False):
        clip_store = self._get_clip_store()
        if clip_store is None:
            return {"skipped": "clip store not ready"}

        cfg = self.settings_store.load()
        auto_refreshed = self._maybe_refresh(clip_store, force_refresh)
        queued = self._queue_new_clips(clip_store, cfg)
        cleaned = self._maybe_cleanup(clip_store, cfg)

        result = {"queued": queued, "refreshed": auto_refreshed,
                  "cleanup": cleaned}
        self.state.set_pass(result)
        return result

    def _maybe_refresh(self, clip_store, force):
        if not force and self._last_refresh is not None:
            age = (self._now() - self._last_refresh).total_seconds()
            if age < self.refresh_seconds:
                return False
        blink = self._get_blink()
        if blink is None:
            return False
        try:
            clips_index.refresh_index(blink, clip_store)
        except Exception:
            log.exception("recording scheduler: manifest refresh failed")
            return False
        self._last_refresh = self._now()
        return True

    def _queue_new_clips(self, clip_store, cfg):
        auto = cfg.get("auto_cache") or {}
        auto_on = bool(auto.get("enabled"))
        wanted = set(auto.get("cameras") or [])
        schedules = cfg.get("schedules") or []
        now = self._now()

        queued = 0
        for rec in clip_store.all_clips():
            if rec.get("state") != clips_store.STATE_INDEXED:
                continue
            if rec.get("cached") or rec.get("in_manifest") is False:
                continue
            if self.state.is_evicted(rec["id"]):
                continue
            camera = rec.get("camera")
            if auto_on and (not wanted or camera in wanted):
                clip_store.enqueue(rec["id"])
                queued += 1
            elif schedule.camera_active(schedules, camera, now):
                clip_store.enqueue(rec["id"])
                queued += 1
        return queued

    def _maybe_cleanup(self, clip_store, cfg):
        cache_cfg = cfg.get("cache") or {}
        interval_min = cache_cfg.get("cleanup_interval_min") or 15
        last = self.state.last_cleanup()
        if last is not None:
            try:
                last_at = datetime.datetime.fromisoformat(last.get("at", ""))
                if (self._now() - last_at).total_seconds() \
                        < interval_min * 60:
                    return None
            except ValueError:
                pass
        result = cache.cleanup(clip_store, self.state, cache_cfg)
        self.state.set_cleanup(result)
        return result


def _default_state():
    from . import state as state_mod
    return state_mod.RecordingState()