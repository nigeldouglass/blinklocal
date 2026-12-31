"""Several clips at once: tags and the zip."""

import io
import os
import tempfile
import unittest
import zipfile
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.account import auth
from app.ai import service as ai, store as ai_store
from app.clips import picks
from app.clips.store import ClipStore


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.object(ai_store, "AI_DIR", self.tmp.name + "/ai")
        patch.start()
        self.addCleanup(patch.stop)
        self.store = ClipStore(self.tmp.name + "/clips",
                               self.tmp.name + "/index.json")
        app = FastAPI()
        app.state.clip_store = self.store
        app.include_router(picks.create_router())
        self.user = {"id": "u1", "role": "user"}
        app.dependency_overrides[auth.require_user] = lambda: self.user
        self.client = TestClient(app)

    def clip(self, clip_id, body=b"video", camera="Porch",
             when="2026-12-30T18:05:00+00:00"):
        self.store.register_recording(clip_id, camera, when, len(body or b""))
        if body is None:
            self.store.update(clip_id, cached=False)
        else:
            with open(self.store.clip_path(clip_id), "wb") as f:
                f.write(body)


class Tags(Base):
    def send(self, action, ids, tag="fox", status=200):
        r = self.client.post("/api/picks/tags",
                             json={"ids": ids, "tag": tag, "action": action})
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def test_adds_and_says_what_was_left(self):
        self.clip("1")
        self.clip("2")
        ai.add_clip_tag("2", "fox")
        out = self.send("add", ["1", "2", "9", "../../etc/passwd"], " Fox ")
        self.assertEqual([c["id"] for c in out["changed"]], ["1"])
        self.assertEqual(out["changed"][0]["tag_origins"], {"fox": "user"})
        self.assertEqual(out["same"], 1)
        self.assertEqual([x["reason"] for x in out["left"]], [picks.GONE] * 2)

    def test_takes_off_only_tags_a_person_added(self):
        for i in "123":
            self.clip(i)
        ai.add_clip_tag("1", "fox")
        ai._save_record({"clip_id": "2", "id": "2", "tags": ["fox"],
                         "suggestions": [], "tag_origins": {"fox": "ai"}})
        out = self.send("remove", ["1", "2", "3"])
        self.assertEqual([c["id"] for c in out["changed"]], ["1"])
        self.assertEqual(len(out["left"]), 2)
        self.assertEqual(ai.get_record("2")["tags"], ["fox"])
        self.assertEqual(ai.get_record("1")["tags"], [])

    def test_limits(self):
        self.send("add", [], status=422)
        self.send("add", ["1"] * (picks.MAX_TAGGED + 1), status=422)
        self.send("add", ["1"], "x" * 41, status=422)
        self.send("add", ["1"], "  ", status=400)
        self.send("delete", ["1"], status=422)


class Zip(Base):
    def ask(self, ids, status=200):
        r = self.client.post("/api/picks/zip", json={"ids": ids})
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def test_a_whole_zip_with_names_that_differ(self):
        big = os.urandom(700_000)
        self.clip("1", big)
        self.clip("2", b"two")
        self.clip("3", b"three", camera="Bird box")
        self.clip("4", None)
        got = self.ask(["1", "2", "3", "4", "5"])
        self.assertEqual(got["count"], 3)
        self.assertEqual([x["reason"] for x in got["left"]],
                         [picks.NOT_HERE, picks.GONE])
        r = self.client.get(got["url"])
        self.assertEqual(r.status_code, 200)
        self.assertEqual(int(r.headers["content-length"]), len(r.content))
        self.assertEqual(got["size"], len(r.content))
        self.assertIn("attachment", r.headers["content-disposition"])
        z = zipfile.ZipFile(io.BytesIO(r.content))
        self.assertIsNone(z.testzip())
        self.assertEqual(z.namelist(), ["Porch_2026-12-30T18_05_00.mp4",
                                        "Porch_2026-12-30T18_05_00_2.mp4",
                                        "Birdbox_2026-12-30T18_05_00.mp4"])
        self.assertTrue(all(i.compress_type == zipfile.ZIP_STORED
                            for i in z.infolist()))
        self.assertEqual(z.read(z.namelist()[0]), big)
        self.assertEqual(z.infolist()[0].date_time, (2026, 12, 30, 18, 5, 0))

    def test_only_the_person_who_asked_can_fetch_it(self):
        self.clip("1")
        url = self.ask(["1"])["url"]
        self.user = {"id": "u2", "role": "admin"}
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_nothing_here_too_much_and_too_many(self):
        self.clip("1", None)
        self.assertIn("None of these", self.ask(["1"], 409)["detail"])
        self.clip("2")
        with mock.patch.object(picks, "MAX_BYTES", 10):
            self.assertIn("Choose fewer", self.ask(["2"], 413)["detail"])
        self.ask([str(i) for i in range(picks.MAX_CLIPS + 1)], 422)

    def test_addresses_expire(self):
        t = picks.Tickets()
        with mock.patch.object(picks, "KEEP_SECONDS", 0):
            token = t.add(["1"], "u1")
        self.assertIsNone(t.get(token, "u1"))
        for _ in range(picks.MAX_TICKETS + 5):
            t.add(["1"], "u1")
        self.assertEqual(len(t._all), picks.MAX_TICKETS)


if __name__ == "__main__":
    unittest.main()
