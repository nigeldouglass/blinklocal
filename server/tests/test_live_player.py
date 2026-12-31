"""Contract tests for the live view <video> player.

The live pane has two picture paths: an MJPEG <img> (video only,
works in every browser) and an fMP4 <video> driven by MSE, or Managed
Media Source on an iPhone, which is the path that carries sound.
These tests pin the pieces together so a later edit cannot quietly
drop one. The critical one is the iOS attach: a ManagedMediaSource
only fires sourceopen when remote playback is disabled on the
element, and the MediaSource must be attached via video.src, which
runs the media load algorithm. A bare <source> child does not load,
which is what left the pane showing a black box on the iPhone. Run
from the server folder:

    python3 -m unittest tests.test_live_player -v
"""

import os
import unittest

from tests import APP_DIR

STATIC = os.path.join(APP_DIR, "static")


def read(*parts):
    with open(os.path.join(STATIC, *parts)) as f:
        return f.read()


class LivePlayerPathTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js = read("js", "views.js")
        cls.api = read("js", "api.js")

    def test_both_picture_elements_exist(self):
        self.assertIn('id="lvimg"', self.js)
        self.assertIn('id="lvvideo"', self.js)

    def test_fmp4_endpoint_url_is_built_by_the_api_layer(self):
        self.assertIn("API.liveFmp4Url", self.api)
        self.assertIn("/api/live/view.fmp4", self.api)

    def test_mse_and_managed_mms_are_both_detected(self):
        # iPhones only expose MSE as ManagedMediaSource (iOS 17.1+);
        # desktops have plain MediaSource. The player accepts either.
        self.assertIn("window.ManagedMediaSource || window.MediaSource", self.js)
        self.assertIn('"ManagedMediaSource" in window', self.js)

    def test_ios_disables_remote_playback(self):
        # Without this, ManagedMediaSource never fires sourceopen on
        # iOS and the pane stays black.
        self.assertIn("video.disableRemotePlayback = true", self.js)

    def test_media_source_is_attached_via_src(self):
        # video.src runs the media load algorithm, so the MediaSource
        # attaches and sourceopen fires. A bare <source> child does
        # not load on its own; that was the black-box bug.
        self.assertIn("video.src = objUrl", self.js)
        self.assertNotIn("appendChild(sourceEl)", self.js)

    def test_a_video_codec_string_is_offered(self):
        self.assertIn("video/mp4;codecs=", self.js)

    def test_playback_safety_net_falls_back_to_mjpeg(self):
        # If nothing plays within 10s (an iOS quirk, a codec the
        # SourceBuffer rejects), fall back to the <img> rather than
        # leaving a black box on screen.
        self.assertIn("st.startTimer", self.js)
        self.assertIn("playbackStarted", self.js)
        self.assertIn('fallbackToImg("no playback within 10s")', self.js)

    def test_buffer_is_capped_and_evicted_to_stay_near_live(self):
        # Live latency: cap the append queue (drop the oldest chunk)
        # and evict played data on a timer so the buffer cannot grow.
        self.assertIn("st.queue.length > 40", self.js)
        self.assertIn("st.evictTimer = setInterval", self.js)
        self.assertIn("video.currentTime - 2", self.js)

    def test_mjpeg_fallback_path_intact(self):
        self.assertIn("function startImg()", self.js)
        self.assertIn("API.liveStreamUrl()", self.js)
        self.assertIn("/api/live/view.mjpeg", self.api)


if __name__ == "__main__":
    unittest.main()