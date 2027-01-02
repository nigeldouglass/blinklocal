"""The Timeline and Diary pages hang together with the Library: the
switch, the menu entry that stays lit, and scripts that parse."""

import json
import shutil
import subprocess
import unittest
from pathlib import Path

from tests import APP_DIR

STATIC = APP_DIR / "static"


def js(name):
    return (STATIC / "js" / name).read_text(encoding="utf-8")


class LibraryPagesTests(unittest.TestCase):
    def test_every_page_has_the_switch(self):
        self.assertIn('V.librarySwitch("library")', js("views.js"))
        self.assertIn('V.librarySwitch("diary")', js("diary.js"))
        self.assertIn('V.librarySwitch("highlights")', js("highlights.js"))

    def test_library_stays_lit_in_the_menu(self):
        app = js("app.js")
        self.assertIn('timeline: "library", diary: "library"', app)
        self.assertIn('case "timeline":', app)
        self.assertIn('case "diary":', app)
        self.assertIn('case "highlights":', app)

    def test_the_timeline_is_part_of_the_clips_page(self):
        views, strip = js("views.js"), js("timeline.js")
        self.assertIn("V.timeStrip($(\"#strip\")", views)
        self.assertNotIn('"timeline", "Timeline"', views)
        # The same clips and the same dates as the list below it.
        self.assertIn("strip.draw(found,", views)
        self.assertIn("pointermove", strip)
        # An old link opens the Library on that day.
        self.assertIn("V.showDay(loc.arg)", js("app.js"))

    def test_the_hours_run_down_the_side_of_the_list(self):
        self.assertIn('<div class="hour">', js("views.js"))

    def test_a_group_shows_its_first_clip(self):
        """Rows run newest first, so the first clip is the last one."""
        self.assertIn("clipThumb(Object.assign({}, row[row.length - 1]",
                      js("views.js"))

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_a_clip_gone_from_the_drive_is_crossed_out(self):
        """Amber until somebody decides, then plain. Never for a live one."""
        views = js("views.js")
        source = ("function isLive(c)" +
                  views.split("function isLive(c)", 1)[1].split("\n", 1)[0] +
                  "\nfunction isGone(c)" +
                  views.split("function isGone(c)", 1)[1]
                       .split("function nothingWord", 1)[0])
        run = subprocess.run(["node", "-e", source + """
          function icon(n) { return "<" + n + ">"; }
          var on = {in_manifest: true, cached: true};
          var gone = {in_manifest: false, cached: true};
          var kept = {in_manifest: false, cached: true, keep_copy: {by: "A"}};
          var live = {in_manifest: false, cached: true, source: "live"};
          console.log(JSON.stringify([[on], [gone], [kept], [live], [on, gone]]
            .map(function (row) {
              var m = sourceMark(row[0], row);
              return [/<(usb|usboff|record)>/.exec(m)[1], / undecided"/.test(m)];
            })));"""], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(run.stdout),
                         [["usb", False], ["usboff", True], ["usboff", False],
                          ["record", False], ["usboff", True]])

    def test_clips_gone_from_the_drive_have_their_own_filter(self):
        self.assertIn('label: "Not on USB", test: isGone', js("views.js"))

    def test_a_moment_follows_the_finger(self):
        views = js("views.js")
        moved = views.split('bar.addEventListener("input"', 1)[1]
        self.assertIn("follow(t)", moved.split("});", 1)[0])

    def test_choosing_clips_offers_the_ai_and_delete_to_admins(self):
        text = js("select.js")
        self.assertIn('concat(admin() && ai ? [["ask", "spark", "Ask AI"]] : [], '
                      'admin() ? [["gone", "selbin", "Delete"]] : [])', text)

    def test_the_timeline_reaches_back_and_works_from_the_keyboard(self):
        strip = js("timeline.js")
        for part in ('data-move="', "stripscroll", "ArrowLeft:", "Home:"):
            self.assertIn(part, strip)

    def test_the_timeline_starts_at_today_unless_a_clip_was_open(self):
        self.assertIn('if (from === null || (loc.route !== "library" && '
                      'loc.route !== "clip")) V.timelineToday();', js("app.js"))
        self.assertIn("else if (!o.place.at) lineToday();", js("timeline.js"))
        # A closed page measures 0 and would note the oldest days.
        self.assertEqual(js("timeline.js").count("!el.isConnected"), 2)

    def test_the_bar_under_the_timeline_can_be_dragged(self):
        self.assertIn('bindBar($(".stripall span"))', js("timeline.js"))
        # Dragging it on a phone must not pull the page down to sync.
        self.assertIn(".stripall", js("sync.js"))

    def test_every_recorded_video_has_the_speed_button(self):
        for name, players in (("views.js", 2), ("highlights.js", 1)):
            self.assertEqual(js(name).count("Speed.html()"), players)
            self.assertEqual(js(name).count("Speed.bind(root, video)"), players)
        # Without this a Moment would slow down again at its second clip.
        self.assertIn("video.defaultPlaybackRate", js("speed.js"))
        # Opening a page again starts at 1.0x: no speed is remembered.
        self.assertIn("      set(1);\n    }", js("speed.js"))
        self.assertNotIn("chosen", js("speed.js"))

    def test_the_timeline_zooms_without_pinching_too(self):
        strip = js("timeline.js")
        for part in ("touchmove", '"wheel"', '"gesturechange"', '"Zoom in"',
                     '"Zoom out"', "/^[-+=_]$/"):
            self.assertIn(part, strip)

    def test_syncing_is_on_home_and_the_library(self):
        self.assertIn("Sync.button()", js("app.js"))
        self.assertIn("Sync.button(true)", js("views.js"))
        sync = js("sync.js")
        self.assertIn("API.syncClips()", sync)
        # A browser tab keeps pulling down for itself.
        self.assertIn("window.HomeScreen.open()", sync)

    def test_ask_ai_waits_for_an_ai(self):
        self.assertIn("V.aiReady()", js("select.js") + js("views.js"))

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_the_next_step_of_signing_in_to_blink(self):
        cases = [
            ({"state": "logged_in"}, ""),
            ({"state": "needs_otp", "pending_otp": True}, "code"),
            ({"state": "needs_otp", "pending_otp": False}, "again"),
            ({"state": "logged_out", "details_needed": True}, "details"),
            ({"state": "error", "credentials_rejected": True}, "details"),
            ({"state": "error"}, "again"),
        ]
        script = ("global.window = {Views: {}};"
                  + js("blinksignin.js")
                  + ";console.log(JSON.stringify(%s.map(window.BlinkSignIn.step)))"
                  % json.dumps([c[0] for c in cases]))
        ran = subprocess.run(["node", "-e", script], capture_output=True,
                             text=True, timeout=30)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertEqual(json.loads(ran.stdout), [c[1] for c in cases])

    def test_scripts_load_before_the_shell_and_parse(self):
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        for name in ("dates.js", "timeline.js", "diary.js", "sendfiles.js",
                     "select.js", "highlights.js", "sync.js",
                     "blinksignin.js"):
            self.assertLess(page.index("js/" + name), page.index("js/app.js"))
            if shutil.which("node"):
                done = subprocess.run(["node", "--check", str(STATIC / "js" / name)],
                                      capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)

    def test_diary_says_how_it_counts(self):
        text = js("diary.js")
        self.assertIn("How visits are counted", text)
        self.assertIn("d.gap_minutes", text)
        self.assertIn("How far to trust it", text)


if __name__ == "__main__":
    unittest.main()
