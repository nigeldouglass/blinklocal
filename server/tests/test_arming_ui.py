"""The arming and Home Assistant screens, run in node like test_ui_design."""

import shutil
import unittest

from tests.test_ui_design import read, run_js

FILES = ("views.js", "settings.js", "arming.js", "homeassistant.js")


def js(expression):
    return run_js(expression, *FILES)


@unittest.skipUnless(shutil.which("node"), "node not available")
class ArmingScreenTests(unittest.TestCase):
    def test_times_and_days_in_words(self):
        self.assertEqual(js("['00:05','12:00','22:30'].map(Arming.clock)"),
                         ["12:05 AM", "12:00 PM", "10:30 PM"])
        self.assertEqual(js("[[0,1,2,3,4,5,6],[0,1,2,3,4],[5,6],[2],[0,2]].map(Arming.days)"),
                         ["Every day", "Weekdays", "Weekends", "Wednesdays", "Mon, Wed"])

    def system(self, admin="true", **state):
        import json
        return js("Arming.systemCard(%s, null, %s, false)" % (json.dumps(
            {"id": "7", "name": "Home", "waiting": False, "want": None,
             "error": None, "changed": None, **state}), admin))

    def test_system_states(self):
        self.assertIn("Armed: cameras record movement", self.system(armed=True))
        self.assertIn("Disarmed", self.system(armed=False))
        self.assertIn("not known", self.system(armed=None))
        waiting = self.system(armed=True, waiting=True, want=False)
        self.assertIn("Armed: cameras record movement", waiting)
        self.assertIn("Waiting for Blink to disarm it", waiting)
        self.assertIn(" disabled", waiting)
        self.assertIn("&lt;b&gt;", self.system(armed=True, error="<b>"))

    def test_only_an_admin_gets_controls(self):
        self.assertNotIn("<button", self.system("false", armed=True))
        cam = "Arming.cameraRow({camera_id: '1', name: '<i>', armed: true}, %s)"
        self.assertNotIn("<button", js(cam % "false"))
        self.assertIn('role="switch"', js(cam % "true"))
        self.assertNotIn("<i>", js(cam % "true"))

    def test_disarming_asks_first(self):
        source = read("js", "arming.js")
        self.assertRegex(source, r'!arm && !await UI\.confirm')
        self.assertRegex(source, r'!on && !await UI\.confirm')

    def test_example_uses_the_event_the_server_sends(self):
        text = js("HomeAssistant.EXAMPLE")
        for word in ("event_type: blink_clip", "data.recent", "data.summary", "data.camera"):
            self.assertIn(word, text)


if __name__ == "__main__":
    unittest.main()
