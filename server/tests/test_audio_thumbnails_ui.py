"""Contract tests for iOS audio and camera thumbnails in the UI.

Audio on iOS comes from an audio-only fMP4 endpoint fed into an MSE
<audio> element beside the MJPEG picture, wired to the Unmute
control. Camera thumbnails get a manual button on the Live camera
view and on Devices, show as a still over the placeholder tiles,
and are configurable in Settings (auto on/off, time of day, source).
Run from the server folder:

    python3 -m unittest tests.test_audio_thumbnails_ui -v
"""

import os
import shutil
import subprocess
import unittest

from tests import APP_DIR

STATIC = os.path.join(APP_DIR, "static")


def read(*parts):
    with open(os.path.join(STATIC, *parts)) as f:
        return f.read()


VIEWS = read("js", "views.js")
SOUND = read("js", "livesound.js")
APP = read("js", "app.js")
API = read("js", "api.js")
CSS = read("css", "style.css")


class AudioOnIosTests(unittest.TestCase):
    def test_audio_element_in_stage(self):
        self.assertIn('<audio id="lvaudio"', VIEWS)

    def test_add_source_buffer_takes_mime_only(self):
        """addSourceBuffer takes one argument, the MIME string. The
        audio path once passed the kind ('audio') first, so every
        browser rejected the buffer."""
        self.assertIn("c.sb = ms.addSourceBuffer(MIME);", SOUND)
        self.assertIn("'audio/mp4;codecs=\"mp4a.40.2\"'", SOUND)

    def test_play_is_called_in_the_tap_not_after_a_wait(self):
        """iPhones refuse sound that starts later than the tap, so
        play() must run before anything asynchronous."""
        opening = SOUND[SOUND.index("function open()"):]
        self.assertLess(opening.index("el.play()"), opening.index("fetch("))
        self.assertIn("start: function () { close(); tries = 0; open(); }", SOUND)

    def test_managed_media_source_can_open(self):
        self.assertIn("el.disableRemotePlayback = true", SOUND)

    def test_only_played_sound_is_evicted(self):
        """It once removed everything up to the end of the buffer,
        which cut off the sound still to be played."""
        self.assertIn("c.sb.remove(b.start(0), t - 5)", SOUND)

    def test_failures_are_told_to_the_user(self):
        for words in ("needs a tap", "isn't sending any sound",
                      "couldn't start", "iOS 17.1"):
            self.assertIn(words, SOUND)
        self.assertIn('id="lvSound"', VIEWS)
        self.assertIn('e.name === "NotAllowedError"', SOUND)

    def test_sound_module_is_loaded_before_the_player(self):
        with open(os.path.join(STATIC, "index.html")) as f:
            page = f.read()
        self.assertLess(page.index("js/livesound.js"), page.index("js/views.js"))
        self.assertIn("API.liveAudioUrl", VIEWS)
        self.assertIn('"/api/live/audio.fmp4?t="', API)

    def test_unmute_starts_audio_in_mjpeg_mode(self):
        self.assertIn("function startAudio()", VIEWS)
        self.assertIn("function stopAudio()", VIEWS)
        self.assertIn("liveCtx.useVideo", VIEWS)

    def test_audio_starts_with_picture_when_unmuted(self):
        self.assertIn("if (!liveCtx.muted) startAudio();", VIEWS)

    def test_audio_stopped_with_player_teardown(self):
        self.assertIn("liveStopAudio", VIEWS)
        self.assertIn("if (liveStopAudio)", VIEWS)


class ThumbnailUiTests(unittest.TestCase):
    def test_update_thumbnail_button_on_camera_view(self):
        self.assertIn('id="lvThumb"', VIEWS)
        self.assertIn("API.captureCamThumb(cam.camera_id)", VIEWS)


    def test_api_helpers_use_send_not_req(self):
        """The thumbnail helpers must call send(), the only request
        helper api.js defines. They once called req(), which does not
        exist, so every button failed with "Can't find variable: req"."""
        self.assertNotIn("req(", API)
        self.assertIn('send("POST", "/api/cameras/thumbnails/run-all"', API)
        self.assertIn('send("POST", "/api/cameras/thumbnails/"', API)
        self.assertIn('send("PUT", "/api/cameras/thumbnails/settings"', API)


class JsSyntaxTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node not available")
    def test_views_app_api_parse(self):
        for name in ("views.js", "app.js", "api.js", "livesound.js"):
            path = os.path.join(STATIC, "js", name)
            result = subprocess.run(["node", "--check", path],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
