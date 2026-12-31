"""Daily highlights: which clips, the video itself, and keeping it."""

import datetime as dt
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.account import auth
from app.clips.store import ClipStore
from app.highlights import build, picking, router, scheduler, shelf

DAY = dt.date(2026, 12, 30)


def clip(**kw):
    return {"id": "1", "tags": [], "tag_origins": {}, "ai_summary": "", **kw}


class Worth(unittest.TestCase):
    def value(self, kind="day", **kw):
        return picking.worth(clip(**kw), kind)[0]

    def test_order_of_interest(self):
        fav = self.value(tags=["cat"], favourite={"by": "N"})
        person = self.value(tags=["person"])
        parcel = self.value(tags=["package"])
        fox = self.value(tags=["fox"])
        unsure = self.value(tags=["animal"])
        self.assertEqual(sorted([unsure, fox, parcel, person, fav]),
                         [unsure, fox, parcel, person, fav])

    def test_nothing_found_is_left_out(self):
        self.assertEqual(self.value(tags=["night", "wall"]), 0)
        self.assertEqual(self.value(
            tags=["hedgehog"],
            ai_summary="A static view with no visible movement or subjects."), 0)
        # A person's own tag outranks the AI's sentence.
        self.assertGreater(self.value(
            tags=["hedgehog"], tag_origins={"hedgehog": "user"},
            ai_summary="No visible movement."), 0)
        self.assertGreater(self.value(favourite={"by": "N"}), 0)
        self.assertEqual(self.value(favourite={"by": "N"},
                                    ai_summary="An empty yard with no activity."), 0)

    def test_a_doubtful_summary_counts_for_less(self):
        sure = self.value(tags=["fox"], ai_summary="A fox crosses the lawn.")
        doubt = self.value(tags=["fox"], ai_summary="Possibly a fox.")
        other = self.value(tags=["fox"], ai_summary="Leaves blow about.")
        self.assertGreater(sure, doubt)
        self.assertGreater(sure, other)

    def test_overnight_takes_anything_but_puts_animals_first(self):
        for clip in ({"tags": ["person"]}, {"tags": ["package"]},
                     {"favourite": {"by": "N"}}):
            self.assertGreater(self.value("night", **clip), 0)
        self.assertGreater(self.value("night", tags=["badger"]),
                           self.value("night", tags=["person"]))
        self.assertGreater(self.value("day", tags=["person"]),
                           self.value("day", tags=["badger"]))
        self.assertEqual(self.value("night", tags=["wall"]), 0)


class Choosing(unittest.TestCase):
    def one(self, i, camera, minute, value=3.0, subject="fox"):
        return {"id": str(i), "camera": camera, "value": value, "here": True,
                "subject": subject,
                "when": dt.datetime(2026, 12, 30, 1) + dt.timedelta(minutes=minute)}

    def test_cameras_and_times_are_spread(self):
        clips = [self.one(i, "Porch", i) for i in range(6)] + [
            self.one(10, "Gate", 200), self.one(11, "Porch", 300)]
        first = [c["id"] for c in picking.in_order(clips)[:3]]
        self.assertIn("10", first)
        self.assertIn("11", first)

    def test_window_stays_inside_the_clip(self):
        self.assertEqual(picking.window(10.0, 30.0, 5.0), (8.0, 5.0))
        self.assertEqual(picking.window(0.5, 30.0, 5.0), (0.0, 5.0))
        self.assertEqual(picking.window(29.5, 30.0, 5.0), (25.0, 5.0))
        self.assertEqual(picking.window(None, 30.0, 5.0), (12.5, 5.0))
        self.assertEqual(picking.window(1.0, 3.0, 5.0), (0.0, 3.0))

    def test_about_fifty_seconds(self):
        for n in (5, 8, 12):
            self.assertTrue(40 <= n * picking.part_length(n) <= 60)

    def test_periods(self):
        at = dt.datetime(2026, 12, 31, 11, 59)
        self.assertEqual(picking.current("night", at), DAY)
        self.assertEqual(picking.current("day", at), dt.date(2026, 12, 31))
        self.assertEqual(picking.period("night", DAY)[1],
                         dt.datetime(2026, 12, 31, 12))


class Shelf(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.shelf = shelf.Shelf(self.tmp.name + "/h")

    def video(self, day, made, size=1000):
        src = self.tmp.name + "/v"
        with open(src, "wb") as f:
            f.write(b"x" * size)
        self.shelf.put(f"2026-12-{day:02d}-day", src, None,
                       {"made_at": made, "parts": [], "seconds": 1})

    def ids(self):
        return [v["id"][8:10] for v in self.shelf.videos()]

    def test_old_ones_go_and_the_cap_holds(self):
        now = time.time()
        self.video(1, now - 20 * 86400)
        self.video(2, now - 3 * 86400)
        self.assertEqual(self.ids(), ["02"])
        mb = 1024 * 1024
        self.video(3, now - 2000, 60 * mb)
        self.video(4, now - 1000, 60 * mb)
        self.assertEqual(self.ids(), ["04", "03", "02"])
        self.shelf.save_settings({"max_mb": 100})
        self.shelf.tidy()
        self.assertEqual(self.ids(), ["04"])

    def test_tidy_touches_nothing_else(self):
        self.video(1, time.time())
        old = time.time() - 9999999
        for name in ("clip.mp4", "notes.json", ".new-abc", "2026-01-01-day.mp4"):
            with open(os.path.join(self.shelf.folder, name), "w") as f:
                f.write("x")
            os.utime(os.path.join(self.shelf.folder, name), (old, old))
        self.shelf.tidy()
        self.assertEqual(sorted(os.listdir(self.shelf.folder)),
                         ["2026-12-01-day.json", "2026-12-01-day.mp4",
                          "clip.mp4", "notes.json"])

    def test_settings_are_checked_and_survive_damage(self):
        for bad in ({"auto": 1}, {"time": "25:00"}, {"keep_days": 0},
                    {"keep_days": True}, {"max_mb": 5}, {"other": 1}, {}, []):
            with self.assertRaises(ValueError):
                self.shelf.save_settings(bad)
        self.assertFalse(self.shelf.settings()["auto"])
        self.shelf.save_settings({"keep_days": 30})
        with open(self.shelf.folder + "/settings.json", "w") as f:
            f.write("{")
        self.assertEqual(self.shelf.settings(), shelf.DEFAULTS)

    def test_when_the_daily_one_is_due(self):
        eight = dt.datetime(2026, 12, 30, 8, 0)
        self.shelf.save_settings({"auto": True}, now=eight - dt.timedelta(hours=1))
        s = self.shelf.settings()
        self.assertFalse(scheduler.due(s, eight - dt.timedelta(minutes=1)))
        self.assertTrue(scheduler.due(s, eight))
        self.assertTrue(scheduler.due(s, eight + dt.timedelta(hours=5)))
        self.assertFalse(scheduler.due({**s, "last_run": "2026-12-30"}, eight))
        self.assertFalse(scheduler.due({**s, "auto": False}, eight))
        # Turned on in the afternoon: the first is tomorrow's.
        self.shelf.save_settings({"auto": True}, now=eight + dt.timedelta(hours=6))
        self.assertFalse(scheduler.due(self.shelf.settings(),
                                       eight + dt.timedelta(hours=7)))


def probe(path, *args):
    return json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-of", "json", *args, path],
        capture_output=True, check=True, text=True).stdout)


def state_of(pid):
    """The first letter of a process's state; the image has no ps."""
    if os.path.exists("/proc/self/stat"):
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rpartition(")")[2].split()[0]
    return subprocess.run(["ps", "-o", "stat=", "-p", str(pid)],
                          capture_output=True, text=True).stdout[:1]


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                     "needs ffmpeg")
class Making(unittest.TestCase):
    """With real videos of different sizes, speeds and shapes."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ,
                              HIGHLIGHTS_TMP_DIR=self.tmp.name + "/tmp")
        env.start()
        self.addCleanup(env.stop)
        self.store = ClipStore(self.tmp.name + "/clips",
                               self.tmp.name + "/index.json")
        self.shelf = shelf.Shelf(self.tmp.name + "/h")
        self.listed = []
        lister = mock.patch.object(
            picking.services, "list_clips",
            lambda store, limit=0: {"clips": self.listed})
        lister.start()
        self.addCleanup(lister.stop)

    def clip(self, n, size="1280x720", rate="24", sound=16000, seconds=6,
             extra=()):
        cid = f"c{n}"
        when = dt.datetime(2026, 12, 30, 9 + n, tzinfo=dt.timezone.utc).isoformat()
        self.store.register_recording(cid, f"Camera's {n}: 100%", when, 1)
        cmd = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
               f"testsrc2=s={size}:r={rate}:d={seconds}"]
        if sound:
            cmd += ["-f", "lavfi", "-i", f"sine=440:r={sound}:d={seconds}",
                    "-c:a", "aac"]
        subprocess.run(cmd + ["-c:v", "libx264", "-preset", "ultrafast",
                              "-pix_fmt", "yuv420p", *extra, "-y",
                              self.store.clip_path(cid)], check=True)
        self.listed.append({**self.store.get(cid), "tags": ["fox"],
                            "duration": seconds, "cached": True})
        return cid

    def make(self, busy=lambda: None):
        maker = build.Maker(self.store, self.shelf, busy)
        return maker, maker.start("day", DAY)

    def finish(self, job, limit=90):
        end = time.monotonic() + limit
        while job.running() and time.monotonic() < end:
            time.sleep(0.05)
        self.assertFalse(job.running(), job.message)

    def test_mixed_clips_become_one_clean_video(self):
        self.clip(0)
        self.clip(1, "640x360", "30000/2002", 44100)
        self.clip(2, "480x640", "30", sound=None)
        self.clip(3, "1920x1080", "25", 48000, seconds=3)
        self.clip(4, extra=("-pix_fmt", "yuvj420p"))
        broken = self.clip(5)
        with open(self.store.clip_path(broken), "wb") as f:
            f.write(b"not a video")
        before = {n: os.path.getsize(os.path.join(self.store.clips_dir, n))
                  for n in os.listdir(self.store.clips_dir)}
        _, job = self.make()
        self.finish(job)
        self.assertEqual(job.state, "ready", job.error)
        video = self.shelf.get("2026-12-30-day")
        self.assertEqual([p["clip"] for p in video["parts"]],
                         ["c0", "c1", "c2", "c3", "c4"])
        path = self.shelf.path(video["id"], ".mp4")
        v, a = probe(path, "-show_streams")["streams"]
        self.assertEqual((v["codec_name"], v["profile"], v["pix_fmt"], v["width"],
                          v["height"], v["avg_frame_rate"]),
                         ("h264", "High", "yuv420p", 1280, 720, "30/1"))
        self.assertEqual((a["codec_name"], a["channels"]), ("aac", 2))
        wanted = sum(p["seconds"] for p in video["parts"])
        self.assertAlmostEqual(float(v["duration"]), wanted, delta=0.1)
        self.assertAlmostEqual(float(a["duration"]), wanted, delta=0.1)
        # Every frame a thirtieth of a second after the last, joins included.
        times = [float(p["pts_time"]) for p in probe(
            path, "-select_streams", "v", "-show_entries",
            "packet=pts_time")["packets"]]
        self.assertTrue(all(abs(b - a - 1 / 30) < 0.002
                            for a, b in zip(times, times[1:])))
        with open(path, "rb") as f:
            head = f.read()
        self.assertLess(head.find(b"moov"), head.find(b"mdat"))   # faststart
        self.assertTrue(os.path.getsize(self.shelf.path(video["id"], ".jpg")))
        # The clips are as they were, and no temporary files are left.
        self.assertEqual(before, {
            n: os.path.getsize(os.path.join(self.store.clips_dir, n))
            for n in os.listdir(self.store.clips_dir)})
        self.assertEqual(os.listdir(build.temp_dir()), [])

    def test_no_label_when_ffmpeg_cannot_write_one(self):
        for n in range(3):
            self.clip(n)
        font = self.tmp.name + "/some.ttf"
        with open(font, "w") as f:
            f.write("a font")
        run = build.Build.ffmpeg

        def without(job, *args):
            return "drawtext" not in str(args) and run(job, *args)
        with mock.patch.object(build, "FONTS", (font,)), \
                mock.patch.object(build.Build, "ffmpeg", without):
            _, job = self.make()
            self.finish(job)
        self.assertEqual(job.state, "ready", job.error)
        self.assertFalse(job.labels)

    def test_too_little_says_so(self):
        self.clip(0)
        self.clip(1)
        self.listed[1]["cached"] = False
        _, job = self.make()
        self.finish(job)
        self.assertEqual(job.state, "failed")
        self.assertEqual(job.error, "Only 1 clip with something to show. A video "
                         "needs at least 3. 1 more is not on this server.")
        self.assertEqual(self.shelf.videos(), [])

    def test_waits_for_live_view_then_carries_on(self):
        for n in range(3):
            self.clip(n)
        reason = ["a live view is open"]
        with mock.patch.object(build, "QUIET_SECONDS", 0):
            maker, job = self.make(lambda: reason[0])
            time.sleep(1)
            self.assertEqual(job.public()["message"],
                             "Waiting while a live view is open")
            self.assertEqual(self.shelf.videos(), [])
            with self.assertRaises(build.Busy):
                maker.start("night", DAY)
            self.assertIs(maker.start("day", DAY), job)
            reason[0] = None
            self.finish(job)
        self.assertEqual(job.state, "ready", job.error)
        self.assertGreater(job.waited, 0.5)

    def test_ffmpeg_stands_still_and_can_be_cancelled(self):
        job = build.Build(self.store, self.shelf, lambda: None, "day", DAY)
        job.dir = self.tmp.name
        flag = threading.Event()
        job.busy = lambda: "clips are being copied" if flag.is_set() else None
        result, procs, start = [], [], subprocess.Popen

        def noted(*args, **kw):
            procs.append(start(*args, **kw))
            return procs[-1]

        def work():
            try:
                job.ffmpeg("-re", "-f", "lavfi", "-i",
                           "testsrc2=s=320x180:r=10:d=60", "slow.mp4")
            except build.Cancelled:
                result.append("cancelled")
        t = threading.Thread(target=work)
        with mock.patch.object(build.subprocess, "Popen", noted):
            t.start()
            time.sleep(0.3)
        self.addCleanup(job.cancel.set)
        time.sleep(1)
        flag.set()
        time.sleep(1.2)
        self.assertEqual(state_of(procs[0].pid), "T")
        job.cancel.set()
        t.join(5)
        self.assertEqual(result, ["cancelled"])
        self.assertIsNotNone(procs[0].poll())

    def test_time_limits(self):
        for n in range(3):
            self.clip(n)
        with mock.patch.object(build, "WORK_SECONDS", -1):
            _, job = self.make()
            self.finish(job)
        self.assertIn("too long", job.error)
        with mock.patch.object(build, "WAIT_SECONDS", 0):
            _, job = self.make(lambda: "a live view is open")
            self.finish(job)
        self.assertIn("busy for an hour", job.error)


class Routes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        store = ClipStore(self.tmp.name + "/c", self.tmp.name + "/i.json")
        self.maker = build.Maker(store, shelf.Shelf(self.tmp.name + "/h"))
        self.user = {"id": "u1", "role": "user"}
        who = mock.patch.object(auth, "current_user", lambda request: self.user)
        who.start()
        self.addCleanup(who.stop)
        app = FastAPI()
        app.include_router(router.create_router(self.maker))
        self.client = TestClient(app)

    def test_settings_are_for_admins(self):
        put = lambda b: self.client.put("/api/highlights/settings", json=b)
        self.assertEqual(put({"auto": True}).status_code, 403)
        self.user = {"id": "a", "role": "admin"}
        self.assertEqual(put({"keep_days": 7}).json()["keep_days"], 7)
        self.assertEqual(put({"keep_days": "7"}).status_code, 400)
        self.assertEqual(put({"last_run": None}).status_code, 400)
        got = self.client.get("/api/highlights/settings").json()
        self.assertEqual((got["videos"], got["auto"]), (0, False))

    def test_bad_requests(self):
        post = lambda b: self.client.post("/api/highlights", json=b).status_code
        self.assertEqual(post({"kind": "week", "date": "2026-12-01"}), 400)
        self.assertEqual(post({"kind": "day", "date": "../x"}), 400)
        self.assertEqual(post({"kind": "day", "date": "2999-01-01"}), 400)
        for bad in ("settings.json", "2026-12-01-day", "..%2f..%2fx"):
            self.assertEqual(self.client.get(
                f"/api/highlights/{bad}/file").status_code, 404)

    def test_who_can_stop_a_build(self):
        job = build.Build(None, None, None, "day", DAY, by="u1")
        self.maker.job = job
        self.user = {"id": "u2", "role": "user"}
        self.assertFalse(self.client.get("/api/highlights/job").json()["job"]["can_stop"])
        self.assertEqual(self.client.delete("/api/highlights/job").status_code, 403)
        self.user = {"id": "u1", "role": "user"}
        self.assertEqual(self.client.delete("/api/highlights/job").status_code, 200)
        self.assertTrue(job.cancel.is_set())

    def test_every_day_is_listed_with_a_reason(self):
        days = self.client.get("/api/highlights").json()["days"]
        self.assertEqual(len(days), 28)
        self.assertTrue(all(d["why"].startswith("No clips") for d in days))


if __name__ == "__main__":
    unittest.main()
