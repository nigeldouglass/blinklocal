"""Live view endpoints.

- GET  /api/live/status        the one session and its recorder
- POST /api/live/start         {camera_id}: open the session (another
                               camera's session is stopped first)
- POST /api/live/stop          close it (a recording is saved)
- POST /api/live/record/start  start recording the open session
- POST /api/live/record/continue  the "Continue?" click: the recording
                               carries on (the timer keeps counting)
- POST /api/live/record/stop  stop and save now
- GET  /api/live/view.mjpeg    the picture: multipart MJPEG fed by an
                               ffmpeg per connection (cookie auth, so
                               an <img> tag just works)
- GET  /api/live/view.fmp4     the picture and sound: a fragmented MP4
                               fed by an ffmpeg per connection, for the
                               MSE <video> player
- GET  /api/live/audio.fmp4    the sound alone, for the <audio> player
                               beside the MJPEG picture

Every route sits behind the /api auth gate like the rest.
"""

import logging

from fastapi import APIRouter
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from .manager import LiveViewError

log = logging.getLogger("blinklocal.liveview")


class StartBody(BaseModel):
    camera_id: str


def create_router(manager):
    router = APIRouter(prefix="/api/live", tags=["live"])

    def _err(exc):
        return JSONResponse({"error": str(exc)}, status_code=409)

    @router.get("/status")
    def status():
        return manager.status()

    @router.post("/start")
    def start(body: StartBody):
        try:
            return manager.start(body.camera_id)
        except LiveViewError as exc:
            return _err(exc)

    @router.post("/stop")
    def stop():
        return manager.stop()

    @router.post("/record/start")
    def record_start():
        try:
            return manager.record_start()
        except LiveViewError as exc:
            return _err(exc)

    @router.post("/record/continue")
    def record_continue():
        try:
            return manager.record_continue()
        except LiveViewError as exc:
            return _err(exc)

    @router.post("/record/stop")
    def record_stop():
        try:
            return manager.record_stop()
        except LiveViewError as exc:
            return _err(exc)

    @router.get("/view.mjpeg")
    def view_mjpeg():
        try:
            viewer = manager.subscribe_viewer()
        except LiveViewError as exc:
            return _err(exc)

        def frames():
            try:
                while True:
                    frame = viewer.next_frame(timeout=20)
                    if frame is None:
                        break  # session over or the encoder died
                    yield (b"--frame\r\nContent-Type: image/jpeg\r\n"
                           b"Content-Length: " + str(len(frame)).encode()
                           + b"\r\n\r\n") + frame + b"\r\n"
            finally:
                manager.unsubscribe_viewer(viewer)

        return StreamingResponse(
            frames(),
            media_type="multipart/x-mixed-replace; boundary=frame",
            headers={"Cache-Control": "no-store",
                     "X-Accel-Buffering": "no"})

    @router.get("/view.fmp4")
    def view_fmp4():
        """The live stream as a fragmented MP4 (picture and sound).
        MJPEG cannot carry audio, so this is the path that gives the
        live view sound: the browser fetches it and appends each
        chunk to a SourceBuffer (MSE, or Managed Media Source on an
        iPhone)."""
        try:
            viewer = manager.subscribe_viewer(fmt="fmp4")
        except LiveViewError as exc:
            return _err(exc)

        def chunks():
            try:
                while True:
                    chunk = viewer.next_chunk(timeout=20)
                    if chunk is None:
                        break  # session over or the encoder died
                    yield chunk
            finally:
                manager.unsubscribe_viewer(viewer)

        return StreamingResponse(
            chunks(),
            media_type="video/mp4",
            headers={"Cache-Control": "no-store",
                     "X-Accel-Buffering": "no"})

    @router.get("/audio.fmp4")
    def audio_fmp4():
        """Audio only, for the MSE <audio> player beside MJPEG.
        The same fragmented MP4 shape as /view.fmp4 but the AAC
        track alone. This is the sound path on iOS Safari, where
        the picture comes from the MJPEG <img> and the audio from
        here."""
        try:
            viewer = manager.subscribe_viewer(fmt="audio")
        except LiveViewError as exc:
            return _err(exc)

        def chunks():
            try:
                while True:
                    chunk = viewer.next_chunk(timeout=20)
                    if chunk is None:
                        break  # session over or the encoder died
                    yield chunk
            finally:
                manager.unsubscribe_viewer(viewer)

        return StreamingResponse(
            chunks(),
            media_type="audio/mp4",
            headers={"Cache-Control": "no-store",
                     "X-Accel-Buffering": "no"})

    return router