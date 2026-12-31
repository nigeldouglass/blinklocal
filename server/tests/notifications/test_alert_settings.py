"""The alert settings and events, using the values Blink really reports."""

import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="alerts-test-"))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.notifications import api, poller, settings_store, state


def cam(**kw):
    base = dict(name="House", motion_detected=False, arm=True, battery="ok")
    base.update(kw)
    return SimpleNamespace(**base)


class PollerTests(unittest.TestCase):
    def setUp(self):
        self.st = {"events": []}
        self.settings = settings_store._default()

    def collect(self, *cams):
        return [e["type"] for e in
                poller._collect_events(self.st, list(cams), self.settings)]

    def test_battery_word_low_alerts_once_until_ok(self):
        self.assertEqual(self.collect(cam()), [])
        self.assertEqual(self.collect(cam(battery="low")), ["low_battery"])
        self.assertEqual(self.collect(cam(battery="low")), [])
        self.assertEqual(self.collect(cam(battery="ok")), [])
        self.assertEqual(self.collect(cam(battery="low")), ["low_battery"])

    def test_battery_percentage_still_uses_the_threshold(self):
        self.assertEqual(self.collect(cam(battery=21)), [])
        self.assertEqual(self.collect(cam(battery=20)), ["low_battery"])
        self.assertEqual(self.collect(cam(battery=15)), [])

    def test_unknown_battery_values_do_not_alert(self):
        for value in (None, "", "unknown"):
            self.assertEqual(self.collect(cam(battery=value)), [])

    def test_arming_change_alerts_after_the_first_look(self):
        self.assertEqual(self.collect(cam(arm=True)), [])
        self.assertEqual(self.collect(cam(arm=False)), ["armed"])
        self.assertEqual(self.collect(cam(arm="unknown")), [])


def found(*times, camera="House"):
    return {"camera": camera, "clips": [{"time": t, "on_drive": True} for t in times]}


T1, T2 = "2026-12-30T22:25:05+00:00", "2026-12-30T22:27:00+00:00"


class MotionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)

        async def answered(blink, store):
            return True

        for target, name, value in (
                (state, "DATA_DIR", tmp.name),
                (state, "STATE_FILE", tmp.name + "/state.json"),
                (poller.people, "anyone_wants_alerts", lambda: True),
                (poller.clips_index, "check_new_clips", answered)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        poller.clips_index.take_detections()

    def tick(self, *detections):
        poller.clips_index._detections.extend(detections)
        session = SimpleNamespace(state="logged_in", blink=SimpleNamespace(
            cameras={"House": cam(name="House ", camera_id="7")}))
        asyncio.run(poller._tick(session))
        return state.load()["events"]

    def test_one_event_per_clip_however_often_it_is_reported(self):
        for _ in range(3):
            self.assertEqual(len(self.tick(found(T1))), 1)
        events = self.tick(found(T1, T2))
        self.assertEqual([e["clip_time"] for e in events], [T2, T1])
        self.assertEqual((events[0]["time"], events[0]["camera_id"]), (T2, "7"))

    def test_motion_with_no_clip_time_is_not_repeated(self):
        self.tick(found())
        self.assertEqual(len(self.tick(found())), 1)

    def test_what_the_ai_saw_is_put_in_the_event(self):
        self.tick(found(T1))
        self.assertIsNone(poller.clip_tagged("House", T2, ["person"], ""))
        poller.clip_tagged("House ", T1, ["night", "hedgehog"], "A hedgehog walks by.")
        event = state.recent_events()[0]
        self.assertEqual((event["title"], event["body"], event["category"]),
                         ("Hedgehog at House", "A hedgehog walks by.", "animal"))

    def test_nothing_is_recorded_while_nobody_wants_alerts(self):
        with mock.patch.object(poller.people, "anyone_wants_alerts", lambda: False):
            self.assertEqual(self.tick(found(T1)), [])
        self.assertEqual(self.tick(), [])

    def test_checks_slow_down_while_the_drive_is_busy(self):
        calls = []

        async def check(blink, store):
            calls.append(1)
            return False

        poller._check.update(next=0.0, wait=60)
        self.addCleanup(poller._check.update, next=0.0, wait=60)
        with mock.patch.object(poller.clips_index, "check_new_clips", check):
            asyncio.run(poller._check_for_clips(None, None, lambda: True))
            self.assertEqual(calls, [])
            for wait in (120, 240, 300, 300):
                poller._check["next"] = 0.0
                asyncio.run(poller._check_for_clips(None, None, None))
                self.assertEqual(poller._check["wait"], wait)


class SettingsApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for name, value in (("DATA_DIR", self.tmp.name),
                            ("SETTINGS_FILE", self.tmp.name + "/settings.json")):
            p = mock.patch.object(settings_store, name, value)
            p.start()
            self.addCleanup(p.stop)
        app = FastAPI()
        app.include_router(api.router)
        from app.account import auth
        app.dependency_overrides[auth.require_admin] = lambda: {}
        self.client = TestClient(app)

    def put(self, body):
        return self.client.put("/api/notifications/settings", json=body)

    def test_the_admin_sets_the_battery_level_and_server(self):
        self.assertEqual(self.put({"battery_threshold_pct": 30}).status_code, 200)
        self.assertEqual(self.put({"battery_threshold_pct": 0}).status_code, 400)
        self.assertEqual(self.put({"ntfy_url": "ftp://x"}).status_code, 400)
        self.assertEqual(self.client.get("/api/notifications/settings").json(),
                         {"ntfy_url": "", "battery_threshold_pct": 30})

    def test_the_stored_ntfy_sign_in_is_never_given_out(self):
        settings_store.update_settings({"ntfy_user": "a", "ntfy_password": "hush"})
        self.assertNotIn("hush", self.client.get("/api/notifications/settings").text)
        self.assertNotIn("hush", self.put({"battery_threshold_pct": 25}).text)

    def test_phones_can_connect_follows_the_bind_address(self):
        with mock.patch.dict(os.environ, {"NTFY_URL": ""}):
            for bind, expected in (("", False), ("127.0.0.1", False),
                                   ("0.0.0.0", True), ("192.168.1.5", True)):
                with mock.patch.dict(os.environ, {"NTFY_BIND": bind}):
                    self.assertEqual(api.phones_can_connect(), expected, bind)


if __name__ == "__main__":
    unittest.main()
