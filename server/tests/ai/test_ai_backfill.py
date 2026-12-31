"""Tests for full-clip tagging and the backfill job.

Run from the server folder:

    python3 -m unittest tests.ai.test_ai_backfill -v

No AI server and no Blink: ffmpeg is stubbed where frame extraction is
involved, the tagging path runs in mock mode, and the clip index is a
temporary DATA_DIR. Frame planning is pure arithmetic and is tested
directly.
"""

import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.account import register_account, sessions
from app.account import store as account_store
from app.ai import backfill, service, store
from app.ai.router import router as ai_router
# app.ai.__init__ exports `router` (the APIRouter), shadowing the
# submodule of the same name, so import the helper directly.
from app.ai.router import set_clip_store

ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "admin-pass-123"
DATA_USER = "user@example.com"
DATA_PASSWORD = "user-pass-123"


def sign_in(client, email, password, role="user"):
    try:
        user = account_store.create_user(email, password, role=role)
    except ValueError:
        user = account_store.get_user_by_email(email)
    token = sessions.create_session(user["id"], 30)
    client.cookies.set(sessions.COOKIE_NAME, token)
    return user


class FakeClipStore:
    """Stands in for the clips ClipStore: an index dict on disk-shaped
    records, an enqueue() that marks queued, and a worker thread that
    'downloads' by flipping the record to cached/done."""

    def __init__(self, clips_dir):
        self.clips_dir = clips_dir
        self.records = {}
        self.enqueued = []
        self._stop = threading.Event()
        self.worker = threading.Thread(target=self._run, daemon=True)
        self.worker.start()

    def add(self, clip_id, cached=False, **fields):
        rec = {"id": clip_id, "camera": "Front Door",
               "timestamp": "2026-12-29T10:00:00+00:00",
               "duration": 30.0, "size": 1000,
               "state": "done" if cached else "indexed",
               "cached": cached, "error": None}
        rec.update(fields)
        self.records[clip_id] = rec
        return rec

    def all_clips(self):
        return [dict(r) for r in self.records.values()]

    def get(self, clip_id):
        rec = self.records.get(str(clip_id))
        return dict(rec) if rec else None

    def enqueue(self, clip_id):
        rec = self.records.get(str(clip_id))
        if rec is None:
            return None
        self.enqueued.append(clip_id)
        rec["state"] = "queued"
        rec["error"] = None
        return dict(rec)

    def _run(self):
        """The 'download worker': every 0.05 s, promote one queued clip."""
        while not self._stop.wait(0.05):
            for rec in self.records.values():
                if rec["state"] == "queued":
                    rec["state"] = "downloading"
                    time.sleep(0.05)
                    path = os.path.join(self.clips_dir, rec["id"] + ".mp4")
                    with open(path, "wb") as fh:
                        fh.write(b"fake-clip")
                    rec["state"] = "done"
                    rec["cached"] = True
                    break

    def stop(self):
        self._stop.set()
        self.worker.join(timeout=2)


class FramePlanTests(unittest.TestCase):
    """plan_frame_times: the even-spacing fallback plus the opening burst.

    The motion-aware sampler (sample_frame_times) is the normal path;
    plan_frame_times is what a clip falls back to when the motion
    measurement is unavailable or finds nothing to weight toward.
    """

    def test_empty_duration(self):
        self.assertEqual(service.plan_frame_times(None), [])
        self.assertEqual(service.plan_frame_times(0), [])

    def test_opening_burst_is_always_present(self):
        # Blink records from the motion event: the first seconds always
        # get frames, whatever the rest of the plan says.
        for duration in (5, 20, 60, 600):
            times = service.plan_frame_times(duration)
            early = [t for t in times if t < service.OPENING_WINDOW_S]
            self.assertGreaterEqual(len(early), 4,
                                    f"{duration}s clip: {times[:6]}")

    def test_budget_capped_by_settings(self):
        # The default budget is the max_frames setting (60); the burst
        # is added on top of it.
        times = service.plan_frame_times(60)
        self.assertLessEqual(
            len(times),
            service.store.MAX_FRAMES_MAX + service.OPENING_FRAMES)
        self.assertGreater(len(times), 30,
                           "a 60 s clip should use most of the budget")

    def test_max_frames_argument_caps_the_plan(self):
        times = service.plan_frame_times(600, max_frames=4)
        self.assertLessEqual(len(times),
                             4 + service.OPENING_FRAMES)

    def test_frames_inside_clip(self):
        for duration in (1.0, 5, 20, 60, 600):
            times = service.plan_frame_times(duration)
            self.assertTrue(times)
            for t in times:
                self.assertGreaterEqual(t, 0)
                self.assertLess(t, duration)
            # no two frames closer than the dedup gap
            for a, b in zip(times, times[1:]):
                self.assertGreaterEqual(b - a, 0.2)

    def test_short_clip_still_gets_frames(self):
        self.assertTrue(service.plan_frame_times(1.0))


class OpeningBurstTests(unittest.TestCase):
    """The fixed opening frames on top of the weighted plan."""

    def test_burst_times(self):
        times = service.opening_frame_times(60)
        self.assertEqual(len(times), service.OPENING_FRAMES)
        self.assertLess(times[-1], service.OPENING_WINDOW_S)

    def test_burst_short_clip(self):
        # Only the frames that fit before the end.
        self.assertEqual(service.opening_frame_times(1.0),
                         [0.0, 0.4, 0.8])

    def test_burst_empty(self):
        self.assertEqual(service.opening_frame_times(None), [])
        self.assertEqual(service.opening_frame_times(0), [])


class MotionSamplingTests(unittest.TestCase):
    """sample_frame_times weights frames toward movement."""

    def test_measurement_failure_falls_back_to_even_spacing(self):
        with mock.patch.object(service, "measure_motion", return_value=None):
            times = service.sample_frame_times("x.mp4", 30)
        self.assertEqual(times, service.plan_frame_times(30))

    def test_static_footage_falls_back(self):
        # Every second changes the same little: night-vision noise.
        scores = [1.0] * 30
        with mock.patch.object(service, "measure_motion",
                               return_value=scores):
            times = service.sample_frame_times("x.mp4", 31)
        self.assertEqual(times, service.plan_frame_times(31))

    def test_active_seconds_get_frames(self):
        scores = [0.5] * 10 + [40.0] * 5 + [0.5] * 15  # motion 10-15 s
        with mock.patch.object(service, "measure_motion",
                               return_value=scores):
            times = service.sample_frame_times("x.mp4", 30)
        moved = [t for t in times if 9.5 <= t < 16]
        self.assertGreaterEqual(len(moved), 2, times)

    def test_opening_burst_kept_even_with_late_motion(self):
        scores = [0.5] * 25 + [50.0] * 5
        with mock.patch.object(service, "measure_motion",
                               return_value=scores):
            times = service.sample_frame_times("x.mp4", 30)
        self.assertTrue(any(t < service.OPENING_WINDOW_S for t in times))

    def test_budget_respected(self):
        scores = [50.0] * 60          # everything moves
        with mock.patch.object(service, "measure_motion",
                               return_value=scores):
            times = service.sample_frame_times("x.mp4", 60,
                                               max_frames=10)
        self.assertLessEqual(len(times), 10 + service.OPENING_FRAMES)

    def test_active_seconds_kept_while_thinning(self):
        # 8 active seconds, budget 10: the quiet seconds give way, the
        # active ones all keep a frame.
        scores = [0.5] * 10 + [50.0] * 8 + [0.5] * 12
        with mock.patch.object(service, "measure_motion",
                               return_value=scores):
            times = service.sample_frame_times("x.mp4", 30, max_frames=10)
        covered = sorted({int(t) for t in times if 10 <= t < 18})
        self.assertEqual(covered, list(range(10, 18)), times)

    def test_times_inside_clip(self):
        scores = [0.5] * 10 + [40.0] * 5 + [0.5] * 15
        with mock.patch.object(service, "measure_motion",
                               return_value=scores):
            times = service.sample_frame_times("x.mp4", 30)
        for t in times:
            self.assertGreaterEqual(t, 0)
            self.assertLess(t, 30)


class FrameModeSettingTests(unittest.TestCase):
    """The frame_mode setting: default, validation, persistence."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ai-frame-test-")
        os.environ["DATA_DIR"] = self.tmp
        store.DATA_DIR = self.tmp
        store.AI_DIR = os.path.join(self.tmp, "ai")
        store.SETTINGS_FILE = os.path.join(store.AI_DIR, "settings.json")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_default_is_thumbnail(self):
        self.assertEqual(store.load_settings()["frame_mode"], "thumbnail")

    def test_set_and_get(self):
        store.update_settings({"frame_mode": "full_clip"})
        self.assertEqual(store.load_settings()["frame_mode"], "full_clip")

    def test_invalid_rejected(self):
        with self.assertRaises(store.SettingsError):
            store.update_settings({"frame_mode": "everything"})

    def test_case_insensitive(self):
        store.update_settings({"frame_mode": " FULL_CLIP "})
        self.assertEqual(store.load_settings()["frame_mode"], "full_clip")


class ExtractFrameTests(unittest.TestCase):
    """extract_frames with ffmpeg stubbed out."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ai-frames-test-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _fake_clip(self):
        path = os.path.join(self.tmp, "123.mp4")
        with open(path, "wb") as fh:
            fh.write(b"not-really-a-video")
        return path

    def test_no_duration_probes_ffprobe(self):
        clip = self._fake_clip()
        commands = []

        def fake_run(cmd, **kw):
            commands.append(cmd)
            if cmd[0] == "ffprobe":
                return mock.Mock(stdout=json.dumps({"format": {"duration": "40.0"}}),
                                 returncode=0)
            return mock.Mock(stdout="", returncode=0)

        with mock.patch.object(service, "ffmpeg_bin", return_value="ffmpeg"), \
             mock.patch.object(service, "ffprobe_bin", return_value="ffprobe"), \
             mock.patch("shutil.which", return_value="/usr/bin/ffmpeg"), \
             mock.patch.object(service.subprocess, "run", side_effect=fake_run):
            # No frame files are written, so extract must raise rather
            # than return an empty list.
            with self.assertRaises(service.TaggingError):
                service.extract_frames(clip)
        probe_cmds = [c for c in commands if c[0] == "ffprobe"]
        self.assertTrue(probe_cmds, "expected an ffprobe duration call")
        self.assertIn("-show_entries", probe_cmds[0])

    def test_missing_ffmpeg_raises(self):
        clip = self._fake_clip()
        with mock.patch.object(service, "ffmpeg_bin",
                               return_value="definitely-not-ffmpeg"), \
             mock.patch("shutil.which", return_value=None):
            with self.assertRaises(service.TaggingError):
                service.extract_frames(clip, duration_s=30)

    def test_frames_written_and_decoded(self):
        clip = self._fake_clip()
        written = []
        expected = service.plan_frame_times(60)

        def fake_run(cmd, **kw):
            # cmd[-1] is the output jpg path
            out = cmd[-1]
            with open(out, "wb") as fh:
                fh.write(b"\xff\xd8\xff JPEG-ish")
            written.append(out)
            return mock.Mock()

        with mock.patch.object(service, "ffmpeg_bin",
                               return_value=os.path.join(self.tmp, "ffmpeg")), \
             mock.patch("shutil.which", return_value="/usr/bin/ffmpeg"), \
             mock.patch.object(service, "measure_motion",
                               return_value=None), \
             mock.patch.object(service.subprocess, "run",
                               side_effect=fake_run):
            frames = service.extract_frames(clip, duration_s=60)

        self.assertEqual(len(frames), len(expected))
        for t, url in frames:
            self.assertTrue(url.startswith("data:image/jpeg;base64,"))
            self.assertGreaterEqual(t, 0)
        times = [t for t, _ in frames]
        self.assertEqual(times, sorted(times))
        # temp files cleaned up
        for out in written:
            self.assertFalse(os.path.exists(out))


class FullClipTagTests(unittest.TestCase):
    """tag_clip in full-clip mode, with the AI call stubbed."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ai-fullclip-test-")
        os.environ["DATA_DIR"] = self.tmp
        store.DATA_DIR = self.tmp
        store.AI_DIR = os.path.join(self.tmp, "ai")
        store.SETTINGS_FILE = os.path.join(store.AI_DIR, "settings.json")
        self.clips_dir = os.path.join(self.tmp, "clips")
        os.makedirs(self.clips_dir)
        service.CLIPS_DIR = self.clips_dir
        self.clip = os.path.join(self.clips_dir, "777.mp4")
        with open(self.clip, "wb") as fh:
            fh.write(b"fake-clip")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_full_clip_needs_cache(self):
        # No clip file: full-clip mode must say so, not fall back.
        with self.assertRaises(service.TaggingError) as ctx:
            service.tag_clip({"id": "999"}, frame_mode="full_clip",
                             force_mock=True)
        self.assertIn("not cached", str(ctx.exception))

    def test_thumbnail_mode_never_needs_cache(self):
        # Thumbnail mode tags from metadata alone when the clip is gone.
        # (Mock tags carry no "motion" since 29 December, so the clip
        # needs a camera for the mock to have a tag.)
        record = service.tag_clip({"id": "999", "camera": "Front Door"},
                                  frame_mode="thumbnail", force_mock=True)
        self.assertTrue(record["tags"])

    def test_full_clip_uses_frames(self):
        seen = {}

        def fake_sample(path, duration, max_frames=None):
            seen["duration"] = duration
            return [0.5, 1.5]

        def fake_extract(path, times):
            return [(t, f"data:image/jpeg;base64,F{t}") for t in times]

        with mock.patch.object(service, "sample_frame_times",
                               side_effect=fake_sample), \
             mock.patch.object(service, "extract_frame_images",
                               side_effect=fake_extract):
            record = service.tag_clip(
                {"id": "777", "camera": "Front Door", "duration_s": 30},
                frame_mode="full_clip", force_mock=True)
        self.assertEqual(seen["duration"], 30)
        self.assertTrue(record["suggestions"])
        self.assertTrue(record["summary"])
        self.assertEqual(record["frames_sampled"], 2)


class BackfillTests(unittest.TestCase):
    """The backfill job against a fake clip store, tagging in mock mode."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ai-backfill-test-")
        os.environ["DATA_DIR"] = self.tmp
        store.DATA_DIR = self.tmp
        store.AI_DIR = os.path.join(self.tmp, "ai")
        store.SETTINGS_FILE = os.path.join(store.AI_DIR, "settings.json")
        store.API_KEYS_FILE = os.path.join(store.AI_DIR, "api_keys.env")
        store.ensure_dirs()
        self.clips_dir = os.path.join(self.tmp, "clips")
        os.makedirs(self.clips_dir)
        service.CLIPS_DIR = self.clips_dir
        self.client_store = FakeClipStore(self.clips_dir)

    def tearDown(self):
        self.client_store.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _wait(self, job, timeout=15):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not job.status()["running"]:
                return job.status()
            time.sleep(0.05)
        self.fail("backfill did not finish in time")

    def test_tags_untagged_clips_only(self):
        # One clip already has a record: must be skipped. Since the
        # open-vocabulary change (29 December) mock tags are applied
        # straight away, so tagging alone makes it "tagged".
        record = service.tag_clip({"id": "111", "camera": "Front Door"},
                                  force_mock=True)
        self.assertTrue(record["tags"])
        self.client_store.add("111", cached=True)
        self.client_store.add("222", cached=True)
        self.client_store.add("333", cached=False)

        job = backfill.BackfillJob(self.client_store)
        job.start()
        status = self._wait(job)

        self.assertEqual(status["state"], "done")
        self.assertEqual(status["total"], 2)       # 222 and 333, not 111
        self.assertEqual(status["done"], 2)
        self.assertEqual(status["failed"], 0)
        self.assertTrue(os.path.exists(
            os.path.join(self.clips_dir, "333.mp4")))

    def test_uncached_clip_downloaded_then_tagged(self):
        self.client_store.add("444", cached=False)
        job = backfill.BackfillJob(self.client_store)
        job.start()
        status = self._wait(job)
        self.assertEqual(status["done"], 1)
        self.assertIn("444", self.client_store.enqueued)

    def test_failure_recorded_run_continues(self):
        # 555 cannot be tagged: make the AI call fail for it only.
        self.client_store.add("555", cached=True)
        self.client_store.add("666", cached=True)
        real_tag = service.tag_clip

        def picky(clip, thumbnail_path=None, force_mock=False,
                  frame_mode=None, existing_tags=None, existing_summary=None):
            if clip.get("id") == "555":
                raise service.TaggingError("boom")
            return real_tag(clip, thumbnail_path, force_mock, frame_mode)

        with (
            mock.patch.object(service, "tag_clip", side_effect=picky),
            # A model-output failure is re-queued with the poison cap;
            # keep the backoff short so the test is quick.
            mock.patch.object(backfill, "RETRY_BACKOFF_S", (0.05,)),
            mock.patch.object(backfill, "RETRY_MAX_ATTEMPTS", 3),
        ):
            job = backfill.BackfillJob(self.client_store)
            job.start()
            status = self._wait(job)

        self.assertEqual(status["failed"], 1)
        self.assertEqual(status["done"], 1)
        self.assertEqual(status["will_retry"], 0)
        self.assertTrue(any("555" in f for f in status["failures"]))

    def test_stop_leaves_progress(self):
        for i in range(6):
            self.client_store.add(f"c{i}", cached=True)
        # Make tagging slow enough to stop mid-run. NOTE: call the real
        # tagger, not service.tag_clip, which is the patched mock here.
        real_tag = service.tag_clip

        def slow_tag(clip, thumbnail_path=None, force_mock=False,
                     frame_mode=None, existing_tags=None, existing_summary=None):
            time.sleep(0.3)
            return real_tag(clip, thumbnail_path, force_mock, frame_mode)

        with mock.patch.object(service, "tag_clip", new=slow_tag):
            job = backfill.BackfillJob(self.client_store)
            job.start()
            deadline = time.time() + 10
            while time.time() < deadline:
                if job.status()["done"] >= 1 or job.status()["state"] == "done":
                    break
                time.sleep(0.05)
            job.stop()
            status = self._wait(job)
        self.assertEqual(status["state"], "done")
        self.assertLessEqual(status["done"], 6)
        left = status["left"]
        self.assertEqual(status["done"] + status["failed"] + left,
                         status["total"])

    def test_second_start_refused(self):
        for i in range(3):
            self.client_store.add(f"d{i}", cached=True)
        job = backfill.BackfillJob(self.client_store)
        # Hold the first run open, or it can finish before the second.
        go, run = threading.Event(), job._run
        job._run = lambda targets: (go.wait(30), run(targets))
        job.start()
        backfill._job = job
        try:
            with self.assertRaises(backfill.BackfillError):
                backfill.start_backfill(self.client_store)
        finally:
            backfill._job = None
            go.set()
        self._wait(job)


class BackfillApiTests(unittest.TestCase):
    """The REST surface: admin gate, status, start, stop."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ai-backfill-api-")
        # The made-up tagger, which counts as an AI only when asked for.
        asked = mock.patch.dict(os.environ, AI_MOCK="1")
        asked.start()
        self.addCleanup(asked.stop)
        os.environ["DATA_DIR"] = self.tmp
        store.DATA_DIR = self.tmp
        store.AI_DIR = os.path.join(self.tmp, "ai")
        store.SETTINGS_FILE = os.path.join(store.AI_DIR, "settings.json")
        store.API_KEYS_FILE = os.path.join(self.tmp, "ai", "api_keys.env")
        store.ensure_dirs()
        os.environ["ADMIN_EMAIL"] = ADMIN_EMAIL
        os.environ["ADMIN_PASSWORD"] = ADMIN_PASSWORD
        self.app = FastAPI()
        register_account(self.app)
        self.app.include_router(ai_router)
        self.client = TestClient(self.app)
        self.store = FakeClipStore(self.tmp)
        service.CLIPS_DIR = self.tmp      # FakeClipStore writes here
        set_clip_store(self.store)

    def tearDown(self):
        set_clip_store(None)
        self.store.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def admin_client(self):
        sign_in(self.client, ADMIN_EMAIL, ADMIN_PASSWORD, role="admin")
        return self.client

    def user_client(self):
        sign_in(self.client, DATA_USER, DATA_PASSWORD, role="user")
        return self.client

    def test_status_open_to_signed_in(self):
        r = self.user_client().get("/api/ai/backfill")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()["running"])

    def test_start_is_admin_only(self):
        r = self.user_client().post("/api/ai/backfill", json={})
        self.assertEqual(r.status_code, 403)
        anonymous = TestClient(self.app)
        r = anonymous.post("/api/ai/backfill", json={})
        self.assertEqual(r.status_code, 401)

    def test_stop_is_admin_only(self):
        r = self.user_client().post("/api/ai/backfill/stop")
        self.assertEqual(r.status_code, 403)

    def test_start_and_finish(self):
        self.store.add("a1", cached=True)
        self.store.add("a2", cached=True)
        admin = self.admin_client()
        r = admin.post("/api/ai/backfill", json={})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()["total"], 2)
        deadline = time.time() + 15
        while time.time() < deadline:
            s = admin.get("/api/ai/backfill").json()
            if not s["running"]:
                break
            time.sleep(0.05)
        self.assertEqual(s["done"], 2)
        self.assertEqual(s["failed"], 0)

    def test_second_start_conflict(self):
        for i in range(2):
            self.store.add(f"b{i}", cached=True)
        admin = self.admin_client()
        # Slow tagging so the first run is certainly still going when
        # the second POST arrives (the mock alone finishes too fast).
        real_tag = service.tag_clip

        def slow_tag(clip, thumbnail_path=None, force_mock=False,
                     frame_mode=None, existing_tags=None, existing_summary=None):
            time.sleep(0.3)
            return real_tag(clip, thumbnail_path, force_mock, frame_mode)

        with mock.patch.object(service, "tag_clip", new=slow_tag):
            r = admin.post("/api/ai/backfill", json={})
            self.assertEqual(r.status_code, 201)
            r = admin.post("/api/ai/backfill", json={})
            self.assertEqual(r.status_code, 409)
        deadline = time.time() + 15
        while time.time() < deadline:
            s = admin.get("/api/ai/backfill").json()
            if not s["running"]:
                break
            time.sleep(0.05)
        self.assertEqual(s["done"], 2)


if __name__ == "__main__":
    unittest.main()