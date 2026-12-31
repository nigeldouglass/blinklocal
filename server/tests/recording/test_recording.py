"""Unit tests for the recording module. Run from the server folder:

    python3 -m unittest tests.recording.test_recording -v

Nothing touches the network, a camera, blinkpy or ffmpeg. The clip
store is the real clips-module ClipStore pointed at a temp folder, so
the queue and eviction hand-off between the two modules is tested as
wired, not mocked.
"""

import datetime
import json
import os
import tempfile
import unittest

from app.clips.store import ClipStore
from app.recording import cache, schedule, settings_store, state as state_mod
from app.recording.scheduler import RecordingScheduler

MON_9AM = datetime.datetime(2026, 12, 28, 9, 0)  # a Monday


class TempCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clips_dir = os.path.join(self.tmp.name, "clips")
        self.store = ClipStore(self.clips_dir,
                               os.path.join(self.tmp.name, "index.json"))
        self.settings_path = os.path.join(self.tmp.name, "settings.json")
        self.state_path = os.path.join(self.tmp.name, "recording", "state.json")
        self.settings = settings_store.RecordingSettingsStore(self.settings_path)
        self.state = state_mod.RecordingState(self.state_path)

    def seed(self, records):
        """Add manifest records: (id, camera, iso timestamp, size)."""
        self.store.merge_manifest([
            {"id": cid, "camera": cam, "timestamp": ts, "size": size}
            for cid, cam, ts, size in records
        ])

    def cache_clip(self, clip_id, size=2048, with_thumb=True):
        """Pretend the worker downloaded and thumbnailed a clip."""
        path = self.store.clip_path(clip_id)
        with open(path, "wb") as f:
            f.write(b"x" * size)
        thumb = self.store.thumb_path(clip_id)
        if with_thumb:
            with open(thumb, "wb") as f:
                f.write(b"t" * 128)
        self.store.update(clip_id, state="done", cached=True,
                          thumbnail_cached=with_thumb)

    def scheduler(self, now=None):
        return RecordingScheduler(
            get_clip_store=lambda: self.store,
            get_blink=lambda: None,
            settings_store=self.settings,
            state=self.state,
            now_fn=now or (lambda: MON_9AM),
        )


class SettingsStoreTests(TempCase):
    def test_defaults(self):
        cfg = self.settings.load()
        # On by default (new clips are
        # auto-cached as they appear; the Settings toggle turns it off).
        self.assertTrue(cfg["auto_cache"]["enabled"])
        self.assertEqual(cfg["auto_cache"]["cameras"], [])
        self.assertEqual(cfg["schedules"], [])
        self.assertEqual(cfg["cache"]["max_gb"], 50)

    def test_update_keeps_other_feature_keys(self):
        with open(self.settings_path, "w") as f:
            json.dump({"notifications": {"enabled": True, "topic": "blink"}}, f)
        self.settings.update({"auto_cache": {"enabled": True}})
        with open(self.settings_path) as f:
            data = json.load(f)
        self.assertTrue(data["notifications"]["enabled"])
        self.assertTrue(data["recording"]["auto_cache"]["enabled"])
        self.assertEqual(data["recording"]["cache"]["max_gb"], 50)

    def test_partial_patch_keeps_sibling_keys(self):
        self.settings.update({"cache": {"max_clips": 5}})
        cfg = self.settings.load()
        self.assertEqual(cfg["cache"]["max_clips"], 5)
        self.assertEqual(cfg["cache"]["max_gb"], 50)  # default kept

    def test_invalid_values_rejected_and_not_saved(self):
        bad = [
            {"schedules": [{"camera": "Front", "start": "25:00", "end": "06:00"}]},
            {"schedules": [{"camera": "Front", "start": "08:00", "end": "06:00",
                            "days": [9]}]},
            {"schedules": [{"camera": "", "start": "08:00", "end": "18:00"}]},
            {"cache": {"max_gb": -5}},
            {"cache": {"max_clips": -1}},
            {"auto_cache": {"cameras": ["ok", ""]}},
        ]
        for patch in bad:
            with self.assertRaises(settings_store.SettingsError):
                self.settings.update(patch)
        self.assertFalse(os.path.exists(self.settings_path))


class ScheduleTests(unittest.TestCase):
    def test_same_day_window(self):
        self.assertTrue(schedule.in_window("08:00", "18:00", MON_9AM))
        self.assertFalse(schedule.in_window("08:00", "18:00",
                                            MON_9AM.replace(hour=19)))

    def test_window_past_midnight(self):
        sched = {"camera": "Back", "start": "22:00", "end": "06:00"}
        self.assertTrue(schedule.matches(sched, MON_9AM.replace(hour=23)))
        self.assertTrue(schedule.matches(sched, MON_9AM.replace(hour=5)))
        self.assertFalse(schedule.matches(sched, MON_9AM.replace(hour=12)))

    def test_day_filter(self):
        sched = {"camera": "Back", "days": [0], "start": "00:00", "end": "23:59"}
        self.assertTrue(schedule.matches(sched, MON_9AM))            # Monday
        tuesday = MON_9AM + datetime.timedelta(days=1)
        self.assertFalse(schedule.matches(sched, tuesday))

    def test_disabled_never_matches(self):
        sched = {"camera": "Back", "enabled": False, "start": "00:00",
                 "end": "23:59"}
        self.assertFalse(schedule.matches(sched, MON_9AM))

    def test_camera_active_checks_camera(self):
        schedules = [{"camera": "Driveway", "start": "00:00", "end": "23:59"}]
        self.assertTrue(schedule.camera_active(schedules, "Driveway", MON_9AM))
        self.assertFalse(schedule.camera_active(schedules, "Porch", MON_9AM))


class SchedulerTests(TempCase):
    def test_auto_cache_all_cameras(self):
        self.settings.update({"auto_cache": {"enabled": True}})
        self.seed([(1, "Driveway", "2026-12-28T08:00:00", 100),
                   (2, "Porch", "2026-12-28T08:05:00", 100)])
        result = self.scheduler().pass_once()
        self.assertEqual(result["queued"], 2)
        self.assertEqual(self.store.get("1")["state"], "queued")
        self.assertEqual(self.store.get("2")["state"], "queued")

    def test_auto_cache_selected_cameras_only(self):
        self.settings.update({"auto_cache": {"enabled": True,
                                             "cameras": ["Driveway"]}})
        self.seed([(1, "Driveway", "2026-12-28T08:00:00", 100),
                   (2, "Porch", "2026-12-28T08:05:00", 100)])
        self.scheduler().pass_once()
        self.assertEqual(self.store.get("1")["state"], "queued")
        self.assertEqual(self.store.get("2")["state"], "indexed")

    def test_schedule_queues_only_watched_camera(self):
        # Window testing only: auto-cache is off so nothing queues
        # outside the schedule window (it is on by default now).
        self.settings.update({"auto_cache": {"enabled": False}})
        self.settings.update({"schedules": [
            {"camera": "Driveway", "start": "08:30", "end": "17:00"}]})
        self.seed([(1, "Driveway", "2026-12-28T08:00:00", 100),
                   (2, "Porch", "2026-12-28T08:05:00", 100)])
        self.scheduler().pass_once()  # Monday 09:00, inside the window
        self.assertEqual(self.store.get("1")["state"], "queued")
        self.assertEqual(self.store.get("2")["state"], "indexed")

    def test_schedule_outside_window_does_nothing(self):
        self.settings.update({"auto_cache": {"enabled": False}})
        self.settings.update({"schedules": [
            {"camera": "Driveway", "start": "17:30", "end": "23:00"}]})
        self.seed([(1, "Driveway", "2026-12-28T08:00:00", 100)])
        self.scheduler().pass_once()  # Monday 09:00, outside the window
        self.assertEqual(self.store.get("1")["state"], "indexed")

    def test_evicted_clip_not_requeued(self):
        self.settings.update({"auto_cache": {"enabled": True}})
        self.seed([(1, "Driveway", "2026-12-28T08:00:00", 100)])
        self.cache_clip("1")
        self.store.update("1", state="indexed", cached=False)  # as cleanup does
        self.state.mark_evicted(["1"])
        result = self.scheduler().pass_once()
        self.assertEqual(result["queued"], 0)
        self.assertEqual(self.store.get("1")["state"], "indexed")

    def test_pass_cleans_up_when_over_cap(self):
        self.settings.update({
            "auto_cache": {"enabled": True},
            "cache": {"max_clips": 1, "cleanup_interval_min": 5},
        })
        self.seed([(1, "Driveway", "2026-12-28T07:00:00", 100),
                   (2, "Driveway", "2026-12-28T08:00:00", 100),
                   (3, "Driveway", "2026-12-28T08:30:00", 100)])
        self.cache_clip("1")
        self.cache_clip("2")
        self.cache_clip("3")
        result = self.scheduler().pass_once()  # clips 4.. are indexed; 1-3 done
        self.assertEqual(result["queued"], 0)  # nothing new to queue
        cleanup = result["cleanup"]
        self.assertTrue(cleanup["over_cap"])
        self.assertEqual(cleanup["removed"], 2)  # cap is 1 cached clip
        self.assertEqual(sorted(cleanup["evicted"]), ["1", "2"])  # oldest first
        self.assertFalse(os.path.exists(self.store.clip_path("1")))
        self.assertTrue(os.path.exists(self.store.clip_path("3")))
        self.assertEqual(self.store.get("1")["state"], "indexed")
        self.assertTrue(self.state.is_evicted("1"))

    def test_cleanup_respects_interval(self):
        self.settings.update({"cache": {"max_clips": 0,
                                        "cleanup_interval_min": 60}})
        self.seed([(1, "Driveway", "2026-12-28T07:00:00", 100)])
        self.cache_clip("1")
        # Real clock here: the interval check compares against the
        # timestamp state.py writes, which is the real clock too.
        self.scheduler(now=datetime.datetime.now).pass_once()
        self.cache_clip("1")                  # cache it again
        second = self.scheduler(now=datetime.datetime.now).pass_once()
        self.assertIsNone(second["cleanup"])
        self.assertTrue(os.path.exists(self.store.clip_path("1")))

    def test_no_clip_store_skips(self):
        sched = RecordingScheduler(
            get_clip_store=lambda: None, get_blink=lambda: None,
            settings_store=self.settings, state=self.state)
        self.assertIn("skipped", sched.pass_once())


class CacheTests(TempCase):
    def test_usage_measures_disk(self):
        self.seed([(1, "Driveway", "2026-12-28T08:00:00", 100)])
        self.cache_clip("1", size=2048)
        usage = cache.usage(self.store)
        self.assertEqual(usage["cached_clips"], 1)
        self.assertEqual(usage["clip_bytes"], 2048)
        self.assertEqual(usage["thumb_bytes"], 128)

    def test_under_cap_removes_nothing(self):
        self.seed([(1, "Driveway", "2026-12-28T08:00:00", 100)])
        self.cache_clip("1")
        result = cache.cleanup(self.store, self.state, {"max_gb": 1,
                                                        "max_clips": 5})
        self.assertFalse(result["over_cap"])
        self.assertEqual(result["removed"], 0)
        self.assertTrue(os.path.exists(self.store.clip_path("1")))

    def test_over_size_removes_oldest_first(self):
        # Shrink a "GB" to 1 KiB so the test writes kilobytes, not gigabytes.
        cache.GB = 1024
        self.addCleanup(setattr, cache, "GB", 1024 ** 3)
        self.seed([(1, "Driveway", "2026-12-28T06:00:00", 100),
                   (2, "Driveway", "2026-12-28T07:00:00", 100),
                   (3, "Driveway", "2026-12-28T08:00:00", 100)])
        for cid in ("1", "2", "3"):
            self.cache_clip(cid, size=512, with_thumb=False)
        cfg = {"max_gb": 1, "max_clips": 0}
        # 1.5 KiB cached, cap 1 KiB: clip 1 (oldest) must go.
        result = cache.cleanup(self.store, self.state, cfg)
        self.assertTrue(result["over_cap"])
        self.assertEqual(result["evicted"], ["1"])
        self.assertFalse(os.path.exists(self.store.clip_path("1")))
        self.assertFalse(os.path.exists(self.store.thumb_path("1")))
        self.assertTrue(os.path.exists(self.store.clip_path("2")))
        # Local state reset so a manual re-download works, and the
        # eviction list stops the scheduler re-downloading it.
        self.assertEqual(self.store.get("1")["state"], "indexed")
        self.assertFalse(self.store.get("1")["cached"])
        self.assertTrue(self.state.is_evicted("1"))

    def test_dry_run_touches_nothing(self):
        cache.GB = 1024
        self.addCleanup(setattr, cache, "GB", 1024 ** 3)
        self.seed([(1, "Driveway", "2026-12-28T06:00:00", 100)])
        self.cache_clip("1", size=2048, with_thumb=False)
        result = cache.cleanup(self.store, self.state, {"max_gb": 1},
                               dry_run=True)
        self.assertEqual(result["removed"], 1)
        self.assertTrue(os.path.exists(self.store.clip_path("1")))
        self.assertTrue(self.store.get("1")["cached"])
        self.assertFalse(self.state.is_evicted("1"))

    def test_over_count_cap(self):
        self.seed([(1, "D", "2026-12-28T06:00:00", 100),
                   (2, "D", "2026-12-28T07:00:00", 100)])
        self.cache_clip("1")
        self.cache_clip("2")
        result = cache.cleanup(self.store, self.state,
                               {"max_gb": None, "max_clips": 1})
        self.assertEqual(result["evicted"], ["1"])
        self.assertEqual(cache.usage(self.store)["cached_clips"], 1)


if __name__ == "__main__":
    unittest.main()