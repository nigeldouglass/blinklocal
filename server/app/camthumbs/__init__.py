"""Camera thumbnails: one still per camera, refreshed on demand.

One integration point from main.py:

    from .camthumbs import register

    register(app, clip_store, live_manager)

register() mounts the router at /api/cameras/thumbnails and starts
the scheduler thread, which at the configured time of day grabs a
frame for every camera using the same capture path as the manual
button (capture.capture). The thumbnail itself is a JPEG under
data/camthumbs/; presence is checked by file, timestamps and the
source that made it live in data/camthumbs.json.
"""

import logging
import threading

from . import router as router_mod
from . import scheduler

log = logging.getLogger("blinklocal.camthumbs")


def register(app, clip_store, live_manager=None):
    app.include_router(router_mod.create_router(clip_store, live_manager))
    stop = threading.Event()
    app.state.camthumbs_stop = stop
    thread = threading.Thread(
        target=scheduler.run_loop, args=(clip_store, live_manager, stop),
        kwargs={"name_map_fn": router_mod.camera_names},
        name="camthumbs-scheduler", daemon=True)
    thread.start()
    log.info("camera thumbnails registered, scheduler started")
