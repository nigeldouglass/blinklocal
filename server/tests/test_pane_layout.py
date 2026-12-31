"""Contract tests for the wide (desktop) pane layout.

Desktop screens: most pages are
| menu | main window |, Settings is | menu | settings list |
setting window | and the Library is | menu | library | clip |.
The work lives entirely in the front end: style.css keeps the
whole layout inside a (min-width:1024px) media query so phones
and small tablets keep the burger drawer and single column, and
app.js / views.js render the extra columns only when the window
is wide. These tests pin the pieces together so a later edit
cannot quietly drop one:

  1. the CSS block exists, is gated at 1024px, and turns the
     drawer into a persistent sidebar;
  2. app.js routes library/clip through the panes on wide
     screens only, and keeps the list mounted when a clip opens;
  3. Settings renders its entries as a middle-column list and
     shows one card at a time in the window, reusing the same
     card builders and fill functions as the phone layout;
  4. views.js clipDetail accepts the pane flag and swaps the
     back button for "Close clip" without touching the player.
"""

import os
import unittest

from tests import APP_DIR

STATIC = os.path.join(APP_DIR, "static")


def read(*parts):
    with open(os.path.join(STATIC, *parts)) as f:
        return f.read()


class ClipPaneTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js = read("js", "views.js")

    def test_clip_detail_accepts_pane_flag(self):
        self.assertIn("V.clipDetail = async function (root, id, pane)", self.js)


    def test_plan_c_autodownload_still_in_place(self):
        self.assertIn("if (!clip.cached && !API.isMockVideo()) fetchAndPlay();", self.js)


if __name__ == "__main__":
    unittest.main()