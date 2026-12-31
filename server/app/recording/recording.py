"""Wiring: how the recording module plugs into the app.

One call from main.py, after register_clips(app) (the scheduler reads
app.state.clip_store, which register_clips builds):

    from .recording import register_recording

    @asynccontextmanager
    async def lifespan(app):
        ...
        register_clips(app)          # the clip library, already wired
        register_recording(app)      # <- here, after register_clips
        yield
        app.state.recording.stop()   # stop the scheduler on shutdown

What register_recording(app) does:
  1. builds a RecordingState (data/recording/state.json: eviction
     list, last cleanup, last pass) and a RecordingSettingsStore (the
     "recording" key of data/settings.json);
  2. builds a RecordingScheduler wired to app.state.clip_store and
     app.state.blink (looked up on each pass, so it starts working as
     soon as the clip library and Blink login exist) and starts it;
  3. mounts /api/recording from router.create_router().

Env vars (all optional, defaults in settings.py):
  RECORDING_SETTINGS_FILE    shared settings file (DATA_DIR/settings.json)
  RECORDING_STATE_FILE       runtime state (DATA_DIR/recording/state.json)
  RECORDING_POLL_SECONDS     scheduler pass interval (60)
  RECORDING_REFRESH_SECONDS  manifest refresh gap (300)
"""

import logging

from .router import create_router
from .scheduler import RecordingScheduler
from .settings_store import RecordingSettingsStore
from .state import RecordingState

log = logging.getLogger("blink_app.recording")


class _Recording:
    """What hangs off app.state.recording: the scheduler, its state and
    the settings store, for shutdown and for tests."""

    def __init__(self, scheduler, state, settings_store):
        self.scheduler = scheduler
        self.state = state
        self.settings_store = settings_store

    def stop(self):
        self.scheduler.stop()


def register_recording(app):
    settings_store = RecordingSettingsStore()
    state = RecordingState()
    scheduler = RecordingScheduler(
        get_clip_store=lambda: getattr(app.state, "clip_store", None),
        get_blink=lambda: getattr(app.state, "blink", None),
        settings_store=settings_store,
        state=state,
    )
    app.include_router(create_router())
    app.state.recording = _Recording(scheduler, state, settings_store)
    scheduler.start()
    log.info("recording scheduler started (poll %ss)", scheduler.poll_seconds)
    return app.state.recording