"""Opening the app from a phone's home screen.

The phone fetches the manifest and icons without the sign-in cookie, so
they must load signed out, and nothing else may.
"""

import os
import re
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="home-screen-test-"))
os.environ.setdefault("BLINK_EMAIL", "")
os.environ.setdefault("BLINK_PASSWORD", "")

from fastapi.testclient import TestClient

from tests import APP_DIR
from app import main
from app.account import auth

STATIC = APP_DIR / "static"


def size(png: bytes) -> str:
    assert png.startswith(b"\x89PNG")
    return "%dx%d" % struct.unpack(">II", png[16:24])


class HomeScreenTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)

    def test_manifest_and_icons_load_signed_out(self):
        page = self.client.get("/").text
        got = self.client.get(re.search(r'rel="manifest" href="([^"]+)"', page)[1])
        self.assertEqual(got.status_code, 200)
        self.assertEqual(got.headers["content-type"], "application/manifest+json")
        manifest = got.json()
        self.assertEqual((manifest["display"], manifest["start_url"], manifest["scope"]),
                         ("standalone", "/", "/"))
        self.assertLessEqual({"192x192", "512x512"}, {i["sizes"] for i in manifest["icons"]})
        self.assertIn("maskable", {i.get("purpose") for i in manifest["icons"]})
        for icon in manifest["icons"]:
            self.assertEqual(size(self.client.get(icon["src"]).content), icon["sizes"])
        apple = re.search(r'rel="apple-touch-icon" href="([^"]+)"', page)[1]
        self.assertEqual(size(self.client.get(apple).content), "180x180")
        for name in ("apple-mobile-web-app-capable", "mobile-web-app-capable"):
            self.assertIn(f'<meta name="{name}" content="yes">', page)

    def test_nothing_else_became_public(self):
        self.assertEqual(auth.GATE_EXEMPT, {"/api/health", "/api/auth/login", "/api/auth/me"})
        with mock.patch.object(auth, "gate_active", return_value=True):
            for path in ("/api/status", "/api/certs/ca", "/api/certs/ca.mobileconfig",
                         "/api/auth/users", "/api/settings"):
                self.assertEqual(self.client.get(path).status_code, 401, path)

    def test_no_service_worker(self):
        """One that cached the app would keep updates from phones."""
        for f in [STATIC / "index.html", *STATIC.glob("js/*.js")]:
            self.assertNotIn("serviceWorker", f.read_text(encoding="utf-8"), f.name)


if __name__ == "__main__":
    unittest.main()
