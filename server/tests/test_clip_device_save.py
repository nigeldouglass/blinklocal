"""Sharing a cached clip to the user's own device.

The clip's share must open the device's own share
sheet directly (the iOS one with AirDrop, Messages, Mail), not save the
file and ask the user to share it from Downloads. The backend serves
the cached mp4 from GET /api/clips/{id}/file with attachment headers;
the clip page fetches it as a blob and hands it to the Web Share API
(navigator.share with files), falling back to a plain download where
file sharing is unsupported. The NAS queue action ("Download copy")
for uncached clips is unchanged, and the auth gate covers the new path
like every other /api route.
"""

import asyncio
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="clip-file-test-"))
os.environ.setdefault("BLINK_EMAIL", "")
os.environ.setdefault("BLINK_PASSWORD", "")

from tests import APP_DIR
from app.clips.store import ClipStore
from app.clips import services

STATIC = os.path.join(APP_DIR, "static", "js")

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    HAS_FASTAPI = True
except ImportError:  # pragma: no cover
    HAS_FASTAPI = False


def _make_app(store):
    from app.clips.router import create_router
    app = FastAPI()
    app.include_router(create_router())
    # The router reads the store off request.app.state.clip_store.
    app.state.clip_store = store
    return app


@unittest.skipUnless(HAS_FASTAPI, "fastapi not installed")
class ClipFileEndpointTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="clip-file-")
        self.store = ClipStore(self.dir, os.path.join(self.dir, "index.json"))
        self.store.merge_manifest([{
            "id": "11", "camera": "Driveway", "event": "motion",
            "timestamp": "2026-12-29T18:58:04", "size": 4,
        }])
        self.client = TestClient(_make_app(self.store))

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_uncached_clip_404s(self):
        r = self.client.get("/api/clips/11/file")
        self.assertEqual(r.status_code, 404)
        self.assertIn("error", r.json())

    def test_unknown_clip_404s(self):
        r = self.client.get("/api/clips/999/file")
        self.assertEqual(r.status_code, 404)

    def test_cached_clip_serves_the_file_as_an_attachment(self):
        path = self.store.clip_path("11")
        with open(path, "wb") as f:
            f.write(b"fake mp4 bytes")
        self.store.update("11", state="done", cached=True)

        r = self.client.get("/api/clips/11/file")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content, b"fake mp4 bytes")
        self.assertTrue(r.headers["content-type"].startswith("video/mp4"))
        disp = r.headers.get("content-disposition", "")
        self.assertIn("attachment", disp)
        # A readable save-as name: camera name
        # without spaces, then the timestamp ISO-style with T and
        # underscores: Driveway_2026-12-29T18_58_04.mp4.
        self.assertIn("Driveway_2026-12-29T18_58_04.mp4", disp)
        self.assertNotIn("blink-", disp)
        self.assertTrue(disp.endswith('.mp4"'))

    def test_path_is_under_the_api_gate(self):
        # The account middleware blocks every /api path except the
        # explicit gate exemptions; the new route must not be one.
        from app.account import auth as account_auth
        self.assertFalse(any(p.startswith("/api/clips")
                             for p in account_auth.GATE_EXEMPT))


class FrontendContractTests(unittest.TestCase):
    def _read(self, name):
        with open(os.path.join(STATIC, name), encoding="utf-8") as f:
            return f.read()

    def test_api_has_the_file_url_and_device_save(self):
        src = self._read("api.js")
        self.assertIn('"/api/clips/" + encodeURIComponent(id) + "/file"', src)
        self.assertIn("API.saveClipToDevice", src)
        self.assertIn("a.click();", src)

    def test_api_shares_the_clip_through_the_web_share_api(self):
        src = self._read("api.js")
        # Blob fetch of the /file endpoint, then navigator.share with
        # the file; plain download link where file sharing is missing.
        # canShare is no longer the gate: WebKit misreports for files,
        # so the share is attempted and its rejection handled (the
        # 23:24 screenshot could not tell a false canShare from a
        # lost user gesture).
        self.assertIn("API.shareClipToDevice", src)
        self.assertIn("new File([blob], name, { type: \"video/mp4\" })", src)
        self.assertNotIn("navigator.canShare", src)
        self.assertIn("navigator.share({", src)
        self.assertIn("files: [file]", src)
        self.assertIn("URL.createObjectURL(blob)", src)
        # The prefetched-blob fast path: share called inside the click,
        # because iOS drops user activation across awaits.
        self.assertIn("API.prefetchClipFile", src)
        self.assertIn("API.shareClipSync", src)
        self.assertIn("API.clipBlob", src)
        self.assertIn('e.name === "NotAllowedError"', src)

    def test_api_has_recording_settings(self):
        src = self._read("api.js")
        self.assertIn("/api/recording/settings", src)


    def test_ios_http_banner_points_at_the_secure_address(self):
        # On iPhone over http the share sheet can never appear: the
        # shell offers a one-tap jump to the https address (29 Dec).
        src = self._read("app.js")
        self.assertIn("httpsHint", src)
        self.assertIn("window.isSecureContext", src)
        # The secure URL carries the https port from .env: one helper
        # builds it.
        self.assertIn("API.httpsOrigin()", src)
        api = self._read("api.js")
        self.assertIn('meta[name="https-port"]', api)
        self.assertIn('"https://" + location.hostname + ":" + API.HTTPS_PORT', api)
        self.assertIn("blink-https-hint", src)

    def test_the_page_carries_the_https_port_from_the_settings(self):
        from app import main
        for value, port in (("", 9443), ("9555", 9555), (" 9555 ", 9555),
                            ("x", 9443), ("0", 9443), ("70000", 9443)):
            with mock.patch.dict(os.environ, {"WEBAPP_HTTPS_PORT": value}):
                self.assertEqual(main._https_port(), port)
                page = asyncio.run(main.index()).body.decode()
            self.assertIn(f'name="https-port" content="{port}"', page)


if __name__ == "__main__":
    unittest.main()