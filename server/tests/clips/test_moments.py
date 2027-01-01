"""Sharing a whole moment as one video (moments.py)."""

import os
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="moments-test-"))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.clips import moments, store as store_mod


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not available")
class MomentTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="moments-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.tmp = os.path.join(self.root, "tmp")
        env = mock.patch.dict(os.environ, {"MOMENTS_TMP_DIR": self.tmp})
        env.start()
        self.addCleanup(env.stop)
        self.clips = os.path.join(self.root, "clips")
        self.store = store_mod.ClipStore(self.clips, os.path.join(self.root, "i.json"))
        self.store.merge_manifest([
            {"id": n, "camera": "House", "size": 1, "timestamp": f"2026-12-30T10:0{n}:00+00:00"}
            for n in (1, 2, 3)])
        jobs = mock.patch.object(moments, "_MOMENTS", moments.Moments())
        jobs.start()
        self.addCleanup(jobs.stop)
        app = FastAPI()
        app.state.clip_store = self.store
        app.include_router(moments.create_router())
        self.web = TestClient(app)

    def clip(self, cid, size="320x180", sound=True, share=True, color="red"):
        path = self.store.clip_path(cid)
        cmd = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color={color}:s={size}:r=15:d=1"]
        if sound:
            cmd += ["-f", "lavfi", "-i", "sine=r=16000:d=1"]
        subprocess.run(cmd + ["-pix_fmt", "yuv420p", "-y", path], check=True)
        if share:
            shutil.copy(path, self.store.share_path(cid))
        self.store.update(cid, cached=True, state="done", duration=1.0)

    def ask(self, ids=("1", "2", "3"), **more):
        return self.web.post("/api/moments/share", json={"ids": list(ids), **more})

    def finish(self, r):
        self.assertEqual(r.status_code, 202, r.text)
        st = r.json()
        end = time.time() + 60
        while st["state"] == "working" and time.time() < end:
            time.sleep(0.05)
            st = self.web.get("/api/moments/share/" + st["id"]).json()
        return st

    def test_joined_oldest_first_outside_the_library(self):
        self.clip("1", color="red")
        self.clip("2", color="green")
        self.clip("3", color="blue")
        before = sorted(os.listdir(self.clips))
        st = self.finish(self.ask(("3", "1", "2"), prepare=True))
        self.assertEqual(st["state"], "ready", st)
        self.assertAlmostEqual(st["seconds"], 3, delta=0.4)
        self.assertEqual(sorted(os.listdir(self.clips)), before)
        r = self.web.get(f"/api/moments/share/{st['id']}/file")
        self.assertEqual(r.headers["content-type"], "video/mp4")
        self.assertIn("House_2026-12-30T10_01_00_moment.mp4", r.headers["content-disposition"])
        path = os.path.join(self.root, "out.mp4")
        with open(path, "wb") as f:
            f.write(r.content)
        rgb = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vf", "fps=1,scale=1:1",
                              "-pix_fmt", "rgb24", "-f", "rawvideo", "-"],
                             capture_output=True, check=True).stdout[:9]
        self.assertEqual([max(range(3), key=lambda c: rgb[i + c]) for i in (0, 3, 6)], [0, 1, 2])

    def test_several_cameras_as_one_video_or_one_each(self):
        for cid, size, camera in (("1", "320x180", "House"), ("2", "640x360", "Shed"), ("3", "320x180", "House ")):
            self.clip(cid, size=size)
            self.store.update(cid, camera=camera)
        st = self.finish(self.ask())
        self.assertEqual([f["camera"] for f in st["files"]], [""], st)
        self.assertTrue(st["files"][0]["name"].startswith("Cameras_2026-12-30T10_01"), st)
        self.assertAlmostEqual(st["seconds"], 3, delta=0.5)

        # Each camera's own clips match, so this needs no conversion.
        st = self.finish(self.ask(prepare=True, per_camera=True))
        self.assertEqual(st["state"], "ready", st)
        self.assertEqual([f["camera"] for f in st["files"]], ["House", "Shed"])
        self.assertEqual(sorted(os.listdir(moments._MOMENTS.get(st["id"]).dir)), ["moment-0.mp4", "moment-1.mp4"])
        for n, (name, seconds, width) in enumerate((("House", 2, 320), ("Shed", 1, 640))):
            self.assertAlmostEqual(st["files"][n]["seconds"], seconds, delta=0.4)
            r = self.web.get(f"/api/moments/share/{st['id']}/file?n={n}")
            self.assertIn(name + "_2026-12-30T10_0", r.headers["content-disposition"])
            path = os.path.join(self.root, "out.mp4")
            with open(path, "wb") as f:
                f.write(r.content)
            self.assertEqual(moments.probe(path)["width"], width)
        for n in (2, -1):
            self.assertEqual(self.web.get(f"/api/moments/share/{st['id']}/file?n={n}").status_code, 404)

    def test_too_long_for_one_camera_names_it(self):
        for cid, camera in (("1", "House"), ("2", "Shed"), ("3", "Gate")):
            self.clip(cid)
            self.store.update(cid, duration=600, camera=camera)
        self.assertEqual(self.finish(self.ask())["longest"]["camera"], "")
        self.store.update("2", duration=1500)
        st = self.finish(self.ask(per_camera=True))
        self.assertEqual((st["state"], st["longest"]),
                         ("choose", {"camera": "Shed", "seconds": 1500, "size": None}))
        self.store.update("2", duration=600)
        self.assertEqual(self.finish(self.ask(per_camera=True))["state"], "ready")

    def test_other_sizes_no_sound_and_no_share_copy(self):
        self.clip("1", size="640x360")
        self.clip("2", sound=False)
        self.clip("3", share=False)
        self.assertEqual(self.finish(self.ask(prepare=True))["state"], "on_demand")
        st = self.finish(self.ask())
        self.assertEqual((st["state"], st["left_out"]), ("ready", 0), st)
        self.assertAlmostEqual(st["seconds"], 3, delta=0.5)
        got = moments.probe(moments._MOMENTS.get(st["id"]).files[0]["path"])
        self.assertEqual((got["width"], got["height"]), (640, 360))
        self.assertTrue(got["audio"])
        self.assertFalse(os.path.exists(self.store.share_path("3")))

    def test_only_clips_in_the_library_are_accepted(self):
        self.clip("1")
        outside = os.path.join(self.root, "secret.mp4")
        shutil.copy(self.store.clip_path("1"), outside)
        for ids in (["1", "../secret"], ["1", "/etc/passwd"], ["1", "99"], ["1", "1"],
                    ["1"], [], ["1", 2], ["1", "2\n"], "12", None, ["1"] * 200):
            r = self.web.post("/api/moments/share", json={"ids": ids})
            self.assertIn(r.status_code, (400, 404), ids)
        self.assertEqual(self.web.get("/api/moments/share/..%2f..%2fsecret/file").status_code, 404)
        # A link in the clip folder must not lead out of it either.
        self.clip("3")
        os.symlink(outside, os.path.join(self.clips, "2.mp4"))
        self.store.update("2", cached=True, state="done")
        with self.assertLogs("blinklocal.moments", level="ERROR"):
            self.assertEqual(self.finish(self.ask(("1", "2")))["state"], "failed")

    def test_a_playlist_named_mp4_is_not_followed(self):
        self.clip("1")
        self.clip("2")
        for path in (self.store.clip_path("2"), self.store.share_path("2")):
            with open(path, "w") as f:
                f.write("ffconcat version 1.0\nfile '%s'\n" % self.store.clip_path("1"))
        with self.assertLogs("blinklocal.moments", level="WARNING"):
            st = self.finish(self.ask(("1", "2")))
        self.assertEqual((st["state"], st["left_out"]), ("ready", 1))
        self.assertAlmostEqual(st["seconds"], 1, delta=0.3)

    def test_missing_clips_are_fetched_first(self):
        self.clip("1")
        self.clip("2")
        st = self.ask(prepare=True)
        self.assertEqual(self.finish(st)["state"], "on_demand")
        self.assertEqual(self.store.get("3")["state"], "indexed")
        st = self.ask().json()
        end = time.time() + 10
        while self.store.get("3")["state"] != "queued" and time.time() < end:
            time.sleep(0.02)
        self.assertIn("from the USB drive", self.web.get("/api/moments/share/" + st["id"]).json()["message"])
        self.clip("3")
        self.assertEqual(self.finish(self.ask())["state"], "ready")

    def test_clips_gone_from_the_drive_are_left_out_and_counted(self):
        self.clip("1")
        self.clip("2")
        self.store.update("3", in_manifest=False)
        st = self.finish(self.ask())
        self.assertEqual((st["state"], st["left_out"]), ("ready", 1))

    def test_too_long_for_messages_asks_what_is_wanted(self):
        for n in "123":
            self.clip(n)
            self.store.update(n, duration=600)
        for more in ({}, {"prepare": True}):
            st = self.finish(self.ask(**more))
            self.assertEqual((st["state"], st["longest"]["seconds"], st["files"]),
                             ("choose", 1800, []))
        self.assertEqual(os.listdir(self.tmp), [])
        st = self.finish(self.ask(length="fit"))
        self.assertEqual((st["state"], st["trimmed"], st["left_out"]), ("ready", 1, 0))
        self.assertAlmostEqual(st["seconds"], 2, delta=0.4)
        st = self.finish(self.ask(length="whole"))
        self.assertEqual((st["state"], st["trimmed"]), ("ready", 0))
        self.assertAlmostEqual(st["seconds"], 3, delta=0.4)
        self.assertEqual(self.ask(length="long").status_code, 400)

    def test_too_large_for_messages_asks_as_well(self):
        for n in "123":
            self.clip(n)
        size = os.path.getsize(self.store.share_path("1"))
        with mock.patch.object(moments, "MESSAGE_BYTES", int(size * 2.5)):
            st = self.finish(self.ask())
            self.assertEqual((st["state"], st["longest"]["size"]), ("choose", 3 * size))
            st = self.finish(self.ask(length="fit"))
            self.assertEqual((st["state"], st["trimmed"]), ("ready", 1))
            self.assertLessEqual(st["size"], moments.MESSAGE_BYTES)
            self.assertEqual(self.finish(self.ask(length="whole"))["trimmed"], 0)

    def test_clips_that_would_not_fit_are_not_fetched(self):
        self.clip("1")
        self.clip("2")
        for n in "123":
            self.store.update(n, duration=600)
        st = self.finish(self.ask(length="fit"))
        self.assertEqual((st["state"], st["trimmed"]), ("ready", 1))
        self.assertEqual(self.store.get("3")["state"], "indexed")

    def test_one_at_a_time_and_stopped_when_the_page_has_gone(self):
        self.clip("1")
        self.clip("2")
        first = self.ask().json()            # waits for clip 3
        self.assertEqual(self.ask(("1", "2")).status_code, 409)
        self.assertEqual(self.ask().json()["id"], first["id"])
        job = moments._MOMENTS._jobs[first["id"]]
        job.seen -= moments.GONE_SECONDS + 1
        end = time.time() + 10
        while job.running() and time.time() < end:
            time.sleep(0.05)
        self.assertEqual(job.state, "cancelled")
        self.assertEqual(self.finish(self.ask(("1", "2")))["state"], "ready")

    def test_files_go_after_a_while_over_the_limit_and_at_start_up(self):
        for n in "123":
            self.clip(n)
        a = self.finish(self.ask(("1", "2")))
        b = self.finish(self.ask(("2", "3")))
        self.assertEqual(len(os.listdir(self.tmp)), 2)
        with mock.patch.object(moments, "KEEP_BYTES", b["size"] + 1):
            moments._MOMENTS._sweep()
        self.assertEqual(self.web.get(f"/api/moments/share/{a['id']}/file").status_code, 404)
        moments._MOMENTS.get(b["id"]).seen -= moments.KEEP_SECONDS + 1
        moments._MOMENTS._sweep()
        self.assertEqual(os.listdir(self.tmp), [])
        os.makedirs(os.path.join(self.tmp, "left"))
        moments.purge()
        self.assertFalse(os.path.exists(self.tmp))


if __name__ == "__main__":
    unittest.main()
