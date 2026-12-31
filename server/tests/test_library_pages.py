"""The Timeline and Diary pages hang together with the Library: the
switch, the menu entry that stays lit, and scripts that parse."""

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

    def test_a_moment_follows_the_finger(self):
        views = js("views.js")
        moved = views.split('bar.addEventListener("input"', 1)[1]
        self.assertIn("follow(t)", moved.split("});", 1)[0])

    def test_choosing_clips_offers_the_ai_and_delete_to_admins(self):
        text = js("select.js")
        self.assertIn('concat(admin() ? [["ask", "spark", "Ask AI"], '
                      '["gone", "selbin", "Delete"]]', text)

    def test_scripts_load_before_the_shell_and_parse(self):
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        for name in ("dates.js", "timeline.js", "diary.js", "sendfiles.js",
                     "select.js", "highlights.js"):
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
