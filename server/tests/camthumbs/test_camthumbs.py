"""Tests for camera thumbnails: settings, capture and scheduler."""

import datetime as dt
import json
import os
import tempfile
import unittest
from unittest import mock

from app.camthumbs import capture, scheduler, settings_store


class FakeStore:
    def __init__(self, records, clips_dir):
        self._records = records
        self.clips_dir = clips_dir

    def all_clips(self):
        return list(self._records)

    def clip_path(self, clip_id):
        return os.path.join(self.clips_dir, clip_id + ".mp4")


def _fake_runner_factory(out_path_holder, returncode=0):
    def runner(args, **kw):
        out_path_holder.append(args[-1])
        with open(args[-1], "wb") as fh:
            fh.write(b"\xff\xd8\xff fake jpeg")
        return mock.Mock(returncode=returncode)
    return runner


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig = settings_store.SETTINGS_FILE
        settings_store.SETTINGS_FILE = os.path.join(self.tmp, "settings.json")

    def tearDown(self):
        settings_store.SETTINGS_FILE = self._orig

    def test_defaults_when_file_missing(self):
        self.assertEqual(settings_store.get_settings(),
                         {"auto": True, "time": "06:00",
                          "source": "live", "last_run": None})

    def test_update_merges_and_preserves_other_keys(self):
        with open(settings_store.SETTINGS_FILE, "w") as fh:
            json.dump({"clips": {"offset": 2}}, fh)
        out = settings_store.update_settings({"auto": False, "time": "07:30",
                                              "source": "latest_clip"})
        self.assertFalse(out["auto"])
        self.assertEqual(out["time"], "07:30")
        self.assertEqual(out["source"], "latest_clip")
        with open(settings_store.SETTINGS_FILE) as fh:
            self.assertEqual(json.load(fh)["clips"], {"offset": 2})

    def test_bad_values_rejected(self):
        for patch in ({"time": "25:00"}, {"time": "7:30"}, {"time": "07:60"},
                      {"source": "go2rtc"}, {"auto": "yes"}):
            with self.assertRaises(ValueError):
                settings_store.update_settings(patch)


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig = (capture.THUMB_DIR, capture.META_FILE)
        capture.THUMB_DIR = os.path.join(self.tmp, "camthumbs")
        capture.META_FILE = os.path.join(self.tmp, "camthumbs.json")

    def tearDown(self):
        capture.THUMB_DIR, capture.META_FILE = self._orig

    def test_capture_from_clip_uses_first_frame(self):
        clip = os.path.join(self.tmp, "clip1.mp4")
        with open(clip, "wb") as fh:
            fh.write(b"video")
        out = os.path.join(self.tmp, "out.jpg")
        seen = []
        capture.capture_from_clip(clip, out, runner=_fake_runner_factory(seen))
        self.assertTrue(os.path.isfile(out))
        self.assertEqual(seen, [out])
        with open(out, "rb") as fh:
            self.assertEqual(fh.read()[:3], b"\xff\xd8\xff")

    def test_capture_from_clip_missing_file(self):
        with self.assertRaises(capture.CaptureError):
            capture.capture_from_clip(os.path.join(self.tmp, "nope.mp4"),
                                      os.path.join(self.tmp, "out.jpg"))

    def test_latest_clip_record_matches_by_name(self):
        records = [
            {"id": "newest", "camera": "Pear Tree", "cached": False},
            {"id": "new", "camera": "pear tree ", "cached": True},
            {"id": "old", "camera": "Pear Tree", "cached": True},
        ]
        store = FakeStore(records, self.tmp)
        rec = capture.latest_clip_record(store, "100001", {"100001": "Pear Tree"})
        self.assertEqual(rec["id"], "new")

    def test_latest_clip_record_prefers_camera_id(self):
        records = [
            {"id": "a", "camera": "Other"},
            {"id": "b", "camera_id": 100001, "cached": True},
        ]
        store = FakeStore(records, self.tmp)
        rec = capture.latest_clip_record(store, "100001", {})
        self.assertEqual(rec["id"], "b")

    def test_capture_latest_clip_writes_jpeg_and_meta(self):
        clip = os.path.join(self.tmp, "clip1.mp4")
        with open(clip, "wb") as fh:
            fh.write(b"video")
        store = FakeStore([{"id": "clip1", "camera": "Pear Tree", "cached": True}], self.tmp)
        with mock.patch.object(capture, "capture_from_clip",
                               side_effect=lambda p, o, *a, **kw: (open(o, "wb").write(b"\xff\xd8x"), o)[1]):
            path = capture.capture("100001", "latest_clip", store,
                                   {"100001": "Pear Tree"})
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(capture.meta("100001")["source"], "latest_clip")
        self.assertTrue(capture.has_thumb("100001"))

    def test_capture_live_blocked_while_view_open(self):
        with self.assertRaises(capture.CaptureError):
            capture.capture("100001", "live", FakeStore([], self.tmp), {},
                            live_busy=lambda: True,
                            live_opener=lambda cid, out: out)

    def test_capture_live_via_opener(self):
        def opener(cid, out):
            with open(out, "wb") as fh:
                fh.write(b"\xff\xd8x")
            return out
        path = capture.capture("100001", "live", FakeStore([], self.tmp), {},
                               live_busy=lambda: False, live_opener=opener)
        self.assertTrue(os.path.isfile(path))


class SchedulerDueTests(unittest.TestCase):
    def test_due_on_time_not_run_today(self):
        settings = {"auto": True, "time": "06:00"}
        self.assertTrue(scheduler.due(settings, dt.datetime(2026, 12, 30, 6, 0), None))

    def test_not_due_when_auto_off(self):
        self.assertFalse(scheduler.due({"auto": False, "time": "06:00"},
                                       dt.datetime(2026, 12, 30, 6, 0), None))

    def test_not_due_twice_a_day(self):
        self.assertFalse(scheduler.due({"auto": True, "time": "06:00"},
                                       dt.datetime(2026, 12, 30, 6, 0), "2026-12-30"))

    def test_not_due_wrong_minute(self):
        self.assertFalse(scheduler.due({"auto": True, "time": "06:00"},
                                       dt.datetime(2026, 12, 30, 6, 1), None))


if __name__ == "__main__":
    unittest.main()
