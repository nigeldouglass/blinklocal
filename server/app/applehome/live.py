"""Live views opened by Apple Home.

They use the app's one live view session (liveview/manager.py) and give
way to people using the app: Home can join the camera being watched or
open one when nothing is on, but never replaces another camera.

A camera runs down its batteries while it streams, so every view Home
opens has to be kept alive. It ends when the bridge says so, when the
bridge's connection drops, or KEEP_SECONDS after the bridge was last
heard from, whichever is first.
"""

import asyncio
import collections
import logging
import threading
import time

from ..liveview.manager import LiveViewError

log = logging.getLogger("applehome.live")

KEEP_SECONDS = 12
CHECK_SECONDS = 2
# About 20 seconds of picture: a reader this far behind is not reading.
BEHIND_BYTES = 4 * 1024 * 1024


class TsViewer:
    """The camera's MPEG-TS as it arrives, for the bridge's own ffmpeg.
    Has what LiveViewManager expects of a viewer. offer() is called on
    the Blink loop, chunk() on the web server's."""

    def __init__(self, loop):
        self.token = None
        self._loop = loop
        self._queue = asyncio.Queue()
        self._held = 0
        self._closed = False

    def offer(self, payload):
        self._tell(bytes(payload))

    def close(self):
        self._tell(None)

    def _tell(self, item):
        try:
            self._loop.call_soon_threadsafe(self._put, item)
        except RuntimeError:
            pass            # the server is stopping

    def _put(self, item):
        if self._closed:
            return
        if item is None or self._held > BEHIND_BYTES:
            self._closed = True
            item = None
        else:
            self._held += len(item)
        self._queue.put_nowait(item)

    async def chunk(self, timeout):
        """Bytes, b"" when nothing came in time, None at the end."""
        try:
            item = await asyncio.wait_for(self._queue.get(), timeout)
        except asyncio.TimeoutError:
            return b""
        if item:
            self._held -= len(item)
        return item


class HomeLive:
    def __init__(self, manager):
        self.manager = manager
        self._lock = threading.RLock()
        # Held while a session opens, which can wait for an old one to end.
        self._opening = threading.Lock()
        self._views = {}        # the bridge's id for a view -> its details
        self._over = collections.OrderedDict()      # why the last few ended
        self._stopping = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is None and self.manager is not None:
            self._thread = threading.Thread(target=self._watch, daemon=True,
                                            name="applehome-live")
            self._thread.start()

    def shutdown(self):
        self._stopping.set()
        self.end_all("the server is stopping")

    def _watch(self):
        while not self._stopping.wait(CHECK_SECONDS):
            try:
                self.expire(time.monotonic())
            except Exception:  # noqa: BLE001 - this is what saves batteries
                log.exception("the Apple Home live view check failed")

    def expire(self, now: float):
        with self._lock:
            late = [k for k, v in self._views.items()
                    if now - v["seen"] > KEEP_SECONDS]
        for view_id in late:
            self.end(view_id, "the bridge went quiet")

    def open(self, view_id: str, camera_id: str) -> dict:
        """Raises LiveViewError when another camera is being watched."""
        if self.manager is None:
            raise LiveViewError("live view is not available")
        with self._opening:
            with self._lock:
                if view_id in self._views:
                    raise LiveViewError("that view is already open")
            token = self.manager.start_shared(camera_id, "home")
            with self._lock:
                self._views[view_id] = {"camera_id": camera_id, "token": token,
                                        "seen": time.monotonic()}
        log.info("Apple Home opened a live view of camera %s", camera_id)
        return self.keep(view_id)

    def keep(self, view_id: str) -> dict:
        """Still wanted. Returns how the session is doing."""
        with self._lock:
            view = self._views.get(view_id)
            if view is None:
                return {"state": "ended", "error": self._over.get(view_id)}
            view["seen"] = time.monotonic()
        session = self.manager.session_info(view["token"])
        if session is None:             # another camera has taken over
            self.end(view_id, "another camera was opened in the app")
            return self.keep(view_id)
        return {"state": session["state"], "error": session.get("error")}

    def end(self, view_id: str, why: str) -> None:
        with self._lock:
            view = self._views.pop(view_id, None)
            if view is None:
                return
            self._over[view_id] = why
            while len(self._over) > 20:
                self._over.popitem(last=False)
            others = any(v["token"] == view["token"] for v in self._views.values())
        if not others:
            self.manager.release(view["token"], "home")
        log.info("Apple Home live view of camera %s ended: %s",
                 view["camera_id"], why)

    def end_all(self, why: str) -> None:
        with self._lock:
            ids = list(self._views)
        for view_id in ids:
            self.end(view_id, why)

    def count(self) -> int:
        with self._lock:
            return len(self._views)

    async def stream(self, view_id: str, gone):
        """The camera's bytes, from when it answers to when it stops.
        gone() is awaited to find out whether the bridge has left. The
        manager ends a session whose camera never answers.

        The manager's lock can be held for seconds while a recording is
        saved, so anything that takes it runs on a thread."""
        loop = asyncio.get_running_loop()
        viewer = view = None

        def finish():
            if viewer is not None:
                self.manager.unsubscribe_viewer(viewer)
            session = self.manager.session_info(view["token"]) if view else None
            self.end(view_id, (session or {}).get("error") or "its connection closed")

        try:
            with self._lock:
                view = self._views.get(view_id)
            if view is None:
                return
            viewer = TsViewer(loop)
            if not await asyncio.to_thread(self.manager.add_viewer, viewer,
                                           view["token"]):
                return
            while view_id in self._views:
                chunk = await viewer.chunk(1.0)
                if chunk is None:
                    return
                if chunk:
                    yield chunk
                elif await gone():
                    return
        finally:
            # Not awaited: this also runs while the request is cancelled.
            loop.run_in_executor(None, finish)
