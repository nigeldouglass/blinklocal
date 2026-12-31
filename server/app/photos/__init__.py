"""Regular photos: a picture from a camera at set times, kept by day.

One integration point from main.py:

    from .photos import register_photos

    register_photos(app, clip_store, live_manager)

Off for every camera until an admin turns it on. The picture itself comes
through camthumbs.capture, the same path as the camera pictures, so one
wake-up serves both. plan.py says when a photo is due, runner.py takes it,
store.py keeps it, and season.py joins one photo a day into a video.
"""

import logging

from .. import blink_client
from . import router as router_mod
from . import season, store as store_mod
from .runner import Runner

log = logging.getLogger("blinklocal.photos")


def register_photos(app, clip_store, live_manager=None):
    photo_store = store_mod.PhotoStore()

    def copying():
        worker = getattr(app.state, "clip_worker", None)
        return bool(worker and worker.in_flight)

    def live():
        return bool(live_manager and live_manager.has_session())

    def cameras():
        return blink_client.session.camera_list()

    season.purge()
    runner = Runner(photo_store, clip_store, cameras, live=live, copying=copying)
    seasons = season.Seasons(photo_store, clip_store, live)
    app.include_router(router_mod.create_router(
        photo_store, runner, seasons, cameras))
    app.state.photos = runner
    runner.start()
    return runner
