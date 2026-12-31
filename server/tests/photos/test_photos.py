"""Regular photos: when they are due, taking them, keeping them, and the
season video. A fake clock and stand-in cameras throughout."""

import datetime as dt
import json
import os
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import camera_use, config
from app.account import auth
from app.camthumbs import capture, settings_store as picture_settings
from app.clips import settings as clip_settings
from app.photos import plan, router as router_mod, runner as runner_mod, season, \
    settings_store, store as store_mod

UTC = dt.timezone.utc
HAVE_FFMPEG = shutil.which(clip_settings.FFMPEG_BIN) is not None


def utc(*parts):
    return dt.datetime(*parts, tzinfo=UTC)


def cfg(**more):
    return {**settings_store.CAMERA, **more}


def picture(path, colour="red", size="64x36"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    subprocess.run([clip_settings.FFMPEG_BIN, "-y", "-v", "error", "-f", "lavfi",
                    "-i", f"color={colour}:s={size}", "-frames:v", "1", path], check=True)
    return path


class Clips:
    def __init__(self, folder="", records=()):
        self.folder, self.records = folder, list(records)

    def all_clips(self):
        return list(self.records)

    def thumb_path(self, cid):
        return os.path.join(self.folder, cid + ".jpg")


class Base(unittest.TestCase):
    def setUp(self):
        os.environ["TZ"] = "Europe/London"
        time.tzset()
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        for target, name, value in (
                (config, "DATA_DIR", self.dir),
                (capture, "THUMB_DIR", os.path.join(self.dir, "camthumbs")),
                (capture, "META_FILE", os.path.join(self.dir, "camthumbs.json")),
                (picture_settings, "SETTINGS_FILE", os.path.join(self.dir, "settings.json"))):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)


class PlanTests(Base):
    def test_photos_a_day(self):
        for change, n in (({"every": "off"}, 0), ({"every": "1"}, 24),
                          ({"every": "2"}, 12), ({"every": "4"}, 6),
                          ({"every": "6"}, 4), ({"every": "day"}, 1),
                          ({"every": "2", "from": "08:00", "to": "16:00"}, 5),
                          ({"every": "1", "from": "22:00", "to": "02:00"}, 5),
                          ({"every": "4", "from": "10:00"}, 4)):
            self.assertEqual(plan.per_day(cfg(**change)), n, change)

    def test_clock_time_holds_in_summer_and_winter(self):
        noon = cfg(every="day", at="12:00")
        self.assertEqual(plan.slots(noon, dt.date(2026, 1, 5)), [utc(2026, 1, 5, 12)])
        self.assertEqual(plan.slots(noon, dt.date(2026, 7, 5)), [utc(2026, 7, 5, 11)])

    def test_clocks_going_forward(self):
        # 29 March 2026: 1:00 AM becomes 2:00 AM, so the day has 23 hours.
        got = plan.slots(cfg(every="1"), dt.date(2026, 3, 29))
        self.assertEqual(len(got), 23)
        self.assertTrue(all(b - a == dt.timedelta(hours=1) for a, b in zip(got, got[1:])))
        # A time that does not exist is an hour later, not lost.
        self.assertEqual(plan.slots(cfg(every="day", at="01:30"), dt.date(2026, 3, 29)),
                         [utc(2026, 3, 29, 1, 30)])

    def test_clocks_going_back(self):
        # 25 October 2026: 1:00 AM to 2:00 AM happens twice. One photo.
        got = plan.slots(cfg(every="1"), dt.date(2026, 10, 25))
        self.assertEqual(len(got), len(set(got)))
        self.assertEqual(len(got), 24)
        once = cfg(every="day", at="01:30")
        first = plan.due(once, utc(2026, 10, 25, 0, 31))
        self.assertEqual(first, utc(2026, 10, 25, 0, 30))
        self.assertIsNone(plan.due(once, utc(2026, 10, 25, 1, 31), handled=first))

    def test_only_the_newest_and_only_while_it_is_recent(self):
        hourly = cfg(every="1")
        self.assertEqual(plan.due(hourly, utc(2026, 1, 5, 12, 10)), utc(2026, 1, 5, 12))
        self.assertIsNone(plan.due(hourly, utc(2026, 1, 5, 12, 40)))
        self.assertIsNone(plan.due(hourly, utc(2026, 1, 5, 12, 10),
                                   handled=utc(2026, 1, 5, 12)))
        self.assertIsNone(plan.due(hourly, utc(2026, 1, 5, 12, 10),
                                   since=utc(2026, 1, 5, 12, 5)))

    def test_hours_over_midnight(self):
        night = cfg(every="2", **{"from": "22:00", "to": "04:00"})
        self.assertEqual(plan.due(night, utc(2026, 1, 6, 2, 1)), utc(2026, 1, 6, 2))
        self.assertEqual(plan.upcoming(night, utc(2026, 1, 6, 4, 1)), utc(2026, 1, 6, 22))


class SettingsTests(Base):
    def test_off_and_kept_a_year_to_begin_with(self):
        got = settings_store.load()
        self.assertEqual(got, {"cameras": {}, "keep_days": 365, "keep_daily": True,
                               "daily_at": "12:00"})
        self.assertEqual(settings_store.camera(got, "1")["every"], "off")

    def test_saved_privately_and_a_damaged_file_is_survived(self):
        settings_store.update({"cameras": {"1": {"every": "2"}}, "keep_days": 90},
                              utc(2026, 1, 1))
        path = os.path.join(self.dir, "photos", "settings.json")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(settings_store.load()["cameras"]["1"]["every"], "2")
        for bad in ("{", "[]", '{"cameras": {"1": {"every": "3"}, "../x": {}}, "keep_days": "x"}'):
            with open(path, "w") as fh:
                fh.write(bad)
            got = settings_store.load()
            self.assertEqual(settings_store.camera(got, "1")["every"], "off")
            self.assertEqual(got["keep_days"], 365)

    def test_bad_choices_are_refused(self):
        for bad in ({}, {"keep_days": 5}, {"keep_days": True}, {"keep_daily": 1},
                    {"daily_at": "9:00"}, {"other": 1}, {"cameras": []},
                    {"cameras": {"1": {"every": "3"}}},
                    {"cameras": {"1": {"at": ""}}},
                    {"cameras": {"1": {"since": "x"}}},
                    {"cameras": {"1": {"from": "08:00", "to": "08:00"}}},
                    {"cameras": {"9": {"every": "2"}}},
                    {"cameras": {"../1": {"every": "2"}}}):
            with self.assertRaises(ValueError, msg=bad):
                settings_store.update(bad, utc(2026, 1, 1), known={"1"})


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg is not installed")
class RunnerTests(Base):
    """Pictures are real JPEGs, as sameness is judged on what they show."""

    def setUp(self):
        super().setUp()
        picture_settings.update_settings({"auto": False})
        self.clock = utc(2026, 1, 5, 11, 59)
        self.live = self.copying = False
        self.cams = [{"camera_id": c, "online": True} for c in ("1", "2", "3")]
        self.taken = []
        self.answer = {}
        self.colours = iter(["red", "green", "blue", "white", "yellow", "purple",
                             "orange", "pink", "cyan", "brown", "navy", "olive"])
        self.photos = store_mod.PhotoStore()
        self.runner = self.make()

    def make(self):
        return runner_mod.Runner(
            self.photos, Clips(), lambda: self.cams, live=lambda: self.live,
            copying=lambda: self.copying, now=lambda: self.clock, take=self.take)

    def take(self, cid):
        self.taken.append((cid, self.clock))
        answer = self.answer.get(cid)
        if isinstance(answer, BaseException):
            raise answer
        return self.shot(cid, answer or next(self.colours))

    def shot(self, cid, colour):
        path = picture(capture.thumb_path(cid), colour)
        with mock.patch.object(capture.dt, "datetime", wraps=dt.datetime) as fake:
            fake.now.return_value = self.clock.astimezone().replace(tzinfo=None)
            capture._record(cid, "live")
        return path

    def choose(self, *cids, **change):
        settings_store.update({"cameras": {c: change or {"every": "1"} for c in cids}},
                              self.clock - dt.timedelta(days=1))

    def run_until(self, when, step=20):
        while self.clock < when:
            self.runner.tick()
            self.clock += dt.timedelta(seconds=step)

    def message(self, cid):
        return self.runner.last(cid)["message"]

    def test_nothing_happens_until_it_is_turned_on(self):
        self.run_until(utc(2026, 1, 5, 13, 5), 60)
        self.assertEqual(self.taken, [])

    def test_a_photo_is_kept_with_its_time(self):
        self.choose("1")
        self.run_until(utc(2026, 1, 5, 14, 30))
        self.assertEqual([t.hour for _, t in self.taken], [12, 13, 14])
        got, _ = self.photos.page("1")
        self.assertEqual(len(got), 3)
        self.assertEqual(got[-1]["day"], "2026-01-05")
        path = self.photos.path("1", got[0]["id"])
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode), 0o700)
        self.assertTrue(os.path.isfile(self.photos.path("1", got[0]["id"], small=True)))

    def test_cameras_take_turns(self):
        self.choose("1", "2", "3")
        self.run_until(utc(2026, 1, 5, 12, 20))
        self.assertEqual([c for c, _ in self.taken], ["1", "2", "3"])
        times = [t for _, t in self.taken]
        self.assertTrue(all(b - a >= dt.timedelta(minutes=1)
                            for a, b in zip(times, times[1:])))

    def test_gives_way_then_takes_it_or_skips_it(self):
        self.choose("1")
        self.live = True
        self.run_until(utc(2026, 1, 5, 12, 10))
        self.assertEqual(self.taken, [])
        self.live, self.copying = False, True
        self.run_until(utc(2026, 1, 5, 12, 15))
        self.assertEqual(self.taken, [])
        self.copying = False
        with camera_use.lock:
            self.run_until(utc(2026, 1, 5, 12, 20))
        self.assertEqual(self.taken, [])
        self.run_until(utc(2026, 1, 5, 12, 22))
        self.assertEqual(len(self.taken), 1)
        self.live = True
        self.run_until(utc(2026, 1, 5, 13, 50))
        self.live = False
        self.run_until(utc(2026, 1, 5, 13, 59))
        self.assertEqual(len(self.taken), 1)       # 1 PM was missed, not made up
        self.assertIn("live view was open", self.message("1"))
        self.run_until(utc(2026, 1, 5, 14, 2))
        self.assertEqual(len(self.taken), 2)

    def test_busy_failing_or_offline_waits_for_the_next_time(self):
        self.choose("1", "2", "3")
        self.answer = {"1": ValueError("Liveview response missing server"),
                       "2": capture.CaptureError("the camera did not answer in time")}
        self.cams[2]["online"] = False
        self.run_until(utc(2026, 1, 5, 12, 59))
        self.assertEqual([c for c, _ in self.taken], ["1", "2"])
        self.assertIn("busy or offline", self.message("1"))
        self.assertEqual(self.message("2"), "The camera did not answer in time.")
        self.assertEqual(self.message("3"), "The camera was offline.")
        self.assertEqual(self.photos.summary(), {})
        self.answer, self.cams[2]["online"] = {}, True
        self.run_until(utc(2026, 1, 5, 13, 10))
        self.assertEqual(len(self.photos.summary()), 3)

    def test_the_same_picture_again_is_not_a_new_photo(self):
        self.choose("1")
        self.answer = {"1": "red"}
        self.run_until(utc(2026, 1, 5, 13, 30))
        self.assertEqual(len(self.taken), 2)
        self.assertEqual(self.photos.summary()["1"]["count"], 1)
        self.assertIn("previous picture", self.message("1"))
        self.answer = {"1": "blue"}
        self.run_until(utc(2026, 1, 5, 14, 30))
        self.assertEqual(self.photos.summary()["1"]["count"], 2)

    def test_the_first_photo_is_compared_with_the_camera_picture(self):
        self.shot("1", "red")
        self.clock += dt.timedelta(hours=3)
        self.choose("1")
        self.answer = {"1": "red"}
        self.run_until(utc(2026, 1, 5, 15, 30))
        self.assertEqual(self.photos.summary(), {})

    def test_a_picture_that_cannot_be_read_is_not_kept(self):
        self.choose("1")

        def broken(cid):
            path = capture.thumb_path(cid)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(b"\xff\xd8 no")
            return path
        self.runner.take = broken
        self.run_until(utc(2026, 1, 5, 12, 10))
        self.assertEqual(self.photos.summary(), {})
        self.assertIn("can't be read", self.message("1"))

    def test_a_restart_does_not_make_up_for_lost_time(self):
        self.choose("1", "2")
        self.run_until(utc(2026, 1, 5, 12, 5))
        self.assertEqual(len(self.taken), 2)
        self.clock = utc(2026, 1, 9, 9, 40)        # four days off
        self.runner = self.make()
        self.run_until(utc(2026, 1, 9, 9, 59))
        self.assertEqual(len(self.taken), 2)
        self.run_until(utc(2026, 1, 9, 10, 5))
        self.assertEqual(len(self.taken), 4)
        self.runner = self.make()                  # straight after a photo
        self.run_until(utc(2026, 1, 9, 10, 30))
        self.assertEqual(len(self.taken), 4)

    def test_a_crash_while_taking_does_not_wake_the_camera_again(self):
        self.choose("1")

        class Crash(BaseException):
            pass
        self.answer = {"1": Crash()}
        with self.assertRaises(Crash):
            self.run_until(utc(2026, 1, 5, 12, 10))
        self.runner = self.make()
        self.run_until(utc(2026, 1, 5, 12, 50))
        self.assertEqual(len(self.taken), 1)

    def test_a_recent_camera_picture_is_kept_instead(self):
        self.choose("1")
        self.clock = utc(2026, 1, 5, 11, 55)
        self.shot("1", "red")
        self.run_until(utc(2026, 1, 5, 12, 30))
        self.assertEqual(self.taken, [])
        got, _ = self.photos.page("1")
        self.assertEqual(got[0]["id"], "20260105T115500Z")
        self.run_until(utc(2026, 1, 5, 13, 5))
        self.assertEqual(len(self.taken), 1)

    def test_waits_for_the_daily_picture_update(self):
        picture_settings.update_settings({"auto": True, "time": "12:05", "source": "live"})
        self.choose("1")
        self.run_until(utc(2026, 1, 5, 12, 7))
        self.assertEqual(self.taken, [])
        self.shot("1", "red")
        picture_settings.update_settings({"last_run": "2026-01-05"})
        self.run_until(utc(2026, 1, 5, 12, 30))
        self.assertEqual(self.taken, [])
        self.assertEqual(self.photos.summary()["1"]["count"], 1)

    def test_a_camera_is_never_woken_twice_in_half_an_hour(self):
        self.choose("1", every="day", at="12:00")
        self.run_until(utc(2026, 1, 5, 12, 5))
        self.shot("1", "black")
        self.answer = {}
        self.choose("1", every="day", at="12:20")
        self.clock = utc(2026, 1, 5, 12, 20)
        with mock.patch.object(runner_mod, "REUSE", dt.timedelta(0)):
            self.run_until(utc(2026, 1, 5, 12, 40))
        self.assertEqual(len(self.taken), 1)

    def test_stops_when_the_disk_is_nearly_full(self):
        self.choose("1")
        with mock.patch.object(store_mod.shutil, "disk_usage",
                               return_value=mock.Mock(total=10**12, free=10**9)):
            self.run_until(utc(2026, 1, 5, 12, 10))
        self.assertEqual(self.taken, [])
        self.assertIn("nearly full", self.message("1"))

    def test_the_days_the_clocks_change(self):
        for start, hours in ((utc(2026, 3, 28, 23, 55), 23), (utc(2026, 10, 24, 22, 55), 25)):
            self.taken, self.clock = [], start
            self.colours = iter(f"0x{n:06x}" for n in range(0x101010, 0xffffff, 0x0a1b2c))
            self.runner = self.make()
            self.choose("1")
            self.run_until(start + dt.timedelta(hours=hours), 120)
            # The hour that happens twice in autumn has one photo.
            self.assertEqual(len(self.taken), min(hours, 24))
            gaps = {b - a for (_, a), (_, b) in zip(self.taken, self.taken[1:])}
            self.assertGreaterEqual(min(gaps), dt.timedelta(minutes=55))


class StoreTests(Base):
    def setUp(self):
        super().setUp()
        self.photos = store_mod.PhotoStore()

    def put(self, *when, cid="1"):
        """A stand-in photo, without ffmpeg."""
        pid = store_mod.photo_id(utc(*when))
        src = os.path.join(self.dir, "src.jpg")
        with open(src, "wb") as fh:
            fh.write(b"x" * 100)
        with mock.patch.object(store_mod.PhotoStore, "_shrink", return_value=False):
            self.photos.add(cid, utc(*when), src, "schedule")
        return pid

    def test_pages_days_and_neighbours(self):
        ids = [self.put(2026, 6, d, h) for d in (1, 2, 3) for h in (11, 23)]
        got, more = self.photos.page("1", limit=4)
        self.assertEqual([p["id"] for p in got], ids[:1:-1])
        self.assertTrue(more)
        got, more = self.photos.page("1", before=ids[2], limit=4)
        self.assertEqual([p["id"] for p in got], [ids[1], ids[0]])
        self.assertFalse(more)
        # 11 PM in UTC is midnight in British summer time: the next day.
        self.assertEqual(self.photos.days("1", "2026-06"),
                         {"2026-06-01": 1, "2026-06-02": 2, "2026-06-03": 2, "2026-06-04": 1})
        got, _ = self.photos.page("1", day="2026-06-02")
        self.assertEqual([p["id"] for p in got], [ids[2], ids[1]])
        here = self.photos.beside("1", ids[1])
        self.assertEqual((here["older"], here["newer"]), (ids[0], ids[2]))

    def test_no_photo_is_opened_to_list_them(self):
        self.put(2026, 1, 1, 12)
        fresh = store_mod.PhotoStore()
        with mock.patch.object(store_mod, "fingerprint", side_effect=AssertionError), \
                mock.patch.object(store_mod.PhotoStore, "_size", side_effect=AssertionError):
            self.assertEqual(fresh.summary()["1"]["count"], 1)

    def test_a_lost_or_damaged_index_is_made_again(self):
        ids = [self.put(2026, 1, d, 12) for d in (1, 2, 3)]
        index = os.path.join(self.dir, "photos", "1", "2026-01", "index.json")
        os.unlink(self.photos.path("1", ids[0]))
        for damage in ("{", "[]", json.dumps({ids[1]: "x", "../../settings": [1, ""]}), None):
            if damage is None:
                os.unlink(index)
            else:
                with open(index, "w") as fh:
                    fh.write(damage)
            got = store_mod.PhotoStore().summary()["1"]
            self.assertEqual((got["count"], got["bytes"]), (2, 200))

    def test_quick_with_years_of_photos(self):
        folder = os.path.join(self.dir, "photos", "1")
        start, rows = utc(2024, 1, 1), {}
        for n in range(24 * 700):
            pid = store_mod.photo_id(start + dt.timedelta(hours=n))
            rows.setdefault(f"{pid[:4]}-{pid[4:6]}", {})[pid] = [1000, "schedule"]
        with mock.patch.object(store_mod.PhotoStore, "_load_month",
                               lambda s, p: rows[os.path.basename(p)]):
            for month in rows:
                os.makedirs(os.path.join(folder, month))
            began = time.monotonic()
            self.photos.summary()
            self.photos.page("1")
            self.photos.days("1", "2025-06")
            self.assertLess(time.monotonic() - began, 1)

    def test_age_deletion_keeps_the_daily_photo(self):
        old = [self.put(2025, 1, d, h) for d in (1, 2) for h in (6, 11, 18)]
        new = self.put(2026, 1, 1, 6)
        choices = {**settings_store.DEFAULTS, "keep_days": 30}
        now = utc(2026, 1, 5, 12)
        self.assertEqual(self.photos.tidy(choices, now), 4)
        left = [p["id"] for p in self.photos.page("1")[0]]
        self.assertEqual(left, [new, old[4], old[1]])
        self.assertEqual(self.photos.tidy(choices, now), 0)
        self.assertEqual(self.photos.tidy({**choices, "keep_days": 0, "keep_daily": False}, now), 0)
        self.assertEqual(self.photos.tidy({**choices, "keep_daily": False}, now), 2)

    def test_age_deletion_touches_nothing_else(self):
        self.put(2020, 1, 1, 12)
        outside = os.path.join(self.dir, "clips")
        os.makedirs(outside)
        root = os.path.join(self.dir, "photos")
        others = [os.path.join(self.dir, "settings.json"),
                  os.path.join(outside, "20200101T120000Z.jpg"),
                  os.path.join(root, "state.json"), os.path.join(root, "settings.json"),
                  os.path.join(root, "20200101T120000Z.jpg"),
                  os.path.join(root, "1", "2020-01", "notes.txt"),
                  os.path.join(root, "1", "2020-01", "holiday.jpg")]
        for path in others:
            with open(path, "w") as fh:
                fh.write("{}")
            os.utime(path, (0, 0))
        # Links that lead out of the folder, by camera and by month.
        month = os.path.join(self.dir, "elsewhere", "2020-02")
        os.makedirs(month)
        away = os.path.join(month, "20200201T120000Z.jpg")
        with open(away, "w") as fh:
            fh.write("x")
        os.symlink(os.path.dirname(month), os.path.join(root, "2"))
        os.symlink(month, os.path.join(root, "1", "2020-02"))
        fresh = store_mod.PhotoStore()
        gone = fresh.tidy({**settings_store.DEFAULTS, "keep_days": 30,
                           "keep_daily": False}, utc(2026, 1, 1))
        self.assertEqual(gone, 1)
        for path in [*others, away]:
            self.assertTrue(os.path.exists(path), path)

    def test_a_month_swapped_for_a_link_is_left_alone(self):
        pid = self.put(2020, 1, 1, 12)
        month = os.path.dirname(self.photos.path("1", pid))
        away = os.path.join(self.dir, "2020-01")
        os.rename(month, away)
        os.symlink(away, month)
        self.assertEqual(self.photos.delete("1", [pid]), 0)
        self.assertTrue(os.path.exists(os.path.join(away, pid + ".jpg")))

    def test_only_checked_names_become_paths(self):
        for cid, pid in (("..", "20200101T120000Z"), ("1", "../x"), ("1/2", "20200101T120000Z"),
                         ("1", "20200101T120000Z\n")):
            with self.assertRaises(ValueError):
                self.photos.path(cid, pid)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg is not installed")
class SeasonTests(Base):
    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ, SEASON_TMP_DIR=os.path.join(self.dir, "tmp"))
        patch.start()
        self.addCleanup(patch.stop)
        self.photos = store_mod.PhotoStore()
        self.live = False
        self.clips = Clips(self.dir)
        self.seasons = season.Seasons(self.photos, self.clips, lambda: self.live)
        # Two a day on 1, 2 and 5 May; 5 May has only an early one.
        for n, (d, h) in enumerate(((1, 5), (1, 11), (2, 11), (2, 16), (5, 6))):
            src = picture(os.path.join(self.dir, "src.jpg"), f"0x{n * 40:02x}8060",
                          "640x360" if n % 2 else "1920x1080")
            self.photos.add("1", utc(2026, 5, d, h), src, "schedule")

    def add_clip(self, day, hour):
        name = f"c{day}-{hour}"
        picture(self.clips.thumb_path(name), "yellow")
        self.clips.records.append({"id": name, "camera": "Nest box ", "thumbnail_cached": True,
                                   "timestamp": utc(2026, 5, day, hour).isoformat()})

    def args(self, first="2026-05-01", last="2026-05-06", clips=False):
        return "1", "Nest Box", first, last, "12:00", clips

    def finish(self, job, seconds=60):
        end = time.monotonic() + seconds
        while job.state == "working" and time.monotonic() < end:
            time.sleep(0.05)
        return job

    def test_the_nearest_photo_and_the_days_missing(self):
        got = season.choose(self.photos, self.clips, *self.args())
        self.assertEqual([os.path.basename(f["path"]) for f in got["frames"]],
                         ["20260501T110000Z.jpg", "20260502T110000Z.jpg", "20260505T060000Z.jpg"])
        self.assertEqual(got["missing"], [["2026-05-03", "2026-05-04"], ["2026-05-06", "2026-05-06"]])
        look = self.seasons.look(*self.args())
        self.assertEqual((look["days"], look["span"], look["far"]), (3, 6, 1))
        self.assertIsNone(look["problem"])

    def test_too_few_days_is_said_plainly(self):
        look = self.seasons.look(*self.args(last="2026-05-02"))
        self.assertIn("Only 2 days have a photo", look["problem"])
        with self.assertRaises(season.SeasonError):
            self.seasons.start(*self.args(last="2026-05-02"), 5)

    def test_clips_only_fill_the_gaps_and_only_when_asked(self):
        self.add_clip(1, 11)
        self.add_clip(3, 20)
        self.add_clip(3, 13)
        with mock.patch.object(season, "date_font", return_value="font"):
            look = self.seasons.look(*self.args())
            self.assertEqual((look["days"], look["clip_days"]), (3, 1))
            got = season.choose(self.photos, self.clips, *self.args(clips=True))
            self.assertEqual([f["clip"] for f in got["frames"]], [False, False, True, False])
            self.assertTrue(got["frames"][2]["path"].endswith("c3-13.jpg"))
        # Where the picture could not be marked as a clip's, none is used.
        with mock.patch.object(season, "date_font", return_value=None):
            self.assertEqual(self.seasons.look(*self.args(clips=True))["days"], 3)

    def test_the_video_plays_in_safari(self):
        job = self.finish(self.seasons.start(*self.args(), 2))
        self.assertEqual((job.state, job.error), ("ready", None))
        info = json.loads(subprocess.run(
            [clip_settings.FFPROBE_BIN, "-v", "error", "-show_streams", "-of", "json", job.path],
            capture_output=True, check=True).stdout)["streams"][0]
        self.assertEqual((info["codec_name"], info["pix_fmt"], info["width"], info["height"]),
                         ("h264", "yuv420p", 1280, 720))
        self.assertAlmostEqual(job.seconds, 1.5, delta=0.1)
        with open(job.path, "rb") as fh:
            data = fh.read()
        self.assertLess(data.index(b"moov"), data.index(b"mdat"))
        self.assertEqual(os.listdir(job.dir), ["season.mp4"])
        self.assertEqual((job.first, job.last, job.used), ("2026-05-01", "2026-05-05", 3))

    def test_works_without_a_font(self):
        with mock.patch.object(season, "date_font", return_value=None):
            job = self.finish(self.seasons.start(*self.args(), 5))
        self.assertEqual((job.state, job.dates), ("ready", False))

    def test_waits_for_live_view_and_one_at_a_time(self):
        self.live = True
        job = self.seasons.start(*self.args(), 5)
        time.sleep(0.3)
        self.assertEqual(job.message, "Waiting for the live view to close")
        self.assertEqual(os.listdir(job.dir), ["date.txt"] if job.dates else [])
        with self.assertRaises(season.Busy):
            self.seasons.start(*self.args(), 5)
        self.live = False
        self.assertEqual(self.finish(job).state, "ready")

    def test_can_be_stopped_and_has_a_time_limit(self):
        self.live = True
        job = self.seasons.start(*self.args(), 5)
        self.seasons.cancel(job.id)
        self.assertEqual(self.finish(job).state, "cancelled")
        self.assertFalse(os.path.exists(job.dir))
        self.live = False
        with mock.patch.object(season, "WORK_SECONDS", -1):
            job = self.finish(self.seasons.start(*self.args(), 5))
        self.assertEqual(job.state, "failed")
        self.assertIn("took too long", job.error)

    def test_a_damaged_photo_costs_one_day(self):
        self.photos.add("1", utc(2026, 5, 4, 11), picture(os.path.join(self.dir, "s.jpg")), "schedule")
        with open(self.photos.path("1", "20260504T110000Z"), "wb") as fh:
            fh.write(b"no")
        job = self.finish(self.seasons.start(*self.args(), 5))
        self.assertEqual((job.state, job.used, job.public()["unreadable"]), ("ready", 3, 1))


class RouterTests(Base):
    def setUp(self):
        super().setUp()
        self.photos = store_mod.PhotoStore()
        cams = lambda: [{"camera_id": 1, "name": "Nest box", "online": True}]  # noqa: E731
        runner = runner_mod.Runner(self.photos, Clips(), cams)
        app = FastAPI()
        app.include_router(router_mod.create_router(
            self.photos, runner, season.Seasons(self.photos, Clips(), lambda: False), cams))
        self.role = "admin"
        auth_patch = mock.patch.object(auth, "current_user", lambda request: {"role": self.role})
        auth_patch.start()
        self.addCleanup(auth_patch.stop)
        self.client = TestClient(app)
        src = os.path.join(self.dir, "src.jpg")
        with open(src, "wb") as fh:
            fh.write(b"picture")
        with mock.patch.object(store_mod.PhotoStore, "_shrink", return_value=False):
            self.pid = self.photos.add("1", utc(2026, 1, 5, 12), src, "schedule")

    def test_choices_are_for_admins(self):
        put = {"cameras": {"1": {"every": "1"}}}
        self.role = "user"
        self.assertEqual(self.client.put("/api/photos/settings", json=put).status_code, 403)
        self.assertEqual(self.client.delete(f"/api/photos/1/photo/{self.pid}").status_code, 403)
        self.assertEqual(self.client.get("/api/photos/old?keep_days=30&keep_daily=1").status_code, 403)
        self.role = "admin"
        cam = self.client.put("/api/photos/settings", json=put).json()["cameras"][0]
        self.assertEqual((cam["every"], cam["per_day"]), ("1", 24))
        self.assertTrue(cam["next"])
        bad = self.client.put("/api/photos/settings", json={"cameras": {"7": {"every": "1"}}})
        self.assertEqual(bad.status_code, 400)

    def test_everyone_can_look(self):
        self.role = "user"
        cam = self.client.get("/api/photos").json()["cameras"][0]
        self.assertEqual((cam["count"], cam["every"]), (1, "off"))
        got = self.client.get("/api/photos/1/list").json()
        self.assertEqual(got["photos"][0]["id"], self.pid)
        self.assertEqual(self.client.get("/api/photos/1/days?month=2026-01").json(),
                         {"days": {"2026-01-05": 1}})
        r = self.client.get(f"/api/photos/1/photo/{self.pid}.jpg?small=1")
        self.assertEqual((r.status_code, r.content), (200, b"picture"))
        self.assertIn("Nest-box-2026-01-05-1200.jpg", r.headers["content-disposition"])
        self.assertIsNone(self.client.get(f"/api/photos/1/photo/{self.pid}").json()["older"])

    def test_delete_one(self):
        self.assertEqual(self.client.delete(f"/api/photos/1/photo/{self.pid}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/photos/1/photo/{self.pid}.jpg").status_code, 404)
        self.assertFalse(os.path.exists(self.photos.path("1", self.pid)))

    def test_bad_addresses_are_refused(self):
        for path, status in (("1/list?before=x", 400), ("1/list?day=2026-13-01", 400),
                             ("1/days?month=2026-1", 400), ("a.b/list", 404),
                             ("1/photo/..%2Fstate.json", 404), ("1/photo/state.jpg", 404),
                             ("1/season?from=x&to=2026-01-01", 400),
                             ("1/season?from=2020-01-01&to=2025-01-01", 400),
                             ("season/x/file", 404)):
            self.assertEqual(self.client.get("/api/photos/" + path).status_code, status, path)
        few = self.client.post("/api/photos/1/season", json={
            "from": "2026-01-01", "to": "2026-01-10", "at": "12:00"})
        self.assertEqual(few.status_code, 400)
        self.assertIn("Only 1 day has a photo", few.json()["detail"])


class CaptureTests(unittest.TestCase):
    """The shared way of taking a picture gives way and gives up."""

    def grab(self, stop=None, seconds=0.6):
        import asyncio
        ended = []

        async def slow(*args):
            try:
                await asyncio.sleep(60)
            finally:
                ended.append(True)
        with mock.patch.object(capture, "_grab_async", slow), \
                mock.patch.object(capture, "LIVE_SECONDS", seconds):
            began = time.monotonic()
            with self.assertRaises(capture.CaptureError) as caught:
                capture.grab_live_frame("1", "/nowhere.jpg", stop=stop)
        self.assertLess(time.monotonic() - began, 5)
        self.assertEqual(ended, [True])     # not left running on the Blink loop
        return str(caught.exception)

    def test_late(self):
        self.assertIn("did not answer in time", self.grab())

    def test_live_view_opened(self):
        self.assertIn("live view was opened", self.grab(stop=lambda: True, seconds=30))

    def test_one_camera_at_a_time(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(capture, "THUMB_DIR", folder), camera_use.lock:
            with self.assertRaises(capture.CaptureError):
                capture.capture("1", "live", Clips(), {}, live_opener=lambda *a: a)


if __name__ == "__main__":
    unittest.main()
