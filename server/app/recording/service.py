"""Service functions behind the /api/recording endpoints.

Kept apart from router.py so they can be tested without FastAPI. The
clip store comes from the app (app.state.clip_store, built by the
clips module) and is passed in; this module never constructs one.
Each function returns plain data or raises RecordingError with an
HTTP status the router maps.
"""

import datetime

from ..clips import settings as clips_settings
from . import cache, schedule, settings_store
from .state import RecordingState


class RecordingError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def _settings_store(settings_store_obj=None):
    return settings_store_obj or settings_store.RecordingSettingsStore()


def get_settings(settings_store_obj=None):
    return _settings_store(settings_store_obj).load()


def update_settings(patch, settings_store_obj=None):
    try:
        return _settings_store(settings_store_obj).update(patch)
    except settings_store.SettingsError as exc:
        raise RecordingError(400, str(exc)) from exc


def watchlist(clip_store, settings_store_obj=None, when=None):
    """Per-camera view: how many clips are indexed, queued and cached,
    which watch windows cover the camera, and whether it is being
    watched right now."""
    if when is None:
        when = datetime.datetime.now()
    cfg = get_settings(settings_store_obj)
    schedules = cfg.get("schedules") or []

    counts = {}
    for rec in clip_store.all_clips():
        c = counts.setdefault(rec.get("camera") or "unknown",
                              {"indexed": 0, "queued": 0, "cached": 0})
        state = rec.get("state")
        if rec.get("cached"):
            c["cached"] += 1
        elif state == "queued" or state == "downloading":
            c["queued"] += 1
        elif state == "indexed":
            c["indexed"] += 1

    auto = cfg.get("auto_cache") or {}
    cameras = set(clip_store.cameras())
    for s in schedules:
        cameras.add(s.get("camera"))
    cameras.discard(None)

    wanted = set(auto.get("cameras") or [])
    rows = []
    for camera in sorted(cameras):
        camera_schedules = [s for s in schedules if s.get("camera") == camera]
        rows.append({
            "camera": camera,
            **(counts.get(camera) or {"indexed": 0, "queued": 0, "cached": 0}),
            "schedules": camera_schedules,
            "watching_now": schedule.camera_active(schedules, camera, when),
            "auto_cached": bool(auto.get("enabled"))
                           and (not wanted or camera in wanted),
        })
    return {"auto_cache": auto, "watching_now": bool(rows and any(
        r["watching_now"] for r in rows)), "cameras": rows}


def cache_info(clip_store, settings_store_obj=None, state=None,
               scheduler=None):
    """Cache usage against the caps, the last cleanup, and when the
    next scheduled cleanup is due. Includes USB drive space when the
    container can see the drive."""
    cfg = get_settings(settings_store_obj)
    cache_cfg = cfg.get("cache") or {}
    state = state or RecordingState()
    usage_info = cache.usage(clip_store)

    last_cleanup = state.last_cleanup()
    next_cleanup = None
    if last_cleanup and last_cleanup.get("at"):
        try:
            last_at = datetime.datetime.fromisoformat(last_cleanup["at"])
            interval = cache_cfg.get("cleanup_interval_min") or 15
            next_cleanup = (last_at
                            + datetime.timedelta(minutes=interval)).isoformat(
                                timespec="seconds")
        except ValueError:
            pass

    return {
        "clips_dir": clips_settings.CLIPS_DIR,
        "usage": usage_info,
        "caps": {
            "max_gb": cache_cfg.get("max_gb"),
            "max_clips": cache_cfg.get("max_clips") or 0,
            "cleanup_interval_min": cache_cfg.get("cleanup_interval_min"),
        },
        "over_cap": cache.over_cap(usage_info, cache_cfg),
        "last_cleanup": last_cleanup,
        "next_cleanup_due": next_cleanup,
        "last_pass": state.last_pass(),
        "evicted_count": len(state.evicted_ids()),
    }


def run_cleanup(clip_store, dry_run=False, settings_store_obj=None,
                state=None):
    """Cleanup now, ignoring the interval. dry_run reports what would
    go without touching the disk or the clip index."""
    cfg = get_settings(settings_store_obj)
    state = state or RecordingState()
    result = cache.cleanup(clip_store, state, cfg.get("cache") or {},
                           dry_run=dry_run)
    if not dry_run:
        state.set_cleanup(result)
    return result


def run_once(clip_store, settings_store_obj=None, scheduler=None,
             force_refresh=True):
    """Manual trigger: one scheduler pass now (refresh the manifest,
    queue what the rules select, clean up if due)."""
    if scheduler is None:
        raise RecordingError(503, "recording scheduler not running")
    return scheduler.pass_once(force_refresh=force_refresh)