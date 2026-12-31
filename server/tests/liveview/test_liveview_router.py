"""Contract tests for the live view router, focused on the fMP4
endpoint the MSE <video> player consumes. The player fetches
/api/live/view.fmp4 and appends each chunk to a SourceBuffer, so the
endpoint has to stream the fragmented MP4 through with a video/mp4
content type, subscribe the viewer in fMP4 format, and unsubscribe it
once the stream ends. The fMP4 structure itself is pinned by
Fmp4ViewerTest in test_liveview.py; this file pins the HTTP layer
around it. Skipped when fastapi or httpx is not installed. Run from
the server folder:

    python3 -m unittest tests.liveview.test_liveview_router -v
"""

import unittest

from app.liveview.manager import LiveViewError
from app.liveview.router import create_router

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False


def ftyp_box():
    """A small but structurally valid ftyp box, the first box of the
    init segment, so the streamed body's leading bytes are ftyp."""
    payload = b"iso5" + (0).to_bytes(4, "big") + b"iso5iso6mp41"
    return (8 + len(payload)).to_bytes(4, "big") + b"ftyp" + payload


class FakeViewer:
    def __init__(self, chunks):
        self._chunks = list(chunks)

    def next_chunk(self, timeout=None):
        if self._chunks:
            return self._chunks.pop(0)
        return None


class FakeManager:
    def __init__(self, viewer=None, error=None):
        self._viewer = viewer
        self._error = error
        self.subscribed_fmt = None
        self.unsubscribed = None

    def subscribe_viewer(self, fmt="mjpeg"):
        if self._error:
            raise self._error
        self.subscribed_fmt = fmt
        return self._viewer

    def unsubscribe_viewer(self, viewer):
        self.unsubscribed = viewer


def make_client(manager):
    app = FastAPI()
    app.include_router(create_router(manager))
    return TestClient(app, raise_server_exceptions=False)


@unittest.skipUnless(HAS_FASTAPI, "fastapi/httpx not installed")
class Fmp4EndpointTests(unittest.TestCase):
    def setUp(self):
        self.init = ftyp_box()
        self.viewer = FakeViewer([self.init, b"moof fragment one",
                                  b"moof fragment two"])
        self.manager = FakeManager(self.viewer)
        self.client = make_client(self.manager)

    def test_streams_with_mp4_content_type(self):
        r = self.client.get("/api/live/view.fmp4")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.headers["content-type"].startswith("video/mp4"))

    def test_body_is_the_init_segment_then_fragments_in_order(self):
        r = self.client.get("/api/live/view.fmp4")
        self.assertTrue(r.content.startswith(self.init))
        self.assertEqual(r.content,
                         self.init + b"moof fragment one" + b"moof fragment two")

    def test_subscribes_in_fmp4_format_and_unsubscribes_afterwards(self):
        self.client.get("/api/live/view.fmp4")
        self.assertEqual(self.manager.subscribed_fmt, "fmp4")
        self.assertIs(self.manager.unsubscribed, self.viewer)

    def test_no_store_and_no_buffering_headers(self):
        r = self.client.get("/api/live/view.fmp4")
        self.assertEqual(r.headers.get("cache-control"), "no-store")
        self.assertEqual(r.headers.get("x-accel-buffering"), "no")

    def test_409_when_there_is_no_streaming_session(self):
        manager = FakeManager(error=LiveViewError("no live view streaming"))
        r = make_client(manager).get("/api/live/view.fmp4")
        self.assertEqual(r.status_code, 409)
        self.assertIn("no live view streaming", r.json()["error"])


@unittest.skipUnless(HAS_FASTAPI, "fastapi/httpx not installed")
class AudioEndpointTests(unittest.TestCase):
    """The audio-only fMP4 endpoint the iOS <audio> player consumes."""

    def setUp(self):
        self.viewer = FakeViewer([ftyp_box(), b"audio moof fragment"])
        self.manager = FakeManager(self.viewer)
        self.client = make_client(self.manager)

    def test_streams_with_audio_mp4_content_type(self):
        r = self.client.get("/api/live/audio.fmp4")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.headers["content-type"].startswith("audio/mp4"))

    def test_subscribes_in_audio_format_and_unsubscribes_afterwards(self):
        self.client.get("/api/live/audio.fmp4")
        self.assertEqual(self.manager.subscribed_fmt, "audio")
        self.assertIs(self.manager.unsubscribed, self.viewer)

    def test_409_when_there_is_no_streaming_session(self):
        manager = FakeManager(error=LiveViewError("no live view streaming"))
        r = make_client(manager).get("/api/live/audio.fmp4")
        self.assertEqual(r.status_code, 409)


if __name__ == "__main__":
    unittest.main()