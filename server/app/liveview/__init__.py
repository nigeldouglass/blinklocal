"""Live view: Blink's own live-view
websocket, one session at a time, with opt-in recording.

Blink has no RTSP. The live stream is an unofficial websocket the
Blink app itself uses; blinkpy 0.26.2 implements it natively
(camera.init_livestream() / BlinkLiveStream.iter_mpegts()).

The session runs on the blink loop for as long as it is open. The
MPEG-TS payloads it yields are fanned out to:

- viewers: each HTTP MJPEG connection gets its own ffmpeg subprocess
  re-encoding the pipe to JPEG frames (router.py serves them);
- the recorder: an ffmpeg subprocess writing a normal MP4, which on
  stop is registered in the clip store, thumbnailed, share-varied and
  AI-tagged like any downloaded clip.

Recording is opt-in while the session is open ("just looking" until
he presses Record). After 60 s it asks "Continue?": a 10 s grace
window in which the UI can POST record/continue to carry on to the
next minute; with no click the recording stops and saves itself.
"""

from .manager import (CONFIRM_AFTER_S, CONFIRM_GRACE_S,  # noqa: F401
                      LiveViewManager, Recorder, MjpegViewer, RecordError)
from .router import create_router  # noqa: F401


def register(app, clip_store):
    """Wire the live view into a FastAPI app. Returns the manager.

    main.py's lifespan calls manager.shutdown() on the way down (a
    recording in flight is saved into the clip store first).
    """
    manager = LiveViewManager(clip_store)
    app.state.liveview = manager
    app.include_router(create_router(manager))
    return manager