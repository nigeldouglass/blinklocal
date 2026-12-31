"""Tag origins in the clips listing and tag filter (29 December).

Run from the server folder:

    python3 -m unittest tests.clips.test_tag_origins -v

The AI metadata folder is a temporary directory; the clip index is a
fake store. Nothing here touches Blink or the network. The UI draws
"ai"-origin tags dashed and "user"-origin tags solid, in the clip
rows, on the detail page and in the tag filter panel.
"""

import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from app.clips import services


class FakeStore:
    def __init__(self, records):
        self.records = records

    def all_clips(self):
        return [dict(r) for r in self.records]


class TagOriginsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="clips-origins-test-")
        patch = mock.patch("app.clips.settings.AI_METADATA_DIR", self.tmp)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _record(self, clip_id, rec):
        with open(os.path.join(self.tmp, clip_id + ".json"), "w") as f:
            json.dump(rec, f)

    def test_with_tags_adds_origins_and_merges_tags(self):
        self._record("c1", {"clip_id": "c1",
                            "tags": ["person", "hedgehog"],
                            "tag_origins": {"person": "ai",
                                            "hedgehog": "user"}})
        rec = {"id": "c1", "tags": ["person"], "timestamp": None}
        out = services._with_tags(rec)
        self.assertEqual(sorted(out["tags"]), ["hedgehog", "person"])
        self.assertEqual(out["tag_origins"],
                         {"person": "ai", "hedgehog": "user"})

    def test_legacy_record_without_origins_counts_as_ai(self):
        self._record("c2", {"clip_id": "c2", "tags": ["vehicle"]})
        out = services._with_tags({"id": "c2", "tags": [],
                                   "timestamp": None})
        self.assertEqual(out["tag_origins"], {"vehicle": "ai"})

    def test_unrecorded_clip_has_empty_origins(self):
        out = services._with_tags({"id": "c3", "tags": ["index-tag"],
                                   "timestamp": None})
        self.assertEqual(out["tag_origins"], {})

    def test_metadata_dot_json_in_the_folder_is_ignored(self):
        with open(os.path.join(self.tmp, "metadata.json"), "w") as f:
            json.dump({"clip_id": "x", "tags": ["noise"]}, f)
        self.assertEqual(services._ai_tag_origins(), {})

    def test_all_tag_origins_ai_wins_over_index(self):
        self._record("c4", {"clip_id": "c4", "tags": ["person", "mole"],
                            "tag_origins": {"person": "ai", "mole": "user"}})
        store = FakeStore([{"id": "c4", "tags": ["person"]},
                           {"id": "c5", "tags": ["index-only"]}])
        origins = services.all_tag_origins(store)
        self.assertEqual(origins["person"], "ai")     # AI copy wins
        self.assertEqual(origins["mole"], "user")
        self.assertEqual(origins["index-only"], "user")

    def test_all_tags_still_offers_every_origin(self):
        self._record("c6", {"clip_id": "c6", "tags": ["hedgehog"],
                            "tag_origins": {"hedgehog": "user"}})
        store = FakeStore([{"id": "c6", "tags": ["person"]}])
        self.assertEqual(services.all_tags(store), ["hedgehog", "person"])


if __name__ == "__main__":
    unittest.main()