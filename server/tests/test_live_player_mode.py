"""Contract tests for the live player choice (iOS MJPEG-first).

The 30 December iPhone retest: the fMP4/MSE player stalled on a black
pane in Safari even after the ManagedMediaSource attach fix, so iOS
Safari now takes the MJPEG <img> feed at once and sound is left out
there. Desktop browsers keep fMP4 with audio. These tests pin the
user-agent decision and the debug readout a person reads off a
screenshot, and (when node is available) run the decision functions
against real user-agent strings rather than just grepping the source.
Run from the server folder:

    python3 -m unittest tests.test_live_player_mode -v
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest

from tests import APP_DIR

STATIC = os.path.join(APP_DIR, "static")


def read(*parts):
    with open(os.path.join(STATIC, *parts)) as f:
        return f.read()


# Real-world user agents, one per platform we care about.
IPHONE_SAFARI = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_7 like Mac OS X) "
                 "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 "
                 "Mobile/15E148 Safari/604.1")
IPAD_SAFARI = ("Mozilla/5.0 (iPad; CPU OS 17_7 like Mac OS X) "
               "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 "
               "Mobile/15E148 Safari/604.1")
IPHONE_CHROME = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_7 like Mac OS X) "
                 "AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/126.0 "
                 "Mobile/15E148 Safari/604.1")
DESKTOP_CHROME = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/126.0.0.0 Safari/537.36")
DESKTOP_SAFARI = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) "
                  "AppleWebKit/605.1.15 (KHTML, like Gecko) "
                  "Version/17.5 Safari/605.1.15")
ANDROID_CHROME = ("Mozilla/5.0 (Linux; Android 14; Pixel 8 Pro) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/126.0.0.0 Mobile Safari/537.36")


class LivePlayerModeSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js = read("js", "views.js")

    def test_decision_helpers_exist(self):
        self.assertIn("function liveIsIOS(ua)", self.js)
        self.assertIn("function liveIsSafari(ua)", self.js)
        self.assertIn("function livePlayerMode(ua, mseSupported)", self.js)

    def test_ios_safari_forces_mjpeg(self):
        self.assertIn('if (liveIsIOS(ua) && liveIsSafari(ua)) return "mjpeg";',
                      self.js)

    def test_in_app_ios_browsers_are_not_safari(self):
        # Chrome/Firefox on iOS are WebKit too, but they do not carry
        # the plain Safari token the way Safari does.
        self.assertIn("CriOS|FxiOS|EdgiOS|OPiOS|Chrome|Android", self.js)

    def test_player_uses_the_decision_from_the_user_agent(self):
        self.assertIn(
            "var mode = livePlayerMode(navigator.userAgent, liveMseSupported());",
            self.js)
        self.assertIn('useVideo: mode === "fmp4", mode: mode', self.js)


    def test_fmp4_read_loop_continues_reading(self):
        # The reader must loop or only the first fragment is ever
        # appended and the video never plays.
        self.assertIn("              pump();\n              read();", self.js)


@unittest.skipUnless(shutil.which("node"), "node not available")
class LivePlayerModeRunTests(unittest.TestCase):
    """Run the actual decision functions against real user agents."""

    def run_cases(self):
        js = read("js", "views.js")
        start = js.index("function liveIsIOS(ua)")
        end = js.index("V.livePlayerMode = livePlayerMode;") + len(
            "V.livePlayerMode = livePlayerMode;")
        # The helpers use no DOM; stub V so the assignments land.
        body = "var V = {};\n" + js[start:end] + "\n"
        cases = [
            (IPHONE_SAFARI, True), (IPAD_SAFARI, True),
            (IPHONE_CHROME, True), (DESKTOP_CHROME, True),
            (DESKTOP_SAFARI, True), (ANDROID_CHROME, True),
            (IPHONE_SAFARI, False), (DESKTOP_CHROME, False),
            ("", True),
        ]
        body += "var cases = %s;\n" % json.dumps(cases)
        body += ("var out = cases.map(function (c) { return [\n"
                 "  livePlayerMode(c[0], c[1]), liveIsIOS(c[0]),\n"
                 "  liveIsSafari(c[0])]; });\n"
                 "console.log(JSON.stringify(out));")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as fh:
            fh.write(body)
            path = fh.name
        try:
            proc = subprocess.run(["node", path], capture_output=True,
                                  text=True, timeout=30)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_modes_for_real_user_agents(self):
        expected = [
            ("mjpeg", True, True),    # iPhone Safari, MSE or not
            ("mjpeg", True, True),    # iPad Safari
            ("fmp4", True, False),    # Chrome on iOS: not Safari
            ("fmp4", False, False),   # desktop Chrome
            ("fmp4", False, True),    # desktop Safari
            ("fmp4", False, False),   # Android Chrome
            ("mjpeg", True, True),    # iPhone Safari, no MSE
            ("mjpeg", False, False),  # desktop, no MSE
            ("fmp4", False, False),   # unknown UA, MSE present
        ]
        self.assertEqual(self.run_cases(), [list(e) for e in expected])

    def test_ios_safari_is_mjpeg_even_when_mse_reports_supported(self):
        # The whole point: ManagedMediaSource presence must not pull
        # iOS Safari back onto the stalling fMP4 path.
        self.assertEqual(self.run_cases()[0][0], "mjpeg")


if __name__ == "__main__":
    unittest.main()
