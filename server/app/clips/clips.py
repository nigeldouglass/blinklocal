"""Wiring note: how the clip library plugs into the app.

One call from main.py is all the integration pass needs:

    from .clips import register_clips

    @asynccontextmanager
    async def lifespan(app):
        ...                      # existing Blink setup
        register_clips(app)      # <- here, after state.blink exists
        yield

What register_clips(app) does:
  1. builds a ClipStore on settings.CLIPS_DIR (default
     /data/clips) and the JSON index at settings.INDEX_FILE (default
     /data/clips_index.json), creating the folders;
  2. mounts the router (create_router()) at /api/clips;
  3. starts the ClipWorker daemon thread, which reads
     app.state.blink for the session (it is fine if that is None at
     first: queued clips wait until login) and runs all blinkpy and
     ffmpeg work on the dedicated blink loop (loop.py).

No config.py changes are required; optional env vars (see
settings.py): CLIPS_DIR, CLIPS_INDEX, THUMBNAIL_OFFSET_SECONDS,
THUMBNAIL_SHORT_SECONDS, CLIPS_POLL_SECONDS, CLIPS_DOWNLOAD_TIMEOUT,
FFMPEG_BIN, FFPROBE_BIN.

The app must keep setting app.state.blink after login (it already
does); the worker picks the session up on its next poll.
"""

import logging

from . import settings
from .store import ClipStore
from .worker import ClipWorker

log = logging.getLogger("blink_…s.py")


def register_clips(app):
    """Wire the clip library into a FastAPI app. Returns the store."""
    store = ClipStore(settings.CLIPS_DIR, settings.INDEX_FILE)
    app.state.clip_store = store

    # Anything left "downloading" was interrupted by the last restart:
    # put it back in the queue so the worker picks it up again. Clips
    # already cached or done are untouched, and tagged clips are
    # skipped by the backfill whatever their download state.
    reset = store.reset_in_flight()
    if reset:
        log.info("clip library: %s clip(s) left downloading by the "
                 "last stop are queued again", reset)

    # Clips listed as failed whose video is here all the same.
    from . import thumbnails
    found = store.recover_saved(lambda p: thumbnails.probe_media(p)["duration"])
    if found:
        log.info("clip library: %s clip(s) listed as failed were already "
                 "saved here", found)

    from .router import create_router
    app.include_router(create_router())
    from . import moments
    moments.purge()
    app.include_router(moments.create_router())
    from . import picks
    app.include_router(picks.create_router())

    def _auto_tag_hook(record):
        """AI tagging for a clip that just finished downloading
        (new clips are tagged as they arrive). Imported
        here, at wire-up time, so the clips module does not depend on
        the ai module at import time."""
        from .. import applehome
        from ..ai import autotag
        from ..homeassistant import publisher as homeassistant
        from ..notifications import poller

        def alert(clip, tagged):
            poller.clip_tagged(clip.get("camera"), clip.get("timestamp"),
                               tagged.get("tags"), tagged.get("summary"))
            homeassistant.clip_tagged(clip, tagged)
            applehome.clip_tagged(clip, tagged)

        autotag.schedule(store, record, on_tagged=alert)

    worker = ClipWorker(
        store,
        get_blink=lambda: getattr(app.state, "blink", None),
        poll_seconds=settings.POLL_SECONDS,
        on_downloaded=_auto_tag_hook,
    )
    worker.start()
    app.state.clip_worker = worker

    log.info(
        "clip library registered: %s clips indexed, clips in %s",
        store.summary()["clips"], settings.CLIPS_DIR,
    )
    return store