"""Night vision and the Blink app's own alerts, with the real blinkpy
against a stand-in for Blink's servers."""

import os
import tempfile
import types
import unittest

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="blinkset-test-"))

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app import blinkask
from tests import fakeblink
from app.account import auth
from app.blinksettings import alertflags, nightvision, register

CONFIG, UPDATE = "/network/77/camera/1/config", "/network/77/camera/1/update"
OWL = "/networks/77/owls/2/config"
FLAGS = "/notifications/configuration"
COMMAND = {"id": 5, "network_id": 77, "command": "config_set"}
DONE = {"complete": True, "status_code": 908}


class Base(unittest.TestCase):
    def setUp(self):
        self.server = fakeblink.install(self)
        old = nightvision.READ_WAITS
        nightvision.READ_WAITS = (0, 0)
        self.addCleanup(setattr, nightvision, "READ_WAITS", old)
        self.blink = fakeblink.account(self.server, (
            ("Porch ", 1, "catalina"), ("Desk", 2, "owl"),
            ("Garden", 3, "sedona"), ("Shed", 4, None)))
        self.session = types.SimpleNamespace(state="logged_in", blink=self.blink)
        self.app = FastAPI()
        register(self.app, self.session)
        self.app.dependency_overrides[auth.require_admin] = lambda: {"email": "a@b"}
        self.http = TestClient(self.app)
        self.server.answers["/command/5"] = DONE

    def light(self, start):
        """A catalina whose setting follows what it is sent."""
        now = {"v": start}

        def update(data):
            now["v"] = data["illuminator_enable"]
            return COMMAND
        self.server.answers[UPDATE] = update
        self.server.answers[CONFIG] = lambda _: {
            "camera": [{"id": 1, "illuminator_enable": now["v"]}]}

    def night(self, camera_id=1, value=None):
        path = f"/api/blink-settings/night-vision/{camera_id}"
        return self.http.put(path, json={"value": value}) if value \
            else self.http.get(path)


class NightVisionTests(Base):
    def test_catalina_is_read_changed_and_read_back(self):
        self.light(2)
        self.assertEqual(self.night().json()["value"], "auto")
        got = self.night(value="off")
        self.assertEqual((got.status_code, got.json()["value"]), (200, "off"))
        self.assertEqual(self.server.sent(UPDATE), [{"illuminator_enable": 0}])
        self.assertEqual(self.server.asked[-1][1][-len(CONFIG):], CONFIG)

    def test_sends_and_reads_the_same_as_blinkpy(self):
        for name, path in (("Porch ", UPDATE), ("Desk", OWL)):
            cam = self.blink.cameras[name]
            self.server.answers[path] = {}
            reading = CONFIG if name == "Porch " else OWL
            for value in nightvision.VALUES:
                blinkask.blinkloop.run_sync(cam.async_set_night_vision(value))
                theirs = self.server.sent(path)[-1]
                self.server.answers[reading] = {"camera": [theirs]} \
                    if name == "Porch " else theirs
                ours = self.night(cam.camera_id, value)
                self.assertEqual(ours.status_code, 200)
                self.assertEqual(self.server.sent(path)[-1], theirs)

                async def ask():
                    return await cam.night_vision
                self.assertEqual(blinkask.blinkloop.run_sync(ask())
                                 ["illuminator_enable"], value)

    def test_other_models_are_out_of_reach_without_asking(self):
        for camera_id in (3, 4):
            got = self.night(camera_id).json()
            self.assertEqual((got["can_change"], got["value"]), (False, None))
            self.assertEqual(self.night(camera_id, "on").status_code, 409)
        self.assertEqual(self.server.asked, [])

    def test_no_answer_or_an_odd_one_is_a_failure_never_a_value(self):
        for answer in (None, {}, {"camera": []}, {"camera": [{}]},
                       {"camera": [{"illuminator_enable": 9}]},
                       {"camera": [{"illuminator_enable": True}]},
                       {"camera": "x"}, {"message": "Not allowed"}):
            self.server.answers[CONFIG] = answer
            got = self.night()
            self.assertEqual(got.status_code, 502, answer)
            self.assertNotIn("value", got.json())

    def test_busy_is_tried_again_then_said(self):
        self.light(0)
        answer = self.server.answers[CONFIG]
        self.server.answers[CONFIG] = [fakeblink.BUSY, answer]
        self.assertEqual(self.night().json()["value"], "off")
        self.server.answers[UPDATE] = fakeblink.Response(fakeblink.BUSY, 409)
        got = self.night(value="on")
        self.assertEqual(got.status_code, 502)
        self.assertIn("busy", got.json()["detail"])

    def test_not_believed_until_blink_says_so(self):
        self.light(1)
        self.server.answers[UPDATE] = COMMAND       # taken, but no change
        self.assertIn("still says it is on", self.night(value="off").json()["detail"])
        self.server.answers["/command/5"] = {"status_code": 700}
        self.assertIn("did not take", self.night(value="off").json()["detail"])
        self.server.answers[CONFIG] = None
        self.assertIn("not confirmed", self.night(value="off").json()["detail"])
        self.server.answers[UPDATE] = None
        self.assertIn("did not answer", self.night(value="off").json()["detail"])
        self.server.answers[UPDATE] = fakeblink.Response({"message": "No"}, 403)
        self.assertIn("refused", self.night(value="off").json()["detail"])

    def test_time_limit_and_unexpected_errors(self):
        self.server.answers[CONFIG] = RuntimeError("token")
        self.assertIn("could not be reached", self.night().json()["detail"])

        async def slow():
            import asyncio
            await asyncio.sleep(5)
        import asyncio
        with self.assertRaises(blinkask.NoAnswer):
            asyncio.run(blinkask.run(slow(), 0.05))

    def test_bad_values_unknown_camera_signed_out(self):
        self.assertEqual(self.night(value="dim").status_code, 422)
        self.assertEqual(self.night(99).status_code, 404)
        self.session.state = "error"
        self.assertEqual(self.night().status_code, 503)


class AlertTests(Base):
    def setUp(self):
        super().setUp()
        self.flags = {"motion": True, "low_battery": True,
                      "camera_offline": False, "odd": {"a": 1}}

        def post(data):
            self.flags.update(data["notifications"])
            return {"message": "updated"}
        self.gets = lambda _: {"notifications": dict(self.flags)}
        self.server.answers[FLAGS] = lambda data: post(data) if data \
            else self.gets(None)

    def put(self, flag, on):
        return self.http.put("/api/blink-settings/alerts",
                             json={"flag": flag, "on": on})

    def test_only_what_blink_returned(self):
        got = self.http.get("/api/blink-settings/alerts").json()
        self.assertEqual([(a["name"], a["on"]) for a in got["alerts"]],
                         [("Motion", True), ("Low battery", True),
                          ("Camera offline", False)])
        self.assertEqual((got["other"], got["motion"]), (["Odd"], True))
        del self.flags["motion"]
        self.assertIsNone(self.http.get("/api/blink-settings/alerts").json()["motion"])

    def test_sends_only_the_changed_one_and_reads_back(self):
        got = self.put("motion", False)
        self.assertEqual(self.server.sent(FLAGS), [{"notifications": {"motion": False}}])
        self.assertIs(got.json()["motion"], False)
        self.assertEqual(self.server.asked[-1][0], "get")
        self.put("motion", False)
        self.assertEqual(len(self.server.sent(FLAGS)), 1)     # already so

    def test_never_sends_a_name_blink_did_not_give(self):
        for flag in ("made_up", "odd"):
            self.assertEqual(self.put(flag, True).status_code, 404)
        self.assertEqual(self.server.sent(FLAGS), [])

    def test_failures(self):
        for answer, words in ((None, "did not answer"), ({}, "without"),
                              (fakeblink.BUSY, "busy"),
                              ({"notifications": []}, "without")):
            self.server.answers[FLAGS] = answer
            got = self.http.get("/api/blink-settings/alerts")
            self.assertEqual(got.status_code, 502)
            self.assertIn(words, got.json()["detail"])

    def test_not_believed_until_read_back(self):
        self.server.answers[FLAGS] = lambda data: {} if data else self.gets(None)
        self.assertIn("still says it is on", self.put("motion", False).json()["detail"])

    def test_names(self):
        self.assertEqual(alertflags.label("sync_module_offline"), "Sync module offline")
        self.assertEqual(alertflags.label("cameraUsage"), "Camera usage")


class AdminTests(Base):
    def test_admin_only(self):
        def refuse():
            raise HTTPException(403, "Admin access required.")
        self.app.dependency_overrides[auth.require_admin] = refuse
        self.assertEqual(self.night().status_code, 403)
        self.assertEqual(self.night(value="on").status_code, 403)
        self.assertEqual(self.http.get("/api/blink-settings/alerts").status_code, 403)
        self.assertEqual(self.http.put("/api/blink-settings/alerts", json={
            "flag": "motion", "on": False}).status_code, 403)
        self.assertEqual(self.server.asked, [])


if __name__ == "__main__":
    unittest.main()
