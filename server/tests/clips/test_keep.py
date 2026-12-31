"""Favourites, and deleting copies of clips that have gone from the drive."""

import os
import tempfile
import threading
import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.account import auth
from app.ai import backfill, service as ai
from app.recording import cache
from app.clips import keep, sharejob
from app.clips.router import create_router
from app.clips.store import ClipStore

ADMIN = {"id": "u1", "name": "Alex", "email": "alex@example.test", "role": "admin"}
USER = {"id": "u2", "name": "", "email": "sam@example.test", "role": "user"}


def listed(*ids):
    return [{"id": i, "camera": "Garden", "size": 10,
             "timestamp": f"2026-12-30T10:{int(i) % 60:02d}:{int(i) // 60:02d}+00:00"} for i in ids]


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.store = self.open_store()
        for patch in (mock.patch.object(ai.store, "AI_DIR", os.path.join(tmp.name, "ai")),
                      mock.patch.dict(ai._forgotten, clear=True)):
            patch.start()
            self.addCleanup(patch.stop)
        self.user = ADMIN
        for patch in (mock.patch.object(auth, "current_user", lambda request: self.user),
                      mock.patch.object(auth.store, "list_users", lambda: [ADMIN, USER])):
            patch.start()
            self.addCleanup(patch.stop)
        app = FastAPI()
        app.state.clip_store = self.store
        app.include_router(create_router())
        self.client = TestClient(app)

    def open_store(self):
        return ClipStore(os.path.join(self.dir, "clips"), os.path.join(self.dir, "index.json"))

    def refresh(self, *ids, times=1):
        for _ in range(times):
            self.store.merge_manifest(listed(*ids), complete=True, cameras={"Garden"})

    def copy(self, *ids):
        for i in ids:
            for path in (self.store.clip_path(i), self.store.share_path(i), self.store.thumb_path(i)):
                with open(path, "wb") as f:
                    f.write(b"x")
            self.store.update(i, state="done", cached=True, thumbnail_cached=True, share_cached=True)
            ai._save_record({"clip_id": i, "tags": ["fox"], "tagged_at": "x"})

    def library(self, n):
        ids = [str(i) for i in range(1, n + 1)]
        self.refresh(*ids)
        self.copy(*ids)
        return ids

    def has(self, i):
        return [os.path.exists(p) for p in (
            self.store.clip_path(i), self.store.share_path(i),
            self.store.thumb_path(i), ai._record_path(i))]

    def gone(self):
        return self.client.get("/api/clips/gone").json()

    def delete(self, *ids, **more):
        return self.client.post("/api/clips/gone/delete", json={"ids": list(ids), **more})


class FavouriteTests(Base):
    def star(self, *ids, on=True):
        return self.client.put("/api/clips/favourites", json={"ids": list(ids), "on": on})

    def test_anyone_signed_in_can_star_and_it_says_who(self):
        self.library(2)
        self.user = USER
        self.assertEqual(self.star("1", "2").status_code, 200)
        mark = self.client.get("/api/clips/1").json()["favourite"]
        self.assertEqual((mark["by"], mark["user_id"]), ("sam", "u2"))
        self.assertTrue(mark["at"])
        self.star("1", on=False)
        self.assertNotIn("favourite", self.store.get("1"))
        self.user = None
        self.assertEqual(self.star("1").status_code, 401)

    def test_bad_input(self):
        self.library(1)
        for body in ({"ids": [], "on": True}, {"ids": ["1"], "on": "yes"}, {"ids": "1", "on": True}):
            self.assertEqual(self.client.put("/api/clips/favourites", json=body).status_code, 422)
        self.assertEqual(self.star("99", "../x").status_code, 404)

    def test_survives_refresh_download_again_and_restart(self):
        self.library(1)
        self.star("1")
        self.refresh("1", times=3)
        self.store.force_queue("1")
        self.store.claim_next()
        self.store.update("1", state="done", cached=True)
        self.assertTrue(self.open_store().get("1")["favourite"])

    def test_starring_a_clip_with_no_copy_fetches_one(self):
        self.refresh("1")
        self.star("1")
        self.assertEqual(self.store.get("1")["state"], "queued")

    def test_cleanup_keeps_favourites(self):
        self.library(3)
        self.star("1")
        state = mock.Mock()
        result = cache.cleanup(self.store, state, {"max_clips": 1})
        self.assertEqual(result["evicted"], ["2", "3"])
        self.assertTrue(os.path.exists(self.store.clip_path("1")))
        self.assertTrue(os.path.exists(self.store.thumb_path("1")))


class GoneTests(Base):
    def test_asked_once_then_remembered(self):
        ids = self.library(20)
        self.refresh(*ids[2:])
        self.assertEqual(self.gone()["count"], 0)       # one list is not enough
        self.refresh(*ids[2:])
        g = self.gone()
        self.assertEqual((g["count"], g["mass"]), (2, False))
        self.client.post("/api/clips/gone/keep", json={"ids": ["1", "3"]})
        self.assertEqual([c["id"] for c in self.gone()["clips"]], ["2"])
        self.assertNotIn("keep_copy", self.store.get("3"))
        self.refresh(*ids[2:], times=2)
        self.store = self.client.app.state.clip_store = self.open_store()
        self.assertEqual(self.gone()["count"], 1)
        self.assertEqual(self.delete("1").json()["deleted"], [])

    def test_never_asks_about_the_wrong_clips(self):
        ids = self.library(40)
        self.store.register_recording("live1", "Garden", "2026-12-30T10:00:00+00:00", 5)
        self.copy("live1")
        self.refresh(*ids[5:], times=2)
        self.store.mark(["1"], "favourite", {"by": "Sam"})
        self.store.update("2", state="downloading")
        self.store.update("3", state="queued")
        os.remove(self.store.clip_path("4"))
        self.assertEqual([c["id"] for c in self.gone()["clips"]], ["5"])
        r = self.delete("live1", "1", "2", "3", "4", "6", "../x", "404").json()
        self.assertEqual(r["deleted"], [])
        self.assertEqual(len(r["left"]), 8)
        for i in ("live1", "1", "2", "3", "6"):
            self.assertTrue(os.path.exists(self.store.clip_path(i)), i)

    def test_delete_leaves_nothing_behind(self):
        ids = self.library(20)
        self.refresh(*ids[1:], times=2)
        self.assertEqual(self.delete("1").json(), {"deleted": ["1"], "left": []})
        self.assertEqual(self.has("1"), [False] * 4)
        self.assertEqual(self.has("2"), [True] * 4)
        self.assertIsNone(self.open_store().get("1"))
        self.assertEqual(self.client.get("/api/clips/1").status_code, 404)

    def test_a_clip_that_came_back_is_not_deleted(self):
        ids = self.library(20)
        self.refresh(*ids[1:], times=2)
        self.assertEqual(self.gone()["count"], 1)
        self.refresh(*ids)
        self.assertEqual(self.gone()["count"], 0)
        self.assertNotIn("gone_at", self.store.get("1"))
        self.assertEqual(self.delete("1").json()["deleted"], [])
        self.assertEqual(self.has("1"), [True] * 4)

    def test_losing_much_of_the_drive_is_not_offered_as_tidying(self):
        ids = self.library(20)
        self.refresh(*ids[:10], times=2)
        g = self.gone()
        self.assertEqual((g["mass"], g["lost"], g["of"]), (True, 10, 20))
        self.assertEqual(self.delete("11").status_code, 409)
        self.assertEqual(self.has("11"), [True] * 4)
        self.assertEqual(self.delete("11", mass_seen=True).json()["deleted"], ["11"])

    def test_loss_in_steps_within_a_day_adds_up(self):
        ids = self.library(20)
        self.refresh(*ids[:17], times=2)
        self.assertFalse(self.gone()["mass"])
        self.refresh(*ids[:14], times=2)
        self.assertEqual((self.gone()["lost"], self.gone()["mass"]), (6, True))

    def test_warning_stays_when_a_new_drive_fills_up(self):
        ids = self.library(20)
        self.refresh("100", times=2)
        self.refresh(*[str(i) for i in range(100, 200)], times=2)
        self.assertTrue(self.gone()["mass"])
        self.assertEqual(self.gone()["count"], len(ids))

    def test_clips_marked_by_an_earlier_version(self):
        ids = self.library(20)
        self.refresh(*ids[2:], times=2)
        for i in ("1", "2"):
            for key in ("gone_at", "gone_lost", "gone_of"):
                self.store.mark([i], key, None)
        self.assertEqual((self.gone()["count"], self.gone()["mass"]), (2, False))

    def test_admin_only(self):
        self.library(1)
        for user, code in ((USER, 403), (None, 401)):
            self.user = user
            self.assertEqual(self.client.get("/api/clips/gone").status_code, code)
            self.assertEqual(self.delete("1").status_code, code)
            self.assertEqual(self.client.post("/api/clips/gone/keep", json={"ids": ["1"]}).status_code, code)
            self.assertEqual(self.client.delete("/api/clips/1").status_code, code)

    def test_a_file_that_cannot_be_deleted_keeps_the_clip(self):
        ids = self.library(20)
        self.refresh(*ids[1:], times=2)
        os.remove(self.store.thumb_path("1"))
        os.mkdir(self.store.thumb_path("1"))
        r = self.delete("1").json()
        self.assertEqual(r["deleted"], [])
        self.assertTrue(os.path.exists(self.store.clip_path("1")))
        self.assertIsNotNone(self.store.get("1"))


class DeleteOneTests(Base):
    def test_live_recording(self):
        self.library(1)
        self.store.register_recording("live1", "Garden", "2026-12-30T10:00:00+00:00", 5)
        self.copy("live1")
        self.store.mark(["live1"], "favourite", {"by": "Sam"})
        self.assertEqual(self.client.delete("/api/clips/live1").status_code, 409)
        self.store.mark(["live1"], "favourite", None)
        self.assertEqual(self.client.delete("/api/clips/live1").status_code, 200)
        self.assertEqual(self.has("live1"), [False] * 4)
        self.assertEqual(self.client.delete("/api/clips/1").status_code, 409)   # on the drive
        self.assertEqual(self.client.delete("/api/clips/live1").status_code, 404)
        self.assertEqual(self.has("1"), [True] * 4)


class WorkInHandTests(Base):
    """Jobs that were already busy with a clip when it was deleted."""

    def delete_one(self):
        ids = self.library(20)
        self.refresh(*ids[1:], times=2)
        self.delete("1")
        return ids

    def test_late_ai_answer_is_dropped_and_the_clip_stays_deleted(self):
        ids = self.delete_one()
        with self.assertRaises(ai.TaggingError):
            ai._save_record({"clip_id": "1", "tags": ["fox"]})
        self.assertFalse(os.path.exists(ai._record_path("1")))
        self.refresh(*ids)                      # Blink lists it again
        self.assertIsNone(self.store.get("1"))
        with self.assertRaises(ai.TaggingError):
            ai._save_record({"clip_id": "1", "tags": ["fox"]})

    def test_backfill_skips_it(self):
        ids = self.library(20)
        rec = self.store.get("1")
        self.refresh(*ids[1:], times=2)
        self.delete("1")
        job = backfill.BackfillJob(self.store, workers=1)
        job.total = 5
        with mock.patch.object(ai, "tag_clip") as tag:
            self.assertEqual(job._tag_one(rec), ("gone", None))
        tag.assert_not_called()
        self.assertEqual(job.total, 4)

    def test_late_share_copy_is_removed(self):
        ids = self.library(20)
        self.refresh(*ids[1:], times=2)
        os.remove(self.store.share_path("1"))
        job = sharejob.ShareVariantJob(self.store)

        def make(video, out):
            done = threading.Thread(target=self.delete, args=("1",))
            done.start()
            done.join()
            with open(out, "wb") as f:
                f.write(b"late")

        with mock.patch.object(sharejob.transcode, "make_share_variant", make):
            job._run([self.store.get("1")])
        self.assertEqual(self.has("1"), [False] * 4)
        job.total = 1
        job._run([{"id": "1"}])
        self.assertEqual((job.total, job.failed), (0, 0))


if __name__ == "__main__":
    unittest.main()
