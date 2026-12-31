"""Scheduled thumbnail grab, once a day at the configured time.

A daemon thread checks every 30 seconds. When the local time of
day matches the setting, automatic capture is on, and the grab has
not already run today, it captures every camera through the shared
capture path and records last_run. The time-of-day and source come
from settings_store, so the manual button and the schedule can
never disagree about how a thumbnail is made.
"""

import datetime as dt
import logging
import threading
import time

from . import capture, settings_store

log = logging.getLogger("blinklocal.camthumbs.scheduler")


def due(settings, now, last_run):
    """Should the scheduled grab run now?

    now is a datetime; last_run is a YYYY-MM-DD string or None.
    Pure, so the boundary cases are unit-testable.
    """
    if not settings.get("auto"):
        return False
    hour, _, minute = settings.get("time", "06:00").partition(":")
    if now.hour != int(hour) or now.minute != int(minute):
        return False
    return last_run != now.date().isoformat()


def run_all(clip_store, live_manager=None, name_map_fn=None, source=None):
    """Grab a thumbnail for every known camera. Returns a result list.

    name_map_fn() returns {camera_id: name} from the live Blink
    session; without one the live grab still works, only the
    latest-clip name match is unavailable. A camera whose live view
    is open is skipped rather than killing the user's session.
    """
    settings = settings_store.get_settings()
    if source is None:
        source = settings["source"]
    names = {}
    if name_map_fn is not None:
        try:
            names = name_map_fn() or {}
        except Exception:  # noqa: BLE001 - thumbnails are not critical
            log.exception("camera name map unavailable")
    ids = [str(k) for k in names] or sorted(
        {cid for cid in (capture._load_meta() or {})})
    if not ids and name_map_fn is not None:
        return []
    results = []
    for cid in ids:
        try:
            path = capture.capture(
                cid, source, clip_store, names,
                live_busy=lambda: bool(live_manager and live_manager.has_session()),
                wait=60)
            results.append({"camera_id": cid, "ok": True, "path": path})
        except Exception as exc:  # noqa: BLE001 - one camera must not stop the rest
            log.warning("thumbnail for %s failed: %s", cid, exc)
            results.append({"camera_id": cid, "ok": False, "error": str(exc)})
    return results


def run_loop(clip_store, live_manager, stop_event, interval=30,
             name_map_fn=None):
    while not stop_event.wait(interval):
        try:
            settings = settings_store.get_settings()
            if due(settings, dt.datetime.now(), settings.get("last_run")):
                log.info("scheduled camera thumbnail grab at %s", settings["time"])
                run_all(clip_store, live_manager, name_map_fn)
                settings_store.update_settings(
                    {"last_run": dt.datetime.now().date().isoformat()})
        except Exception:  # noqa: BLE001 - keep the scheduler alive
            log.exception("camera thumbnail scheduler tick failed")
