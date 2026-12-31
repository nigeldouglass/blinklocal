"""The start and end dates of the Library's Day filter (dates.js),
run in node with a local time zone that is not UTC."""

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

from tests import APP_DIR

JS = APP_DIR / "static" / "js"


@unittest.skipUnless(shutil.which("node"), "node not installed")
class DateRangeTests(unittest.TestCase):
    def run_js(self, expression):
        code = ("global.window = {};" + (JS / "dates.js").read_text(encoding="utf-8")
                + ";var D = window.DateRange;console.log(JSON.stringify(" + expression + "))")
        out = subprocess.run(["node", "-e", code], capture_output=True, text=True,
                             env=dict(os.environ, TZ="Europe/London"))
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def resolve(self, start, end):
        return self.run_js('D.resolve("%s", "%s", "2026-11-29", "2026-12-31")' % (start, end))

    def test_both_days_are_included(self):
        self.assertEqual(self.run_js(
            'D.parse("2026-12-03") && ["2026-12-02","2026-12-03","2026-12-05","2026-12-06",""].map('
            'function (k) { return D.has({from: "2026-12-03", to: "2026-12-05"}, k); })'),
            [False, True, True, False, False])

    def test_one_date_leaves_the_other_end_open(self):
        self.assertEqual(self.resolve("2026-12-03", ""),
                         {"from": "2026-12-03", "to": "", "swapped": False})
        self.assertEqual(self.resolve("", "2026-12-03"),
                         {"from": "", "to": "2026-12-03", "swapped": False})
        self.assertIsNone(self.resolve("", ""))

    def test_start_after_end_is_read_the_other_way_round(self):
        self.assertEqual(self.resolve("2026-12-20", "2026-12-10"),
                         {"from": "2026-12-10", "to": "2026-12-20", "swapped": True})

    def test_limits_and_impossible_dates(self):
        self.assertEqual(self.resolve("2020-01-01", "2027-05-01"),
                         {"from": "2026-11-29", "to": "2026-12-31", "swapped": False})
        self.assertIsNone(self.resolve("2026-02-31", "tomorrow"))

    def test_days_are_local(self):
        """11:30 PM UTC in July is the next day in London."""
        self.assertEqual(self.run_js('D.key("2026-07-01T23:30:00+00:00")'), "2026-07-02")
        self.assertEqual(self.run_js('D.add("2026-10-24", 1) + D.add("2026-10-25", 1)'),
                         "2026-10-252026-10-26")

    def test_labels(self):
        self.assertEqual(self.run_js(
            '[["2026-12-03","2026-12-05"],["2026-12-03","2026-12-03"],["2026-12-03",""],["","2026-12-05"]].map('
            'function (x) { return D.label({from: x[0], to: x[1]}); })'),
            ["3 Dec 26 to 5 Dec 26", "3 Dec 26", "From 3 Dec 26", "Up to 5 Dec 26"])


class LibraryWiringTests(unittest.TestCase):
    def test_day_filter_offers_custom_dates_and_remembers_them(self):
        js = (JS / "views.js").read_text(encoding="utf-8")
        self.assertIn('<option value="custom">Custom dates</option>', js)
        self.assertIn("DateRange.clean(f.from)", js)
        page = (JS.parent / "index.html").read_text(encoding="utf-8")
        self.assertLess(page.index("js/dates.js"), page.index("js/views.js"))


if __name__ == "__main__":
    unittest.main()
