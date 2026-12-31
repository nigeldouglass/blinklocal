"""Snoozing, nearby cameras, choices per camera, and unusual activity.

Every test sets its own clock. Times are local (Europe/London)."""

import asyncio
import json
import os
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="rules-test-"))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.clips import index as clips_index
from app.clips import services
from app.notifications import (api, channels, delivery, nearby, people, poller,
                               snooze, state, subjects, unusual)
from tests.notifications.test_delivery import HOUSE as BOX
from tests.notifications.test_delivery import Base as DeliveryBase

FRONT = "Side Gate"
PORCH = "Porch"


def at(*parts, fold=0):
    """Unix time of a local time."""
    return datetime(*parts, fold=fold).timestamp()


class Base(DeliveryBase):
    def setUp(self):
        zone = mock.patch.dict(os.environ, {"TZ": "Europe/London"})
        zone.start()
        time.tzset()
        self.addCleanup(time.tzset)
        self.addCleanup(zone.stop)
        super().setUp()
        self.now = at(2026, 12, 30, 15, 0)
        self.n = 100

    def clip(self, camera, *tags, ago=5.0, summary=""):
        """A new clip, already tagged unless no tags are given."""
        self.n += 1
        self.motion(str(self.n), ago=ago, camera=camera)
        self.copied(str(self.n))
        if tags:
            self.tagged(*tags, clip_id=str(self.n), summary=summary)
        return str(self.n)

    def seen(self, camera, *tags, now=None, **kw):
        """One clip arriving and being settled at once."""
        if now is not None:
            self.now = now
        self.clip(camera, *tags, **kw)
        self.run_due()

    def choose(self, **patch):
        people.update_settings(self.ann, patch)

    def last_why(self, uid=None):
        return self.why(uid or self.ann)[0]


class SnoozeTests(Base):
    def test_it_is_personal_only_for_that_camera_and_ends_by_itself(self):
        self.person("Ben")
        snooze.start(self.ann, BOX + " ", "1h", self.now)
        self.seen(BOX, "cat")
        self.assertEqual((self.titles("Ann"), self.titles("Ben")), ([], ["Cat at " + BOX]))
        self.assertEqual(self.last_why(), "snoozed")
        self.seen(PORCH, "cat", now=self.now + 600)
        self.assertEqual(self.titles("Ann"), ["Cat at Porch"])
        self.seen(BOX, "cat", now=self.now + 3600)
        self.assertEqual(self.titles("Ann"), ["Cat at Porch", "Cat at " + BOX])

    def test_a_clip_from_during_it_is_not_sent_once_it_is_over(self):
        snooze.start(self.ann, BOX, "30m", self.now - 1790)
        clip = self.clip(BOX)           # 5 seconds ago, not tagged yet
        self.now += 60
        self.tagged("person", clip_id=clip)
        self.run_due()
        self.assertEqual((self.sent, self.last_why()), ([], "snoozed"))

    def test_ending_it_early_starts_alerts_again(self):
        snooze.start(self.ann, BOX, "3h", self.now)
        self.assertEqual(snooze.active(self.ann, self.now),
                         [{"camera": BOX, "until": self.now + 3 * 3600}])
        snooze.end(self.ann, BOX, self.now + 60)
        self.assertEqual(snooze.active(self.ann, self.now + 60), [])
        self.seen(BOX, "cat", now=self.now + 120)
        self.assertEqual(len(self.sent), 1)

    def test_batteries_arming_and_system_problems_still_get_through(self):
        snooze.start(self.ann, "House", "morning", self.now)
        for kind in ("low_battery", "armed", state.SYSTEM):
            asyncio.run(poller.record_event("House", kind, kind))
        self.run_due()
        self.assertEqual(len(self.sent), 3)

    def test_until_tomorrow_morning(self):
        for now, end in (((2026, 12, 30, 22, 0), (2026, 12, 31, 7, 0)),
                         ((2026, 12, 31, 0, 30), (2026, 12, 31, 7, 0)),
                         ((2026, 12, 31, 5, 30), (2027, 1, 1, 7, 0)),
                         # the clocks go forward, then back, that night
                         ((2027, 3, 27, 22, 0), (2027, 3, 28, 7, 0)),
                         ((2026, 10, 24, 22, 0), (2026, 10, 25, 7, 0))):
            self.assertEqual(snooze.end_of("morning", at(*now)), at(*end), now)
        # An hour is an hour, even when the clock repeats one.
        before = at(2026, 10, 25, 1, 30)
        self.assertEqual(snooze.end_of("1h", before) - before, 3600)

    def test_it_is_on_disk_and_damage_does_not_stop_alerts(self):
        snooze.start(self.ann, BOX, "1h", self.now)
        with open(people._path()) as fh:
            kept = json.load(fh)["people"][self.ann]["snoozes"]
        self.assertEqual(kept[BOX.lower()]["until"], self.now + 3600)
        people.set_extra(self.ann, "snoozes", {BOX.lower(): "x", "b": {"from": None}})
        self.seen(BOX, "cat")
        self.assertEqual(len(self.sent), 1)

    def test_the_signed_in_person_changes_only_their_own(self):
        ben = self.person("Ben")
        app = FastAPI()
        app.include_router(api.router)
        app.dependency_overrides[api.me] = lambda: {"id": self.ann, "role": "user"}
        client = TestClient(app)
        got = client.put("/api/notifications/me/snooze",
                         json={"camera": BOX, "length": "30m"}).json()
        self.assertEqual([s["camera"] for s in got["snoozes"]], [BOX])
        self.assertEqual(snooze.active(ben), [])
        for bad in ({"camera": BOX, "length": "99h"}, {"camera": " ", "length": "1h"},
                    {"camera": "x" * 101, "length": "1h"}):
            self.assertEqual(client.put("/api/notifications/me/snooze", json=bad).status_code, 400)
        got = client.delete("/api/notifications/me/snooze", params={"camera": BOX}).json()
        self.assertEqual(got["snoozes"], [])


class NearbyTests(Base):
    def replacing(self):
        async def send(alert, user):
            self.sent.append((user["name"], alert))
        channels.register("test", "Test", send, lambda: True, default_on=True,
                          replaces=lambda user: True)

    def test_followers_are_held_back_where_an_alert_cannot_be_replaced(self):
        self.seen(PORCH, "cat")
        self.seen(FRONT, "cat", now=self.now + 60)
        self.assertEqual(self.titles(), ["Cat at Porch"])
        self.assertEqual(self.last_why(), "nearby")
        # Side Gate was never named, so its next clip is news.
        self.seen(FRONT, "cat", now=self.now + 90)
        self.assertEqual(self.titles(), ["Cat at Porch", "Cat at " + FRONT])

    def test_followers_quietly_replace_the_first_where_they_can(self):
        self.replacing()
        self.seen(PORCH, "cat", summary="A cat walks past.")
        first = self.sent[0][1]
        self.assertEqual((first["message"].split("\n")[0], first["update"]),
                         ("A cat walks past.", None))
        self.seen(FRONT, "cat", now=self.now + 60)
        self.seen(BOX, "hedgehog", now=self.now + 50)
        self.assertEqual(self.titles(), [
            "Cat at Porch", "Cat at Porch and Side Gate",
            "Cat at Porch, cat at Side Gate, hedgehog at Upper nest box"])
        for _name, later in self.sent[1:]:
            self.assertEqual((later["thread"], later["update"], later["priority"],
                              later["clip_id"]), (first["thread"], True, 2, first["clip_id"]))
        self.assertIn("Hedgehog at Upper nest box, 3:01 PM", self.sent[2][1]["message"])

    def test_clips_ready_together_go_in_one_alert(self):
        self.clip(PORCH, "cat", ago=60)
        self.clip(FRONT, "cat", ago=30)
        self.clip(BOX, "cat", ago=10)
        self.run_due()
        self.assertEqual(self.titles(), ["Cat at Porch, Side Gate and Upper nest box"])
        self.assertEqual(self.why(self.ann), ["sent"] * 3)
        self.seen(FRONT, "cat", now=self.now + 150)     # its own quiet time
        self.assertEqual(self.last_why(), "grouped")

    def test_something_more_important_gets_its_own_alert(self):
        self.replacing()
        self.seen(PORCH, "cat")
        self.seen(FRONT, "person", now=self.now + 30)
        self.seen(BOX, "cat", now=self.now + 30)
        self.assertEqual(self.titles(), ["Cat at Porch", "Person at " + FRONT,
                                         "Person at Side Gate, cat at Upper nest box"])
        self.assertEqual([a["update"] for _n, a in self.sent], [None, None, True])
        self.assertNotEqual(self.sent[0][1]["thread"], self.sent[1][1]["thread"])

    def test_two_minutes_across_midnight_and_the_clocks_going_back(self):
        for first in (at(2026, 12, 30, 23, 59, 20), at(2026, 10, 25, 1, 59, 20)):
            self.sent.clear()
            self.seen(PORCH, "cat", now=first)
            self.seen(FRONT, "cat", now=first + 100)
            self.assertEqual(len(self.sent), 1)
            self.seen(BOX, "cat", now=first + 121)
            self.assertEqual(len(self.sent), 2)

    def test_the_switch_turns_it_off(self):
        self.choose(group_nearby=False)
        self.seen(PORCH, "cat")
        self.seen(FRONT, "cat", now=self.now + 5)
        self.assertEqual(len(self.sent), 2)
        self.assertIsNone(self.sent[0][1]["thread"])

    def test_nothing_joins_an_alert_that_failed(self):
        async def broken(alert, user):
            raise RuntimeError("no route")
        self.replacing()
        works = channels.get("test").send
        channels.register("test", "Test", broken, lambda: True, default_on=True)
        self.seen(PORCH, "cat")
        channels.register("test", "Test", works, lambda: True, default_on=True)
        self.seen(FRONT, "cat", now=self.now + 30)
        self.assertEqual(self.titles(), ["Cat at " + FRONT])

    def test_nothing_joins_an_alert_a_restart_cut_off(self):
        self.clip(PORCH, "cat")

        async def stopped(*args):
            raise asyncio.CancelledError
        with mock.patch.object(delivery, "_send", stopped):
            with self.assertRaises(asyncio.CancelledError):
                self.run_due()
        self.seen(FRONT, "cat", now=self.now + 30)
        self.run_due(60)
        self.assertEqual(self.titles(), ["Cat at " + FRONT])

    def test_each_person_has_their_own_group(self):
        self.person("Ben", muted_cameras=[PORCH])
        self.seen(PORCH, "cat")
        self.seen(FRONT, "cat", now=self.now + 30)
        self.assertEqual((self.titles("Ann"), self.titles("Ben")),
                         (["Cat at Porch"], ["Cat at " + FRONT]))

    def test_many_cameras_are_counted(self):
        items = [{"label": w, "camera": c, "time": ""} for w, c in
                 (("Cat", "A"), ("Fox", "B"), ("Cat", "C"), ("Cat", "D"))]
        self.assertEqual(nearby.title({"items": items}), "Movement at 4 cameras")


class CameraChoiceTests(Base):
    def test_a_camera_can_differ_from_the_usual_choice(self):
        self.choose(about="chosen", subjects=["person"], group_nearby=False,
                    camera_subjects={BOX: {"about": "chosen", "subjects": ["animal"]},
                                     PORCH: {"about": "any", "subjects": []}})
        for camera in (FRONT, BOX, PORCH):
            self.seen(camera, "fox", now=self.now + 400)
        self.assertEqual(self.titles(), ["Fox at " + BOX, "Fox at Porch"])
        self.seen(BOX, "person", now=self.now + 400)
        self.assertEqual(self.last_why(), "not_chosen")
        self.choose(camera_subjects={BOX.lower(): None})
        self.assertEqual(list(people.get_settings(self.ann)["camera_subjects"]), [PORCH])
        self.seen(BOX, "person", now=self.now + 400)
        self.assertEqual(self.titles()[-1], "Person at " + BOX)

    def test_choices_made_before_this_carry_over(self):
        people._write({self.ann: {"settings": {
            "enabled": True, "about": "chosen", "subjects": ["cat"], "unsure": False,
            "muted_cameras": [PORCH], "armed": False, "low_battery": True,
            "quiet_hours": {"enabled": False, "start": "22:00", "end": "06:30"},
            "channels": {}}}})
        mine = people.get_settings(self.ann)
        self.assertEqual((mine["subjects"], mine["muted_cameras"], mine["armed"]),
                         (["cat"], [PORCH], False))
        self.assertEqual((mine["camera_subjects"], mine["package_cameras"],
                          mine["group_nearby"], mine["ntfy_updates"]), ({}, [], True, False))
        self.assertFalse(mine["unusual"]["person"]["enabled"])
        self.assertFalse(mine["unusual"]["absence"]["enabled"])
        self.seen(FRONT, "cat")
        self.seen(FRONT, "person", now=self.now + 400)
        self.assertEqual(self.titles(), ["Cat at " + FRONT])

    def test_packages_on_chosen_cameras(self):
        self.choose(about="chosen", subjects=["cat"], package_cameras=[FRONT],
                    group_nearby=False)
        self.seen(FRONT, "delivery", "van")
        self.seen(PORCH, "package", now=self.now + 10)
        self.assertEqual(self.titles(), ["Package at " + FRONT])

    def test_a_person_with_a_package_is_one_alert(self):
        self.choose(package_cameras=[FRONT])
        self.seen(FRONT, "person", "package")
        self.seen(FRONT, "package", now=self.now + 40)
        self.assertEqual(self.titles(), ["Person and package at " + FRONT])
        self.assertEqual(subjects.seen(["person", "parcel"], ["person"])["label"], "Person")

    def test_bad_settings_are_refused_and_damaged_ones_ignored(self):
        for bad in ({"camera_subjects": []}, {"camera_subjects": {"": None}},
                    {"camera_subjects": {"A": {"about": "any"}}},
                    {"camera_subjects": {"A": {"about": "none", "subjects": []}}},
                    {"camera_subjects": {"A": {"about": "any", "subjects": ["<b>"]}}},
                    {"package_cameras": "A"}, {"group_nearby": 1},
                    {"unusual": {}}, {"unusual": {"person": {"start": "7"}}},
                    {"unusual": {"person": {"start": "05:00"}}},
                    {"unusual": {"absence": {"nights": 1}}},
                    {"unusual": {"absence": {"nights": True}}},
                    {"unusual": {"absence": {"animals": ["unicorn"]}}},
                    {"unusual": {"ghost": {"enabled": True}}}):
            with self.assertRaises(ValueError, msg=bad):
                people.update_settings(self.ann, bad)
        people._write({self.ann: {"settings": {
            "camera_subjects": {"A": 3, "B": {"about": "any"}}, "package_cameras": "x",
            "group_nearby": None, "unusual": {"person": {"cameras": 4}, "absence": 2}}}})
        self.seen(FRONT, "cat")
        self.assertEqual(len(self.sent), 1)


class OddHoursTests(Base):
    def setUp(self):
        super().setUp()
        self.rule(enabled=True, cameras=[FRONT])
        self.choose(about="chosen", subjects=["cat"])

    def rule(self, **patch):
        self.choose(unusual={"person": patch})

    def test_only_those_hours_and_cameras(self):
        for when, camera in (((2026, 12, 30, 23, 59), FRONT), ((2026, 12, 31, 0, 0), FRONT),
                             ((2026, 12, 31, 2, 0), PORCH), ((2026, 12, 31, 5, 0), FRONT)):
            self.seen(camera, "person", now=at(*when) + 5)
        self.assertEqual(len(self.sent), 1)
        alert = self.sent[0][1]
        self.assertTrue(alert["title"].startswith("Person at Side Gate, 12:00 AM"))
        self.assertEqual(alert["priority"], 4)

    def test_hours_past_midnight_and_the_clocks_changing(self):
        self.rule(start="22:00", end="02:00")
        # 28 March 2027 has no 1 o'clock; 25 October 2026 has two.
        for when, expected in ((at(2027, 3, 28, 0, 59), 1), (at(2027, 3, 28, 0, 59) + 120, 0),
                               (at(2026, 10, 25, 1, 30), 1), (at(2026, 10, 25, 1, 30, fold=1), 1),
                               (at(2026, 10, 25, 1, 59, fold=1) + 120, 0)):
            self.sent.clear()
            self.seen(FRONT, "person", now=when + 5)
            self.assertEqual(len(self.sent), expected, datetime.fromtimestamp(when))

    def test_quiet_hours_win_unless_told_otherwise(self):
        self.choose(quiet_hours={"enabled": True, "start": "23:00", "end": "06:30"})
        self.seen(FRONT, "person", now=at(2026, 12, 31, 1, 0))
        self.assertEqual((self.sent, self.last_why()), ([], "quiet_hours"))
        self.rule(in_quiet_hours=True)
        self.seen(FRONT, "person", now=at(2026, 12, 31, 2, 0))
        self.assertEqual(len(self.sent), 1)
        self.seen(FRONT, "cat", now=at(2026, 12, 31, 3, 0))
        self.assertEqual((len(self.sent), self.last_why()), (1, "quiet_hours"))

    def test_a_quiet_clip_does_not_get_through_because_the_ai_was_slow(self):
        self.rule(in_quiet_hours=True, end="07:00")
        self.choose(about="any",
                    quiet_hours={"enabled": True, "start": "23:00", "end": "06:30"})
        self.now = at(2026, 12, 31, 6, 29, 30)
        clip = self.clip(FRONT)
        self.assertTrue(self.run_due())
        self.tagged("cat", clip_id=clip)
        self.run_due(60)
        self.assertEqual((self.sent, self.last_why()), ([], "quiet_hours"))

    def test_it_gets_through_after_a_person_just_before(self):
        self.choose(subjects=["person"])
        self.seen(FRONT, "person", now=at(2026, 12, 30, 23, 58))
        for minute in (1, 3):
            self.seen(FRONT, "person", now=at(2026, 12, 31, 0, minute))
        self.assertEqual(len(self.sent), 2)

    def test_a_snoozed_or_switched_off_camera_stays_silent(self):
        now = at(2026, 12, 31, 1, 0)
        snooze.start(self.ann, FRONT, "1h", now)
        self.seen(FRONT, "person", now=now + 60)
        self.choose(muted_cameras=[FRONT])
        self.seen(FRONT, "person", now=now + 7200)
        self.assertEqual(self.why(self.ann), ["camera_off", "snoozed"])


class AbsenceTests(Base):
    """Seen each night until 20 December, then not at all."""

    def setUp(self):
        super().setUp()
        self.choose(unusual={"absence": {"enabled": True, "nights": 3}})
        self.run = False
        for patch in (mock.patch.object(unusual, "_clips", self.clips),
                      mock.patch.object(unusual, "_library", self.library),
                      mock.patch.object(unusual, "_busy", lambda: self.run),
                      mock.patch.object(unusual, "working",
                                        lambda session, now: {BOX.lower()} if self.up else set())):
            patch.start()
            self.addCleanup(patch.stop)
        self.up, self.found = True, []
        for day in range(8, 21):
            self.visit(date(2026, 12, day))

    def library(self):
        return self.found

    def visit(self, night, *tags, camera=BOX, hour=23):
        when = datetime(night.year, night.month, night.day, hour, 30).timestamp()
        self.found.append({"id": f"v{len(self.found)}", "camera": camera,
                           "tags": list(tags) or ["hedgehog"],
                           "timestamp": datetime.fromtimestamp(when, timezone.utc).isoformat()})

    def watch(self, first, last, hours=range(24)):
        """Look every 5 minutes on these nights, server up in hours."""
        now = datetime(first.year, first.month, first.day, 12).timestamp()
        end = datetime.combine(last + timedelta(days=1), datetime.min.time()
                               ).replace(hour=12).timestamp()
        data = unusual._read()
        with mock.patch.object(unusual, "_read", lambda: data), \
                mock.patch.object(unusual, "_write", lambda d: None):
            while now < end:
                if datetime.fromtimestamp(now).hour in hours:
                    unusual.sample(None, now)
                now += 300
        unusual._write(data)

    def look(self, *when):
        raised = unusual.look(at(*when))
        asyncio.run(delivery.run_due(at(*when) + 1))
        return raised

    def dec(self, *days):
        return [date(2026, 12, d) for d in days]

    def test_one_alert_for_one_absence(self):
        self.watch(*self.dec(21, 27))
        self.assertEqual(self.look(2026, 12, 23, 13), 0)     # two nights
        self.assertEqual(self.look(2026, 12, 24, 11, 59), 0)
        self.assertEqual(self.look(2026, 12, 24, 12, 0), 1)
        (_n, alert), = self.sent
        self.assertEqual((alert["title"], alert["kind"]),
                         ("No hedgehog clips for 3 nights", "absence"))
        self.assertEqual(alert["message"], "The last certain one was at Upper nest box "
                                           "on 20 Dec 26, 11:30 PM.")
        self.assertTrue(alert["url"].endswith("/#/diary"))
        for day in (24, 25, 26, 27, 28):
            self.assertEqual(self.look(2026, 12, day, 14), 0)
        self.assertEqual(len(self.sent), 1)

    def test_told_again_only_after_it_has_been_back(self):
        self.watch(*self.dec(21, 31))
        self.look(2026, 12, 24, 13)
        self.visit(date(2026, 12, 26), "animal")        # could be anything
        self.assertEqual(self.look(2026, 12, 30, 13), 0)
        self.found.pop()
        self.visit(date(2026, 12, 27))
        self.assertEqual(self.look(2026, 12, 30, 13), 0)
        self.assertEqual(self.look(2026, 12, 31, 13), 1)

    def test_civil_hours_and_quiet_hours(self):
        self.watch(*self.dec(21, 27))
        self.choose(quiet_hours={"enabled": True, "start": "12:00", "end": "15:00"})
        for hour in (0, 3, 9, 13, 20, 23):
            self.assertEqual(self.look(2026, 12, 24, hour, 30), 0, hour)
        self.assertEqual(self.look(2026, 12, 24, 15, 30), 1)

    def test_an_event_a_restart_left_behind_waits_for_a_better_hour(self):
        self.watch(*self.dec(21, 27))
        unusual.look(at(2026, 12, 24, 19, 59))
        with state._lock:
            st = state.load()
            st["events"][0]["noted_at"] = at(2026, 12, 24, 19, 59)
            state.save(st)
        asyncio.run(delivery.run_due(at(2026, 12, 25, 2)))
        self.assertEqual(self.sent, [])
        for _ in range(2):
            asyncio.run(delivery.run_due(at(2026, 12, 25, 12, 5)))
        self.assertEqual(len(self.sent), 1)

    def test_nights_nobody_was_watching_do_not_count(self):
        self.watch(*self.dec(21, 21))
        self.up = False
        self.watch(*self.dec(22, 22))           # Blink, a camera or tagging was off
        self.up = True
        self.watch(*self.dec(23, 24))
        self.assertEqual(self.look(2026, 12, 25, 13), 0)
        self.assertEqual(unusual.assess(["hedgehog"], at(2026, 12, 25, 13))
                         ["hedgehog"]["stopped"], "not_watched")
        self.watch(*self.dec(25, 25))
        self.assertEqual(self.look(2026, 12, 26, 13), 1)
        self.assertEqual(self.titles(), ["No hedgehog clips for 3 nights"])

    def test_only_the_hours_it_comes_in_matter(self):
        self.watch(*self.dec(21, 23), hours=[*range(18, 24), *range(0, 7)])
        self.assertEqual(self.look(2026, 12, 24, 13), 1)

    def test_a_server_off_at_that_hour_says_nothing(self):
        self.watch(*self.dec(21, 23), hours=[h for h in range(24) if h != 23])
        self.assertEqual(self.look(2026, 12, 24, 13), 0)

    def test_clips_with_no_tags_and_a_tagging_run_hold_it_back(self):
        self.watch(*self.dec(21, 24))
        self.run = True
        self.assertEqual(self.look(2026, 12, 24, 13), 0)
        self.run = False
        self.visit(date(2026, 12, 22), "x")
        self.found[-1]["tags"] = []
        self.assertEqual(self.look(2026, 12, 24, 13), 0)
        self.tagged(clip_id=self.found[-1]["id"])       # looked at, nothing there
        self.assertEqual(self.look(2026, 12, 24, 13), 1)

    def test_it_must_have_been_a_regular(self):
        self.watch(*self.dec(21, 27))
        self.found = self.found[-(unusual.MIN_SEEN - 1):]
        self.assertEqual(self.look(2026, 12, 24, 13), 0)
        self.found = []
        self.assertEqual(self.look(2026, 12, 24, 13), 0)

    def test_deleting_its_clips_is_not_an_absence(self):
        self.watch(*self.dec(21, 24))
        self.visit(date(2026, 12, 22))
        self.look(2026, 12, 24, 13)
        self.found.pop()
        self.assertEqual(self.look(2026, 12, 24, 14), 0)

    def test_it_is_private_to_the_person_who_asked(self):
        ben = self.person("Ben")
        self.watch(*self.dec(21, 24))
        self.look(2026, 12, 24, 13)
        self.assertEqual(self.titles("Ben"), [])
        self.assertEqual(state.recent_events(5, ben, admin=True), [])
        self.assertEqual(len(state.recent_events(5, self.ann)), 1)

    def test_nights_the_clocks_change(self):
        self.assertNotIn(1, unusual._hours_of(date(2027, 3, 27)))
        self.assertEqual(unusual._hours_of(date(2026, 10, 24))[1], 2)
        self.watch(date(2027, 3, 26), date(2027, 3, 28))
        self.watch(date(2026, 10, 24), date(2026, 10, 24))
        data = unusual._read()
        self.assertTrue(unusual._watched(data, date(2027, 3, 27), {BOX.lower()}, {1, 2}))

    def test_a_damaged_note_only_means_a_longer_wait(self):
        self.watch(*self.dec(21, 24))
        for text in ("{", '{"nights": 3, "latest": {}}', '{"nights": {"a": {"b": [1]}}, "latest": {}}'):
            with open(unusual._path(), "w") as fh:
                fh.write(text)
            self.assertEqual(self.look(2026, 12, 24, 13), 0)


class WorkingTests(Base):
    def setUp(self):
        super().setUp()
        self.sync = SimpleNamespace(
            sync_id="5", network_id="5", name="Home", status="online", local_storage=True,
            local_storage_status={}, network_info={"network": {"armed": True}})
        self.cam = SimpleNamespace(name="House ", camera_id="7", status="done",
                                   motion_enabled=True, sync=self.sync)
        self.session = SimpleNamespace(state="logged_in", blink=SimpleNamespace(
            homescreen={}, sync={"Home": self.sync}, cameras={"House": self.cam},
            last_refresh=None))
        for patch in (mock.patch.dict(clips_index.last_answer,
                                      {"blink": self.now - 60, "drive": self.now - 60}),
                      mock.patch.object(delivery, "_copies_clips", lambda camera: True),
                      # facts.seconds refuses times after the real one
                      mock.patch("app.health.facts.seconds", lambda v: v)):
            patch.start()
            self.addCleanup(patch.stop)

    def test_everything_has_to_be_working(self):
        def now():
            return unusual.working(self.session, self.now)
        self.assertEqual(now(), {"house"})
        for thing, name, value in ((self.cam, "motion_enabled", False),
                                   (self.cam, "status", "offline"),
                                   (self.sync, "status", "offline"),
                                   (self.sync, "network_info", {"network": {"armed": False}}),
                                   (self.sync, "network_info", None),
                                   (self.sync, "local_storage_status", {"usb_storage_full": True}),
                                   (self.session, "state", "needs_otp")):
            with mock.patch.object(thing, name, value):
                self.assertEqual(now(), set(), name)
        for name, quiet in (("blink", unusual.BLINK_QUIET), ("drive", unusual.DRIVE_QUIET)):
            with mock.patch.dict(clips_index.last_answer, {name: self.now - quiet - 1}):
                self.assertEqual(now(), set(), name)
        self.ai["auto_tag_new_clips"] = False
        self.assertEqual(now(), set())

    def test_samples_are_counted_once_and_old_nights_dropped(self):
        for _ in range(3):
            unusual.sample(self.session, self.now)
        night = unusual._read()["nights"]["2026-12-30"]["house"]
        self.assertEqual((night[15], sum(night)), (1, 1))
        self.now += 40 * 86400
        unusual.sample(self.session, self.now)
        self.assertEqual(list(unusual._read()["nights"]), ["2027-02-08"])

    def test_the_real_library_is_read(self):
        self.clips.merge_manifest([{"id": "9", "camera": "House",
                                    "timestamp": "2026-12-29T23:00:00+00:00", "size": 1}])
        self.tagged("hedgehog", clip_id="9")
        with mock.patch.object(unusual, "_clips", self.clips), \
                mock.patch("app.clips.settings.AI_METADATA_DIR", self.dir + "/ai/metadata"):
            self.assertEqual(services.list_clips(self.clips, limit=0)["clips"][0]["tags"],
                             ["hedgehog"])
            got = unusual.assess(["hedgehog"], self.now)["hedgehog"]
            self.assertEqual((got["last"]["night"], got["seen"], got["ready"]),
                             ("2026-12-29", 1, False))
            got = unusual.overview(self.ann, self.now)["animals"][0]
            self.assertEqual((got["animal"], got["blocked"]), ("hedgehog", False))


if __name__ == "__main__":
    unittest.main()
