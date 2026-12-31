"""An update must reach the browser without anyone clearing its cache.

Three parts, each covering a way an old page can survive:
  - "/" is never stored, and /static/* is checked on every load;
  - the page names its files with the release version, so a new page
    cannot run old scripts;
  - /version lets a page that has been open since the last release (a tab
    or a Home Screen app) notice and reload itself.
"""

import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="static-cache-test-"))
os.environ.setdefault("BLINK_EMAIL", "")
os.environ.setdefault("BLINK_PASSWORD", "")

from fastapi.testclient import TestClient

from app import main


class StaticCacheTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)

    def test_static_js_is_no_cache(self):
        r = self.client.get("/static/js/views.js")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers.get("cache-control"), "no-cache")
        self.assertTrue(r.headers.get("etag"))

    def test_the_api_is_not_described_to_visitors(self):
        for path in ("/docs", "/redoc", "/openapi.json"):
            self.assertEqual(self.client.get(path).status_code, 404)

    def test_index_is_not_stored(self):
        self.assertEqual(self.client.get("/").headers["cache-control"], "no-store")

    def test_every_file_on_the_page_carries_the_version(self):
        page = self.client.get("/").text
        version = self.client.get("/version").json()["version"]
        files = re.findall(r'(?:src|href)="(/static/[^"]+)"', page)
        self.assertGreaterEqual(len(files), 4)
        for f in files:
            self.assertTrue(f.endswith("?v=" + version), f)
            self.assertEqual(self.client.get(f).status_code, 200, f)
        self.assertIn(f'content="{version}"', page)
        self.assertNotIn("__VERSION__", page)

    def test_version_needs_no_sign_in_and_is_not_stored(self):
        r = self.client.get("/version")
        self.assertEqual((r.status_code, r.headers["cache-control"]), (200, "no-store"))

    def test_version_changes_with_any_file(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "static").mkdir()
            f = Path(d) / "static" / "a.js"
            with mock.patch.object(main, "APP_DIR", Path(d)):
                f.write_text("one")
                first = main.ui_version()
                f.write_text("two")
                self.assertNotEqual(first, main.ui_version())


if __name__ == "__main__":
    unittest.main()
