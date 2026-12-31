"""Router smoke tests over the whole /api/clips surface. Skipped when
fastapi or httpx is not installed."""

import datetime
import json
import os
import tempfile
import unittest
from unittest import mock

from app.clips import index, settings
from app.clips.store import ClipStore
from tests.clips.test_clips import FakeItem

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False


@unittest.skipUnless(HAS_FASTAPI, "fastapi not installed")
class RouterTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.clips_dir = os.path.join(self._tmp.name, "clips")
        self.index_file = os.path.join(self._tmp.name, "clips_index.json")

        from app.clips.router import create_router

        self.store = ClipStore(self.clips_dir, self.index_file)
        # FakeItem defaults to the current time, so the day=today /
        # day=older filters are date-independent.
        item = FakeItem(11, "Driveway")
        index.register_items([item])
        self.store.merge_manifest([index.record_from_item(item)])

        app = FastAPI()
        app.state.clip_store = self.store
        app.state.blink = None
        app.include_router(create_router())
        from app.account import auth
        app.dependency_overrides[auth.require_admin] = lambda: {}
        self.client = TestClient(app)

    def tearDown(self):
        self._tmp.cleanup()

    def test_list(self):
        r = self.client.get("/api/clips")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["total"], 1)

    def test_list_filters(self):
        self.assertEqual(
            self.client.get("/api/clips?camera=Driveway&day=today"
                            ).json()["total"], 1)
        self.assertEqual(
            self.client.get("/api/clips?camera=Driveway&day=older"
                            ).json()["total"], 0)

    def test_queue_is_not_an_id(self):
        # /queue must not be swallowed by /{clip_id}
        r = self.client.get("/api/clips/queue")
        self.assertEqual(r.status_code, 200)
        self.assertIn("counts", r.json())

    def test_detail_and_missing(self):
        self.assertEqual(self.client.get("/api/clips/11").status_code, 200)
        self.assertEqual(self.client.get("/api/clips/999").status_code, 404)

    def test_thumbnail_404_until_cached(self):
        self.assertEqual(
            self.client.get("/api/clips/11/thumbnail").status_code, 404)

    def test_download_enqueues(self):
        r = self.client.post("/api/clips/11/download")
        self.assertEqual(r.status_code, 202)
        self.assertEqual(r.json()["state"], "queued")

    def test_thumbnails_regenerate_endpoint(self):
        # The Settings "Regenerate all" button hits this; it reports how
        # many cached clips are being re-grabbed and how many are not
        # cached yet (those need a download first).
        for cid in (11, 12):
            if cid != 11:
                self.store.merge_manifest(
                    [index.record_from_item(FakeItem(cid))])
            path = self.store.clip_path(cid)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(b"fake-mp4")
            self.store.update(cid, cached=True)
        self.store.merge_manifest([index.record_from_item(FakeItem(13))])
        r = self.client.post("/api/clips/thumbnails/regenerate")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["queued"], 2)
        self.assertEqual(body["uncached"], 1)

    def test_download_queue_is_idempotent(self):
        # Plan C: Play on an uncached clip queues the download and the
        # page polls; a repeated press (or the Download button after
        # Play) must never double-queue or error.
        r1 = self.client.post("/api/clips/11/download")
        r2 = self.client.post("/api/clips/11/download")
        self.assertEqual((r1.status_code, r2.status_code), (202, 202))
        self.assertEqual(r2.json()["state"], "queued")
        counts = self.client.get("/api/clips/queue").json()["counts"]
        self.assertEqual(counts.get("queued"), 1)
        # Once the worker reports it done and cached, the same POST is
        # a plain 200 "already here", not a re-queue.
        self.store.update(11, state="done", cached=True)
        r3 = self.client.post("/api/clips/11/download")
        self.assertEqual(r3.status_code, 200)

    def test_detail_flips_cached_and_video_serves_file(self):
        # The polling swap contract: detail reports cached:false until
        # the file is on disk, then cached:true and /video serves it.
        d = self.client.get("/api/clips/11").json()
        self.assertFalse(d["cached"])
        self.assertEqual(
            self.client.get("/api/clips/11/video").status_code, 404)
        path = os.path.join(self.clips_dir, "11.mp4")
        with open(path, "wb") as f:
            f.write(b"\x00\x00\x00\x14ftypisom")
        self.store.update(11, state="done", cached=True)
        d = self.client.get("/api/clips/11").json()
        self.assertTrue(d["cached"])
        r = self.client.get("/api/clips/11/video")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["content-type"], "video/mp4")

    def test_refresh_needs_blink(self):
        r = self.client.post("/api/clips/refresh")
        self.assertEqual(r.status_code, 409)

    def test_sync_needs_blink_and_leaves_a_live_view_alone(self):
        self.assertEqual(self.client.post("/api/clips/sync").status_code, 409)
        self.client.app.state.liveview = mock.Mock(has_session=lambda: True)
        got = self.client.post("/api/clips/sync")
        self.assertEqual(got.status_code, 409)
        self.assertIn("watched live", got.json()["error"])

    def test_tags_endpoint(self):
        # /tags must not be swallowed by /{clip_id}
        with tempfile.TemporaryDirectory() as meta:
            with open(os.path.join(meta, "7.json"), "w") as f:
                json.dump({"tags": ["person", "vehicle"]}, f)
            with open(os.path.join(meta, "8.json"), "w") as f:
                json.dump({"tags": ["person"],
                           "tag_origins": {"person": "user"}}, f)
            with mock.patch.object(settings, "AI_METADATA_DIR", meta):
                r = self.client.get("/api/clips/tags")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["tags"], ["person", "vehicle"])
        # origins lets the filter draw AI tags dashed (29 December)
        self.assertEqual(r.json()["origins"],
                         {"person": "ai", "vehicle": "ai"})

    def test_cached_filter(self):
        self.assertEqual(
            self.client.get("/api/clips?cached=1").json()["total"], 0)
        os.makedirs(self.clips_dir, exist_ok=True)
        with open(os.path.join(self.clips_dir, "11.mp4"), "wb") as f:
            f.write(b"\x00\x00\x00\x14ftypisom")
        self.store.update(11, state="done", cached=True)
        self.assertEqual(
            self.client.get("/api/clips?cached=1").json()["total"], 1)
        # cached=0 (or absent) keeps every clip
        self.assertEqual(
            self.client.get("/api/clips?cached=0").json()["total"], 1)

    def test_tag_filter(self):
        with tempfile.TemporaryDirectory() as meta:
            with open(os.path.join(meta, "11.json"), "w") as f:
                json.dump({"tags": ["person", "vehicle"]}, f)
            with mock.patch.object(settings, "AI_METADATA_DIR", meta):
                r = self.client.get("/api/clips", params={"tags": "person"})
                self.assertEqual(r.json()["total"], 1)
                self.assertEqual(r.json()["clips"][0]["tags"],
                                 ["person", "vehicle"])
                r = self.client.get("/api/clips", params={"tags": "dog"})
                self.assertEqual(r.json()["total"], 0)

    def test_camera_filter_matches_trimmed_names(self):
        # An account name with a trailing space is indexed trimmed, so
        # the browser's trimmed filter value matches.
        item = FakeItem(12, "Upper nest box ")
        rec = index.record_from_item(item)
        self.assertEqual(rec["camera"], "Upper nest box")
        self.store.merge_manifest([rec])
        r = self.client.get("/api/clips",
                            params={"camera": "Upper nest box"})
        self.assertEqual(r.json()["total"], 1)
        # An old index entry that kept the stray space still matches.
        self.store.update(12, camera="Upper nest box ")
        r = self.client.get("/api/clips",
                            params={"camera": "Upper nest box"})
        self.assertEqual(r.json()["total"], 1)


if __name__ == "__main__":
    unittest.main()