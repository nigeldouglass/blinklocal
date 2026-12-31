"""Clip detail auto-download on open (Plan C follow-up).

Opening an uncached clip's detail page must queue its download through
the Plan C path (POST /api/clips/{id}/download plus the 2-second poll)
without the user pressing Play or Download first. The behaviour lives
in views.js (V.clipDetail's "Auto-fetch on open" kick calling
fetchAndPlay); these contract tests keep it from being lost in a later
edit. The backend side (idempotent queue, cached flip) is covered by
clips/test_router.py: test_download_queue_is_idempotent and
test_detail_flips_cached_and_video_serves_file.
"""

import os
import re
import tempfile
import unittest

from tests import APP_DIR

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="clip-autodownload-test-"))
os.environ.setdefault("BLINK_EMAIL", "")
os.environ.setdefault("BLINK_PASSWORD", "")

VIEWS_JS = os.path.join(APP_DIR, "static", "js", "views.js")


def clip_detail_source():
    """The body of V.clipDetail, up to the next named function."""
    with open(VIEWS_JS) as f:
        src = f.read()
    start = src.index("V.clipDetail = async function")
    m = re.search(r"\n  (?:V\.|function )", src[start + 1:])
    end = start + 1 + m.start() if m else len(src)
    return src[start:end]


class AutoDownloadOnOpenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.detail = clip_detail_source()

    def test_uncached_clip_kicks_fetch_on_open(self):
        self.assertIn(
            "if (!clip.cached && !API.isMockVideo()) fetchAndPlay();",
            self.detail)

    def test_fetch_uses_plan_c_download_path(self):
        # fetchAndPlay queues via API.downloadClip then polls the detail.
        self.assertIn("API.downloadClip(clip.id)", self.detail)
        self.assertIn("API.clip(clip.id)", self.detail)


    def test_no_double_kick_inside_one_open(self):
        self.assertIn("var fetching = false;", self.detail)
        self.assertIn("if (fetching)", self.detail)

    def test_cached_clip_is_left_alone(self):
        # The kick is guarded by !clip.cached, so a cached clip never
        # queues a download on open.
        self.assertIn("if (!clip.cached", self.detail)

    def test_mock_mode_skips_auto_fetch(self):
        self.assertIn("!API.isMockVideo()", self.detail)


if __name__ == "__main__":
    unittest.main()