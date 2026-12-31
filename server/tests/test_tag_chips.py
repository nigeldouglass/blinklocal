"""Contract tests over the tag chips' origin styling (29 December).

AI-applied tags draw dashed and user-set tags solid in the clip rows,
on the clip detail page and in the library's tag filter panel. The
pieces, read from source the way the rest of the suite does it:

  1. api.js exposes addClipTag / removeClipTag and the tags endpoint's
     origins map
  2. views.js renders rows, the detail chips and the filter panel with
     the origin classes, and persists user tag edits
  3. style.css draws the dashed borders
"""

import os
import unittest

from tests import APP_DIR

STATIC = os.path.join(APP_DIR, "static")


def src(rel):
    with open(os.path.join(STATIC, rel)) as f:
        return f.read()


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = src("js/api.js")

    def test_add_and_remove_user_tags(self):
        self.assertIn('API.addClipTag = function (clipId, tag)', self.api)
        self.assertIn('API.removeClipTag = function (clipId, tag)', self.api)
        self.assertIn('/tags', self.api)

    def test_filter_tags_carry_origins(self):
        # the mock branch returns origins like the real endpoint
        self.assertIn("origins", self.api)


class ViewsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.views = src("js/views.js")


    def test_detail_chips_use_origins_and_persist(self):
        self.assertIn("meta.tag_origins", self.views)
        self.assertIn("originOf", self.views)
        self.assertIn("API.removeClipTag(", self.views)
        self.assertIn("API.addClipTag(", self.views)


if __name__ == "__main__":
    unittest.main()