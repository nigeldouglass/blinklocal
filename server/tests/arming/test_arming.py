"""Arming, against stand-ins shaped like blinkpy 0.27's own classes."""

import asyncio
import os
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="arming-test-"))

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.account import auth
from app.arming import blink as calls
from app.arming import schedule, scheduler, service, store
from app.arming.router import create_router
from app.notifications import poller, state as alert_state


class FakeSync:
    """blinkpy's BlinkSyncModule: async_arm returns Blink's command and
    leaves network_info alone until get_network_info asks again."""

    def __init__(self, armed=False):
        self.name, self.network_id = "Home", "77"
        self.real = armed
        self.network_info = {"network": {"armed": armed}}
        self.answers = []        # what async_arm returns; empty: success
        self.obeys = self.readable = True
        self.sent = []
        self.camera_config = {}
        self.homescreen = {}

    @property
    def arm(self):
        return self.network_info["network"]["armed"]

    async def async_arm(self, value):
        self.sent.append(value)
        if self.answers:
            return self.answers.pop(0)
        if self.obeys:
            self.real = value
        return {"id": 1, "network_id": 77, "command": "arm"}

    async def get_network_info(self):
        self.network_info = {"network": {"armed": self.real}} if self.readable else None
        return self.readable

    def get_unique_info(self, name):
        return self.homescreen.get(name)

    async def get_camera_info(self, camera_id, unique_info=None):
        return unique_info or self.camera_config[camera_id]


class FakeCamera:
    battery = "ok"

    def __init__(self, sync, camera_id="1", name="House ", on=True):
        self.sync, self.camera_id, self.name = sync, camera_id, name
        self.motion_enabled = on
        sync.camera_config[camera_id] = {"enabled": on}

    @property
    def arm(self):
        return self.motion_enabled

    async def async_arm(self, value):
        self.sync.camera_config[self.camera_id] = {"enabled": value}
        return {"id": 2, "network_id": 77}


class FakeBlink:
    def __init__(self, armed=False):
        self.home = FakeSync(armed)
        self.sync = {"Home": self.home}
        cam = FakeCamera(self.home)
        self.cameras = {cam.name: cam}

    async def get_homescreen(self):
        pass


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for patch in (mock.patch.dict(os.environ, DATA_DIR=self.dir.name),
                      mock.patch.object(calls, "BUSY_WAITS", (0, 0, 0)),
                      mock.patch.object(calls, "READ_WAITS", (0, 0))):
            patch.start()
            self.addCleanup(patch.stop)
        self.blink = FakeBlink()
        self.sync = self.blink.home
        self.control = service.Controller(lambda: self.blink)

    def change(self, target="system:77", want=True, **kw):
        return self.control.start(target, want, "Sam", **kw).result(10)

    def system(self):
        return self.control.snapshot()["systems"][0]


class ChangeTests(Base):
    def test_the_state_shown_is_the_one_blink_gives_back(self):
        self.assertTrue(self.change())
        got = self.system()
        self.assertEqual((got["armed"], got["waiting"], got["error"]), (True, False, None))
        self.assertEqual(got["changed"]["who"], "Sam")

    def test_a_command_that_changes_nothing_is_reported_as_a_failure(self):
        self.sync.obeys = False
        self.assertFalse(self.change())
        got = self.system()
        self.assertFalse(got["armed"])
        self.assertIn("old state", got["error"])
        self.assertEqual(store.recent()[0]["result"], "failed")

    def test_a_busy_system_is_asked_again_then_reported(self):
        busy = {"message": "System is busy, please wait", "code": 307}
        self.sync.answers = [busy]
        self.assertTrue(self.change())
        self.sync.answers = [busy] * 3
        self.assertFalse(self.change(want=False))
        self.assertIn("busy", self.system()["error"])
        self.assertTrue(self.system()["armed"])

    def test_no_answer_and_a_refusal(self):
        self.sync.answers = [None]
        self.change()
        self.assertIn("did not answer", self.system()["error"])
        self.sync.answers = [{"message": "Not allowed", "code": 101}]
        self.change()
        self.assertIn("Not allowed", self.system()["error"])

    def test_an_unreadable_state_keeps_the_last_one_and_says_so(self):
        self.sync.readable = False
        self.change()
        got = self.system()
        self.assertIs(got["armed"], False)
        self.assertIn("not confirmed", got["error"])

    def test_the_error_goes_once_blink_reports_the_change(self):
        self.sync.readable = False
        self.change()
        self.sync.network_info = {"network": {"armed": True}}
        self.assertIsNone(self.system()["error"])

    def test_one_camera(self):
        self.assertTrue(self.change("camera:1", False))
        cam = self.control.snapshot()["cameras"][0]
        self.assertEqual((cam["name"], cam["armed"]), ("House", False))

    def test_a_mini_reads_its_own_switch_from_the_home_screen(self):
        self.sync.homescreen["House "] = {"enabled": False}
        self.sync.network_info = {"network": {"armed": True}}
        self.assertTrue(self.change("camera:1", False))
        self.assertIs(self.blink.cameras["House "].motion_enabled, False)

    def test_waiting_shows_and_refuses_a_second_change(self):
        async def slow(value):
            await asyncio.sleep(0.3)
            self.sync.real = value
            return {"id": 1}
        self.sync.async_arm = slow
        job = self.control.start("system:77", True, "Sam")
        self.assertEqual((self.system()["waiting"], self.system()["armed"]), (True, False))
        with self.assertRaises(service.Waiting):
            self.control.start("system:77", False, "Sam")
        job.result(5)
        self.assertFalse(self.system()["waiting"])

    def test_the_existing_alerts_see_system_and_camera_changes(self):
        st = alert_state._empty()
        cams = list(self.blink.cameras.values())
        look = lambda: [e["title"] for e in poller._collect_events(st, cams, {})]
        self.assertEqual(look(), [])
        self.change()
        self.assertEqual(look(), ["Blink system armed"])
        self.change("camera:1", False)
        self.assertEqual(look(), ["House  disarmed"])
        self.assertEqual(look(), [])
        self.sync.network_info = None       # no answer is not a change
        self.assertEqual(look(), [])


def at(text):
    return time.mktime(time.strptime(text, "%Y-%m-%d %H:%M"))


class ScheduleTests(Base):
    def setUp(self):
        super().setUp()
        zone = mock.patch.dict(os.environ, TZ="Europe/London")
        zone.start()
        time.tzset()
        self.addCleanup(time.tzset)
        self.addCleanup(zone.stop)
        self.now = at("2026-12-28 12:00")       # a Monday
        clock = mock.patch.object(store.time, "time", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.plan = scheduler.ArmingScheduler(self.control, now=lambda: self.now)

    def rule(self, when, armed, days=range(7), **kw):
        return store.save_rule({"time": when, "armed": armed, "days": list(days), **kw})

    def go(self, text):
        self.now = at(text)
        self.plan.tick()

    def test_off_until_turned_on(self):
        self.rule("22:00", True)
        self.go("2026-12-28 22:00")
        self.assertEqual(self.sync.sent, [])

    def test_runs_once_on_its_days(self):
        self.rule("22:00", True, [0])
        store.set_enabled(True)
        self.go("2026-12-28 21:59")
        self.assertEqual(self.sync.sent, [])
        self.go("2026-12-28 22:00")
        self.go("2026-12-28 22:01")
        self.go("2026-12-29 22:01")
        self.assertEqual(self.sync.sent, [True])
        self.assertEqual(store.recent()[0]["who"], "Schedule")

    def test_a_change_by_hand_stands_until_the_next_time(self):
        self.rule("22:00", True)
        self.rule("07:00", False)
        store.set_enabled(True)
        self.go("2026-12-28 22:00")
        self.now = at("2026-12-28 22:10")
        self.change(want=False)
        self.go("2026-12-28 22:11")
        self.assertEqual(self.sync.sent, [True, False])
        self.go("2026-12-29 07:00")
        self.go("2026-12-29 22:00")
        self.assertEqual(self.sync.sent, [True, False, False, True])

    def test_after_downtime_only_the_newest_recent_action_happens(self):
        self.rule("22:00", True)
        self.rule("22:20", False)
        store.set_enabled(True)
        self.go("2026-12-28 22:40")
        self.go("2026-12-28 22:41")
        self.assertEqual(self.sync.sent, [False])

    def test_a_long_missed_action_is_logged_and_left(self):
        self.rule("22:00", True)
        store.set_enabled(True)
        self.go("2026-12-28 23:30")
        self.go("2026-12-28 23:31")
        self.assertEqual(self.sync.sent, [])
        self.assertEqual([e["result"] for e in store.recent()], ["missed"])

    def test_a_failure_is_tried_again_and_given_up_after_an_hour(self):
        self.rule("22:00", True)
        store.set_enabled(True)
        self.sync.answers = [None] * 50
        self.go("2026-12-28 22:00")
        self.now += 30
        self.plan.tick()
        self.assertEqual(len(self.sync.sent), 1)
        self.go("2026-12-28 22:01")
        self.assertEqual(len(self.sync.sent), 2)
        for minute in range(2, 60):
            self.go(f"2026-12-28 22:{minute:02}")
        self.assertLess(len(self.sync.sent), 10)
        self.go("2026-12-28 23:01")
        self.assertEqual(store.recent()[0]["result"], "missed")

    def test_signed_out_at_the_time_then_back(self):
        self.rule("22:00", True)
        store.set_enabled(True)
        blink, self.blink = self.blink, None
        self.go("2026-12-28 22:00")
        self.blink = blink
        self.go("2026-12-28 22:02")
        self.assertEqual(self.sync.sent, [True])

    def test_a_new_rule_does_not_act_on_a_time_already_gone(self):
        store.set_enabled(True)
        self.rule("11:50", True)
        self.go("2026-12-28 12:01")
        self.assertEqual(self.sync.sent, [])

    def test_clock_changes(self):
        """Forward on 28 March 2027, back on 31 October 2027."""
        self.now = at("2027-03-27 12:00")
        self.rule("01:30", True)
        self.rule("22:00", False)
        store.set_enabled(True)
        first = schedule.upcoming(store.get_schedule(), at("2027-03-27 23:00"))[0]
        self.assertEqual(time.strftime("%d %H:%M %Z", time.localtime(first)), "28 02:30 BST")
        before = schedule.upcoming(store.get_schedule(), at("2027-03-27 21:00"))[0]
        after = schedule.upcoming(store.get_schedule(), at("2027-03-28 21:00"))[0]
        self.assertEqual(after - before, 23 * 3600)
        autumn = store.get_schedule()
        hits, handled, t = 0, {}, at("2027-10-31 00:00")
        for _ in range(4 * 60):
            got = schedule.due(autumn, t, handled).get("system")
            if got and got[1]["time"] == "01:30" and t - got[0] < 60:
                hits += 1
                handled["system"] = got[0]
            t += 60
        self.assertEqual(hits, 1)

    def test_a_camera_rule_uses_the_cameras_own_switch(self):
        self.rule("22:00", False, target="camera:1")
        store.set_enabled(True)
        self.go("2026-12-28 22:00")
        self.assertIs(self.blink.cameras["House "].motion_enabled, False)
        self.assertEqual(self.sync.sent, [])

    def test_opposite_rules_at_one_moment_and_bad_ones_are_refused(self):
        self.rule("22:00", True, [0, 1])
        for bad in ({"time": "22:00", "armed": False, "days": [1]},
                    {"time": "25:00", "armed": True, "days": [1]},
                    {"time": "10:00", "armed": True, "days": []},
                    {"time": "10:00", "armed": True, "days": [9]},
                    {"time": "10:00", "days": [1]}):
            with self.assertRaises(ValueError):
                store.save_rule(bad)

    def test_damaged_files_leave_the_schedule_off(self):
        for text in ("{", "[]", '{"enabled": 1, "rules": [{"id": 3}, 4]}'):
            with open(os.path.join(self.dir.name, "arming.json"), "w") as fh:
                fh.write(text)
            with open(os.path.join(self.dir.name, "arming_state.json"), "w") as fh:
                fh.write(text)
            got = store.get_schedule()
            self.assertEqual((got["enabled"], got["rules"]), (False, []))
            self.assertEqual(store.recent(), [])


class RealBlinkpyTests(unittest.TestCase):
    """The same calls through blinkpy's own classes, with its requests
    answered here, so a renamed method or a moved field shows up."""

    def setUp(self):
        from blinkpy import api, camera, sync_module
        from blinkpy.helpers import util
        self.armed, self.enabled, self.posts = False, True, []

        async def post(blink, url, **kw):
            if url.endswith("/network/77/update"):
                return {"network": {"armed": self.armed, "sync_module_error": False}}
            self.posts.append(url.split("test", 1)[1])
            self.armed = {"arm": True, "disarm": False}.get(url.rsplit("/", 1)[1], self.armed)
            self.enabled = {"enable": True, "disable": False}.get(url.rsplit("/", 1)[1], self.enabled)
            return {"id": 5, "network_id": 77}

        async def get(blink, url, **kw):
            if "/command/" in url:
                return {"complete": True, "status_code": 908}
            return {"camera": [{"name": "House ", "id": 1, "enabled": self.enabled}]}

        async def no_wait(seconds):
            pass
        for patch in (mock.patch.object(api, "http_post", post),
                      mock.patch.object(api, "http_get", get),
                      mock.patch.object(api, "sleep", no_wait),
                      mock.patch.object(util, "sleep", no_wait)):
            patch.start()
            self.addCleanup(patch.stop)
        self.blink = mock.Mock(account_id=9, homescreen={})
        self.blink.urls.base_url = "http://test"
        self.sync = sync_module.BlinkSyncModule(self.blink, "Home", 77, [])
        self.sync.network_info = {"network": {"armed": False}}
        self.cam = camera.BlinkCamera(self.sync)
        self.cam.name, self.cam.camera_id, self.cam.network_id = "House ", "1", "77"
        self.cam.motion_enabled = True
        self.blink.sync = {"Home": self.sync}
        self.blink.cameras = {"House ": self.cam}

    def test_system(self):
        self.assertEqual(calls.systems(self.blink), {"77": self.sync})
        asyncio.run(calls.set_system(self.blink, self.sync, True))
        self.assertIs(calls.system_armed(self.sync), True)
        asyncio.run(calls.set_system(self.blink, self.sync, False))
        self.assertIs(calls.system_armed(self.sync), False)
        self.assertEqual([p.rsplit("/", 1)[1] for p in self.posts], ["arm", "disarm"])

    def test_camera(self):
        asyncio.run(calls.set_camera(self.blink, self.cam, False))
        self.assertIs(self.cam.arm, False)
        self.assertEqual(self.posts, ["/network/77/camera/1/disable"])

    def test_a_mini_without_a_sync_module(self):
        from blinkpy.sync_module import BlinkOwl
        owl = BlinkOwl(self.blink, "Desk", 88, {"id": 3, "serial": "x", "enabled": True})

        async def home():
            self.blink.homescreen = {"networks": [{"id": 88, "armed": self.armed}]}
        self.blink.get_homescreen = home
        asyncio.run(calls.set_system(self.blink, owl, True))
        self.assertIs(calls.system_armed(owl), True)


class ApiTests(Base):
    def setUp(self):
        super().setUp()
        app = FastAPI()
        app.include_router(create_router(self.control))
        self.app, self.client = app, TestClient(app)

    def test_only_an_admin_can_change_anything(self):
        def refuse():
            raise HTTPException(403, "Admin access required.")
        self.app.dependency_overrides[auth.require_admin] = refuse
        for method, path in (("PUT", "/system/77"), ("PUT", "/camera/1"),
                             ("PUT", "/schedule"), ("POST", "/schedule/rules"),
                             ("PUT", "/schedule/rules/x"), ("DELETE", "/schedule/rules/x")):
            got = self.client.request(method, "/api/arming" + path, json={"armed": True})
            self.assertEqual(got.status_code, 403, path)
        self.assertEqual(self.client.get("/api/arming").status_code, 200)

    def test_change_and_schedule(self):
        self.app.dependency_overrides[auth.require_admin] = lambda: {"name": "Sam"}
        c = self.client
        self.assertEqual(c.put("/api/arming/system/77", json={"armed": True}).status_code, 202)
        self.assertEqual(c.put("/api/arming/system/9", json={"armed": True}).status_code, 404)
        self.assertEqual(c.put("/api/arming/camera/1", json={"armed": "yes"}).status_code, 422)
        rule = {"time": "22:00", "armed": True, "days": [0, 1]}
        got = c.post("/api/arming/schedule/rules", json=rule).json()
        self.assertFalse(got["enabled"])
        one = got["rules"][0]["id"]
        got = c.put(f"/api/arming/schedule/rules/{one}", json={"time": "21:30"}).json()
        self.assertEqual((got["rules"][0]["time"], got["rules"][0]["days"]), ("21:30", [0, 1]))
        self.assertIsNotNone(c.put("/api/arming/schedule", json={"enabled": True}).json()["next"])
        self.assertEqual(c.post("/api/arming/schedule/rules",
                                json=dict(rule, target="camera:9")).status_code, 400)
        self.assertEqual(c.delete(f"/api/arming/schedule/rules/{one}").json()["rules"], [])
        self.blink = None
        self.assertEqual(c.put("/api/arming/system/77", json={"armed": True}).status_code, 503)
        self.assertFalse(c.get("/api/arming").json()["available"])


if __name__ == "__main__":
    unittest.main()
