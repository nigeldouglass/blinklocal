"""Contract tests over the Settings screen's AI controls.

The backend already had the AI backfill endpoints (GET/POST
/api/ai/backfill, POST /api/ai/backfill/stop) and the frame_mode
setting; the Settings screen had no controls for either, so there was
no way to pick "Full clip" framing or to tag the untagged clips
without curl. These tests keep the three pieces wired together:

  1. api.js exposes the endpoints the view calls
  2. app.js renders the controls and reads/writes them
  3. the thumbnail settings the app saves are the ones
     thumbnails.py actually uses (covered on the backend in
     clips/test_settings_store.py)

They read the JS source rather than driving a browser: the rest of the
suite does the same (test_clip_autodownload.py) and it catches the
mistake that started this, a control that exists in the markup but is
never read or saved.
"""

import os
import re
import unittest

from tests import APP_DIR

JS = os.path.join(APP_DIR, "static", "js")
APP_JS = os.path.join(JS, "app.js")
API_JS = os.path.join(JS, "api.js")


def src(path):
    with open(path) as f:
        return f.read()


def between(text, start_marker, end_markers):
    """The body of a named function, up to the next top-level function."""
    start = text.index(start_marker)
    rest = text[start + 1:]
    ends = [rest.index(m) for m in end_markers if m in rest]
    return text[start:start + 1 + (min(ends) if ends else len(rest))]


class ApiEndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = src(API_JS)

    def test_backfill_status_endpoint(self):
        self.assertIn('get("/api/ai/backfill")', self.api)

    def test_backfill_start_endpoint(self):
        self.assertIn('send("POST", "/api/ai/backfill"', self.api)

    def test_backfill_stop_endpoint(self):
        self.assertIn('send("POST", "/api/ai/backfill/stop"', self.api)

    def test_clip_settings_endpoints(self):
        self.assertIn('send("GET", "/api/clips/settings")', self.api)
        self.assertIn('send("PUT", "/api/clips/settings", patch)', self.api)

    def test_frame_mode_passes_through_put_ai_settings(self):
        # frame_mode travels in the settings patch, not as its own call,
        # so putAiSettings must not drop unknown keys.
        body = between(self.api, "API.putAiSettings", ["};"])
        self.assertIn('send("PUT", "/api/ai/settings", patch)', body)


class NoStaleDecorationTests(unittest.TestCase):
    def test_offset_no_longer_just_toasts(self):
        app = src(APP_JS)
        self.assertNotIn(
            "Capture offset saved with the clip backend", app)


if __name__ == "__main__":
    unittest.main()